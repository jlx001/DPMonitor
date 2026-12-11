import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from dev_runtime import (
    discover_code_workspace_sessions,
    checkpoint_sqlite_databases,
    find_dirty_repositories,
    merge_workspace_sessions,
    parse_code_status_workspace_roots,
    resolve_codex_command,
    select_existing_workspace_paths,
    workspace_roots_from_storage,
    workspace_sessions_from_storage,
)


class WorkspaceDiscoveryTest(unittest.TestCase):

    def test_codex_resolution_uses_where_when_which_fails(self):
        with tempfile.TemporaryDirectory() as root:
            executable = Path(root) / "codex.exe"
            executable.write_text("", encoding="utf-8")
            resolved = resolve_codex_command(
                which=lambda _name: None,
                environ={
                    "USERPROFILE": str(Path(root) / "missing-user"),
                    "LOCALAPPDATA": str(Path(root) / "missing-local"),
                    "ProgramFiles": str(Path(root) / "missing-program-files"),
                },
                where_runner=lambda: str(executable),
            )
            self.assertEqual(resolved, str(executable))

    def test_codex_resolution_uses_registered_package_root(self):
        with tempfile.TemporaryDirectory() as root:
            package_root = Path(root) / "OpenAI.Codex_26.1201.5006.0_x64_test"
            executable = package_root / "app" / "resources" / "codex.exe"
            executable.parent.mkdir(parents=True)
            executable.write_text("", encoding="utf-8")
            resolved = resolve_codex_command(
                which=lambda _name: None,
                environ={
                    "USERPROFILE": str(Path(root) / "missing-user"),
                    "LOCALAPPDATA": str(Path(root) / "missing-local"),
                    "ProgramFiles": str(Path(root) / "missing-program-files"),
                },
                where_runner=lambda: "",
                package_roots=[str(package_root)],
            )
            self.assertEqual(resolved, str(executable))

    def test_codex_resolution_falls_back_to_windowsapps_alias(self):
        with tempfile.TemporaryDirectory() as root:
            alias = (
                Path(root)
                / "AppData"
                / "Local"
                / "Microsoft"
                / "WindowsApps"
                / "codex.exe"
            )
            alias.parent.mkdir(parents=True)
            alias.write_text("", encoding="utf-8")

            resolved = resolve_codex_command(
                which=lambda _name: None,
                environ={
                    "USERPROFILE": root,
                    "LOCALAPPDATA": str(
                        Path(root) / "portable-does-not-contain-alias"
                    ),
                    "ProgramFiles": str(Path(root) / "Program Files"),
                },
                where_runner=lambda: "",
                package_roots=[],
            )

            self.assertEqual(resolved, str(alias))

    def test_parse_code_status_workspace_roots(self):
        output = """
Workspace Stats:
|  Window (sdk)
|    Folder (D:\\Code\\scenemapsdk): 120 files
|  Window (desktop)
|    Folder (D:\\Code\\scenemapdesktop): more than 1000 files
|  Window (duplicate)
|    Folder (D:\\Code\\scenemapsdk): 120 files
|  Window (remote)
|    Folder (vscode-remote://host/work): Workspace stats not available.
"""
        self.assertEqual(
            parse_code_status_workspace_roots(output),
            [r"D:\Code\scenemapsdk", r"D:\Code\scenemapdesktop"],
        )

    def test_find_dirty_repositories_returns_changed_repositories(self):
        status_output = " M file.py\n?? new.txt\n"
        dirty, errors = find_dirty_repositories(
            [r"D:\Code\sdk"],
            git_runner=lambda path, args: (0, status_output, ""),
        )
        self.assertEqual(errors, [])
        self.assertEqual(dirty, [{
            "path": r"D:\Code\sdk",
            "name": "sdk",
            "change_count": 2,
            "summary": [" M file.py", "?? new.txt"],
        }])

    def test_clean_repository_is_not_returned(self):
        dirty, errors = find_dirty_repositories(
            [r"D:\Code\clean"],
            git_runner=lambda path, args: (0, "", ""),
        )
        self.assertEqual(dirty, [])
        self.assertEqual(errors, [])

    def test_storage_returns_open_folder_and_workspace_roots(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "single"
            workspace_folder = Path(root) / "multi"
            folder.mkdir()
            workspace_folder.mkdir()
            workspace_file = Path(root) / "demo.code-workspace"
            workspace_file.write_text(
                '{"folders":[{"path":"multi"}]}',
                encoding="utf-8",
            )
            storage_path = Path(root) / "storage.json"
            storage_path.write_text(
                (
                    '{"backupWorkspaces":{'
                    f'"folders":[{{"folderUri":"{folder.as_uri()}"}}],'
                    f'"workspaces":[{{"workspaceUri":"{workspace_file.as_uri()}"}}]'
                    '},"windowsState":{}}'
                ),
                encoding="utf-8",
            )

            roots = workspace_roots_from_storage(str(storage_path))

            self.assertEqual(
                {os.path.normcase(path) for path in roots},
                {
                    os.path.normcase(str(folder)),
                    os.path.normcase(str(workspace_folder)),
                },
            )

    def test_storage_supports_multiple_open_workspaces(self):
        with tempfile.TemporaryDirectory() as root:
            folders = []
            entries = []
            for name in ("one", "two"):
                folder = Path(root) / name
                folder.mkdir()
                folders.append(folder)
                entries.append(
                    '{"folderUri":"%s"}' % folder.as_uri())
            storage_path = Path(root) / "storage.json"
            storage_path.write_text(
                '{"backupWorkspaces":{"folders":[%s],"workspaces":[]},'
                '"windowsState":{}}' % ",".join(entries),
                encoding="utf-8",
            )

            roots = workspace_roots_from_storage(str(storage_path))

            self.assertEqual(
                {os.path.normcase(path) for path in roots},
                {os.path.normcase(str(path)) for path in folders},
            )

    def test_workspace_sessions_keep_workspace_file_identity(self):
        with tempfile.TemporaryDirectory() as root:
            first = Path(root) / "Code" / "demo.code-workspace"
            second = Path(root) / "Code1" / "demo.code-workspace"
            for path, folder_name in (
                    (first, "scenemapsdk"),
                    (second, "scenemapdesktop")):
                project = path.parent / folder_name
                project.mkdir(parents=True)
                path.write_text(
                    json.dumps({"folders": [{"path": folder_name}]}),
                    encoding="utf-8",
                )
            storage_path = Path(root) / "storage.json"
            storage_path.write_text(
                json.dumps({
                    "backupWorkspaces": {
                        "folders": [],
                        "workspaces": [
                            {"workspaceUri": first.as_uri()},
                            {"workspaceUri": second.as_uri()},
                        ],
                    },
                    "windowsState": {},
                }),
                encoding="utf-8",
            )

            sessions = workspace_sessions_from_storage(
                str(storage_path))

            self.assertEqual(
                sorted(item["workspace_path"] for item in sessions),
                sorted([str(first), str(second)]),
            )
            self.assertNotEqual(
                sessions[0]["folders"],
                sessions[1]["folders"],
            )

    def test_merge_does_not_claim_closed_storage_workspaces(self):
        sessions = [{
            "workspace_path": r"D:\Code\active.code-workspace",
            "workspace_kind": "file",
            "folders": [r"D:\Code\scenemapsdk"],
        }, {
            "workspace_path": r"D:\Code1\old.code-workspace",
            "workspace_kind": "file",
            "folders": [r"D:\Code1\old"],
        }]

        result = merge_workspace_sessions(
            sessions,
            [r"D:\Code\scenemapsdk"],
        )

        self.assertEqual(
            [item["workspace_path"] for item in result],
            [r"D:\Code\active.code-workspace"],
        )

    def test_new_status_format_uses_opened_window_storage(self):
        with tempfile.TemporaryDirectory() as root:
            code_root = Path(root) / "Code"
            code1_root = Path(root) / "Code1"
            first_project = code_root / "scenemapsdk"
            second_project = code1_root / "scenemapdesktop"
            first_project.mkdir(parents=True)
            second_project.mkdir(parents=True)
            first_workspace = code_root / "scenemapsdk.code-workspace"
            second_workspace = code1_root / "scenemapdesktop.code-workspace"
            first_workspace.write_text(
                json.dumps({"folders": [{"path": "scenemapsdk"}]}),
                encoding="utf-8",
            )
            second_workspace.write_text(
                json.dumps({"folders": [{"path": "scenemapdesktop"}]}),
                encoding="utf-8",
            )
            storage_path = Path(root) / "storage.json"
            storage_path.write_text(
                json.dumps({
                    "backupWorkspaces": {
                        "folders": [],
                        "workspaces": [],
                    },
                    "windowsState": {
                        "openedWindows": [
                            {
                                "workspaceIdentifier": {
                                    "configURIPath":
                                        first_workspace.as_uri(),
                                },
                            },
                            {
                                "workspaceIdentifier": {
                                    "configURIPath":
                                        second_workspace.as_uri(),
                                },
                            },
                        ],
                    },
                }),
                encoding="utf-8",
            )
            status_output = (
                "Workspace Stats:\n"
                "|  Window (scenemapsdk (工作区) - Visual Studio Code)\n"
                "|    Folder (scenemapsdk): 120 files\n"
                "|  Window (scenemapdesktop (工作区) - Visual Studio Code)\n"
                "|    Folder (scenemapdesktop): 200 files\n"
            )

            result = discover_code_workspace_sessions(
                code_cli=r"D:\Code\bin\code.cmd",
                runner=lambda *_args, **_kwargs: subprocess.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout=status_output,
                    stderr="",
                ),
                storage_paths=[str(storage_path)],
            )

            self.assertEqual(
                sorted(
                    item["workspace_path"]
                    for item in result["sessions"]),
                sorted([
                    str(first_workspace),
                    str(second_workspace),
                ]),
            )
            self.assertEqual(len(result["roots"]), 2)

    def test_select_existing_workspace_paths_supports_multiple(self):
        with tempfile.TemporaryDirectory() as root:
            first = Path(root) / "one.code-workspace"
            second = Path(root) / "two"
            first.write_text("{}", encoding="utf-8")
            second.mkdir()
            existing, missing = select_existing_workspace_paths([
                str(first),
                str(second),
                str(Path(root) / "missing"),
            ])
            self.assertEqual(existing, [str(first), str(second)])
            self.assertEqual(missing, [str(Path(root) / "missing")])


class CodexCheckpointTest(unittest.TestCase):

    def test_checkpoint_sqlite_database(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "state.sqlite")
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE sample (value TEXT)")
            connection.execute("INSERT INTO sample VALUES ('ok')")
            connection.commit()
            connection.close()

            result = checkpoint_sqlite_databases(root)

            self.assertEqual(result["checked"], [path])
            self.assertEqual(result["errors"], [])


if __name__ == "__main__":
    unittest.main()
