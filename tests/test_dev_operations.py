import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import dev_environment
import dev_mappings
from portable_secrets import PortableSecretsError
from process_control import ProcessInfo


_missing = object()
_previous_pystray = sys.modules.get("pystray", _missing)
_previous_webview = sys.modules.get("webview", _missing)
sys.modules["pystray"] = mock.MagicMock()
sys.modules["webview"] = mock.MagicMock()
try:
    import main
finally:
    if _previous_pystray is _missing:
        sys.modules.pop("pystray", None)
    else:
        sys.modules["pystray"] = _previous_pystray
    if _previous_webview is _missing:
        sys.modules.pop("webview", None)
    else:
        sys.modules["webview"] = _previous_webview


def process(pid, name, path, command_line="", parent_pid=1):
    return ProcessInfo(pid, parent_pid, name, path, command_line)


class CodexRuntimeStatusTest(unittest.TestCase):

    def test_helpers_do_not_count_as_running_desktop_codex(self):
        processes = [
            process(
                101,
                "ChatGPT.exe",
                r"C:\Program Files\WindowsApps"
                r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
                r"\ChatGPT.exe",
                "--type=renderer",
            ),
            process(
                102,
                "codex.exe",
                r"C:\Program Files\WindowsApps"
                r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
                r"\resources\codex.exe",
                "codex app-server",
            ),
        ]
        with mock.patch.object(
            main.process_control,
            "list_windows_processes",
            return_value=processes,
        ):
            status = main.Bridge._dev_runtime_status()

        self.assertFalse(status["codex_running"])
        self.assertEqual(status["status"], "stopped")


class DevOperationProgressTest(unittest.TestCase):

    def test_shutdown_monitor_schedules_graceful_exit(self):
        bridge = main.Bridge()
        with mock.patch.object(main.threading, "Timer") as timer:
            result = bridge.handle_command("shutdown_monitor", {})

        self.assertTrue(result["success"])
        timer.assert_called_once()
        self.assertEqual(timer.call_args.args[0], 0.2)
        timer.return_value.start.assert_called_once_with()

    def test_progress_event_contains_step_metadata(self):
        events = []
        bridge = main.Bridge()
        bridge.set_event_publisher(
            lambda event, data: events.append((event, data)))

        bridge._publish_dev_progress(
            operation="start",
            step="check_codex",
            index=1,
            total=7,
            status="running",
            label="检查 Codex",
            message="正在检查 Codex 状态",
        )

        self.assertEqual(events[0][0], "dev_operation_progress")
        self.assertEqual(events[0][1], {
            "operation": "start",
            "step": "check_codex",
            "index": 1,
            "total": 7,
            "status": "running",
            "label": "检查 Codex",
            "message": "正在检查 Codex 状态",
        })


class StartupSettingsTest(unittest.TestCase):

    def test_wrong_portable_password_is_reported_before_startup(self):
        errors = []

        def failing_settings():
            raise PortableSecretsError("便携模式主密码错误")

        settings, error = main.initialize_settings(
            settings_factory=failing_settings,
            error_handler=errors.append,
        )

        self.assertIsNone(settings)
        self.assertEqual(error, "便携模式主密码错误")
        self.assertEqual(errors, ["便携模式主密码错误"])


