"""Synchronize local development folders with Git repositories on E."""
import hashlib
import os
import shutil
import subprocess
import tempfile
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


def _run_local_git(local_root, command, args, check=True):
    completed = subprocess.run(
        [command, "-C", local_root, *args],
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


def needs_safe_directory(error_text):
    text = str(error_text or "").casefold()
    return (
        "dubious ownership" in text
        or "detected dubious ownership" in text
    )


def ssh_key_status(home=None):
    home = normalize_path(home or os.path.expanduser("~"))
    ssh_dir = os.path.join(home, ".ssh")
    if not os.path.isdir(ssh_dir):
        return {
            "available": False,
            "directory": ssh_dir,
            "keys": [],
            "known_hosts": False,
        }
    keys = []
    for name in os.listdir(ssh_dir):
        path = os.path.join(ssh_dir, name)
        if (
            os.path.isfile(path)
            and name.startswith("id_")
            and not name.endswith(".pub")
        ):
            keys.append(name)
    return {
        "available": bool(keys),
        "directory": ssh_dir,
        "keys": sorted(keys),
        "known_hosts": os.path.isfile(
            os.path.join(ssh_dir, "known_hosts")),
    }


def ensure_repository_access(local_root, git_command=None):
    local_root = normalize_path(local_root)
    git_command = git_command or resolve_git_command()
    if not os.path.isdir(os.path.join(local_root, ".git")):
        raise OSError("本地目录没有独立 .git")
    try:
        _run_local_git(
            local_root,
            git_command,
            ["rev-parse", "--is-inside-work-tree"],
        )
    except OSError as exc:
        if not needs_safe_directory(exc):
            raise
        subprocess.run(
            [
                git_command,
                "config",
                "--global",
                "--add",
                "safe.directory",
                local_root,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_environment(),
            creationflags=CREATE_NO_WINDOW,
            check=True,
        )
        _run_local_git(
            local_root,
            git_command,
            ["rev-parse", "--is-inside-work-tree"],
        )
    handle = None
    name = ""
    try:
        handle, name = tempfile.mkstemp(
            prefix=".yierbubu-git-write-", dir=local_root)
    except OSError as exc:
        raise OSError("Git 工作目录不可写：{}".format(exc))
    finally:
        if handle is not None:
            os.close(handle)
        if name:
            try:
                os.remove(name)
            except OSError:
                pass
    return {
        "local_root": local_root,
        "safe_directory": local_root,
    }


def compare_heads(local_head, remote_head, is_ancestor):
    if local_head == remote_head:
        return "same"
    if is_ancestor(local_head, remote_head):
        return "remote_newer"
    if is_ancestor(remote_head, local_head):
        return "local_newer"
    return "diverged"


def _commit_existing_repository(
        local_root, git_command, include_untracked=False):
    repository = os.path.join(local_root, ".git")
    entries = _status_entries(
        git_command,
        repository,
        local_root,
        include_untracked=include_untracked,
    )
    if not entries:
        return {
            "committed": False,
            "ignored_deletions": [],
            "untracked_scanned": include_untracked,
        }
    stage_args = (
        ["add", "-f", "-A", "--", "."]
        if include_untracked
        else ["add", "-f", "-u", "--", "."]
    )
    _run_git(
        git_command,
        repository,
        local_root,
        stage_args,
    )
    ignored_deletions = [
        path for path, item in entries.items()
        if item["deleted"]
    ]
    for path in ignored_deletions:
        _run_git(
            git_command,
            repository,
            local_root,
            ["reset", "-q", "HEAD", "--", path],
            check=False,
        )
    staged = _run_git(
        git_command,
        repository,
        local_root,
        ["diff", "--cached", "--quiet"],
        check=False,
    )
    committed = staged.returncode != 0
    if committed:
        timestamp = datetime.now().astimezone().isoformat(
            timespec="seconds")
        _run_git(
            git_command,
            repository,
            local_root,
            ["commit", "-m", "sync Dependencies {}".format(timestamp)],
        )
    _run_git(
        git_command,
        repository,
        local_root,
        ["checkout", "--", "."],
        check=False,
    )
    return {
        "committed": committed,
        "ignored_deletions": ignored_deletions,
        "untracked_scanned": include_untracked,
    }


def sync_existing_repository(
        local_root, repository, git_command=None,
        commit_changes=True, include_untracked=False):
    local_root = normalize_path(local_root)
    repository = normalize_path(repository)
    git_command = git_command or resolve_git_command()
    ensure_repository_access(local_root, git_command)
    if not os.path.isdir(repository):
        raise OSError("E 盘 Git 仓库不存在")

    branch_result = _run_local_git(
        local_root,
        git_command,
        ["rev-parse", "--abbrev-ref", "HEAD"],
    )
    branch = branch_result.stdout.strip()
    if not branch or branch == "HEAD":
        raise OSError("Git 仓库处于 detached HEAD，无法自动同步")

    if commit_changes:
        auto_commit = _commit_existing_repository(
            local_root,
            git_command,
            include_untracked=include_untracked,
        )
    else:
        auto_commit = {
            "committed": False,
            "ignored_deletions": [],
            "skipped": True,
            "untracked_scanned": False,
        }
    local_head = _run_local_git(
        local_root,
        git_command,
        ["rev-parse", "HEAD"],
    ).stdout.strip()

    remote_ref = "refs/heads/{}".format(branch)
    remote_lookup = _run_local_git(
        local_root,
        git_command,
        ["ls-remote", "--heads", repository, remote_ref],
    ).stdout.strip()
    if not remote_lookup:
        _run_local_git(
            local_root,
            git_command,
            [
                "push",
                repository,
                "{}:{}".format(local_head, remote_ref),
            ],
        )
        return {
            "success": True,
            "status": "local_newer",
            "auto_commit": auto_commit,
            "local_head": local_head,
            "remote_head": "",
        }

    _run_local_git(
        local_root,
        git_command,
        ["fetch", "--no-tags", repository, remote_ref],
    )
    remote_head = _run_local_git(
        local_root,
        git_command,
        ["rev-parse", "FETCH_HEAD"],
    ).stdout.strip()

    def is_ancestor(older, newer):
        completed = _run_local_git(
            local_root,
            git_command,
            ["merge-base", "--is-ancestor", older, newer],
            check=False,
        )
        return completed.returncode == 0

    relation = compare_heads(local_head, remote_head, is_ancestor)
    if relation == "same":
        return {
            "success": True,
            "status": "same",
            "auto_commit": auto_commit,
            "local_head": local_head,
            "remote_head": remote_head,
        }
    if relation == "remote_newer":
        _run_local_git(
            local_root,
            git_command,
            ["merge", "--ff-only", remote_head],
        )
        return {
            "success": True,
            "status": "remote_newer",
            "auto_commit": auto_commit,
            "local_head": remote_head,
            "remote_head": remote_head,
        }
    if relation == "local_newer":
        _run_local_git(
            local_root,
            git_command,
            [
                "push",
                repository,
                "{}:{}".format(local_head, remote_ref),
            ],
        )
        return {
            "success": True,
            "status": "local_newer",
            "auto_commit": auto_commit,
            "local_head": local_head,
            "remote_head": local_head,
        }
    return {
        "success": False,
        "status": "diverged",
        "error": "本地和 E 盘 Git 提交已分叉",
        "auto_commit": auto_commit,
        "local_head": local_head,
        "remote_head": remote_head,
    }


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


def _status_entries(
        command, repository, worktree, include_untracked=False):
    untracked_mode = (
        "--untracked-files=all"
        if include_untracked
        else "--untracked-files=no"
    )
    completed = _run_git(
        command,
        repository,
        worktree,
        [
            "status",
            "--porcelain=v1",
            "-z",
            untracked_mode,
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
                         message_prefix="sync",
                         include_untracked=False):
    repository_info = ensure_repository(
        local_root, repository, git_command)
    command = repository_info["git"]
    local_root = repository_info["local_root"]
    repository = repository_info["repository"]
    entries = _status_entries(
        command,
        repository,
        local_root,
        include_untracked=include_untracked,
    )
    if not entries:
        return {
            "committed": False,
            "ignored_deletions": [],
            "untracked_scanned": include_untracked,
        }
    stage_args = (
        ["add", "-f", "-A", "--", "."]
        if include_untracked
        else ["add", "-f", "-u", "--", "."]
    )
    _run_git(
        command, repository, local_root,
        stage_args)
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
        "untracked_scanned": include_untracked,
    }


def restore_latest_commit(
        local_root, repository, git_command=None,
        include_untracked=False):
    committed = commit_local_changes(
        local_root,
        repository,
        git_command,
        message_prefix="auto-save before start",
        include_untracked=include_untracked,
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


def _sync_items(
        items, portable_root, category, action, git_command=None,
        include_untracked=False):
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
                    local_root,
                    repository,
                    git_command,
                    include_untracked=include_untracked,
                )
            else:
                result = commit_local_changes(
                    local_root,
                    repository,
                    git_command,
                    message_prefix="stop {}".format(category),
                    include_untracked=include_untracked,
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


def sync_for_start(
        items, portable_root, category, git_command=None,
        include_untracked=False):
    return _sync_items(
        items,
        portable_root,
        category,
        "start",
        git_command,
        include_untracked=include_untracked,
    )


def sync_for_stop(
        items, portable_root, category, git_command=None,
        include_untracked=False):
    return _sync_items(
        items,
        portable_root,
        category,
        "stop",
        git_command,
        include_untracked=include_untracked,
    )
