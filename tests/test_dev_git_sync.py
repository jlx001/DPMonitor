import os
import subprocess
import tempfile
import unittest
from unittest import mock

import dev_git_sync


class GitWorkspaceSyncTest(unittest.TestCase):

    def test_compare_heads_detects_remote_descendant(self):
        self.assertEqual(
            dev_git_sync.compare_heads(
                "local",
                "remote",
                lambda older, newer:
                    older == "local" and newer == "remote",
            ),
            "remote_newer",
        )

    def test_compare_heads_detects_divergence_without_time(self):
        self.assertEqual(
            dev_git_sync.compare_heads(
                "a",
                "b",
                lambda _older, _newer: False,
            ),
            "diverged",
        )

    def test_existing_repository_fast_forwards_to_remote(self):
        with tempfile.TemporaryDirectory() as root:
            remote = os.path.join(root, "remote.git")
            local = os.path.join(root, "local")
            peer = os.path.join(root, "peer")
            self._git(root, "init", "--bare", "-b", "main", remote)
            self._git(root, "clone", remote, local)
            self._configure(local)
            with open(os.path.join(local, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("base")
            self._git(local, "add", ".")
            self._git(local, "commit", "-m", "base")
            self._git(local, "push", "-u", "origin", "main")
            self._git(root, "clone", remote, peer)
            self._configure(peer)
            with open(os.path.join(peer, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("remote")
            self._git(peer, "add", ".")
            self._git(peer, "commit", "-m", "remote")
            self._git(peer, "push", "origin", "main")

            result = dev_git_sync.sync_existing_repository(
                local, remote)

            self.assertTrue(result["success"])
            self.assertEqual(result["status"], "remote_newer")
            with open(os.path.join(local, "dep.txt"),
                      encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "remote")

    def test_existing_repository_pushes_local_commit(self):
        with tempfile.TemporaryDirectory() as root:
            remote = os.path.join(root, "remote.git")
            local = os.path.join(root, "local")
            self._git(root, "init", "--bare", "-b", "main", remote)
            self._git(root, "clone", remote, local)
            self._configure(local)
            with open(os.path.join(local, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("base")
            self._git(local, "add", ".")
            self._git(local, "commit", "-m", "base")
            self._git(local, "push", "-u", "origin", "main")
            with open(os.path.join(local, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("local")

            result = dev_git_sync.sync_existing_repository(
                local, remote)

            self.assertTrue(result["success"])
            self.assertEqual(result["status"], "local_newer")
            remote_head = self._git(
                remote, "show", "main:dep.txt").stdout.strip()
            self.assertEqual(remote_head, "local")

    def test_existing_repository_fast_sync_skips_untracked_files(self):
        with tempfile.TemporaryDirectory() as root:
            remote = os.path.join(root, "remote.git")
            local = os.path.join(root, "local")
            self._git(root, "init", "--bare", "-b", "main", remote)
            self._git(root, "clone", remote, local)
            self._configure(local)
            with open(os.path.join(local, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("base")
            self._git(local, "add", ".")
            self._git(local, "commit", "-m", "base")
            self._git(local, "push", "-u", "origin", "main")
            with open(os.path.join(local, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("updated")
            new_file = os.path.join(local, "new-package.bin")
            with open(new_file, "wb") as handle:
                handle.write(b"new")

            with mock.patch.object(
                    dev_git_sync,
                    "_run_git",
                    wraps=dev_git_sync._run_git,
                ) as run_git:
                result = dev_git_sync.sync_existing_repository(
                    local,
                    remote,
                    include_untracked=False,
                )

            self.assertTrue(result["success"])
            self.assertTrue(result["auto_commit"]["committed"])
            self.assertFalse(
                result["auto_commit"]["untracked_scanned"])
            self.assertTrue(os.path.isfile(new_file))
            updated = self._git(
                remote, "show", "main:dep.txt").stdout.strip()
            self.assertEqual(updated, "updated")
            absent = subprocess.run(
                [
                    dev_git_sync.resolve_git_command(),
                    "--git-dir",
                    remote,
                    "show",
                    "main:new-package.bin",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(absent.returncode, 0)
            status_args = [
                call.args[3]
                for call in run_git.call_args_list
                if call.args and call.args[3][:1] == ["status"]
            ]
            self.assertEqual(len(status_args), 1)
            self.assertIn("--untracked-files=no", status_args[0])

    def test_start_sync_skips_worktree_scan(self):
        with tempfile.TemporaryDirectory() as root:
            remote = os.path.join(root, "remote.git")
            local = os.path.join(root, "local")
            self._git(root, "init", "--bare", "-b", "main", remote)
            self._git(root, "clone", remote, local)
            self._configure(local)
            with open(os.path.join(local, "dep.txt"), "w",
                      encoding="utf-8") as handle:
                handle.write("base")
            self._git(local, "add", ".")
            self._git(local, "commit", "-m", "base")
            self._git(local, "push", "-u", "origin", "main")

            with mock.patch.object(
                    dev_git_sync,
                    "_commit_existing_repository",
                    side_effect=AssertionError(
                        "start must not scan worktree"),
                ):
                result = dev_git_sync.sync_existing_repository(
                    local,
                    remote,
                    commit_changes=False,
                )

            self.assertTrue(result["success"])
            self.assertTrue(result["auto_commit"]["skipped"])

    def test_repository_paths_are_isolated_by_local_path(self):
        first = dev_git_sync.repository_path(
            r"E:\PortableDev", "Dependencies",
            r"D:\Code\__depends")
        second = dev_git_sync.repository_path(
            r"E:\PortableDev", "Dependencies",
            r"D:\Code1\__depends")
        self.assertNotEqual(first, second)
        self.assertIn("GitRepos", first)

    def test_dubious_ownership_is_detected(self):
        self.assertTrue(dev_git_sync.needs_safe_directory(
            "fatal: detected dubious ownership in repository"))
        self.assertFalse(dev_git_sync.needs_safe_directory(
            "fatal: not a git repository"))

    def test_ssh_key_status_uses_current_user_directory(self):
        with tempfile.TemporaryDirectory() as home:
            ssh_dir = os.path.join(home, ".ssh")
            os.makedirs(ssh_dir)
            with open(os.path.join(ssh_dir, "id_ed25519"), "w",
                      encoding="utf-8") as handle:
                handle.write("private")
            with open(os.path.join(ssh_dir, "known_hosts"), "w",
                      encoding="utf-8") as handle:
                handle.write("host key")

            result = dev_git_sync.ssh_key_status(home)

            self.assertTrue(result["available"])
            self.assertTrue(result["known_hosts"])
            self.assertEqual(result["keys"], ["id_ed25519"])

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
                [local],
                portable,
                "VSCode",
                include_untracked=True,
            )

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
                [local],
                portable,
                "VSCode",
                include_untracked=True,
            )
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
                [local],
                portable,
                "VSCode",
                include_untracked=True,
            )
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
                [local],
                portable,
                "VSCode",
                include_untracked=True,
            )

            self.assertTrue(result["success"])
            self.assertTrue(result["items"][0]["committed"])
            with open(
                    os.path.join(local, "settings.json"),
                    encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "second")
            self.assertTrue(os.path.isfile(
                os.path.join(local, "tasks.json")))

    def test_stop_fast_mode_skips_untracked_files(self):
        with tempfile.TemporaryDirectory() as root:
            local = os.path.join(root, "local")
            portable = os.path.join(root, "portable")
            os.makedirs(local)
            settings = os.path.join(local, "settings.json")
            with open(settings, "w", encoding="utf-8") as handle:
                handle.write("first")
            dev_git_sync.sync_for_start(
                [local],
                portable,
                "Dependencies",
                include_untracked=True,
            )
            with open(settings, "w", encoding="utf-8") as handle:
                handle.write("second")
            new_file = os.path.join(local, "new-package.bin")
            with open(new_file, "wb") as handle:
                handle.write(b"new")

            with mock.patch.object(
                    dev_git_sync,
                    "_run_git",
                    wraps=dev_git_sync._run_git,
                ) as run_git:
                result = dev_git_sync.sync_for_stop(
                    [local], portable, "Dependencies")

            self.assertTrue(result["success"])
            item = result["items"][0]
            self.assertTrue(item["committed"])
            self.assertFalse(item["untracked_scanned"])
            self.assertTrue(os.path.isfile(new_file))
            status_args = [
                call.args[3]
                for call in run_git.call_args_list
                if call.args and call.args[3][:1] == ["status"]
            ]
            self.assertEqual(len(status_args), 1)
            self.assertIn("--untracked-files=no", status_args[0])
            committed = self._git(
                local, "show", "HEAD:settings.json").stdout.strip()
            self.assertEqual(committed, "second")
            absent = subprocess.run(
                [
                    dev_git_sync.resolve_git_command(),
                    "show",
                    "HEAD:new-package.bin",
                ],
                cwd=local,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(absent.returncode, 0)

    def test_deletion_is_not_committed_and_is_restored(self):
        with tempfile.TemporaryDirectory() as root:
            local = os.path.join(root, "local")
            portable = os.path.join(root, "portable")
            os.makedirs(local)
            kept = os.path.join(local, "settings.json")
            with open(kept, "w", encoding="utf-8") as handle:
                handle.write("keep")
            dev_git_sync.sync_for_start(
                [local],
                portable,
                "VSCode",
                include_untracked=True,
            )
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
                [first, second],
                portable,
                "Dependencies",
                include_untracked=True,
            )

            self.assertTrue(result["success"])
            first_repo = result["items"][0]["repository"]
            second_repo = result["items"][1]["repository"]
            self.assertNotEqual(first_repo, second_repo)
            self.assertTrue(os.path.isfile(
                os.path.join(first_repo, "HEAD")))
            self.assertTrue(os.path.isfile(
                os.path.join(second_repo, "HEAD")))

    def _git(self, cwd, *args):
        return subprocess.run(
            [dev_git_sync.resolve_git_command(), *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )

    def _configure(self, repository):
        self._git(repository, "config", "user.name", "Tester")
        self._git(
            repository, "config", "user.email", "tester@example.invalid")


if __name__ == "__main__":
    unittest.main()