class DevLinkPreparationTest(unittest.TestCase):

    def test_prepare_links_mounts_all_enabled_mappings(self):
        codex = dev_mappings.MappingSpec.from_dict({
            "id": "codex-home",
            "name": "Codex",
            "source": r"C:\Users\Test\.codex",
            "target": r"E:\PortableDev\CodexHome",
            "strategy": "junction",
            "mount_mode": "switch",
            "enabled": True,
        })
        work = dev_mappings.MappingSpec.from_dict({
            "id": "work",
            "name": "Work",
            "source": r"D:\Work",
            "target": r"E:\PortableDev\Work",
            "strategy": "junction",
            "mount_mode": "switch",
            "enabled": True,
        })
        bridge = main.Bridge()
        with mock.patch.object(
                    main,
                    "_dev_junction_mappings",
                    return_value=[codex, work],
                ), \
                mock.patch.object(
                    bridge,
                    "validate_dev_paths",
                    return_value={
                        "ok": True,
                        "path_required": [],
                        "actions_required": [],
                    },
                ), \
                mock.patch.object(
                    main.dev_environment,
                    "mount_mapping",
                    side_effect=lambda mapping, **_kwargs: {
                        "ok": True,
                        "status": "mounted",
                        "source": mapping.source,
                    },
                ) as mount_mapping:
            result = bridge._prepare_dev_links()

        self.assertTrue(result["success"])
        self.assertEqual(mount_mapping.call_count, 2)
        self.assertEqual(
            [item["id"] for item in result["mounted"]],
            ["codex-home", "work"],
        )

    def test_prepare_links_reports_blocking_process(self):
        codex = dev_mappings.MappingSpec.from_dict({
            "id": "codex-home",
            "name": "Codex",
            "source": r"C:\Users\Test\.codex",
            "target": r"E:\PortableDev\CodexHome",
            "strategy": "junction",
            "mount_mode": "switch",
            "enabled": True,
        })
        bridge = main.Bridge()
        with mock.patch.object(
                    main,
                    "_dev_junction_mappings",
                    return_value=[codex],
                ), \
                mock.patch.object(
                    main.dev_environment,
                    "mount_mapping",
                    return_value={
                        "ok": False,
                        "status": "blocked",
                        "error": "仍有进程占用本地目录",
                        "blocking": [{
                            "name": "other.exe",
                            "pid": 10,
                        }],
                    },
                ):
            result = bridge._prepare_dev_links()

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["blocking"][0]["pid"], 10)


