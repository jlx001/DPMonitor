"""Persist and link project-level VS Code configuration."""
import filecmp
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime

from dev_environment import create_junction


PROFILE_VERSION = 1
MOUNT_STATE_VERSION = 1
FILE_ATTRIBUTE_HIDDEN = 0x2
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def normalize_local_path(path):
    text = str(path or "").strip()
    if not text:
        raise ValueError("路径不能为空")
    expanded = os.path.expandvars(os.path.expanduser(text))
    return os.path.normpath(os.path.abspath(expanded))


def folder_identity(folder_path):
    normalized = normalize_local_path(folder_path)
    stable = os.path.normcase(normalized)
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def folder_config_target(config_root, folder_path):
    return os.path.join(
        normalize_local_path(config_root),
        "folders",
        folder_identity(folder_path),
        ".vscode",
    )


def load_profile_index(path):
    if not os.path.isfile(path):
        return {
            "version": PROFILE_VERSION,
            "profiles": [],
        }
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("工作区配置索引格式无效")
    profiles = data.get("profiles")
    if not isinstance(profiles, list):
        raise ValueError("工作区配置索引缺少 profiles")
    return {
        "version": PROFILE_VERSION,
        "profiles": profiles,
    }


def save_profile_index(path, index):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".profiles-",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(
                descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(index, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def local_state_root(environ=None):
    environment = environ or os.environ
    user_profile = (
        environment.get("USERPROFILE")
        or os.path.expanduser("~")
    )
    return os.path.join(
        user_profile,
        "AppData",
        "Local",
        "YIERBUBU",
        "VSCodeLayers",
    )


def load_mount_state(path):
    if not os.path.isfile(path):
        return {
            "version": MOUNT_STATE_VERSION,
            "mounts": [],
        }
    with open(path, encoding="utf-8") as handle:
        state = json.load(handle)
    if not isinstance(state, dict):
        raise ValueError("挂载状态格式无效")
    mounts = state.get("mounts")
    if not isinstance(mounts, list):
        raise ValueError("挂载状态缺少 mounts")
    return {
        "version": MOUNT_STATE_VERSION,
        "mounts": mounts,
    }


def save_mount_state(path, state):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".state-",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(
                descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def set_hidden_path(path):
    if os.name != "nt":
        return
    import ctypes

    attributes = ctypes.windll.kernel32.GetFileAttributesW(path)
    if attributes == INVALID_FILE_ATTRIBUTES:
        raise OSError("无法读取路径属性：{}".format(path))
    if not ctypes.windll.kernel32.SetFileAttributesW(
            path, attributes | FILE_ATTRIBUTE_HIDDEN):
        raise OSError("无法隐藏基线目录：{}".format(path))


def is_hidden_path(path):
    if os.name != "nt":
        return False
    import ctypes

    attributes = ctypes.windll.kernel32.GetFileAttributesW(path)
    return (
        attributes != INVALID_FILE_ATTRIBUTES
        and bool(attributes & FILE_ATTRIBUTE_HIDDEN)
    )


def baseline_path_for(source, state_root=None):
    state_root = state_root or local_state_root()
    return os.path.join(
        state_root,
        "baselines",
        folder_identity(source),
        ".vscode",
    )


def mount_state_path(state_root=None):
    root = state_root or local_state_root()
    return os.path.join(root, "state.json")


def _find_mount_record(state, source):
    source_key = os.path.normcase(normalize_local_path(source))
    for record in state.get("mounts") or []:
        record_source = record.get("source")
        if not record_source:
            continue
        if os.path.normcase(normalize_local_path(
                record_source)) == source_key:
            return record
    return None


def _merge_workspace_paths(record, workspace_paths):
    merged = list(record.get("workspace_paths") or [])
    known = {
        os.path.normcase(normalize_local_path(path))
        for path in merged
    }
    for path in workspace_paths or []:
        normalized = normalize_local_path(path)
        key = os.path.normcase(normalized)
        if key in known:
            continue
        merged.append(normalized)
        known.add(key)
    record["workspace_paths"] = merged


def install_recovery_files(state_root=None):
    root = state_root or local_state_root()
    os.makedirs(root, exist_ok=True)
    script_path = os.path.join(root, "Restore-LocalVSCode.ps1")
    command_path = os.path.join(root, "Restore-LocalVSCode.cmd")
    script = r"""$ErrorActionPreference = 'Stop'
$statePath = Join-Path $PSScriptRoot 'state.json'
if (-not (Test-Path -LiteralPath $statePath)) {
    Write-Host '没有需要恢复的 VSCode 配置。'
    exit 0
}
$mainCode = @(Get-CimInstance Win32_Process -Filter "Name='Code.exe'" `
    -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -notmatch '--type='
    })
if ($mainCode.Count -gt 0) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show(
        '请先保存并退出 VS Code，再运行本地恢复。',
        'YIERBUBU 配置恢复',
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Warning
    ) | Out-Null
    exit 2
}
$state = Get-Content -LiteralPath $statePath -Raw |
    ConvertFrom-Json
foreach ($mount in @($state.mounts)) {
    $source = [string]$mount.source
    $baseline = [string]$mount.baseline
    $restorePath = ''
    if ($baseline -and (Test-Path -LiteralPath $baseline)) {
        $restorePath = $source + '.restore-' + [guid]::NewGuid()
        Copy-Item -LiteralPath $baseline -Destination $restorePath `
            -Recurse -ErrorAction Stop
    }
    $sourceItem = Get-Item -LiteralPath $source -Force `
        -ErrorAction SilentlyContinue
    if ($sourceItem) {
        $isLink = (
            $sourceItem.Attributes -band
            [IO.FileAttributes]::ReparsePoint
        ) -ne 0
        if (-not $isLink) {
            throw "恢复失败，目标不是目录联接：$source"
        }
        [IO.Directory]::Delete($source, $false)
    }
    if ($restorePath) {
        Move-Item -LiteralPath $restorePath -Destination $source `
            -ErrorAction Stop
    }
}
$state.mounts = @()
$temporary = $statePath + '.tmp'
$state | ConvertTo-Json -Depth 8 |
    Set-Content -LiteralPath $temporary -Encoding UTF8
Move-Item -LiteralPath $temporary -Destination $statePath -Force
Write-Host '本地 VSCode 配置已恢复。'
"""
    command = (
        "@echo off\r\n"
        "powershell.exe -NoProfile -ExecutionPolicy Bypass "
        "-File \"%~dp0Restore-LocalVSCode.ps1\"\r\n"
        "if errorlevel 1 pause\r\n"
    )
    with open(
            script_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(script)
    with open(
            command_path, "w", encoding="utf-8", newline="") as handle:
        handle.write(command)
    return {
        "script": script_path,
        "command": command_path,
    }


def mount_project_config(source, target, workspace_paths=None,
                         state_root=None):
    normalized_source = normalize_local_path(source)
    normalized_target = normalize_local_path(target)
    root = state_root or local_state_root()
    os.makedirs(root, exist_ok=True)
    install_recovery_files(root)
    state_path = mount_state_path(root)
    state = load_mount_state(state_path)
    record = _find_mount_record(state, normalized_source)

    if _is_project_config_link(normalized_source):
        if validate_project_config_link(
                normalized_source, normalized_target):
            if record is None:
                raise OSError(
                    "检测到旧式永久映射，缺少本地基线：{}".format(
                        normalized_source))
            record["status"] = "mounted"
            _merge_workspace_paths(record, workspace_paths)
            save_mount_state(state_path, state)
            return {
                "status": "already_mounted",
                "source": normalized_source,
                "target": normalized_target,
                "baseline": record.get("baseline") or "",
            }
        raise OSError(
            "项目配置联接目标错误：{}".format(normalized_source))

    if os.path.exists(normalized_source) and not os.path.isdir(
            normalized_source):
        raise OSError(
            "项目配置不是目录：{}".format(normalized_source))

    baseline = baseline_path_for(normalized_source, root)
    if record is not None:
        record_baseline = record.get("baseline") or ""
        if record_baseline:
            baseline = record_baseline
        if os.path.isdir(normalized_source) and os.path.isdir(baseline):
            raise OSError(
                "项目配置状态冲突：{} <> {}".format(
                    normalized_source, baseline))
        if os.path.isdir(normalized_source) and not os.path.isdir(baseline):
            state["mounts"].remove(record)
            record = None

    baseline_created = False
    record_created = False
    local_backup = ""
    try:
        if os.path.isdir(normalized_source):
            if os.path.exists(baseline):
                raise OSError(
                    "本地配置基线已存在：{}".format(baseline))
            _copy_directory_verified(normalized_source, baseline)
            set_hidden_path(baseline)
            baseline_created = True
            local_backup = "{}.mounting-backup-{}".format(
                normalized_source, uuid.uuid4().hex)
            os.replace(normalized_source, local_backup)
            set_hidden_path(local_backup)
            record = {
                "id": "sha256:" + folder_identity(normalized_source),
                "project_root": os.path.dirname(normalized_source),
                "source": normalized_source,
                "target": normalized_target,
                "baseline": baseline,
                "workspace_paths": [],
                "status": "mounting",
                "mounted_at": datetime.now().astimezone().isoformat(
                    timespec="seconds"),
            }
            _merge_workspace_paths(record, workspace_paths)
            state.setdefault("mounts", []).append(record)
            record_created = True
            save_mount_state(state_path, state)
        elif not os.path.isdir(normalized_target):
            if record is not None:
                record["status"] = "disconnected"
                save_mount_state(state_path, state)
            raise OSError(
                "本地配置和 E 盘映射均不可用：{}".format(
                    normalized_source))

        if os.path.exists(normalized_target):
            if not os.path.isdir(normalized_target):
                raise OSError(
                    "E 盘映射不是目录：{}".format(normalized_target))
        else:
            if not baseline_created:
                raise OSError(
                    "缺少可用于初始化映射的本地配置：{}".format(
                        normalized_source))
            os.makedirs(os.path.dirname(normalized_target),
                        exist_ok=True)
            shutil.copytree(baseline, normalized_target, symlinks=True)
            if not _directories_equal(baseline, normalized_target):
                raise OSError(
                    "E 盘映射初始化校验失败：{}".format(
                        normalized_target))

        create_junction(normalized_source, normalized_target)
        if not validate_project_config_link(
                normalized_source, normalized_target):
            raise OSError(
                "项目配置联接验证失败：{}".format(normalized_source))
        if record is None:
            record = {
                "id": "sha256:" + folder_identity(normalized_source),
                "project_root": os.path.dirname(normalized_source),
                "source": normalized_source,
                "target": normalized_target,
                "baseline": "",
                "workspace_paths": [],
                "status": "mounting",
                "mounted_at": datetime.now().astimezone().isoformat(
                    timespec="seconds"),
            }
            _merge_workspace_paths(record, workspace_paths)
            state.setdefault("mounts", []).append(record)
            record_created = True
        else:
            _merge_workspace_paths(record, workspace_paths)
        record["status"] = "mounted"
        save_mount_state(state_path, state)
        if local_backup and os.path.isdir(local_backup):
            shutil.rmtree(local_backup)
        return {
            "status": "mounted",
            "source": normalized_source,
            "target": normalized_target,
            "baseline": record.get("baseline") or "",
        }
    except Exception:
        if _is_project_config_link(normalized_source):
            try:
                os.rmdir(normalized_source)
            except OSError:
                pass
        if local_backup and os.path.isdir(local_backup):
            if not os.path.exists(normalized_source):
                os.replace(local_backup, normalized_source)
        if baseline_created and os.path.isdir(baseline):
            if not os.path.exists(normalized_source):
                _copy_directory_verified(baseline, normalized_source)
            shutil.rmtree(baseline)
        if record_created and record in state.get("mounts", []):
            state["mounts"].remove(record)
        save_mount_state(state_path, state)
        raise


def unmount_project_config(source, state_root=None):
    normalized_source = normalize_local_path(source)
    root = state_root or local_state_root()
    state_path = mount_state_path(root)
    state = load_mount_state(state_path)
    record = _find_mount_record(state, normalized_source)
    if record is None:
        if _is_project_config_link(normalized_source):
            raise OSError(
                "检测到旧式永久映射，缺少本地基线：{}".format(
                    normalized_source))
        return {
            "status": "unmounted",
            "source": normalized_source,
        }
    baseline = record.get("baseline") or ""
    if baseline and not os.path.isdir(baseline):
        raise OSError(
            "本地配置基线不存在：{}".format(baseline))
    restore_temporary = ""
    if baseline:
        restore_temporary = "{}.restore-{}".format(
            normalized_source, uuid.uuid4().hex)
        _copy_directory_verified(baseline, restore_temporary)
    record["status"] = "restoring"
    save_mount_state(state_path, state)

    try:
        if _is_project_config_link(normalized_source):
            os.rmdir(normalized_source)
        elif os.path.exists(normalized_source):
            raise OSError(
                "无法恢复，本地路径不是目录联接：{}".format(
                    normalized_source))
        if restore_temporary:
            os.replace(restore_temporary, normalized_source)
    except Exception:
        if restore_temporary and os.path.isdir(restore_temporary):
            shutil.rmtree(restore_temporary)
        raise

    if baseline:
        shutil.rmtree(baseline)
        baseline_parent = os.path.dirname(baseline)
        try:
            os.rmdir(baseline_parent)
        except OSError:
            pass

    state["mounts"].remove(record)
    save_mount_state(state_path, state)
    return {
        "status": "unmounted",
        "source": normalized_source,
        "restored_baseline": bool(baseline),
    }


def unmount_all(state_root=None):
    root = state_root or local_state_root()
    state_path = mount_state_path(root)
    state = load_mount_state(state_path)
    unmounted = []
    errors = []
    for record in list(state.get("mounts") or []):
        try:
            result = unmount_project_config(
                record.get("source") or "", state_root=root)
            unmounted.append(result)
        except (OSError, ValueError) as exc:
            errors.append({
                "source": record.get("source") or "",
                "error": str(exc),
            })
    return {
        "success": not errors,
        "unmounted": unmounted,
        "errors": errors,
    }


def make_workspace_profile(workspace_path, workspace_kind, folders,
                           config_root):
    normalized_workspace = normalize_local_path(workspace_path)
    normalized_kind = str(workspace_kind or "folder")
    if normalized_kind not in ("folder", "file"):
        raise ValueError("未知工作区类型：{}".format(workspace_kind))

    profile_folders = []
    seen_folders = set()
    for folder in folders:
        normalized_folder = normalize_local_path(folder)
        if normalized_folder in seen_folders:
            continue
        seen_folders.add(normalized_folder)
        profile_folders.append({
            "source": normalized_folder,
            "config_source": os.path.join(
                normalized_folder, ".vscode"),
            "config_target": folder_config_target(
                config_root, normalized_folder),
        })

    development_root = os.path.dirname(normalized_workspace)
    return {
        "id": "sha256:" + folder_identity(normalized_workspace),
        "development_root": development_root,
        "workspace_path": normalized_workspace,
        "workspace_kind": normalized_kind,
        "folders": profile_folders,
    }


def ensure_profile(index, profile):
    profile_id = profile.get("id")
    for position, existing in enumerate(index.get("profiles") or []):
        if existing.get("id") == profile_id:
            index["profiles"][position] = profile
            return profile
    index.setdefault("profiles", []).append(profile)
    return profile


def _normalize_link_target(source, target):
    value = str(target or "")
    if value.startswith("\\\\?\\"):
        value = value[4:]
    if not os.path.isabs(value):
        value = os.path.join(os.path.dirname(source), value)
    return normalize_local_path(value)


def _is_project_config_link(path):
    is_junction = getattr(os.path, "isjunction", lambda _path: False)
    return os.path.islink(path) or is_junction(path)


def validate_project_config_link(source, target):
    if not _is_project_config_link(source):
        return False
    try:
        actual = os.readlink(source)
    except OSError:
        return False
    actual_path = _normalize_link_target(source, actual)
    expected_path = normalize_local_path(target)
    return os.path.normcase(actual_path) == os.path.normcase(expected_path)


def classify_project_config(source, target):
    source_exists = os.path.exists(source)
    target_exists = os.path.exists(target)
    source_is_link = _is_project_config_link(source)
    if source_is_link:
        return (
            "link_valid"
            if validate_project_config_link(source, target)
            else "link_wrong_target"
        )
    if not source_exists and target_exists:
        return "target_only"
    if source_exists and not target_exists:
        return "source_only"
    if not source_exists and not target_exists:
        return "missing"
    if not os.path.isdir(source) or not os.path.isdir(target):
        return "both_real"
    return "both_real"


def inspect_project_config(source, target):
    state = classify_project_config(source, target)
    if state != "both_real":
        return state
    if (_directories_equal(source, target) if (
            os.path.isdir(source) and os.path.isdir(target)) else False):
        return "equal"
    return "conflict"


def _directories_equal(first, second):
    comparison = filecmp.dircmp(first, second)
    if comparison.left_only or comparison.right_only:
        return False
    if comparison.diff_files or comparison.funny_files:
        return False
    _match, mismatch, errors = filecmp.cmpfiles(
        first,
        second,
        comparison.common_files,
        shallow=False,
    )
    if mismatch or errors:
        return False
    for child in comparison.common_dirs:
        if _is_project_config_link(os.path.join(first, child)):
            return False
        if _is_project_config_link(os.path.join(second, child)):
            return False
        if not _directories_equal(
                os.path.join(first, child),
                os.path.join(second, child)):
            return False
    return True


def _copy_directory_verified(source, destination):
    if os.path.exists(destination):
        raise OSError(
            "目标目录已存在：{}".format(destination))
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    shutil.copytree(source, destination, symlinks=True)
    if not _directories_equal(source, destination):
        raise OSError(
            "目录复制校验失败：{}".format(destination))


def _configuration_conflict(source, target):
    return OSError(
        "项目配置冲突：{} <> {}".format(source, target))


def capture_project_config(source, target):
    state = classify_project_config(source, target)
    if state == "link_valid":
        return "linked"
    if state == "missing":
        return "missing"
    if state == "source_only":
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copytree(source, target, symlinks=True)
        if not _directories_equal(source, target):
            raise OSError("项目配置复制校验失败：{}".format(target))
        return "copied"
    if state == "target_only":
        return "target_only"
    if state == "both_real" and _directories_equal(source, target):
        return "equal"
    if state in ("both_real", "link_wrong_target"):
        raise _configuration_conflict(source, target)
    raise OSError("无法识别的项目配置状态：{}".format(state))


def ensure_project_config_link(source, target):
    state = classify_project_config(source, target)
    if state == "link_valid":
        return "linked"
    if state == "missing":
        return "missing"
    if state == "source_only":
        captured = capture_project_config(source, target)
        if captured != "copied":
            raise OSError("项目配置复制失败：{}".format(source))
        state = "both_real"
    if state == "target_only":
        os.makedirs(os.path.dirname(source), exist_ok=True)
        create_junction(source, target)
        if not validate_project_config_link(source, target):
            raise OSError("项目配置联接验证失败：{}".format(source))
        return "linked"
    if state == "both_real":
        if not _directories_equal(source, target):
            raise _configuration_conflict(source, target)
        backup = "{}.mapping-backup-{}".format(
            source, uuid.uuid4().hex)
        os.replace(source, backup)
        try:
            create_junction(source, target)
            if not validate_project_config_link(source, target):
                raise OSError(
                    "项目配置联接验证失败：{}".format(source))
        except Exception:
            if _is_project_config_link(source):
                try:
                    os.rmdir(source)
                except OSError:
                    pass
            if not os.path.exists(source):
                os.replace(backup, source)
            raise
        shutil.rmtree(backup)
        return "linked"
    if state == "link_wrong_target":
        raise _configuration_conflict(source, target)
    raise OSError("无法建立项目配置联接：{}".format(state))
