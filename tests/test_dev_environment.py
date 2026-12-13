import unittest
import os
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import dev_environment
from dev_environment import (
    PathProbe,
    PathState,
    PathSpec,
    VolumeInfo,
    WindowsPathProbe,
    adopt_existing_target,
    classify_path,
    ensure_portable_marker,
    migrate_directory,
    restore_migrated_path,
    validate_junction,
)
import dev_mappings


class FakeProbe(PathProbe):

    def __init__(self, volume=None, paths=None, links=None):
        self.volume = volume
        self.paths = paths or {}
        self.links = links or {}

    def volume_info(self, path):
        return self.volume

    def exists(self, path):
        return self.paths.get(path, False)

    def is_dir(self, path):
        return self.paths.get(path, False)

    def is_link(self, path):
        return path in self.links

    def link_target(self, path):
        return self.links.get(path)

    def is_writable(self, path):
        return True


class DevPathValidationTest(unittest.TestCase):

    def setUp(self):
        self.volume = VolumeInfo(
            label="办公",
            serial="A211D7F1",
            filesystem="NTFS",
            free_bytes=900 * 1024 ** 3,
        )
        self.spec = PathSpec(
            field="codex_home",
            source=r"C:\Users\test\.codex",
            target=r"E:\PortableDev\CodexHome",
            portable_root=r"E:\PortableDev",
            expected_label="办公",
            expected_serial="A211D7F1",
        )

    def test_missing_target_requests_path_selection(self):
        probe = FakeProbe(self.volume)
        result = classify_path(self.spec, probe)
        self.assertEqual(result.status, PathState.TARGET_MISSING)
        self.assertTrue(result.path_required)

    def test_missing_target_under_marked_root_is_ready_for_setup(self):
        probe = FakeProbe(
            self.volume,
            paths={r"E:\PortableDev\.portable-dev-root": True},
        )
        result = classify_path(self.spec, probe)
        self.assertEqual(result.status, PathState.TARGET_MISSING)
        self.assertFalse(result.path_required)

    def test_link_to_expected_target_is_valid(self):
        probe = FakeProbe(
            self.volume,
            paths={
                self.spec.target: True,
                self.spec.portable_root: True,
                r"E:\PortableDev\.portable-dev-root": True,
                self.spec.source: True,
            },
            links={self.spec.source: self.spec.target},
        )
        result = classify_path(self.spec, probe)
        self.assertEqual(result.status, PathState.LINK_VALID)
        self.assertFalse(result.path_required)
        self.assertEqual(result.actual_link_target, self.spec.target)

    def test_windows_probe_treats_junction_as_link(self):
        source = r"C:\Users\test\.codex"
        target = r"\\?\E:\PortableDev\CodexHome"
        with mock.patch(
                "dev_environment.os.path.islink",
                return_value=False), mock.patch(
                "dev_environment.os.path.isjunction",
                return_value=True), mock.patch(
                "dev_environment.os.readlink",
                return_value=target):
            probe = WindowsPathProbe()
            self.assertTrue(probe.is_link(source))
            self.assertEqual(probe.link_target(source), target)

    def test_validate_junction_accepts_windows_junction(self):
        source = r"C:\Users\test\.codex"
        target = r"E:\PortableDev\CodexHome"
        with mock.patch(
                "dev_environment.os.path.islink",
                return_value=False), mock.patch(
                "dev_environment.os.path.isjunction",
                return_value=True), mock.patch(
                "dev_environment.os.readlink",
                return_value=r"\\?\E:\PortableDev\CodexHome"):
            self.assertTrue(validate_junction(source, target))

    def test_real_directory_requires_migration(self):
        probe = FakeProbe(
            self.volume,
            paths={
                self.spec.target: True,
                self.spec.portable_root: True,
                r"E:\PortableDev\.portable-dev-root": True,
                self.spec.source: True,
            },
        )
        result = classify_path(self.spec, probe)
        self.assertEqual(result.status, PathState.SOURCE_IS_REAL_DIR)
        self.assertFalse(result.path_required)

    def test_wrong_volume_requests_path_selection(self):
        volume = VolumeInfo("其他", "BAD00000", "NTFS", 900 * 1024 ** 3)
        probe = FakeProbe(
            volume,
            paths={
                self.spec.target: True,
                self.spec.portable_root: True,
                r"E:\PortableDev\.portable-dev-root": True,
            },
        )
        result = classify_path(self.spec, probe)
        self.assertEqual(result.status, PathState.WRONG_VOLUME)
        self.assertTrue(result.path_required)

    def test_wrong_link_target_is_not_repaired_automatically(self):
        probe = FakeProbe(
            self.volume,
            paths={
                self.spec.target: True,
                self.spec.portable_root: True,
                r"E:\PortableDev\.portable-dev-root": True,
                self.spec.source: True,
            },
            links={self.spec.source: r"E:\Other\CodexHome"},
        )
        result = classify_path(self.spec, probe)
        self.assertEqual(result.status, PathState.LINK_WRONG_TARGET)
        self.assertFalse(result.path_required)

    def test_migration_copies_data_before_creating_link(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "source")
            target = os.path.join(root, "target")
            backup = os.path.join(root, "backup")
            os.makedirs(source)
            os.makedirs(backup)
            with open(os.path.join(source, "state.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("codex-state")
            created = []

            result = migrate_directory(
                source,
                target,
                backup,
                create_link=lambda src, dst: created.append((src, dst)),
                validate_link=lambda src, dst: True,
            )

            self.assertTrue(result["ok"])
            self.assertEqual(
                created, [(source, target)])
            self.assertFalse(os.path.exists(source))
            with open(os.path.join(target, "state.txt"),
                      encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "codex-state")
            with open(os.path.join(backup, "state.txt"),
                      encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "codex-state")

    def test_adopt_existing_target_backs_up_source_before_link(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "source"
            target = Path(root) / "target"
            backup = Path(root) / "backup"
            source.mkdir()
            target.mkdir()
            (source / "old.txt").write_text("source", encoding="utf-8")
            (target / "new.txt").write_text("target", encoding="utf-8")

            def create_link(link, _destination):
                self.assertTrue((backup / "old.txt").is_file())
                Path(link).mkdir()

            result = adopt_existing_target(
                str(source),
                str(target),
                str(backup),
                create_link=create_link,
                validate_link=lambda _link, _destination: True,
            )

            self.assertTrue(result["ok"])
            self.assertEqual(
                (target / "new.txt").read_text(encoding="utf-8"),
                "target",
            )
            self.assertEqual(result["steps"][:3], [
                "backed_up",
                "source_removed",
                "linked",
            ])

    def test_link_failure_restores_original_directory(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "source")
            target = os.path.join(root, "target")
            backup = os.path.join(root, "backup")
            os.makedirs(source)
            os.makedirs(backup)
            with open(os.path.join(source, "state.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("rollback")

            def fail_link(_src, _dst):
                raise OSError("junction failed")

            result = migrate_directory(
                source,
                target,
                backup,
                create_link=fail_link,
                validate_link=lambda _src, _dst: True,
            )

            self.assertFalse(result["ok"])
            self.assertTrue(os.path.isdir(source))
            with open(os.path.join(source, "state.txt"),
                      encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "rollback")

    def test_restore_migrated_path_removes_link_and_copies_backup(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, "source")
            backup = os.path.join(root, "backup")
            os.makedirs(source)
            os.makedirs(backup)
            with open(os.path.join(backup, "state.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("backup")
            os.rmdir(source)
            # Simulate a junction directory entry without creating a real
            # target so cleanup can be deterministic in the test.
            os.makedirs(source)
            self.assertTrue(restore_migrated_path(
                source,
                backup,
                is_link=lambda _path: True,
                remove_link=lambda path: os.rmdir(path),
            ))
            with open(os.path.join(source, "state.txt"),
                      encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "backup")

    def test_portable_marker_records_volume_identity(self):
        with tempfile.TemporaryDirectory() as root:
            marker = ensure_portable_marker(
                root, "办公", "A211D7F1")
            self.assertTrue(os.path.isfile(marker))
            with open(marker, encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("A211D7F1", text)
            self.assertIn("办公", text)


class SwitchMappingTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.source = os.path.join(self.root, "data")
        self.target = os.path.join(self.root, "portable-data")
        self.baseline = dev_mappings.baseline_path(self.source)
        os.makedirs(self.source)
        os.makedirs(self.target)
        with open(os.path.join(self.source, "old.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("old")
        with open(os.path.join(self.target, "portable.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("portable")
        self.mapping = dev_mappings.MappingSpec.from_dict({
            "id": "data",
            "name": "Data",
            "source": self.source,
            "target": self.target,
            "strategy": "junction",
            "mount_mode": "switch",
            "enabled": True,
        })

    def test_mount_renames_real_source_to_stable_baseline(self):
        created = []

        def create_link(link, _destination):
            created.append((link, _destination))
            os.makedirs(link)

        result = dev_environment.mount_mapping(
            self.mapping,
            create_link=create_link,
            validate_link=lambda _link, _destination: True,
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "mounted")
        self.assertEqual(created, [(self.source, self.target)])
        with open(os.path.join(self.baseline, "old.txt"),
                  encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old")
        self.assertTrue(os.path.isdir(self.source))

    def test_mount_copies_source_when_target_is_empty(self):
        empty_target = os.path.join(self.root, "empty-target")
        os.makedirs(empty_target)
        mapping = dev_mappings.MappingSpec.from_dict({
            "id": "empty",
            "name": "Empty",
            "source": self.source,
            "target": empty_target,
            "strategy": "junction",
            "mount_mode": "switch",
            "enabled": True,
        })

        result = dev_environment.mount_mapping(
            mapping,
            create_link=lambda link, _target: os.makedirs(link),
            validate_link=lambda _link, _target: True,
        )

        self.assertTrue(result["ok"])
        self.assertTrue(os.path.isfile(
            os.path.join(empty_target, "old.txt")))

    def test_unmount_restores_baseline_without_copying_target(self):
        dev_environment.mount_mapping(
            self.mapping,
            create_link=lambda link, _target: os.makedirs(link),
            validate_link=lambda _link, _target: True,
        )

        result = dev_environment.unmount_mapping(
            self.mapping,
            is_link=lambda _path: True,
            link_target=lambda _path: self.target,
            remove_link=lambda path: os.rmdir(path),
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "restored")
        with open(os.path.join(self.source, "old.txt"),
                  encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old")
        self.assertFalse(os.path.exists(
            os.path.join(self.source, "portable.txt")))

    def test_no_baseline_link_is_not_removed_on_unmount(self):
        shutil.rmtree(self.source)
        os.makedirs(self.source)
        remove_link = mock.Mock()

        result = dev_environment.unmount_mapping(
            self.mapping,
            is_link=lambda _path: True,
            link_target=lambda _path: self.target,
            remove_link=remove_link,
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "retained_no_baseline")
        self.assertNotIn("remove_link", result)
        remove_link.assert_not_called()

    def test_blocking_process_prevents_rename(self):
        result = dev_environment.mount_mapping(
            self.mapping,
            release_processes=lambda _path: {
                "released": False,
                "blocking": [{
                    "name": "other.exe",
                    "pid": 10,
                    "path": r"C:\Apps\other.exe",
                }],
            },
            create_link=mock.Mock(),
            validate_link=lambda _link, _target: True,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(os.path.isdir(self.source))
        self.assertFalse(os.path.exists(self.baseline))


if __name__ == "__main__":
    unittest.main()
