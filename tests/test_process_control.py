import os
import unittest
from unittest import mock

import process_control
from process_control import (
    ProcessInfo,
    ProcessRule,
    close_vscode_processes,
    close_process_rules,
    development_environment,
    is_vscode_desktop_process,
    list_windows_processes,
    select_codex_processes,
    select_processes,
    start_process_if_missing,
    vscode_process_rules,
    wait_for_processes,
)


def process(pid, name, path, command_line="", parent_pid=1):
    return ProcessInfo(pid, parent_pid, name, path, command_line)


class ProcessSelectionTest(unittest.TestCase):

    def test_finds_process_with_executable_inside_mapped_path(self):
        entries = [
            process(10, "mapapp.exe", r"D:\data\MapApp.exe"),
            process(11, "other.exe", r"C:\Apps\other.exe"),
        ]

        matches = process_control.find_processes_using_path(
            r"D:\data", entries)

        self.assertEqual([item.pid for item in matches], [10])

    def test_finds_process_with_mapped_path_in_command_line(self):
        entries = [
            process(
                12,
                "code.exe",
                r"D:\tools\Code.exe",
                r'Code.exe "D:\data\project.code-workspace"',
            ),
        ]

        matches = process_control.find_processes_using_path(
            r"D:\data", entries)

        self.assertEqual([item.pid for item in matches], [12])

    def test_unknown_process_is_not_force_closed(self):
        other = process(
            11,
            "other.exe",
            r"C:\Apps\other.exe",
            r'other.exe "D:\data\file.db"',
        )
        close_processes = mock.Mock()

        result = process_control.release_known_path_processes(
            r"D:\data",
            known_processes=[],
            list_processes=lambda: [other],
            close_processes=close_processes,
        )

        self.assertFalse(result["released"])
        close_processes.assert_not_called()
        self.assertEqual(result["blocking"][0]["name"], "other.exe")

    def test_process_list_retries_during_com_startup(self):
        calls = []

        class Service:

            def ExecQuery(self, _query):
                return []

        def get_service(_name):
            calls.append(None)
            if len(calls) == 1:
                raise OSError("WMI warming up")
            return Service()

        result = list_windows_processes(
            get_service=get_service,
            sleep=lambda _seconds: None,
            attempts=3,
            delay_seconds=0,
        )

        self.assertEqual(result, [])
        self.assertEqual(len(calls), 2)

    def test_development_environment_removes_portable_password(self):
        with mock.patch.dict(os.environ, {
            "YIERBUBU_PORTABLE_DATA": r"E:\PortableDev\YIERBUBU\data",
            "YIERBUBU_PORTABLE_PASSWORD": "must-not-leak",
            "YIERBUBU_REAL_APPDATA": r"C:\Users\demo\AppData\Roaming",
            "YIERBUBU_REAL_LOCALAPPDATA": r"C:\Users\demo\AppData\Local",
            "APPDATA": r"E:\PortableDev\YIERBUBU\data\Roaming",
            "LOCALAPPDATA": r"E:\PortableDev\YIERBUBU\data\Local",
            "KEEP_ME": "visible",
        }, clear=False):
            environment = development_environment()

        self.assertEqual(environment["KEEP_ME"], "visible")
        self.assertEqual(
            environment["YIERBUBU_PORTABLE_DATA"],
            r"E:\PortableDev\YIERBUBU\data",
        )
        self.assertNotIn("YIERBUBU_PORTABLE_PASSWORD", environment)
        self.assertEqual(
            environment["APPDATA"],
            r"C:\Users\demo\AppData\Roaming",
        )
        self.assertEqual(
            environment["LOCALAPPDATA"],
            r"C:\Users\demo\AppData\Local",
        )

    def test_executable_path_prefix_is_required(self):
        processes = [
            process(
                10,
                "MapApp.exe",
                r"D:\Code\scenemapdesktop\output\MapApp.exe",
            ),
            process(
                11,
                "MapApp.exe",
                r"D:\Other\MapApp.exe",
            ),
        ]
        rule = ProcessRule(
            name="MapApp.exe",
            path_prefix=r"D:\Code\scenemapdesktop",
        )
        self.assertEqual([item.pid for item in select_processes(
            processes, [rule], protected_pids={99})], [10])

    def test_command_line_filter_is_required_for_msbuild(self):
        processes = [
            process(20, "MSBuild.exe", r"C:\MSBuild.exe",
                    r"MSBuild D:\Code\scenemapdesktop\a.vcxproj"),
            process(21, "MSBuild.exe", r"C:\MSBuild.exe",
                    r"MSBuild D:\Other\a.vcxproj"),
        ]
        rule = ProcessRule(
            name="MSBuild.exe",
            command_line_contains=r"D:\Code\scenemapdesktop",
        )
        self.assertEqual([item.pid for item in select_processes(
            processes, [rule], protected_pids={99})], [20])

    def test_launcher_and_current_process_are_never_selected(self):
        processes = [
            process(30, "YIERBUBU.exe", r"D:\Code\YIERBUBU\YIERBUBU.exe"),
            process(31, "DeepSeekMonitor.exe",
                    r"D:\Code\deepseekInfo\DeepSeekMonitor.exe"),
        ]
        rules = [
            ProcessRule(name="YIERBUBU.exe"),
            ProcessRule(name="DeepSeekMonitor.exe"),
        ]
        selected = select_processes(
            processes, rules, protected_pids={30, 31})
        self.assertEqual(selected, [])

    def test_codex_selection_uses_only_codex_rules(self):
        processes = [
            process(
                32,
                "Codex.exe",
                r"C:\Users\Test\AppData\Local\OpenAI\Codex\Codex.exe",
            ),
            process(
                33,
                "MSBuild.exe",
                r"C:\MSBuild.exe",
                r"MSBuild D:\Code\a.vcxproj",
            ),
            process(
                34,
                "Codex.exe",
                r"D:\Other\Codex.exe",
            ),
        ]
        selected = select_codex_processes(
            processes,
            local_app_data=r"C:\Users\Test\AppData\Local",
            protected_pids={99},
        )
        self.assertEqual([item.pid for item in selected], [32])

    def test_codex_group_includes_new_chatgpt_processes(self):
        processes = [
            process(
                35,
                "ChatGPT.exe",
                r"C:\Program Files\WindowsApps"
                r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
                r"\ChatGPT.exe",
            ),
            process(
                36,
                "ChatGPT.exe",
                r"C:\Program Files\WindowsApps"
                r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
                r"\ChatGPT.exe",
                "--type=renderer",
                35,
            ),
            process(
                37,
                "ChatGPT.exe",
                r"C:\Program Files\OtherChatGPT\ChatGPT.exe",
            ),
        ]
        selected = select_codex_processes(processes)
        self.assertEqual(
            [item.pid for item in selected],
            [35, 36],
        )

    def test_vscode_rules_match_only_configured_binary(self):
        rules = vscode_process_rules(r"D:\tools\Microsoft VS Code")
        processes = [
            process(
                70,
                "Code.exe",
                r"D:\tools\Microsoft VS Code\Code.exe",
            ),
            process(71, "Code.exe", r"D:\Other\Code.exe"),
        ]
        self.assertEqual(
            [item.pid for item in select_processes(processes, rules)],
            [70],
        )

    def test_vscode_rules_resolve_install_root_from_code_command(self):
        with mock.patch.object(
                process_control,
                "shutil") as mocked_shutil:
            mocked_shutil.which.return_value = (
                r"D:\Program Files\Microsoft VS Code\bin\code.cmd")
            rules = vscode_process_rules()

        self.assertEqual(
            rules[0].path_prefix,
            "D:\\Program Files\\Microsoft VS Code" + os.sep,
        )

    def test_vscode_helpers_are_not_desktop_processes(self):
        main = process(
            80,
            "Code.exe",
            r"D:\tools\Microsoft VS Code\Code.exe",
        )
        helper = process(
            81,
            "Code.exe",
            r"D:\tools\Microsoft VS Code\Code.exe",
            "--type=crashpad-handler",
        )
        self.assertTrue(is_vscode_desktop_process(main))
        self.assertFalse(is_vscode_desktop_process(helper))

    def test_vscode_close_succeeds_when_only_helpers_remain(self):
        helper = process(
            82,
            "Code.exe",
            r"D:\tools\Microsoft VS Code\Code.exe",
            "--type=renderer",
        )

        def fake_close(_rules, **_kwargs):
            return {
                "ok": False,
                "requested": [],
                "forced": [],
                "errors": ["helper"],
                "remaining": [helper],
            }

        result = close_vscode_processes(close_rules=fake_close)

        self.assertTrue(result["ok"])
        self.assertEqual(result["remaining_main"], [])

    def test_graceful_close_precedes_force_termination(self):
        state = {"alive": True}
        events = []
        current_time = [0.0]

        def list_processes():
            if state["alive"]:
                return [process(40, "MapApp.exe", r"D:\A\MapApp.exe")]
            return []

        def request_close(pid):
            events.append(("close", pid))

        def terminate(pid):
            events.append(("terminate", pid))
            state["alive"] = False

        result = close_process_rules(
            [ProcessRule(name="MapApp.exe", path_prefix=r"D:\A")],
            list_processes=list_processes,
            request_close=request_close,
            terminate=terminate,
            sleep=lambda seconds: current_time.__setitem__(
                0, current_time[0] + seconds),
            clock=lambda: current_time[0],
            close_timeout_seconds=1,
        )

        self.assertEqual(events, [("close", 40), ("terminate", 40)])
        self.assertTrue(result["ok"])
        self.assertEqual(result["remaining"], [])

    def test_close_fails_when_process_survives_force_termination(self):
        current_time = [0.0]
        result = close_process_rules(
            [ProcessRule(name="MapApp.exe", path_prefix=r"D:\A")],
            list_processes=lambda: [
                process(41, "MapApp.exe", r"D:\A\MapApp.exe")
            ],
            request_close=lambda _pid: None,
            terminate=lambda _pid: None,
            sleep=lambda seconds: current_time.__setitem__(
                0, current_time[0] + seconds),
            clock=lambda: current_time[0],
            close_timeout_seconds=1,
        )

        self.assertFalse(result["ok"])
        self.assertEqual([item.pid for item in result["remaining"]], [41])

    def test_windowless_helper_is_terminated_without_full_timeout(self):
        alive = {50, 51}
        events = []
        current_time = [0.0]

        def list_processes():
            values = []
            if 50 in alive:
                values.append(process(
                    50, "ChatGPT.exe", r"C:\Codex\ChatGPT.exe"))
            if 51 in alive:
                values.append(process(
                    51,
                    "codex.exe",
                    r"C:\Codex\resources\codex.exe",
                    "codex app-server",
                ))
            return values

        def request_close(pid):
            events.append(("close", pid))
            return 1 if pid == 50 else 0

        def terminate(pid):
            events.append(("terminate", pid))
            alive.discard(pid)

        close_process_rules(
            [ProcessRule(path_prefix=r"C:\Codex")],
            list_processes=list_processes,
            request_close=request_close,
            terminate=terminate,
            sleep=lambda seconds: (
                events.append(("sleep", seconds)) or
                current_time.__setitem__(
                    0, current_time[0] + seconds)
            ),
            clock=lambda: current_time[0],
            close_timeout_seconds=5,
        )

        helper_terminate = events.index(("terminate", 51))
        first_sleep = next(
            index for index, event in enumerate(events)
            if event[0] == "sleep"
        )
        self.assertLess(helper_terminate, first_sleep)

    def test_start_skips_when_matching_process_is_running(self):
        called = []
        result = start_process_if_missing(
            ProcessRule(name="Codex.exe", path_prefix=r"C:\Apps\Codex"),
            ["Codex.exe"],
            list_processes=lambda: [
                process(50, "Codex.exe", r"C:\Apps\Codex\Codex.exe")
            ],
            launch=lambda command, cwd, env: called.append(command),
        )
        self.assertFalse(result["started"])
        self.assertEqual(called, [])

    def test_start_launches_when_process_is_missing(self):
        called = []
        result = start_process_if_missing(
            ProcessRule(name="Codex.exe", path_prefix=r"C:\Apps\Codex"),
            ["Codex.exe"],
            list_processes=lambda: [],
            launch=lambda command, cwd, env: (
                called.append((command, cwd)) or 123
            ),
            cwd=r"C:\Worktree",
        )
        self.assertTrue(result["started"])
        self.assertEqual(result["pid"], 123)
        self.assertEqual(
            called, [(["Codex.exe"], r"C:\Worktree")])

    def test_wait_for_processes_stops_when_condition_is_met(self):
        snapshots = iter([
            [],
            [],
            [process(
                80,
                "ChatGPT.exe",
                r"C:\Program Files\WindowsApps"
                r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
                r"\ChatGPT.exe",
            )],
        ])
        current_time = [0.0]
        result = wait_for_processes(
            [ProcessRule(
                name="ChatGPT.exe",
                path_prefix=r"C:\Program Files\WindowsApps\OpenAI.Codex_",
            )],
            predicate=lambda processes: bool(processes),
            list_processes=lambda: next(snapshots, []),
            clock=lambda: current_time[0],
            sleep=lambda seconds: current_time.__setitem__(
                0, current_time[0] + seconds),
            timeout_seconds=2,
        )

        self.assertTrue(result["ok"])
        self.assertEqual([item.pid for item in result["matches"]], [80])
        self.assertFalse(result["timed_out"])


if __name__ == "__main__":
    unittest.main()
