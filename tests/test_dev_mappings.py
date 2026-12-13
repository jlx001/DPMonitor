import os
import unittest
from unittest import mock

import dev_mappings


def junction(mapping_id, source, target):
    return {
        "id": mapping_id,
        "name": mapping_id,
        "source": source,
        "target": target,
        "strategy": "junction",
        "mount_mode": "switch",
        "enabled": True,
    }


class MappingPathTest(unittest.TestCase):

    def test_codex_source_uses_current_user_home(self):
        with mock.patch.dict(
                os.environ,
                {"USERPROFILE": r"C:\Users\new-user"},
                clear=False):
            mapping = dev_mappings.MappingSpec.from_dict({
                "id": "codex-home",
                "name": "Codex",
                "source": r"%USERPROFILE%\.codex",
                "target": r"E:\PortableDev\CodexHome",
                "strategy": "junction",
                "mount_mode": "switch",
                "enabled": True,
            })

            self.assertEqual(
                mapping.source,
                os.path.normpath(r"C:\Users\new-user\.codex"),
            )
            self.assertEqual(
                mapping.as_dict()["source"],
                r"%USERPROFILE%\.codex",
            )

    def test_baseline_path_is_stable_and_same_volume(self):
        source = r"D:\data"
        baseline = dev_mappings.baseline_path(source)

        self.assertEqual(baseline, r"D:\data.portable-baseline")
        self.assertEqual(os.path.dirname(baseline), os.path.dirname(source))


class LegacyMigrationTest(unittest.TestCase):

    def test_builds_codex_work_data_vscode_and_dependency_rows(self):
        mappings = dev_mappings.migrate_legacy_mappings({
            "dev_portable_root": r"E:\PortableDev",
            "dev_codex_home_target": r"E:\PortableDev\CodexHome",
            "dev_work_target": r"E:\PortableDev\Work",
            "dev_vscode_workspaces": [r"D:\Code\demo.code-workspace"],
            "dev_dependency_roots": [r"D:\Code\__depends"],
        })
        identifiers = {item["id"] for item in mappings}

        self.assertIn("codex-home", identifiers)
        self.assertIn("work", identifiers)
        self.assertIn("test-data", identifiers)
        self.assertIn("vscode-project-config", identifiers)
        self.assertTrue(any(
            item_id.startswith("dependency-")
            for item_id in identifiers
        ))
        vscode = next(
            item for item in mappings
            if item["id"] == "vscode-project-config"
        )
        self.assertEqual(vscode["source_mode"], "vscode_workspaces")
        self.assertEqual(
            vscode["target"],
            r"E:\PortableDev\GitRepos\VSCode",
        )

    def test_existing_mapping_list_is_preserved(self):
        existing = [junction("custom", r"D:\custom", r"E:\custom")]
        mappings = dev_mappings.migrate_legacy_mappings({
            "dev_mappings": existing,
        })

        self.assertEqual(mappings, existing)

    def test_dependency_ids_are_stable_for_same_path(self):
        config = {
            "dev_portable_root": r"E:\PortableDev",
            "dev_dependency_roots": [r"D:\Code\__depends"],
        }
        first = dev_mappings.migrate_legacy_mappings(config)
        second = dev_mappings.migrate_legacy_mappings(config)

        self.assertEqual(
            [item["id"] for item in first if item["strategy"] == "git_sync"],
            [item["id"] for item in second if item["strategy"] == "git_sync"],
        )

    def test_empty_dependency_list_detects_standard_path(self):
        with mock.patch.object(
                dev_mappings.os.path,
                "isdir",
                side_effect=lambda path:
                    path == r"D:\Code\__depends"):
            mappings = dev_mappings.migrate_legacy_mappings({
                "dev_portable_root": r"E:\PortableDev",
                "dev_dependency_roots": [],
            })

        sources = {
            item.get("source") for item in mappings
            if item["strategy"] == "git_sync"
        }
        self.assertIn(r"D:\Code\__depends", sources)


class MappingValidationTest(unittest.TestCase):

    def test_duplicate_junction_source_is_rejected(self):
        errors = dev_mappings.validate_mappings([
            junction("data", r"D:\data", r"E:\PortableDev\data"),
            junction(
                "data-copy",
                r"d:\DATA",
                r"E:\PortableDev\data-copy",
            ),
        ])

        self.assertIn("duplicate_source", {
            error["code"] for error in errors})

    def test_junction_target_cannot_be_shared(self):
        errors = dev_mappings.validate_mappings([
            junction("one", r"D:\one", r"E:\PortableDev\shared"),
            junction("two", r"D:\two", r"E:\PortableDev\shared"),
        ])

        self.assertIn("duplicate_target", {
            error["code"] for error in errors})

    def test_nested_source_and_target_are_rejected(self):
        errors = dev_mappings.validate_mappings([
            junction("root", r"D:\Code", r"E:\PortableDev\code"),
            junction(
                "child",
                r"D:\Code\child",
                r"E:\PortableDev\child",
            ),
        ])

        self.assertIn("overlapping_source", {
            error["code"] for error in errors})

    def test_vscode_source_mode_requires_git_sync(self):
        errors = dev_mappings.validate_mappings([{
            "id": "vscode",
            "name": "VSCode",
            "source_mode": "vscode_workspaces",
            "target": r"E:\PortableDev\GitRepos\VSCode",
            "strategy": "junction",
            "enabled": True,
        }])

        self.assertEqual(errors[0]["code"], "invalid_vscode_strategy")


if __name__ == "__main__":
    unittest.main()