class DevOperationFlowTest(unittest.TestCase):

    def test_start_closes_codex_before_preparing_links_and_launching(self):
        bridge = main.Bridge()
        events = []
        codex_process = process(
            201,
            "ChatGPT.exe",
            r"C:\Program Files\WindowsApps"
            r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
            r"\ChatGPT.exe",
        )
        running_status = {
            "status": "running",
            "label": "已开工",
            "codex_running": True,
            "vscode_running": True,
        }
        settings = mock.Mock()
        settings.get.side_effect = lambda key, default=None: {
            "dev_vscode_workspaces": [],
            "dev_portable_root": r"E:\PortableDev",
            "dev_start_mapapp": False,
            "dev_mapapp_path": "",
        }.get(key, default)

        def close_codex(rules, **_kwargs):
            events.append("close")
            self.assertEqual(
                _kwargs.get("close_timeout_seconds"),
                5,
            )
            self.assertEqual(
                [rule.name for rule in rules],
                [rule.name for rule in main.process_control.codex_process_rules()],
            )
            return {
                "ok": True,
                "requested": [201],
                "forced": [],
                "errors": [],
                "remaining": [],
            }

        bridge._prepare_dev_links = mock.Mock(side_effect=lambda: (
            events.append("link") or {
                "success": True,
                "repaired": [],
            }
        ))
        bridge._prepare_vscode_workspace_configs = mock.Mock(
            side_effect=lambda paths: (
                events.append("configs") or {
                    "success": True,
                    "workspaces": list(paths),
                    "mappings": [],
                }))
        bridge._start_codex = mock.Mock(side_effect=lambda: (
            events.append("codex") or {
                "started": True,
                "ready": True,
            }
        ))
        bridge._start_vscode = mock.Mock(side_effect=lambda: (
            events.append("vscode") or {
                "started": True,
                "ready": True,
                "workspaces": [r"D:\Code\demo.code-workspace"],
            }
        ))
        bridge._dev_runtime_status = mock.Mock(
            side_effect=lambda: (
                events.append("status") or running_status
            ))

        with mock.patch.object(
                    main,
                    "_settings",
                    settings,
                ), \
                mock.patch.object(
                    main.process_control,
                    "list_windows_processes",
                    return_value=[codex_process],
                ), \
                mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                    side_effect=close_codex,
                ):
            result = bridge.start_dev_environment()

        self.assertTrue(result["success"])
        self.assertEqual(
            events,
            ["close", "link", "configs", "codex", "vscode", "status"],
        )

    def test_start_restarts_vscode_before_mapping_workspace_configs(self):
        bridge = main.Bridge()
        events = []
        codex_process = process(
            201,
            "ChatGPT.exe",
            r"C:\Program Files\WindowsApps"
            r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
            r"\ChatGPT.exe",
        )
        code_process = process(
            202,
            "Code.exe",
            r"D:\tools\Microsoft VS Code\Code.exe",
        )
        workspaces = [
            r"D:\Code\scenemapsdk.code-workspace",
            r"D:\Code1\scenemapdesktop.code-workspace",
        ]
        settings = mock.Mock()
        settings.get.side_effect = lambda key, default=None: {
            "dev_vscode_workspaces": workspaces,
            "dev_start_mapapp": False,
            "dev_mapapp_path": "",
            "dev_project_root": r"D:\Code",
        }.get(key, default)
        bridge._prepare_dev_links = mock.Mock(
            return_value={"success": True, "repaired": []})
        bridge._prepare_vscode_workspace_configs = mock.Mock(
            side_effect=lambda paths: (
                events.append(("configs", tuple(paths))) or {
                    "success": True,
                    "workspaces": list(paths),
                }))
        bridge._start_codex = mock.Mock(
            side_effect=lambda: (
                events.append("codex") or {
                    "started": True,
                    "ready": True,
                }))
        bridge._start_vscode = mock.Mock(
            side_effect=lambda: (
                events.append("vscode") or {
                    "started": True,
                    "ready": True,
                    "workspaces": workspaces,
                }))
        bridge._dev_runtime_status = mock.Mock(
            side_effect=lambda: (
                events.append("status") or {
                    "status": "running",
                    "label": "已开工",
                    "codex_running": True,
                    "vscode_running": True,
                }))

        def close_processes(rules, **_kwargs):
            if rules[0].name == "Code.exe":
                events.append("close_vscode")
            else:
                events.append("close_codex")
            return {
                "ok": True,
                "requested": [],
                "forced": [],
                "errors": [],
                "remaining": [],
            }

        with mock.patch.object(main, "_settings", settings), \
                mock.patch.object(
                    main.process_control,
                    "list_windows_processes",
                    return_value=[codex_process, code_process]), \
                mock.patch.object(
                    main.process_control,
                    "vscode_process_rules",
                    return_value=[
                        main.process_control.ProcessRule(
                            name="Code.exe",
                            path_prefix=r"D:\tools\Microsoft VS Code",
                        )
                    ]), \
                mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                    side_effect=close_processes):
            result = bridge.start_dev_environment()

        self.assertTrue(result["success"])
        self.assertEqual(events[:4], [
            "close_codex",
            "close_vscode",
            ("configs", tuple(workspaces)),
            "codex",
        ])

    def test_prepare_maps_each_workspace_folder_config_only(self):
        with tempfile.TemporaryDirectory() as root:
            development_root = os.path.join(root, "Code")
            portable_root = os.path.join(root, "PortableDev")
            first = os.path.join(development_root, "scenemapsdk")
            second = os.path.join(development_root, "scenemapdesktop")
            os.makedirs(os.path.join(first, ".vscode"))
            os.makedirs(os.path.join(second, ".vscode"))
            os.makedirs(os.path.join(first, "build"))
            workspace_file = os.path.join(
                development_root, "demo.code-workspace")
            with open(workspace_file, "w", encoding="utf-8") as handle:
                json.dump({
                    "folders": [
                        {"path": "scenemapsdk"},
                        {"path": "scenemapdesktop"},
                    ],
                }, handle)
            settings = mock.Mock()
            settings.get.side_effect = lambda key, default=None: {
                "dev_portable_root": portable_root,
                "dev_dependency_roots": [os.path.join(root, "deps")],
            }.get(key, default)
            bridge = main.Bridge()
            synced = []

            def sync_start(items, _portable_root, category,
                           *_args, **_kwargs):
                synced.append((category, list(items)))
                return {
                    "success": True,
                    "items": list(items),
                    "errors": [],
                }

            with mock.patch.object(main, "_settings", settings), \
                    mock.patch.object(
                        main.vscode_profiles,
                        "unmount_all",
                        return_value={
                            "success": True,
                            "unmounted": [],
                            "errors": [],
                        }), \
                    mock.patch.object(
                        main.dev_git_sync,
                        "sync_for_start",
                        side_effect=sync_start):
                result = bridge._prepare_vscode_workspace_configs(
                    [workspace_file])

            self.assertTrue(result["success"], result)
            self.assertEqual(synced[0], (
                "VSCode",
                [
                    os.path.join(first, ".vscode"),
                    os.path.join(second, ".vscode"),
                ],
            ))
            self.assertEqual(synced[1], (
                "Dependencies",
                [os.path.join(root, "deps")],
            ))
            self.assertEqual(result["config_repositories"], [
                os.path.join(first, ".vscode"),
                os.path.join(second, ".vscode"),
            ])

    def test_existing_workspace_config_changes_do_not_require_prompt(self):
        with tempfile.TemporaryDirectory() as root:
            development_root = os.path.join(root, "Code")
            portable_root = os.path.join(root, "PortableDev")
            project = os.path.join(development_root, "scenemapsdk")
            workspace_file = os.path.join(
                development_root, "demo.code-workspace")
            os.makedirs(os.path.join(project, ".vscode"))
            with open(workspace_file, "w", encoding="utf-8") as handle:
                json.dump({
                    "folders": [{"path": "scenemapsdk"}],
                }, handle)
            settings = mock.Mock()
            settings.get.side_effect = lambda key, default=None: {
                "dev_portable_root": portable_root,
            }.get(key, default)
            session = {
                "workspace_path": workspace_file,
                "workspace_kind": "file",
                "folders": [project],
            }
            bridge = main.Bridge()

            with mock.patch.object(main, "_settings", settings):
                result = bridge._find_vscode_config_changes(
                    [session])

            self.assertEqual(result["mappings"], [])

    def test_known_folder_is_not_saved_as_duplicate_workspace(self):
        with tempfile.TemporaryDirectory() as root:
            development_root = os.path.join(root, "Code")
            portable_root = os.path.join(root, "PortableDev")
            project = os.path.join(development_root, "scenemapsdk")
            workspace_file = os.path.join(
                development_root, "demo.code-workspace")
            os.makedirs(project)
            with open(workspace_file, "w", encoding="utf-8") as handle:
                json.dump({
                    "folders": [{"path": "scenemapsdk"}],
                }, handle)
            config_root = os.path.join(
                portable_root, "DevEnv", "VSCode")
            profile = main.vscode_profiles.make_workspace_profile(
                workspace_file,
                "file",
                [project],
                config_root,
            )
            main.vscode_profiles.save_profile_index(
                os.path.join(config_root, "profiles.json"),
                {"version": 1, "profiles": [profile]},
            )
            settings = mock.Mock()
            settings.get.side_effect = lambda key, default=None: {
                "dev_portable_root": portable_root,
            }.get(key, default)
            bridge = main.Bridge()

            with mock.patch.object(main, "_settings", settings):
                new_items = bridge._find_new_vscode_workspaces([{
                    "workspace_path": project,
                    "workspace_kind": "folder",
                    "folders": [project],
                }])

            self.assertEqual(new_items, [])

    def test_stop_closes_vscode_and_codex_without_restarting(self):
        bridge = main.Bridge()
        close_calls = []
        stopped_status = {
            "status": "stopped",
            "label": "已收工",
            "codex_running": False,
            "vscode_running": False,
        }
        bridge._start_codex = mock.Mock()
        bridge._start_vscode = mock.Mock()
        bridge._dev_runtime_status = mock.Mock(return_value=stopped_status)
        bridge._find_new_vscode_workspaces = mock.Mock(
            return_value=[])
        bridge._find_vscode_config_changes = mock.Mock(
            return_value={"mappings": [], "sessions": []})

        def close_rules(rules, **_kwargs):
            close_calls.append([rule.name for rule in rules])
            self.assertEqual(
                _kwargs.get("close_timeout_seconds"),
                5,
            )
            return {
                "ok": True,
                "requested": [],
                "forced": [],
                "errors": [],
                "remaining": [],
            }

        with mock.patch.object(
                    main.dev_runtime,
                    "discover_code_workspace_sessions",
                    return_value={
                        "sessions": [],
                        "roots": [],
                        "error": "",
                    },
                ), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_git_repositories",
                    return_value=[],
                ), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_dirty_repositories",
                    return_value=([], []),
                ), \
                mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                    side_effect=close_rules,
                ), \
                mock.patch.object(
                    main.dev_runtime,
                    "checkpoint_sqlite_databases",
                    return_value={"checked": [], "errors": []},
                ), \
                mock.patch.object(
                    bridge,
                    "validate_dev_paths",
                    return_value={
                        "ok": True,
                        "path_required": [],
                        "actions_required": [],
                    },
                ):
            result = bridge.stop_dev_environment()

        self.assertTrue(result["success"])
        self.assertEqual(
            close_calls,
            [
                ["Code.exe"],
                [
                    "Codex.exe",
                    "ChatGPT.exe",
                    "Codex.exe",
                    "ChatGPT.exe",
                ],
            ],
        )
        bridge._start_codex.assert_not_called()
        bridge._start_vscode.assert_not_called()

    def test_close_vscode_and_commit_writes_git_repositories(self):
        close_result = {
            "ok": True,
            "requested": [],
            "forced": [],
            "errors": [],
            "remaining": [],
        }
        settings = mock.Mock()
        settings.get.side_effect = lambda key, default=None: {
            "dev_portable_root": r"E:\PortableDev",
            "dev_dependency_roots": [r"D:\Code\__depends"],
        }.get(key, default)
        sync_result = {
            "success": True,
            "items": [{
                "local_root": r"D:\Code\demo\.vscode",
                "committed": True,
            }],
            "errors": [],
        }
        with mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                    return_value=close_result,
                ) as close_processes, \
                mock.patch.object(
                    main.vscode_profiles,
                    "unmount_all",
                    return_value={
                        "success": True,
                        "unmounted": [],
                        "errors": [],
                    },
                ) as unmount_all, \
                mock.patch.object(main, "_settings", settings), \
                mock.patch.object(
                    main.dev_git_sync,
                    "sync_for_stop",
                    return_value=sync_result,
                ) as sync_for_stop, \
                mock.patch.object(
                    main.Bridge,
                    "_sync_dependency_mappings",
                    return_value=sync_result,
                ) as sync_dependencies:
            result = main.Bridge()._close_vscode_and_commit(
                [r"D:\Code\demo\.vscode"])

        self.assertTrue(result["ok"])
        self.assertEqual(
            result["workspace_sync"]["items"][0]["committed"],
            True,
        )
        close_processes.assert_called_once()
        unmount_all.assert_called_once_with()
        self.assertEqual(sync_for_stop.call_count, 1)
        sync_dependencies.assert_called_once_with("stop")


