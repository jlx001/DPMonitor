"""Process selection and guarded shutdown for development tooling."""
import ctypes
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from ctypes import wintypes


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    parent_pid: int
    name: str
    executable_path: str
    command_line: str


@dataclass(frozen=True)
class ProcessRule:
    name: str = ""
    path_prefix: str = ""
    command_line_contains: str = ""


def _matches(process, rule):
    if not any((rule.name, rule.path_prefix, rule.command_line_contains)):
        return False
    if rule.name and process.name.casefold() != rule.name.casefold():
        return False
    if rule.path_prefix and not process.executable_path.casefold().startswith(
            rule.path_prefix.casefold()):
        return False
    if (rule.command_line_contains
            and rule.command_line_contains.casefold()
            not in process.command_line.casefold()):
        return False
    return True


def select_processes(processes, rules, protected_pids=None):
    protected_pids = set(protected_pids or ())
    selected = {}
    for process in processes:
        if process.pid in protected_pids or process.pid <= 0:
            continue
        if any(_matches(process, rule) for rule in rules):
            selected[process.pid] = process
    return list(selected.values())


def _path_identity(path):
    return os.path.normcase(os.path.normpath(str(path or "")))


def _process_matches_path(process, path):
    identity = _path_identity(path)
    executable = _path_identity(process.executable_path)
    command_line = _path_identity(process.command_line)
    if executable and (
            executable == identity
            or executable.startswith(identity + os.sep)):
        return True
    return bool(identity and identity in command_line)


def find_processes_using_path(path, processes):
    return [
        process for process in processes
        if process.pid > 0 and _process_matches_path(process, path)
    ]


class _RmUniqueProcess(ctypes.Structure):
    _fields_ = [
        ("process_id", wintypes.DWORD),
        ("process_start_time", wintypes.FILETIME),
    ]


class _RmProcessInfo(ctypes.Structure):
    _fields_ = [
        ("process", _RmUniqueProcess),
        ("application_name", wintypes.WCHAR * 256),
        ("service_name", wintypes.WCHAR * 64),
        ("application_type", wintypes.DWORD),
        ("application_status", wintypes.DWORD),
        ("session_id", wintypes.DWORD),
        ("restartable", wintypes.BOOL),
    ]


def _restart_manager_processes(path):
    if os.name != "nt":
        return []
    try:
        restart_manager = ctypes.WinDLL("rstrtmgr")
        session = wintypes.DWORD()
        session_key = ctypes.create_unicode_buffer(256)
        start_result = restart_manager.RmStartSession(
            ctypes.byref(session), 0, session_key)
        if start_result != 0:
            return []
        try:
            resources = (wintypes.LPCWSTR * 1)(str(path))
            register_result = restart_manager.RmRegisterResources(
                session,
                1,
                resources,
                0,
                None,
                0,
                None,
            )
            if register_result != 0:
                return []
            needed = wintypes.DWORD(0)
            count = wintypes.DWORD(0)
            reasons = wintypes.DWORD(0)
            list_result = restart_manager.RmGetList(
                session,
                ctypes.byref(needed),
                ctypes.byref(count),
                None,
                ctypes.byref(reasons),
            )
            if needed.value == 0:
                return []
            entries = (_RmProcessInfo * needed.value)()
            count = wintypes.DWORD(needed.value)
            list_result = restart_manager.RmGetList(
                session,
                ctypes.byref(needed),
                ctypes.byref(count),
                entries,
                ctypes.byref(reasons),
            )
            if list_result != 0:
                return []
            return [
                (
                    int(entries[index].process.process_id),
                    str(entries[index].application_name or ""),
                )
                for index in range(count.value)
            ]
        finally:
            restart_manager.RmEndSession(session)
    except (AttributeError, OSError, TypeError, ValueError):
        return []


def find_path_processes(path, processes):
    found = {
        process.pid: process
        for process in find_processes_using_path(path, processes)
    }
    for pid, application_name in _restart_manager_processes(path):
        if pid not in found:
            found[pid] = ProcessInfo(
                pid, 0, application_name, "", "")
    return list(found.values())


def _process_details(process):
    return {
        "name": process.name,
        "pid": process.pid,
        "path": process.executable_path,
        "command_line": process.command_line,
    }


