import json
import os
import tempfile
import unittest
from unittest import mock

import vscode_profiles


class ProfileIdentityTest(unittest.TestCase):

    def test_same_basename_uses_different_targets(self):
        first = vscode_profiles.folder_identity(r"D:\Code\scenemapsdk")
        second = vscode_profiles.folder_identity(
            r"D:\Code1\scenemapsdk")
        self.assertNotEqual(first, second)

    def test_path_identity_ignores_case_and_separator_style(self):
        first = vscode_profiles.folder_identity(r"D:\Code\Demo")
        second = vscode_profiles.folder_identity("d:/code/demo/")
        self.assertEqual(first, second)

    def test_profile_index_round_trip_is_atomic(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "profiles.json")
            index = {"version": 1, "profiles": []}
            vscode_profiles.save_profile_index(path, index)
            with open(path, encoding="utf-8") as handle:
                stored = json.load(handle)
            self.assertEqual(stored, index)
            self.assertFalse(os.path.exists(path + ".tmp"))

    def test_mount_state_root_uses_real_user_profile(self):
        with tempfile.TemporaryDirectory() as root:
            state_root = vscode_profiles.local_state_root({
                "USERPROFILE": root,
            })
            self.assertEqual(
                state_root,
                os.path.join(
                    root,
                    "AppData",
                    "Local",
                    "YIERBUBU",
                    "VSCodeLayers",
                ),
            )

    def test_mount_state_writes_atomically(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "state.json")
            state = {"version": 1, "mounts": []}
            vscode_profiles.save_mount_state(path, state)
            self.assertEqual(
                vscode_profiles.load_mount_state(path),
                state,
            )
            self.assertFalse(os.path.exists(path + ".tmp"))


