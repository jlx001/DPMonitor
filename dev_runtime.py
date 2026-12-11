"""Inspect VS Code workspaces and finalize local Codex data."""

import os
import re
import shutil
import sqlite3
import subprocess
import json
from glob import glob
from urllib.parse import unquote, urlparse


CREATE_NO_WINDOW = 0x08000000
WORKSPACE_FOLDER_RE = re.compile(
    r"^\|\s+Folder \((.+)\):\s+(?:\d+ files|more than \d+ files)$"
)
SKIP_DIRECTORIES = {
    ".git",
    ".venv",
    "build",
    "node_modules",
    "output",
    "target",
}


def _where_codex():
    try:
        completed = subprocess.run(
            ["where.exe", "codex"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0:
        return ""
    for line in (completed.stdout or "").splitlines():
        candidate = line.strip()
        if candidate and os.path.isfile(candidate):
            return candidate
    return ""


def _codex_package_roots():
    if os.name != "nt":
        return []
    import winreg

    key_path = (
        r"Software\Classes\Local Settings\Software\Microsoft"
        r"\Windows\CurrentVersion\AppModel\Repository\Packages"
    )
    roots = []
    try:
        repository = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            key_path,
            0,
            winreg.KEY_READ,
        )
    except OSError:
        return []
    try:
        index = 0
        packages = []
        while True:
            try:
                package_name = winreg.EnumKey(repository, index)
            except OSError:
                break
            index += 1
            if package_name.startswith("OpenAI.Codex_"):
                packages.append(package_name)
        for package_name in sorted(packages, reverse=True):
            try:
                package = winreg.OpenKey(
                    repository,
                    package_name,
                    0,
                    winreg.KEY_READ,
                )
            except OSError:
                continue
            try:
                root, _kind = winreg.QueryValueEx(
                    package, "PackageRootFolder")
            except OSError:
                root = ""
            finally:
                package.Close()
            if root:
                roots.append(str(root))
    finally:
        repository.Close()
    return roots


def resolve_codex_command(which=None, environ=None, isfile=None,
                          where_runner=None, package_roots=None):
    which = which or shutil.which
    environ = environ or os.environ
    isfile = isfile or os.path.isfile
    where_runner = where_runner or _where_codex
    discovered = which("codex")
    if discovered:
        return discovered
    discovered = where_runner()
    if discovered and isfile(discovered):
        return discovered
    package_roots = (
        _codex_package_roots()
        if package_roots is None
        else package_roots
    )
    for root in package_roots:
        candidate = os.path.join(
            root,
            "app",
            "resources",
            "codex.exe",
        )
        if isfile(candidate):
            return candidate
    user_profile = (
        environ.get("USERPROFILE")
        or os.path.expanduser("~")
    )
    local_app_data = environ.get("LOCALAPPDATA") or ""
    candidates = [
        os.path.join(
            user_profile,
            "AppData",
            "Local",
            "Microsoft",
            "WindowsApps",
            "codex.exe",
        ),
    ]
    if local_app_data:
        candidates.append(os.path.join(
            local_app_data,
            "Microsoft",
            "WindowsApps",
            "codex.exe",
        ))
    for root_key in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        root = environ.get(root_key)
        if not root:
            continue
        pattern = os.path.join(
            root,
            "WindowsApps",
            "OpenAI.Codex_*",
            "app",
            "resources",
            "codex.exe",
        )
        candidates.extend(sorted(glob(pattern), reverse=True))
    for candidate in candidates:
        if isfile(candidate):
            return candidate
    return ""


def _is_local_path(path):
    return bool(
        re.match(r"^[A-Za-z]:[\\/]", path)
        or path.startswith("\\\\")
    )


def parse_code_status_workspace_roots(text):
    roots = []
    seen = set()
    for line in str(text or "").splitlines():
        match = WORKSPACE_FOLDER_RE.match(line.strip())
        if not match:
            continue
        path = os.path.normpath(match.group(1).strip())
        if not _is_local_path(path):
            continue
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        roots.append(path)
    return roots


def _file_uri_to_path(uri):
    parsed = urlparse(str(uri or ""))
    if parsed.scheme.casefold() != "file":
        return ""
    path = unquote(parsed.path)
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return os.path.normpath(path.replace("/", os.path.sep))


def _workspace_file_roots(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return []
    roots = []
    base = os.path.dirname(path)
    for entry in data.get("folders") or []:
        value = str(entry.get("path") or "")
        if not value and entry.get("uri"):
            value = _file_uri_to_path(entry.get("uri"))
        if not value:
            continue
        if not os.path.isabs(value):
            value = os.path.join(base, value)
        roots.append(os.path.normpath(value))
    return roots


def read_workspace_folders(path):
    return _workspace_file_roots(path)


def _unique_local_paths(paths):
    unique = []
    seen = set()
    for value in paths or []:
        path = os.path.normpath(str(value or ""))
        if not path:
            continue
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def _unique_workspace_sessions(sessions):
    unique = []
    seen = set()
    for session in sessions or []:
        workspace = str(session.get("workspace_path") or "")
        kind = str(session.get("workspace_kind") or "")
        if not workspace or kind not in ("file", "folder"):
            continue
        key = (kind, os.path.normcase(os.path.normpath(workspace)))
        if key in seen:
            continue
        seen.add(key)
        unique.append({
            "workspace_path": os.path.normpath(workspace),
            "workspace_kind": kind,
            "folders": _unique_local_paths(
                session.get("folders") or []),
        })
    return unique


def workspace_sessions_from_storage(storage_path):
    try:
        with open(storage_path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return []
    sessions = []
    sessions.extend(active_workspace_sessions_from_storage(storage_path))
    backup = data.get("backupWorkspaces") or {}
    for entry in backup.get("folders") or []:
        folder = _file_uri_to_path(entry.get("folderUri"))
        if folder:
            sessions.append({
                "workspace_path": folder,
                "workspace_kind": "folder",
                "folders": [folder],
            })
    for entry in backup.get("workspaces") or []:
        workspace = _file_uri_to_path(entry.get("workspaceUri"))
        if workspace:
            sessions.append({
                "workspace_path": workspace,
                "workspace_kind": "file",
                "folders": _workspace_file_roots(workspace),
            })
    windows_state = data.get("windowsState") or {}
    window = windows_state.get("lastActiveWindow") or {}
    folder = _file_uri_to_path(window.get("folder"))
    if folder:
        sessions.append({
            "workspace_path": folder,
            "workspace_kind": "folder",
            "folders": [folder],
        })
    workspace = _file_uri_to_path(window.get("workspace"))
    if workspace:
        sessions.append({
            "workspace_path": workspace,
            "workspace_kind": "file",
            "folders": _workspace_file_roots(workspace),
        })
    return _unique_workspace_sessions(sessions)


def active_workspace_sessions_from_storage(storage_path):
    try:
        with open(storage_path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return []
    sessions = []
    windows_state = data.get("windowsState") or {}
    for entry in windows_state.get("openedWindows") or []:
        identifier = entry.get("workspaceIdentifier") or {}
        workspace = _file_uri_to_path(
            identifier.get("configURIPath"))
        if workspace:
            sessions.append({
                "workspace_path": workspace,
                "workspace_kind": "file",
                "folders": _workspace_file_roots(workspace),
            })
            continue
        folder = _file_uri_to_path(
            entry.get("folder")
            or entry.get("folderUri")
            or identifier.get("folder")
            or identifier.get("folderUri"))
        if folder:
            sessions.append({
                "workspace_path": folder,
                "workspace_kind": "folder",
                "folders": [folder],
            })
    return _unique_workspace_sessions(sessions)


def merge_workspace_sessions(storage_sessions, running_roots):
    running_by_key = {
        os.path.normcase(os.path.normpath(path)): path
        for path in running_roots or []
    }
    ordered = sorted(
        storage_sessions or [],
        key=lambda item: 0 if item.get("workspace_kind") == "file" else 1,
    )
    result = []
    claimed_roots = set()
    for session in ordered:
        roots = _unique_local_paths(session.get("folders") or [])
        root_keys = {
            os.path.normcase(path) for path in roots
        }
        if not root_keys.intersection(running_by_key):
            continue
        if root_keys and root_keys.issubset(claimed_roots):
            continue
        result.append({
            "workspace_path": session["workspace_path"],
            "workspace_kind": session["workspace_kind"],
            "folders": roots,
        })
        claimed_roots.update(root_keys)
    for root_key, root in running_by_key.items():
        if root_key in claimed_roots:
            continue
        result.append({
            "workspace_path": root,
            "workspace_kind": "folder",
            "folders": [root],
        })
    return _unique_workspace_sessions(result)


def workspace_roots_from_storage(storage_path):
    roots = []
    for session in workspace_sessions_from_storage(storage_path):
        roots.extend(session.get("folders") or [])
    return _unique_local_paths(roots)


def _code_status_command(code_cli):
    command = [code_cli, "--status"]
    if code_cli.casefold().endswith((".cmd", ".bat")):
        return [
            os.environ.get("COMSPEC", "cmd.exe"),
            "/d",
            "/c",
            *command,
        ]
    return command


def _default_vscode_storage_paths():
    appdata = (
        os.environ.get("YIERBUBU_REAL_APPDATA")
        or os.environ.get("APPDATA")
    )
    if not appdata:
        return []
    user_root = os.path.join(appdata, "Code", "User")
    paths = [os.path.join(user_root, "globalStorage", "storage.json")]
    profiles = os.path.join(user_root, "profiles")
    if os.path.isdir(profiles):
        for name in os.listdir(profiles):
            paths.append(os.path.join(
                profiles,
                name,
                "globalStorage",
                "storage.json",
            ))
    return paths


def discover_code_workspace_sessions(code_cli=None, runner=None,
                                     storage_paths=None):
    code_cli = code_cli or shutil.which("code")
    if not code_cli:
        return {
            "sessions": [],
            "roots": [],
            "error": "未找到 code 命令",
        }
    runner = runner or subprocess.run
    try:
        completed = runner(
            _code_status_command(code_cli),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "sessions": [],
            "roots": [],
            "error": str(exc),
        }
    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    roots = parse_code_status_workspace_roots(output)
    active_sessions = []
    storage_sessions = []
    paths = (
        storage_paths
        if storage_paths is not None
        else _default_vscode_storage_paths()
    )
    for storage_path in paths:
        active_sessions.extend(
            active_workspace_sessions_from_storage(storage_path))
        storage_sessions.extend(
            workspace_sessions_from_storage(storage_path))
    active_sessions = _unique_workspace_sessions(active_sessions)
    if active_sessions:
        active_roots = []
        for session in active_sessions:
            active_roots.extend(session.get("folders") or [])
        roots = _unique_local_paths(roots + active_roots)
        sessions = merge_workspace_sessions(
            active_sessions, roots)
    elif roots:
        sessions = merge_workspace_sessions(storage_sessions, roots)
    else:
        sessions = []
    error = ""
    if completed.returncode != 0:
        error = (completed.stderr or completed.stdout or "").strip()
    return {
        "sessions": sessions,
        "roots": roots,
        "error": error,
    }


def discover_code_workspaces(code_cli=None, runner=None,
                             storage_paths=None):
    code_cli = code_cli or shutil.which("code")
    if not code_cli:
        return {"roots": [], "error": "未找到 code 命令"}
    runner = runner or subprocess.run
    try:
        completed = runner(
            _code_status_command(code_cli),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"roots": [], "error": str(exc)}
    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    roots = parse_code_status_workspace_roots(output)
    for storage_path in (
            storage_paths
            if storage_paths is not None
            else _default_vscode_storage_paths()):
        roots.extend(workspace_roots_from_storage(storage_path))
    unique = []
    seen = set()
    for path in roots:
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    roots = unique
    error = ""
    if completed.returncode != 0:
        error = (completed.stderr or completed.stdout or "").strip()
    return {"roots": roots, "error": error}


def _is_link(path):
    is_junction = getattr(os.path, "isjunction", lambda _path: False)
    return os.path.islink(path) or is_junction(path)


def find_git_repositories(workspaces, max_depth=3):
    repositories = []
    seen_repositories = set()
    visited = set()
    for workspace in workspaces or []:
        workspace = os.path.abspath(workspace)
        if not os.path.isdir(workspace):
            continue
        stack = [(workspace, 0)]
        while stack:
            directory, depth = stack.pop()
            key = os.path.normcase(directory)
            if key in visited:
                continue
            visited.add(key)
            if os.path.exists(os.path.join(directory, ".git")):
                if key not in seen_repositories:
                    seen_repositories.add(key)
                    repositories.append(directory)
                continue
            if depth >= max_depth:
                continue
            try:
                entries = list(os.scandir(directory))
            except OSError:
                continue
            for entry in reversed(entries):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                if entry.name.casefold() in SKIP_DIRECTORIES:
                    continue
                if _is_link(entry.path):
                    continue
                stack.append((entry.path, depth + 1))
    return repositories


def _run_git_status(repository, args):
    completed = subprocess.run(
        ["git", "-C", repository, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        creationflags=CREATE_NO_WINDOW,
    )
    return (
        completed.returncode,
        completed.stdout or "",
        completed.stderr or "",
    )


def find_dirty_repositories(repositories, git_runner=None):
    git_runner = git_runner or _run_git_status
    dirty = []
    errors = []
    for repository in repositories or []:
        try:
            return_code, output, error = git_runner(
                repository,
                [
                    "-c",
                    "core.quotepath=false",
                    "status",
                    "--porcelain=v1",
                    "--untracked-files=normal",
                ],
            )
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append({"path": repository, "error": str(exc)})
            continue
        if return_code != 0:
            errors.append({
                "path": repository,
                "error": error.strip() or "git status failed",
            })
            continue
        lines = [line for line in output.splitlines() if line.strip()]
        if not lines:
            continue
        dirty.append({
            "path": repository,
            "name": os.path.basename(repository),
            "change_count": len(lines),
            "summary": lines[:12],
        })
    return dirty, errors


def select_existing_workspace_paths(paths):
    existing = []
    missing = []
    seen = set()
    for value in paths or []:
        path = os.path.normpath(os.path.expandvars(
            os.path.expanduser(str(value or "").strip())))
        if not path:
            continue
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        if os.path.exists(path):
            existing.append(path)
        else:
            missing.append(path)
    return existing, missing


def checkpoint_sqlite_databases(codex_root):
    checked = []
    errors = []
    if not os.path.isdir(codex_root):
        return {"checked": checked, "errors": [{
            "path": codex_root,
            "error": "CodexHome does not exist",
        }]}
    for name in sorted(os.listdir(codex_root)):
        if not name.casefold().endswith(".sqlite"):
            continue
        path = os.path.join(codex_root, name)
        if not os.path.isfile(path):
            continue
        try:
            connection = sqlite3.connect(path, timeout=5)
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                connection.close()
            checked.append(path)
        except sqlite3.Error as exc:
            errors.append({"path": path, "error": str(exc)})
    return {"checked": checked, "errors": errors}