def close_processes_by_pid(
        processes,
        request_close=None,
        terminate=None,
        sleep=None,
        list_processes=None,
        clock=None,
        timeout_seconds=3):
    request_close = request_close or request_window_close
    terminate = terminate or terminate_process
    sleep = sleep or time.sleep
    list_processes = list_processes or list_windows_processes
    clock = clock or time.monotonic
    pids = {process.pid for process in processes}
    for process in processes:
        try:
            delivered = request_close(process.pid)
            if delivered == 0:
                terminate(process.pid)
        except Exception:
            try:
                terminate(process.pid)
            except Exception:
                pass
    deadline = clock() + max(float(timeout_seconds), 0.0)
    while clock() < deadline:
        remaining = {process.pid for process in list_processes()}
        if not pids.intersection(remaining):
            return
        sleep(0.05)


def release_known_path_processes(
        path,
        known_processes=None,
        list_processes=None,
        close_processes=None):
    list_processes = list_processes or list_windows_processes
    close_processes = close_processes or close_processes_by_pid
    candidates = find_path_processes(path, list_processes())
    known_pids = {
        process.pid for process in (known_processes or [])
    }
    releasable = [
        process for process in candidates
        if process.pid in known_pids and process.pid != os.getpid()
    ]
    if releasable:
        close_processes(releasable)
        candidates = find_path_processes(path, list_processes())
    blocking = [
        _process_details(process)
        for process in candidates
        if process.pid != os.getpid()
    ]
    return {
        "released": not blocking,
        "closed": [_process_details(process) for process in releasable],
        "blocking": blocking,
    }


def codex_process_rules(local_app_data=None):
    local_app_data = (
        local_app_data
        if local_app_data is not None
        else os.environ.get("LOCALAPPDATA", "")
    )
    return [
        ProcessRule(
            name="Codex.exe",
            path_prefix=r"C:\Program Files\WindowsApps\OpenAI.Codex_",
        ),
        ProcessRule(
            name="ChatGPT.exe",
            path_prefix=r"C:\Program Files\WindowsApps\OpenAI.Codex_",
        ),
        ProcessRule(
            name="Codex.exe",
            path_prefix=os.path.join(local_app_data, "OpenAI", "Codex"),
        ),
        ProcessRule(
            name="ChatGPT.exe",
            path_prefix=os.path.join(local_app_data, "OpenAI", "Codex"),
        ),
    ]


def select_codex_processes(
    processes,
    local_app_data=None,
    protected_pids=None,
):
    return select_processes(
        processes,
        codex_process_rules(local_app_data),
        protected_pids=protected_pids,
    )


def is_codex_desktop_process(process):
    name = process.name.casefold()
    command_line = process.command_line.casefold()
    executable_path = process.executable_path.casefold()
    if name == "chatgpt.exe":
        return "--type=" not in command_line
    if name != "codex.exe":
        return False
    if os.sep + "app" + os.sep + "resources" + os.sep in executable_path:
        return False
    cli_tokens = (" app-server", " exec", " mcp", " login", " logout")
    return (
        "--type=" not in command_line
        and not any(token in command_line for token in cli_tokens)
    )


def vscode_install_root(which=None):
    resolver = which or shutil.which
    command = resolver("code")
    if command:
        command_path = os.path.normpath(os.path.abspath(command))
        command_dir = os.path.dirname(command_path)
        if os.path.basename(command_dir).casefold() == "bin":
            return os.path.dirname(command_dir)
        return command_dir

    candidates = []
    program_files = os.environ.get("ProgramFiles", "").strip()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if program_files:
        candidates.append(
            os.path.join(program_files, "Microsoft VS Code"))
    if local_app_data:
        candidates.append(
            os.path.join(
                local_app_data, "Programs", "Microsoft VS Code"))
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return ""


def vscode_process_rules(path_prefix=None):
    path_prefix = path_prefix or vscode_install_root()
    if not path_prefix:
        return []
    normalized_root = os.path.normpath(path_prefix)
    return [
        ProcessRule(
            name="Code.exe",
            path_prefix=normalized_root + os.sep,
        )
    ]


def is_vscode_desktop_process(process):
    if process.name.casefold() != "code.exe":
        return False
    return "--type=" not in process.command_line.casefold()


def list_windows_processes(get_service=None, sleep=time.sleep,
                           attempts=10, delay_seconds=0.2):
    import win32com.client

    get_service = get_service or win32com.client.GetObject
    query = (
        "SELECT ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine "
        "FROM Win32_Process"
    )
    last_error = None
    for attempt in range(max(int(attempts), 1)):
        try:
            service = get_service(
                "winmgmts:{impersonationLevel=impersonate}!"
                r"\\.\root\cimv2")
            result = []
            for item in service.ExecQuery(query):
                executable_path = str(
                    getattr(item, "ExecutablePath", "") or "")
                if not executable_path:
                    continue
                result.append(ProcessInfo(
                    int(item.ProcessId),
                    int(item.ParentProcessId),
                    str(item.Name or ""),
                    executable_path,
                    str(item.CommandLine or ""),
                ))
            return result
        except Exception as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                break
            sleep(delay_seconds)
    raise last_error