class ProjectConfigTest(unittest.TestCase):

    def test_workspace_profile_contains_only_project_configs(self):
        profile = vscode_profiles.make_workspace_profile(
            r"D:\Code\scenemapsdk.code-workspace",
            "file",
            [r"D:\Code\scenemapsdk", r"D:\Code\scenemapdesktop"],
            r"E:\PortableDev\DevEnv\VSCode",
        )
        self.assertEqual(
            [item["source"] for item in profile["folders"]],
            [r"D:\Code\scenemapsdk", r"D:\Code\scenemapdesktop"],
        )
        for item in profile["folders"]:
            config_target = item["config_target"].casefold()
            self.assertFalse(config_target.endswith("\\build"))
            self.assertFalse(config_target.endswith("\\output"))
            self.assertTrue(config_target.endswith("\\.vscode"))

    def test_capture_copies_only_vscode_directory(self):
        with tempfile.TemporaryDirectory() as root:
            project = os.path.join(root, "project")
            source = os.path.join(project, ".vscode")
            target = os.path.join(root, "config", ".vscode")
            os.makedirs(source)
            os.makedirs(os.path.join(project, "build"))
            with open(
                    os.path.join(source, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write('{"cmake.parallelJobs": 8}\n')
            with open(
                    os.path.join(project, "build", "CMakeCache.txt"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("local build\n")

            result = vscode_profiles.capture_project_config(
                source, target)

            self.assertEqual(result, "copied")
            self.assertTrue(os.path.isfile(
                os.path.join(target, "settings.json")))
            self.assertFalse(os.path.exists(os.path.join(target, "build")))

    def test_conflicting_targets_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "source")
            target = os.path.join(root, "target")
            os.makedirs(source)
            os.makedirs(target)
            with open(
                    os.path.join(source, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("source")
            with open(
                    os.path.join(target, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("target")

            with self.assertRaisesRegex(OSError, "配置冲突"):
                vscode_profiles.capture_project_config(
                    source, target)

    def test_inspection_detects_new_project_config(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "config", ".vscode")
            os.makedirs(source)
            self.assertEqual(
                vscode_profiles.inspect_project_config(
                    source, target),
                "source_only",
            )

    def test_ensure_link_refuses_wrong_target(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "config", ".vscode")
            os.makedirs(source)
            os.makedirs(target)
            with mock.patch.object(
                    vscode_profiles,
                    "_is_project_config_link",
                    return_value=True), \
                    mock.patch.object(
                        vscode_profiles,
                        "validate_project_config_link",
                        return_value=False):
                with self.assertRaisesRegex(OSError, "配置冲突"):
                    vscode_profiles.ensure_project_config_link(
                        source, target)

    def test_ensure_link_replaces_equal_real_directory(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "config", ".vscode")
            os.makedirs(source)
            with open(
                    os.path.join(source, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write('{"cmake.parallelJobs": 8}\n')
            vscode_profiles.capture_project_config(source, target)
            try:
                result = vscode_profiles.ensure_project_config_link(
                    source, target)
                self.assertEqual(result, "linked")
                self.assertTrue(
                    vscode_profiles.validate_project_config_link(
                        source, target))
            finally:
                if vscode_profiles._is_project_config_link(source):
                    os.rmdir(source)

    def test_link_failure_restores_original_directory(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "config", ".vscode")
            os.makedirs(source)
            settings_path = os.path.join(source, "settings.json")
            with open(settings_path, "w", encoding="utf-8") as handle:
                handle.write('{"cmake.parallelJobs": 8}\n')
            vscode_profiles.capture_project_config(source, target)

            with mock.patch.object(
                    vscode_profiles,
                    "create_junction",
                    side_effect=OSError("mklink failed")):
                with self.assertRaisesRegex(OSError, "mklink failed"):
                    vscode_profiles.ensure_project_config_link(
                        source, target)

            self.assertTrue(os.path.isfile(settings_path))
            self.assertFalse(
                vscode_profiles._is_project_config_link(source))
            self.assertFalse(any(
                name.startswith(".vscode.mapping-backup-")
                for name in os.listdir(os.path.dirname(source))
            ))

    def test_mount_moves_original_to_hidden_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "portable", ".vscode")
            state_root = os.path.join(root, "state")
            os.makedirs(source)
            settings = os.path.join(source, "settings.json")
            with open(settings, "w", encoding="utf-8") as handle:
                handle.write('{"cmake.parallelJobs": 8}\n')

            result = vscode_profiles.mount_project_config(
                source,
                target,
                [r"D:\Code\demo.code-workspace"],
                state_root=state_root,
            )

            self.assertEqual(result["status"], "mounted")
            self.assertTrue(
                vscode_profiles.validate_project_config_link(
                    source, target))
            state = vscode_profiles.load_mount_state(
                os.path.join(state_root, "state.json"))
            baseline = state["mounts"][0]["baseline"]
            self.assertTrue(os.path.isfile(
                os.path.join(baseline, "settings.json")))
            self.assertTrue(vscode_profiles.is_hidden_path(baseline))
            self.assertTrue(os.path.isfile(
                os.path.join(target, "settings.json")))
            vscode_profiles.unmount_project_config(
                source, state_root=state_root)

    def test_mount_failure_restores_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "portable", ".vscode")
            state_root = os.path.join(root, "state")
            os.makedirs(source)
            settings = os.path.join(source, "settings.json")
            with open(settings, "w", encoding="utf-8") as handle:
                handle.write("{}")
            with mock.patch.object(
                    vscode_profiles,
                    "create_junction",
                    side_effect=OSError("mklink failed")):
                with self.assertRaisesRegex(OSError, "mklink failed"):
                    vscode_profiles.mount_project_config(
                        source,
                        target,
                        [],
                        state_root=state_root,
                    )
            self.assertTrue(os.path.isfile(settings))
            self.assertFalse(
                vscode_profiles._is_project_config_link(source))

    def test_unmount_restores_local_layer_and_keeps_target(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "portable", ".vscode")
            state_root = os.path.join(root, "state")
            os.makedirs(source)
            local_settings = os.path.join(source, "settings.json")
            with open(local_settings, "w", encoding="utf-8") as handle:
                handle.write("local")
            vscode_profiles.mount_project_config(
                source, target, [], state_root=state_root)
            with open(
                    os.path.join(source, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("portable")

            result = vscode_profiles.unmount_project_config(
                source, state_root=state_root)

            self.assertEqual(result["status"], "unmounted")
            with open(local_settings, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "local")
            with open(
                    os.path.join(target, "settings.json"),
                    encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "portable")
            state = vscode_profiles.load_mount_state(
                os.path.join(state_root, "state.json"))
            self.assertEqual(state["mounts"], [])

    def test_unmount_works_when_portable_target_is_missing(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "portable", ".vscode")
            offline_target = target + ".offline"
            state_root = os.path.join(root, "state")
            os.makedirs(source)
            settings = os.path.join(source, "settings.json")
            with open(settings, "w", encoding="utf-8") as handle:
                handle.write("local")
            vscode_profiles.mount_project_config(
                source, target, [], state_root=state_root)
            os.replace(target, offline_target)

            result = vscode_profiles.unmount_project_config(
                source, state_root=state_root)

            self.assertEqual(result["status"], "unmounted")
            with open(settings, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "local")
            self.assertTrue(os.path.isdir(offline_target))
            self.assertFalse(
                vscode_profiles._is_project_config_link(source))

    def test_missing_baseline_does_not_remove_live_link(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "project", ".vscode")
            target = os.path.join(root, "portable", ".vscode")
            state_root = os.path.join(root, "state")
            os.makedirs(source)
            with open(
                    os.path.join(source, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("{}")
            vscode_profiles.mount_project_config(
                source, target, [], state_root=state_root)
            state_path = os.path.join(state_root, "state.json")
            state = vscode_profiles.load_mount_state(state_path)
            baseline = state["mounts"][0]["baseline"]
            offline_baseline = baseline + ".offline"
            os.replace(baseline, offline_baseline)
            try:
                with self.assertRaisesRegex(OSError, "基线不存在"):
                    vscode_profiles.unmount_project_config(
                        source, state_root=state_root)
                self.assertTrue(
                    vscode_profiles.validate_project_config_link(
                        source, target))
            finally:
                if not os.path.isdir(baseline):
                    os.replace(offline_baseline, baseline)
                vscode_profiles.unmount_project_config(
                    source, state_root=state_root)

    def test_install_recovery_files(self):
        with tempfile.TemporaryDirectory() as root:
            result = vscode_profiles.install_recovery_files(root)
            self.assertTrue(os.path.isfile(result["script"]))
            self.assertTrue(os.path.isfile(result["command"]))
            with open(result["script"], encoding="utf-8") as handle:
                script = handle.read()
            self.assertIn("Get-CimInstance Win32_Process", script)
            self.assertIn("state.json", script)


if __name__ == "__main__":
    unittest.main()
