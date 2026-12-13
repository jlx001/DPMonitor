"""Current-user named-pipe control channel for YIERBUBU."""
import json
import os
import queue
import threading
from dataclasses import asdict, is_dataclass


PIPE_PREFIX = r"\\.\pipe\DeepSeekMonitor.Control."
ALLOWED_COMMANDS = {
    "get_snapshot",
    "show_usage",
    "show_settings",
    "set_manual_next_sk",
    "validate_dev_path",
    "choose_dev_path",
    "initialize_dev_environment",
    "repair_dev_links",
    "start_dev_environment",
    "stop_dev_environment",
    "get_operation_status",
    "shutdown_monitor",
}


class IPCCommandDispatcher:

    def __init__(self, handler):
        self._handler = handler

    def dispatch_line(self, raw):
        try:
            request = json.loads(raw.decode("utf-8").strip())
        except (UnicodeDecodeError, ValueError):
            return {"ok": False, "error": "invalid json"}
        if not isinstance(request, dict):
            return {"ok": False, "error": "request must be an object"}
        command = str(request.get("command") or "")
        payload = request.get("payload", {})
        if not isinstance(payload, dict):
            return {"ok": False, "error": "payload must be an object"}
        if command not in ALLOWED_COMMANDS:
            return {"ok": False, "error": "unsupported command"}
        try:
            data = self._handler.handle_command(command, payload)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        response = {"ok": True, "data": data}
        try:
            json.dumps(
                response,
                ensure_ascii=False,
                separators=(",", ":"),
                default=_json_default,
            )
        except TypeError as exc:
            return {
                "ok": False,
                "error": "响应无法序列化：{}".format(exc),
            }
        return response


def current_user_sid():
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(
            token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    finally:
        win32api.CloseHandle(token)


def default_pipe_name():
    return PIPE_PREFIX + current_user_sid()


def pipe_name_file():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "DeepSeekMonitor", "control-pipe.txt")


def write_pipe_name(path, pipe_name):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(pipe_name + "\n")
    os.replace(temporary, path)


def _security_attributes():
    import win32security

    sddl = "O:{sid}D:(A;;GA;;;{sid})".format(sid=current_user_sid())
    descriptor = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            sddl, win32security.SDDL_REVISION_1)
    )
    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.bInheritHandle = False
    attributes.SECURITY_DESCRIPTOR = descriptor
    return attributes


def _write_json(handle, value):
    import win32file

    payload = (
        json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            default=_json_default,
        ) + "\n"
    ).encode("utf-8")
    win32file.WriteFile(handle, payload)


def _json_default(value):
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(
        "Object of type {} is not JSON serializable".format(
            type(value).__name__))


class NamedPipeControlServer:

    def __init__(self, handler, pipe_name="", on_error=None):
        self.handler = handler
        self.pipe_name = pipe_name or default_pipe_name()
        self.on_error = on_error
        self.dispatcher = IPCCommandDispatcher(handler)
        self._stop = threading.Event()
        self._thread = None
        self._subscribers_lock = threading.Lock()
        self._subscribers = set()
        set_publisher = getattr(handler, "set_event_publisher", None)
        if set_publisher is not None:
            set_publisher(self.publish_event)

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._serve, name="DeepSeekMonitor-ipc", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            import win32file

            win32file.CreateFile(
                self.pipe_name,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            ).Close()
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2)

    def publish_usage(self, snapshot):
        self.publish_event("usage_updated", snapshot)

    def publish_event(self, event, data):
        message = {"event": event, "data": data}
        with self._subscribers_lock:
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(message)
            except queue.Full:
                try:
                    subscriber.get_nowait()
                except queue.Empty:
                    pass
                try:
                    subscriber.put_nowait(message)
                except queue.Full:
                    pass

    def _serve(self):
        import pywintypes
        import win32file
        import win32pipe

        while not self._stop.is_set():
            handle = None
            try:
                handle = win32pipe.CreateNamedPipe(
                    self.pipe_name,
                    win32pipe.PIPE_ACCESS_DUPLEX,
                    win32pipe.PIPE_TYPE_BYTE
                    | win32pipe.PIPE_READMODE_BYTE
                    | win32pipe.PIPE_WAIT
                    | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
                    win32pipe.PIPE_UNLIMITED_INSTANCES,
                    65536,
                    65536,
                    0,
                    _security_attributes(),
                )
            except pywintypes.error as exc:
                if exc.winerror == 5:
                    try:
                        handle = win32pipe.CreateNamedPipe(
                            self.pipe_name,
                            win32pipe.PIPE_ACCESS_DUPLEX,
                            win32pipe.PIPE_TYPE_BYTE
                            | win32pipe.PIPE_READMODE_BYTE
                            | win32pipe.PIPE_WAIT
                            | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
                            win32pipe.PIPE_UNLIMITED_INSTANCES,
                            65536,
                            65536,
                            0,
                            _security_attributes(),
                        )
                    except pywintypes.error as retry_exc:
                        self._report(retry_exc)
                        break
                else:
                    self._report(exc)
                    break
            try:
                try:
                    win32pipe.ConnectNamedPipe(handle, None)
                except pywintypes.error as exc:
                    if exc.winerror not in (109, 535):
                        raise
                threading.Thread(
                    target=self._serve_client,
                    args=(handle,),
                    name="DeepSeekMonitor-ipc-client",
                    daemon=True,
                ).start()
            except Exception as exc:
                self._report(exc)
                try:
                    handle.Close()
                except Exception:
                    pass
                if self._stop.is_set():
                    break

    def _serve_client(self, handle):
        import win32file

        subscribed = False
        subscriber = None
        try:
            _, raw = win32file.ReadFile(handle, 65536)
            try:
                request = json.loads(raw.decode("utf-8").strip())
            except (UnicodeDecodeError, ValueError):
                request = {}
            if request.get("command") == "subscribe_usage":
                subscribed = True
                subscriber = queue.Queue(maxsize=8)
                with self._subscribers_lock:
                    self._subscribers.add(subscriber)
                snapshot = self.handler.handle_command("get_snapshot", {})
                _write_json(handle, {
                    "event": "usage_updated",
                    "data": snapshot,
                })
                while not self._stop.is_set():
                    try:
                        event = subscriber.get(timeout=1)
                    except queue.Empty:
                        continue
                    _write_json(handle, event)
            else:
                _write_json(handle, self.dispatcher.dispatch_line(raw))
        except Exception as exc:
            if not self._stop.is_set():
                self._report(exc)
        finally:
            if subscribed and subscriber is not None:
                with self._subscribers_lock:
                    self._subscribers.discard(subscriber)
            try:
                win32file.CloseHandle(handle)
            except Exception:
                pass

    def _report(self, error):
        if self.on_error is not None:
            self.on_error(error)