def development_environment():
    environment = os.environ.copy()
    environment.pop("YIERBUBU_PORTABLE_PASSWORD", None)
    for name in ("APPDATA", "LOCALAPPDATA"):
        real_value = environment.pop(
            "YIERBUBU_REAL_" + name, None)
        if real_value:
            environment[name] = real_value
    return environment


def request_window_close(pid):
    import win32con
    import win32gui

    delivered = []

    def visit(hwnd, _):
        process_id = win32gui.GetWindowThreadProcessId(hwnd)[1]
        if process_id == pid:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            delivered.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    return len(delivered)


def terminate_process(pid):
    import win32api
    import win32con
    import win32process

    handle = win32api.OpenProcess(
        win32con.PROCESS_TERMINATE, False, pid)
    try:
        win32process.TerminateProcess(handle, 1)
    finally:
        win32api.CloseHandle(handle)


def launch_process(command, cwd=None, env=None):
    process = subprocess.Popen(
        command,
        cwd=cwd or None,
        env=env,
        creationflags=0x08000000,
        close_fds=True,
    )
    return process.pid


def start_process_if_missing(rule, command, cwd=None, env=None,
                             list_processes=list_windows_processes,
                             launch=launch_process, protected_pids=None):
    running = select_processes(
        list_processes(), [rule], protected_pids=protected_pids)
    if running:
        return {
            "started": False,
            "reason": "already_running",
            "pids": [process.pid for process in running],
        }
    pid = launch(command, cwd, env)
    return {"started": True, "pid": pid}


def wait_for_processes(
        rules,
        predicate=None,
        list_processes=list_windows_processes,
        sleep=time.sleep,
        clock=time.monotonic,
        timeout_seconds=30,
        poll_seconds=0.2):
    predicate = predicate or bool
    deadline = clock() + max(float(timeout_seconds), 0.0)
    while True:
        matches = select_processes(list_processes(), rules)
        if predicate(matches):
            return {
                "ok": True,
                "matches": matches,
                "timed_out": False,
            }
        if clock() >= deadline:
            return {
                "ok": False,
                "matches": matches,
                "timed_out": True,
            }
        sleep(max(min(float(poll_seconds), deadline - clock()), 0.0))


def close_process_rules(rules, list_processes=list_windows_processes,
                       request_close=request_window_close,
                       terminate=terminate_process, sleep=time.sleep,
                       clock=time.monotonic, close_timeout_seconds=10):
    protected = {os.getpid()}
    initial = select_processes(
        list_processes(), rules, protected_pids=protected)
    windowless = []
    for process in initial:
        try:
            delivered = request_close(process.pid)
            if delivered == 0:
                windowless.append(process)
        except Exception:
            pass
    forced = []
    errors = []
    for process in windowless:
        try:
            terminate(process.pid)
            forced.append(process.pid)
        except Exception as exc:
            errors.append("{}: {}".format(process.pid, exc))
    deadline = clock() + max(float(close_timeout_seconds), 0.0)
    while select_processes(
            list_processes(), rules, protected_pids=protected):
        if clock() >= deadline:
            break
        sleep(0.2)
    remaining = select_processes(
        list_processes(), rules, protected_pids=protected)
    for process in remaining:
        try:
            terminate(process.pid)
            forced.append(process.pid)
        except Exception as exc:
            errors.append("{}: {}".format(process.pid, exc))
    settle_deadline = clock() + 2.0
    remaining = select_processes(
        list_processes(), rules, protected_pids=protected)
    while remaining and clock() < settle_deadline:
        sleep(0.2)
        remaining = select_processes(
            list_processes(), rules, protected_pids=protected)
    return {
        "ok": not errors and not remaining,
        "requested": [process.pid for process in initial],
        "forced": forced,
        "errors": errors,
        "remaining": remaining,
    }


def close_vscode_processes(close_rules=None, **kwargs):
    close_rules = close_rules or close_process_rules
    result = close_rules(vscode_process_rules(), **kwargs)
    remaining_main = [
        process for process in result.get("remaining") or []
        if is_vscode_desktop_process(process)
    ]
    result["remaining_main"] = remaining_main
    result["ok"] = not remaining_main
    return result