class CodexLaunchTest(unittest.TestCase):

    def test_start_codex_waits_for_desktop_main_process(self):
        bridge = main.Bridge()
        desktop = process(
            301,
            "ChatGPT.exe",
            r"C:\Program Files\WindowsApps"
            r"\OpenAI.Codex_26.1201.5006.0_x64__test\app"
            r"\ChatGPT.exe",
        )
        with mock.patch.object(
                    main.shutil,
                    "which",
                    return_value=r"C:\Codex\codex.exe",
                ), \
                mock.patch.object(
                    main.process_control,
                    "launch_process",
                    return_value=300,
                ) as launch, \
                mock.patch.object(
                    main.process_control,
                    "wait_for_processes",
                    return_value={
                        "ok": True,
                        "matches": [desktop],
                        "timed_out": False,
                    },
                ) as wait:
            result = bridge._start_codex()

        launch.assert_called_once()
        wait.assert_called_once()
        self.assertTrue(result["started"])
        self.assertTrue(result["ready"])

    def test_start_codex_reports_timeout_until_desktop_appears(self):
        bridge = main.Bridge()
        with mock.patch.object(
                    main.shutil,
                    "which",
                    return_value=r"C:\Codex\codex.exe",
                ), \
                mock.patch.object(
                    main.process_control,
                    "launch_process",
                    return_value=300,
                ), \
                mock.patch.object(
                    main.process_control,
                    "wait_for_processes",
                    return_value={
                        "ok": False,
                        "matches": [],
                        "timed_out": True,
                    },
                ):
            result = bridge._start_codex()

        self.assertTrue(result["started"])
        self.assertFalse(result["ready"])
        self.assertIn("45 秒", result["error"])

    def test_start_vscode_waits_for_code_main_process(self):
        bridge = main.Bridge()
        settings = mock.Mock()
        settings.get.return_value = [
            r"D:\Code\one.code-workspace",
            r"D:\Code\two.code-workspace",
        ]
        code_process = process(
            401,
            "Code.exe",
            r"D:\tools\Microsoft VS Code\Code.exe",
        )
        with mock.patch.object(main, "_settings", settings), \
                mock.patch.object(
                    main.dev_runtime,
                    "select_existing_workspace_paths",
                    return_value=(
                        [
                            r"D:\Code\one.code-workspace",
                            r"D:\Code\two.code-workspace",
                        ],
                        [],
                    ),
                ), \
                mock.patch.object(
                    main.shutil,
                    "which",
                    return_value=r"D:\tools\Microsoft VS Code\bin\code.cmd",
                ), \
                mock.patch.object(
                    main.process_control,
                    "launch_process",
                    return_value=400,
                ) as launch, \
                mock.patch.object(
                    main.process_control,
                    "wait_for_processes",
                    return_value={
                        "ok": True,
                        "matches": [code_process],
                        "timed_out": False,
                    },
                ) as wait:
            result = bridge._start_vscode()

        self.assertEqual(launch.call_count, 2)
        wait.assert_called_once()
        self.assertTrue(result["started"])
        self.assertTrue(result["ready"])


