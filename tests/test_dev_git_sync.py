import os
import tempfile
import unittest

import dev_git_sync


class GitWorkspaceSyncTest(unittest.TestCase):

    def test_repository_paths_are_isolated_by_local_path(self):
        first = dev_git_sync.repository_path(
            r"E:\PortableDev", "Dependencies",
            r"D:\Code\__depends")
        second = dev_git_sync.repository_path(
            r"E:\PortableDev", "Dependencies",
            r"D:\Code1\__depends")
        self.assertNotEqual(first, second)
        self.assertIn("GitRepos", first)

    def test_initial_commit_is_stored_on_portable_repository(self):
        with tempfile.TemporaryDirectory() as root:
            local = os.path.join(root, "local")
            portable = os.path.join(root, "portable")
            os.makedirs(local)
            config = os.path.join(local, "settings.json")
            with open(config, "w", encoding="utf-8") as handle:
                handle.write("first")
            repo = dev_git_sync.repository_path(
                portable, "VSCode", local)

            result = dev_git_sync.sync_for_start(
                [local], portable, "VSCode")

            self.assertTrue(result["success"])
            self.assertTrue(os.path.isfile(
                os.path.join(repo, "HEAD")))

    def test_dirty_worktree_is_committed_before_start(self):
        with tempfile.TemporaryDirectory() as root:
            local = os.path.join(root, "local")
            portable = os.path.join(root, "portable")
            os.makedirs(local)
            config = os.path.join(local, "settings.json")
            with open(config, "w", encoding="utf-8") as handle:
                handle.write("first")
            dev_git_sync.sync_for_start(
                [local], portable, "VSCode")
            with open(config, "w", encoding="utf-8") as handle:
                handle.write("uncommitted")
            restored = dev_git_sync.sync_for_start(
                [local], portable, "VSCode")
            self.assertTrue(restored["success"])
            with open(config, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "uncommitted")
            self.assertTrue(
                restored["items"][0]["auto_commit"]["committed"])

    def test_stop_commits_new_and_modified_files(self):
        with tempfile.TemporaryDirectory() as root:
            local = os.path.join(root, "local")
            portable = os.path.join(root, "portable")
            os.makedirs(local)
            with open(
                    os.path.join(local, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("first")
            dev_git_sync.sync_for_start(
                [local], portable, "VSCode")
            with open(
                    os.path.join(local, "settings.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("second")
            with open(
                    os.path.join(local, "tasks.json"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("new")

            result = dev_git_sync.sync_for_stop(
                [local], portable, "VSCode")

            self.assertTrue(result["success"])
            self.assertTrue(result["items"][0]["committed"])
            with open(
                    os.path.join(local, "settings.json"),
                    encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "second")
            self.assertTrue(os.path.isfile(
                os.path.join(local, "tasks.json")))

    def test_deletion_is_not_committed_and_is_restored(self):
        with tempfile.TemporaryDirectory() as root:
            local = os.path.join(root, "local")
            portable = os.path.join(root, "portable")
            os.makedirs(local)
            kept = os.path.join(local, "settings.json")
            with open(kept, "w", encoding="utf-8") as handle:
                handle.write("keep")
            dev_git_sync.sync_for_start(
                [local], portable, "VSCode")
            os.unlink(kept)

            result = dev_git_sync.sync_for_stop(
                [local], portable, "VSCode")

            self.assertTrue(result["success"])
            self.assertFalse(result["items"][0]["committed"])
            self.assertEqual(
                result["items"][0]["ignored_deletions"],
                ["settings.json"],
            )
            self.assertTrue(os.path.isfile(kept))
            with open(kept, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "keep")

    def test_multiple_configs_use_multiple_repositories(self):
        with tempfile.TemporaryDirectory() as root:
            portable = os.path.join(root, "portable")
            first = os.path.join(root, "first")
            second = os.path.join(root, "second")
            os.makedirs(first)
            os.makedirs(second)
            with open(
                    os.path.join(first, "one.txt"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("one")
            with open(
                    os.path.join(second, "two.txt"),
                    "w",
                    encoding="utf-8") as handle:
                handle.write("two")

            result = dev_git_sync.sync_for_stop(
                [first, second], portable, "Dependencies")

            self.assertTrue(result["success"])
            first_repo = result["items"][0]["repository"]
            second_repo = result["items"][1]["repository"]
            self.assertNotEqual(first_repo, second_repo)
            self.assertTrue(os.path.isfile(
                os.path.join(first_repo, "HEAD")))
            self.assertTrue(os.path.isfile(
                os.path.join(second_repo, "HEAD")))


if __name__ == "__main__":
    unittest.main()
