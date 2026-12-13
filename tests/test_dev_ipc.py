import json
import time
import unittest
from unittest import mock

from dev_ipc import IPCCommandDispatcher, NamedPipeControlServer
from process_control import ProcessInfo


class FakeHandler:

    def handle_command(self, command, payload):
        if command == "get_snapshot":
            return {"ok": True, "today_cost": 1.25}
        if command == "shutdown_monitor":
            return {"success": True}
        raise ValueError("unsupported command")


class IPCCommandDispatcherTest(unittest.TestCase):

    def setUp(self):
        self.dispatcher = IPCCommandDispatcher(FakeHandler())

    def test_get_snapshot_returns_json_response(self):
        response = self.dispatcher.dispatch_line(
            b'{"command":"get_snapshot","payload":{}}\n')
        self.assertTrue(response["ok"])
        self.assertEqual(response["data"]["today_cost"], 1.25)

    def test_unknown_command_is_rejected(self):
        response = self.dispatcher.dispatch_line(
            b'{"command":"run_anything","payload":{}}\n')
        self.assertFalse(response["ok"])
        self.assertIn("unsupported", response["error"])

    def test_invalid_json_is_rejected(self):
        response = self.dispatcher.dispatch_line(b"{broken\n")
        self.assertFalse(response["ok"])
        self.assertIn("invalid json", response["error"])

    def test_payload_must_be_object(self):
        response = self.dispatcher.dispatch_line(
            b'{"command":"get_snapshot","payload":[]}\n')
        self.assertFalse(response["ok"])
        self.assertIn("payload", response["error"])

    def test_shutdown_monitor_is_allowed(self):
        response = self.dispatcher.dispatch_line(
            b'{"command":"shutdown_monitor","payload":{}}\n')
        self.assertTrue(response["ok"])
        self.assertTrue(response["data"]["success"])

    def test_non_serializable_response_returns_an_error(self):
        handler = mock.Mock()
        handler.handle_command.return_value = {"callback": len}

        response = IPCCommandDispatcher(handler).dispatch_line(
            b'{"command":"get_snapshot","payload":{}}\n')

        self.assertFalse(response["ok"])
        self.assertIn("无法序列化", response["error"])


class NamedPipeControlServerTest(unittest.TestCase):

    def test_pipe_serializes_process_objects_in_command_result(self):
        import win32file

        class ProcessHandler:

            def handle_command(self, command, payload):
                return {
                    "success": True,
                    "matches": [ProcessInfo(
                        42,
                        1,
                        "ChatGPT.exe",
                        r"C:\Codex\ChatGPT.exe",
                        "",
                    )],
                }

        pipe_name = r"\\.\pipe\DeepSeekMonitor.Test.Process.{}".format(
            time.time_ns())
        server = NamedPipeControlServer(
            ProcessHandler(), pipe_name=pipe_name)
        server.start()
        handle = None
        try:
            deadline = time.monotonic() + 2
            while True:
                try:
                    handle = win32file.CreateFile(
                        pipe_name,
                        win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                        0,
                        None,
                        win32file.OPEN_EXISTING,
                        0,
                        None,
                    )
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            win32file.WriteFile(
                handle,
                b'{"command":"get_snapshot","payload":{}}\n',
            )
            _, raw = win32file.ReadFile(handle, 65536)
            response = json.loads(raw.decode("utf-8"))
            self.assertTrue(response["ok"])
            self.assertEqual(
                response["data"]["matches"][0]["name"],
                "ChatGPT.exe",
            )
        finally:
            if handle is not None:
                handle.Close()
            server.stop()

    def test_named_pipe_round_trip(self):
        import win32file
        import win32pipe

        pipe_name = r"\\.\pipe\DeepSeekMonitor.Test.{}".format(
            time.time_ns())
        server = NamedPipeControlServer(FakeHandler(), pipe_name=pipe_name)
        server.start()
        handle = None
        try:
            deadline = time.monotonic() + 2
            while True:
                try:
                    handle = win32file.CreateFile(
                        pipe_name,
                        win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                        0,
                        None,
                        win32file.OPEN_EXISTING,
                        0,
                        None,
                    )
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            win32file.WriteFile(
                handle,
                b'{"command":"get_snapshot","payload":{}}\n',
            )
            _, raw = win32file.ReadFile(handle, 65536)
            response = json.loads(raw.decode("utf-8"))
            self.assertTrue(response["ok"])
            self.assertEqual(response["data"]["today_cost"], 1.25)
        finally:
            if handle is not None:
                handle.Close()
            server.stop()

    def test_usage_subscription_receives_published_snapshot(self):
        import win32file

        pipe_name = r"\\.\pipe\DeepSeekMonitor.Test.Sub.{}".format(
            time.time_ns())
        server = NamedPipeControlServer(FakeHandler(), pipe_name=pipe_name)
        server.start()
        handle = None
        try:
            deadline = time.monotonic() + 2
            while True:
                try:
                    handle = win32file.CreateFile(
                        pipe_name,
                        win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                        0,
                        None,
                        win32file.OPEN_EXISTING,
                        0,
                        None,
                    )
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            win32file.WriteFile(
                handle,
                b'{"command":"subscribe_usage","payload":{}}\n',
            )
            _, initial = win32file.ReadFile(handle, 65536)
            self.assertEqual(
                json.loads(initial.decode("utf-8"))["event"],
                "usage_updated")
            server.publish_usage({"today_cost": 2.5})
            _, pushed = win32file.ReadFile(handle, 65536)
            self.assertEqual(
                json.loads(pushed.decode("utf-8"))["data"]["today_cost"],
                2.5)
        finally:
            if handle is not None:
                handle.Close()
            server.stop()

    def test_usage_subscription_receives_dev_operation_progress(self):
        import win32file

        pipe_name = r"\\.\pipe\DeepSeekMonitor.Test.Progress.{}".format(
            time.time_ns())
        server = NamedPipeControlServer(FakeHandler(), pipe_name=pipe_name)
        server.start()
        handle = None
        try:
            deadline = time.monotonic() + 2
            while True:
                try:
                    handle = win32file.CreateFile(
                        pipe_name,
                        win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                        0,
                        None,
                        win32file.OPEN_EXISTING,
                        0,
                        None,
                    )
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            win32file.WriteFile(
                handle,
                b'{"command":"subscribe_usage","payload":{}}\n',
            )
            win32file.ReadFile(handle, 65536)
            server.publish_event(
                "dev_operation_progress",
                {
                    "operation": "start",
                    "step": "check_codex",
                    "index": 1,
                    "total": 6,
                    "status": "running",
                    "label": "检查 Codex",
                    "message": "正在检查 Codex 状态",
                },
            )
            _, pushed = win32file.ReadFile(handle, 65536)
            event = json.loads(pushed.decode("utf-8"))
            self.assertEqual(event["event"], "dev_operation_progress")
            self.assertEqual(event["data"]["index"], 1)
        finally:
            if handle is not None:
                handle.Close()
            server.stop()


if __name__ == "__main__":
    unittest.main()