class StopGuardTest(unittest.TestCase):

    def test_full_dependency_sync_requests_untracked_scan(self):
        bridge = main.Bridge()
        bridge._sync_dependency_mappings = mock.Mock(return_value={
            "success": True,
            "items": [{"committed": True}],
            "errors": [],
        })

        result = bridge.sync_dependency_files()

        self.assertTrue(result["success"])
        bridge._sync_dependency_mappings.assert_called_once_with(
            "stop",
            include_untracked=True,
        )

    def test_dirty_repositories_cancel_keeps_all_processes_running(self):
        bridge = main.Bridge()
        bridge._dev_runtime_status = mock.Mock(return_value={
            "status": "running",
            "label": "已开工",
            "codex_running": True,
            "vscode_running": True,
        })
        dirty = [{
            "path": r"D:\Code\demo",
            "name": "demo",
            "change_count": 1,
            "summary": [" M file.py"],
        }]
        bridge._find_new_vscode_workspaces = mock.Mock(
            return_value=[])
        bridge._find_vscode_config_changes = mock.Mock(
            return_value={"mappings": [], "sessions": []})
        with mock.patch.object(
                    main.dev_runtime,
                    "discover_code_workspace_sessions",
                    return_value={
                        "sessions": [{
                            "workspace_path": r"D:\Code\demo",
                            "workspace_kind": "folder",
                            "folders": [r"D:\Code\demo"],
                        }],
                        "roots": [r"D:\Code\demo"],
                        "error": "",
                    },
                ), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_git_repositories",
                    return_value=[r"D:\Code\demo"],
                ), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_dirty_repositories",
                    return_value=(dirty, []),
                ), \
                mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                ) as close_processes:
            result = bridge.stop_dev_environment()

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "dirty_repositories")
        close_processes.assert_not_called()

    def test_unregistered_workspace_requires_confirmation(self):
        bridge = main.Bridge()
        session = {
            "workspace_path": r"D:\Code\new.code-workspace",
            "workspace_kind": "file",
            "folders": [r"D:\Code\new"],
        }
        bridge._find_new_vscode_workspaces = mock.Mock(
            return_value=[session])
        bridge._find_vscode_config_changes = mock.Mock(
            return_value={"mappings": [], "sessions": []})
        bridge._capture_vscode_workspaces = mock.Mock()
        bridge._close_vscode_and_commit = mock.Mock()
        with mock.patch.object(
                    main.dev_runtime,
                    "discover_code_workspace_sessions",
                    return_value={
                        "sessions": [session],
                        "roots": [r"D:\Code\new"],
                        "error": "",
                    }), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_git_repositories",
                    return_value=[]), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_dirty_repositories",
                    return_value=([], [])), \
                mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                ) as close_processes:
            result = bridge.stop_dev_environment(
                confirm_dirty=False)

        self.assertFalse(result["success"])
        self.assertEqual(
            result["status"], "workspace_configs_pending")
        self.assertEqual(
            result["new_workspaces"][0]["workspace_path"],
            r"D:\Code\new.code-workspace",
        )
        bridge._capture_vscode_workspaces.assert_not_called()
        bridge._close_vscode_and_commit.assert_not_called()
        close_processes.assert_not_called()

    def test_confirmed_stop_saves_configs_then_closes_vscode(self):
        bridge = main.Bridge()
        events = []
        session = {
            "workspace_path": r"D:\Code\new.code-workspace",
            "workspace_kind": "file",
            "folders": [r"D:\Code\new"],
        }
        bridge._find_new_vscode_workspaces = mock.Mock(
            return_value=[session])
        bridge._find_vscode_config_changes = mock.Mock(
            return_value={"mappings": [], "sessions": []})
        bridge._capture_vscode_workspaces = mock.Mock(
            side_effect=lambda sessions: (
                events.append("capture") or {
                    "success": True,
                }))
        bridge._workspace_config_sources = mock.Mock(
            return_value=[r"D:\Code\new\.vscode"])
        bridge._close_vscode_and_commit = mock.Mock(
            side_effect=lambda sources: (
                events.append("close_vscode") or {
                    "ok": True,
                    "workspace_sync": {
                        "items": [{
                            "local_root": r"D:\Code\new\.vscode",
                            "committed": True,
                        }],
                    },
                    "dependency_sync": {"items": []},
                }))
        bridge._dev_runtime_status = mock.Mock(return_value={
            "status": "stopped",
            "label": "已收工",
            "codex_running": False,
            "vscode_running": False,
        })
        bridge.validate_dev_paths = mock.Mock(return_value={
            "ok": True,
            "path_required": [],
            "actions_required": [],
        })
        with mock.patch.object(
                    main.dev_runtime,
                    "discover_code_workspace_sessions",
                    return_value={
                        "sessions": [session],
                        "roots": [r"D:\Code\new"],
                        "error": "",
                    }), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_git_repositories",
                    return_value=[]), \
                mock.patch.object(
                    main.dev_runtime,
                    "find_dirty_repositories",
                    return_value=([], [])), \
                mock.patch.object(
                    main,
                    "_dev_path_specs",
                    return_value=[mock.Mock(target=r"E:\CodexHome")]), \
                mock.patch.object(
                    main.dev_runtime,
                    "checkpoint_sqlite_databases",
                    return_value={"errors": [], "checked": []}), \
                mock.patch.object(
                    main.process_control,
                    "close_process_rules",
                    return_value={
                        "ok": True,
                        "remaining": [],
                    }):
            result = bridge.stop_dev_environment(
                confirm_dirty=True)

        self.assertTrue(result["success"])
        self.assertEqual(events, ["capture", "close_vscode"])


if __name__ == "__main__":
    unittest.main()
