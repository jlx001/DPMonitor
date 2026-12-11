"""Synchronize local development folders with Git repositories on E."""
import hashlib
import os
import shutil
import subprocess
from datetime import datetime


CREATE_NO_WINDOW = 0x08000000
GIT_CATEGORIES = {"VSCode", "Dependencies"}


def normalize_path(path):
    value = str(path or "").strip()
    if not value:
        raise ValueError("路径不能为空")
    return os.path.normpath(os.path.abspath(value))


def path_identity(path):
    stable = os.path.normcase(normalize_path(path))
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def repository_path(portable_root, category, local_root):
    if category not in GIT_CATEGORIES:
        raise ValueError("未知 Git 仓库类别：{}".format(category))
    return os.path.join(
        normalize_path(portable_root),
        "GitRepos",
        category,
        path_identity(local_root) + ".git",
    )


def resolve_git_command(which=None):
    resolver = which or shutil.which
    for name in ("git.exe", "git"):
        discovered = resolver(name)
        if discovered:
            return discovered
    raise OSError("未找到 git 命令")


def _git_environment():
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    return environment


def _run_git(command, repository, worktree, args, check=True):
    completed = subprocess.run(
        [
            command,
            "--git-dir={}".format(repository),
            "--work-tree={}".format(worktree),
            *args,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_git_environment(),
        creationflags=CREATE_NO_WINDOW,
    )
    if check and completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise OSError(detail or "git 命令失败：{}".format(args))
    return completed


def _configure_repository(command, repository, worktree):
    _run_git(
        command, repository, worktree,
        ["config", "user.name", "YIERBUBU"])
    _run_git(
        command, repository, worktree,
        ["config", "user.email", "yierbubu@local"])
    _run_git(
        command, repository, worktree,
        ["config", "core.worktree", worktree])
    _run_git(
        command, repository, worktree,
        ["config", "maintenance.auto", "false"])
    _run_git(
        command, repository, worktree,
        ["config", "gc.auto", "0"])


def ensure_repository(local_root, repository, git_command=None):
    local_root = normalize_path(local_root)
    repository = normalize_path(repository)
    if not os.path.isdir(local_root):
        raise OSError("工作目录不存在：{}".format(local_root))
    git_command = git_command or resolve_git_command()
    os.makedirs(os.path.dirname(repository), exist_ok=True)
    pointer = os.path.join(local_root, ".git")
    if not os.path.isfile(os.path.join(repository, "HEAD")):
        if os.path.exists(pointer) and not os.path.isfile(pointer):
            raise OSError(
                "工作目录已有独立 .git，拒绝改建仓库：{}".format(
                    local_root))
        completed = subprocess.run(
            [
                git_command,
                "init",
                "--separate-git-dir={}".format(repository),
                local_root,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_environment(),
            creationflags=CREATE_NO_WINDOW,
        )
        if completed.returncode != 0:
            detail = (
                completed.stderr or completed.stdout).strip()
            raise OSError(detail or "Git 仓库初始化失败")
    if os.path.isfile(pointer):
        with open(pointer, encoding="utf-8") as handle:
            pointer_text = handle.read().strip()
        actual = (
            pointer_text[len("gitdir:"):].strip()
            if pointer_text.startswith("gitdir:")
            else ""
        )
        if not actual:
            raise OSError(
                "工作目录 .git 指针格式无效：{}".format(local_root))
        if not os.path.isabs(actual):
            actual = os.path.join(local_root, actual)
        if os.path.normcase(normalize_path(actual)) != os.path.normcase(
                repository):
            raise OSError(
                "工作目录已指向其他 Git 仓库：{}".format(local_root))
    else:
        with open(pointer, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("gitdir: {}\n".format(repository))
    _configure_repository(git_command, repository, local_root)
    return {
        "local_root": local_root,
        "repository": repository,
        "git": git_command,
    }


def _status_entries(command, repository, worktree):
    completed = _run_git(
        command,
        repository,
        worktree,
        [
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
        ],
    )
    entries = {}
    parts = completed.stdout.split("\0")
    index = 0
    while index < len(parts):
        record = parts[index]
        index += 1
        if not record:
            continue
        status = record[:2]
        path = record[3:]
        if status[0] in ("R", "C"):
            index += 1
        entries[path] = {
            "status": status,
            "deleted": "D" in status,
        }
    return entries


def commit_local_changes(local_root, repository, git_command=None,
                         message_prefix="sync"):
    repository_info = ensure_repository(
        local_root, repository, git_command)
    command = repository_info["git"]
    local_root = repository_info["local_root"]
    repository = repository_info["repository"]
    entries = _status_entries(command, repository, local_root)
    if not entries:
        return {
            "committed": False,
            "ignored_deletions": [],
        }
    _run_git(
        command, repository, local_root,
        ["add", "-f", "-A", "--", "."])
    ignored_deletions = [
        path for path, item in entries.items()
        if item["deleted"]
    ]
    for path in ignored_deletions:
        _run_git(
            command, repository, local_root,
            ["reset", "-q", "HEAD", "--", path],
            check=False,
        )
    staged = _run_git(
        command, repository, local_root,
        ["diff", "--cached", "--quiet"],
        check=False,
    )
    committed = staged.returncode != 0
    if committed:
        timestamp = datetime.now().astimezone().isoformat(
            timespec="seconds")
        _run_git(
            command, repository, local_root,
            ["commit", "-m", "{} {}".format(
                message_prefix, timestamp)],
        )
    _run_git(
        command, repository, local_root,
        ["checkout", "--", "."],
        check=False,
    )
    return {
        "committed": committed,
        "ignored_deletions": ignored_deletions,
    }


def restore_latest_commit(local_root, repository, git_command=None):
    committed = commit_local_changes(
        local_root,
        repository,
        git_command,
        message_prefix="auto-save before start",
    )
    repository_info = ensure_repository(
        local_root, repository, git_command)
    command = repository_info["git"]
    local_root = repository_info["local_root"]
    repository = repository_info["repository"]
    _run_git(
        command, repository, local_root,
        ["reset", "--hard", "HEAD"])
    return {
        "restored": True,
        "auto_commit": committed,
    }


def _sync_items(items, portable_root, category, action, git_command=None):
    results = []
    errors = []
    seen = set()
    for item in items or []:
        local_root = normalize_path(
            item.get("path") if isinstance(item, dict) else item)
        key = os.path.normcase(local_root)
        if key in seen:
            continue
        seen.add(key)
        if not os.path.isdir(local_root):
            errors.append({
                "path": local_root,
                "error": "目录不存在",
            })
            continue
        repository = repository_path(
            portable_root, category, local_root)
        try:
            if action == "start":
                result = restore_latest_commit(
                    local_root, repository, git_command)
            else:
                result = commit_local_changes(
                    local_root,
                    repository,
                    git_command,
                    message_prefix="stop {}".format(category),
                )
            result.update({
                "local_root": local_root,
                "repository": repository,
            })
            results.append(result)
        except (OSError, ValueError) as exc:
            errors.append({
                "path": local_root,
                "error": str(exc),
            })
    return {
        "success": not errors,
        "items": results,
        "errors": errors,
    }


def sync_for_start(items, portable_root, category, git_command=None):
    return _sync_items(
        items, portable_root, category, "start", git_command)


def sync_for_stop(items, portable_root, category, git_command=None):
    return _sync_items(
        items, portable_root, category, "stop", git_command)
