"""Development path validation and junction-aware state inspection."""
import ctypes
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from enum import Enum

import dev_mappings


class PathState(str, Enum):
    TARGET_VALID = "target_valid"
    TARGET_MISSING = "target_missing"
    WRONG_VOLUME = "wrong_volume"
    NOT_WRITABLE = "not_writable"
    LINK_VALID = "link_valid"
    LINK_WRONG_TARGET = "link_wrong_target"
    LINK_BROKEN = "link_broken"
    LINK_MISSING = "link_missing"
    SOURCE_IS_REAL_DIR = "source_is_real_dir"
    TARGET_NOT_EMPTY = "target_not_empty"
    CODEX_IN_USE = "codex_in_use"
    MONITOR_NOT_FOUND = "monitor_not_found"


@dataclass(frozen=True)
class VolumeInfo:
    label: str
    serial: str
    filesystem: str
    free_bytes: int


@dataclass(frozen=True)
class PathSpec:
    field: str
    source: str
    target: str
    portable_root: str
    expected_label: str = ""
    expected_serial: str = ""


@dataclass(frozen=True)
class PathResult:
    field: str
    source: str
    target: str
    status: PathState
    message: str
    path_required: bool
    actual_link_target: str = ""

    def as_dict(self):
        return {
            "field": self.field,
            "source": self.source,
            "target": self.target,
            "status": self.status.value,
            "message": self.message,
            "path_required": self.path_required,
            "actual_link_target": self.actual_link_target,
        }


@dataclass(frozen=True)
class MappingState:
    status: str
    message: str
    source_exists: bool
    source_is_link: bool
    baseline_exists: bool
    target_exists: bool
    actual_link_target: str = ""

    def as_dict(self):
        return {
            "status": self.status,
            "message": self.message,
            "source_exists": self.source_exists,
            "source_is_link": self.source_is_link,
            "baseline_exists": self.baseline_exists,
            "target_exists": self.target_exists,
            "actual_link_target": self.actual_link_target,
        }


class PathProbe:
    """Filesystem boundary used by tests and the Windows implementation."""

    def volume_info(self, path):
        raise NotImplementedError

    def exists(self, path):
        raise NotImplementedError

    def is_dir(self, path):
        raise NotImplementedError

    def is_link(self, path):
        raise NotImplementedError

    def link_target(self, path):
        raise NotImplementedError

    def is_writable(self, path):
        raise NotImplementedError


def _is_link(path):
    is_junction = getattr(os.path, "isjunction", lambda _path: False)
    return os.path.islink(path) or is_junction(path)


class WindowsPathProbe(PathProbe):

    def volume_info(self, path):
        drive, _ = os.path.splitdrive(os.path.abspath(path))
        if not drive:
            return None
        root = drive + os.path.sep
        if not os.path.isdir(root):
            return None
        label_buffer = ctypes.create_unicode_buffer(261)
        filesystem_buffer = ctypes.create_unicode_buffer(261)
        serial = ctypes.c_uint()
        max_component = ctypes.c_uint()
        flags = ctypes.c_uint()
        success = ctypes.windll.kernel32.GetVolumeInformationW(
            root,
            label_buffer,
            len(label_buffer),
            ctypes.byref(serial),
            ctypes.byref(max_component),
            ctypes.byref(flags),
            filesystem_buffer,
            len(filesystem_buffer),
        )
        if not success:
            return None
        free_bytes = ctypes.c_ulonglong()
        total_bytes = ctypes.c_ulonglong()
        total_free_bytes = ctypes.c_ulonglong()
        if not ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                root,
                ctypes.byref(free_bytes),
                ctypes.byref(total_bytes),
                ctypes.byref(total_free_bytes)):
            free_value = 0
        else:
            free_value = int(free_bytes.value)
        return VolumeInfo(
            label=label_buffer.value,
            serial="{:08X}".format(serial.value),
            filesystem=filesystem_buffer.value,
            free_bytes=free_value,
        )

    def exists(self, path):
        return os.path.lexists(path)

    def is_dir(self, path):
        return os.path.isdir(path)

    def is_link(self, path):
        return _is_link(path)

    def link_target(self, path):
        try:
            return os.readlink(path)
        except OSError:
            return ""

    def is_writable(self, path):
        if not os.path.isdir(path):
            return False
        handle = None
        name = ""
        try:
            handle, name = tempfile.mkstemp(
                prefix=".codexmon-write-", dir=path)
            return True
        except OSError:
            return False
        finally:
            if handle is not None:
                os.close(handle)
            if name:
                try:
                    os.remove(name)
                except OSError:
                    pass


def _normalize_link_target(path):
    text = str(path or "")
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith(("\\\\?\\", "\\??\\")):
        return text[4:]
    return text


def _same_path(left, right):
    left = _normalize_link_target(left)
    right = _normalize_link_target(right)
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(
        os.path.normpath(right))


def classify_path(spec, probe=None):
    probe = probe or WindowsPathProbe()
    volume = probe.volume_info(spec.target)
    if volume is None:
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.TARGET_MISSING,
            "目标盘不存在或无法访问，请选择正确的开发盘目录。",
            True,
        )
    if spec.expected_label and volume.label != spec.expected_label:
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.WRONG_VOLUME,
            "目标卷标签不匹配，请选择开发盘目录。",
            True,
        )
    if (spec.expected_serial and volume.serial.upper()
            != spec.expected_serial.upper()):
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.WRONG_VOLUME,
            "目标卷序列号不匹配，请选择正确的开发盘目录。",
            True,
        )
    marker = os.path.join(spec.portable_root, ".portable-dev-root")
    marker_exists = probe.exists(marker)
    if not probe.is_dir(spec.target):
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.TARGET_MISSING,
            ("目标目录尚未创建，可以执行首次迁移。"
             if marker_exists else
             "目标目录不存在，请选择或创建正确的目录。"),
            not marker_exists,
        )
    if not marker_exists:
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.WRONG_VOLUME,
            "目标目录缺少便携开发盘标记。",
            True,
        )
    if not probe.is_writable(spec.target):
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.NOT_WRITABLE,
            "目标目录不可写，请选择其他目录。",
            True,
        )
    if not probe.exists(spec.source):
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.LINK_MISSING,
            "原路径不存在，可以创建目录联接。",
            False,
        )
    if probe.is_link(spec.source):
        actual_target = probe.link_target(spec.source)
        if _same_path(actual_target, spec.target):
            return PathResult(
                spec.field, spec.source, spec.target,
                PathState.LINK_VALID,
                "目录联接有效。",
                False,
                actual_target,
            )
        return PathResult(
            spec.field, spec.source, spec.target,
            PathState.LINK_WRONG_TARGET,
            "原路径已连接到其他目录，需要确认后修复。",
            False,
            actual_target,
        )
    return PathResult(
        spec.field, spec.source, spec.target,
        PathState.SOURCE_IS_REAL_DIR,
        "原路径是普通目录，需要执行首次迁移。",
        False,
    )


def validate_paths(specs, probe=None):
    probe = probe or WindowsPathProbe()
    checks = [classify_path(spec, probe) for spec in specs]
    required = [
        check.as_dict() for check in checks if check.path_required
    ]
    actionable = [
        check.as_dict() for check in checks
        if check.status in (
            PathState.SOURCE_IS_REAL_DIR,
            PathState.LINK_WRONG_TARGET,
            PathState.LINK_MISSING,
        )
    ]
    return {
        "ok": not required and not actionable,
        "path_required": required,
        "checks": [check.as_dict() for check in checks],
        "actions_required": actionable,
    }


def tree_summary(path):
    file_count = 0
    total_bytes = 0
    for directory, _directories, files in os.walk(path):
        for name in files:
            file_path = os.path.join(directory, name)
            try:
                total_bytes += os.path.getsize(file_path)
                file_count += 1
            except OSError:
                continue
    return file_count, total_bytes


def ensure_portable_marker(root, label, serial):
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, ".portable-dev-root")
    payload = {
        "version": 1,
        "label": str(label or ""),
        "serial": str(serial or ""),
    }
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)
    return path


def create_junction(source, target):
    completed = subprocess.run(
        [
            os.environ.get("COMSPEC", "cmd.exe"),
            "/d",
            "/c",
            "mklink",
            "/J",
            source,
            target,
        ],
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace",
        creationflags=0x08000000,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise OSError(detail or "mklink failed")


def validate_junction(source, target):
    if not _is_link(source):
        return False
    try:
        actual = os.readlink(source)
    except OSError:
        return False
    return _same_path(actual, target)


def _set_hidden(path):
    if os.name != "nt":
        return
    try:
        attributes = ctypes.windll.kernel32.GetFileAttributesW(path)
        if attributes != -1:
            ctypes.windll.kernel32.SetFileAttributesW(
                path, attributes | 0x2)
    except (AttributeError, OSError):
        pass


def classify_mapping(mapping, probe=None):
    probe = probe or WindowsPathProbe()
    source = mapping.source
    target = mapping.target
    baseline = dev_mappings.baseline_path(source)
    source_exists = probe.exists(source)
    source_is_link = source_exists and probe.is_link(source)
    baseline_exists = probe.exists(baseline)
    target_exists = probe.is_dir(target)
    actual_target = (
        probe.link_target(source) if source_is_link else "")
    if source_is_link:
        if _same_path(actual_target, target):
            return MappingState(
                "mounted" if baseline_exists else "mounted_no_baseline",
                "目录已挂载。" if baseline_exists else "目录已挂载，无本地基线。",
                source_exists,
                True,
                baseline_exists,
                target_exists,
                actual_target,
            )
        return MappingState(
            "wrong_target",
            "本地目录已链接到其他目标，需要确认后修复。",
            source_exists,
            True,
            baseline_exists,
            target_exists,
            actual_target,
        )
    if source_exists and baseline_exists:
        return MappingState(
            "conflict",
            "原目录和隐藏基线同时存在，停止自动操作。",
            True,
            False,
            True,
            target_exists,
        )
    if source_exists:
        return MappingState(
            "unmounted",
            "本地原目录存在，可以开工挂载。",
            True,
            False,
            baseline_exists,
            target_exists,
        )
    if baseline_exists:
        return MappingState(
            "recoverable",
            "原目录缺失但隐藏基线存在，可以恢复或重新挂载。",
            False,
            False,
            True,
            target_exists,
        )
    return MappingState(
        "missing_source",
        "本地原目录不存在，可以创建无基线映射。",
        False,
        False,
        False,
        target_exists,
    )


def _empty_directory(path):
    return os.path.isdir(path) and not os.listdir(path)


def _ensure_target_from_source(source, target):
    if os.path.isdir(target) and os.listdir(target):
        return False
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.isdir(target):
        shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
    else:
        shutil.copytree(source, target, symlinks=True)
    return True


def mount_mapping(mapping, create_link=None, validate_link=None,
                  release_processes=None):
    if mapping.strategy != dev_mappings.STRATEGY_JUNCTION:
        return {
            "ok": False,
            "status": "wrong_strategy",
            "error": "该映射不是 Junction 策略",
        }
    create_link = create_link or create_junction
    validate_link = validate_link or validate_junction
    source = mapping.source
    target = mapping.target
    baseline = dev_mappings.baseline_path(source)
    if _is_link(source):
        if validate_link(source, target):
            return {
                "ok": True,
                "status": (
                    "mounted" if os.path.exists(baseline)
                    else "mounted_no_baseline"),
                "source": source,
                "target": target,
                "baseline": baseline,
            }
        return {
            "ok": False,
            "status": "wrong_target",
            "error": "本地目录已链接到其他目标",
        }
    if os.path.isdir(source) and os.path.exists(baseline):
        return {
            "ok": False,
            "status": "conflict",
            "error": "原目录和隐藏基线同时存在",
        }
    if os.path.exists(baseline):
        os.makedirs(os.path.dirname(source), exist_ok=True)
        try:
            create_link(source, target)
        except OSError as exc:
            return {
                "ok": False,
                "status": "failed",
                "error": "创建目录联接失败：{}".format(exc),
            }
        return {
            "ok": True,
            "status": "mounted",
            "source": source,
            "target": target,
            "baseline": baseline,
        }

    if os.path.isdir(source):
        if release_processes is not None:
            release = release_processes(source)
            if not release.get("released"):
                return {
                    "ok": False,
                    "status": "blocked",
                    "error": "仍有进程占用本地目录",
                    "blocking": release.get("blocking") or [],
                }
        try:
            if not os.path.isdir(target) or _empty_directory(target):
                _ensure_target_from_source(source, target)
            os.rename(source, baseline)
            _set_hidden(baseline)
        except OSError as exc:
            return {
                "ok": False,
                "status": "failed",
                "error": "重命名本地目录失败：{}".format(exc),
            }
    else:
        if not os.path.isdir(target):
            return {
                "ok": False,
                "status": "target_missing",
                "error": "E 盘目标目录不存在",
            }

    try:
        create_link(source, target)
        if not validate_link(source, target):
            raise OSError("目录联接验证失败")
    except OSError as exc:
        if _is_link(source):
            try:
                os.rmdir(source)
            except OSError:
                pass
        if os.path.isdir(baseline) and not os.path.exists(source):
            try:
                os.rename(baseline, source)
            except OSError:
                pass
        return {
            "ok": False,
            "status": "failed",
            "error": str(exc),
        }
    return {
        "ok": True,
        "status": (
            "mounted" if os.path.exists(baseline)
            else "mounted_no_baseline"),
        "source": source,
        "target": target,
        "baseline": baseline,
    }


def unmount_mapping(mapping, is_link=None, link_target=None,
                    remove_link=None, release_processes=None):
    if mapping.strategy != dev_mappings.STRATEGY_JUNCTION:
        return {
            "ok": False,
            "status": "wrong_strategy",
            "error": "该映射不是 Junction 策略",
        }
    is_link = is_link or _is_link
    link_target = link_target or (
        lambda path: os.readlink(path) if is_link(path) else "")
    remove_link = remove_link or os.rmdir
    source = mapping.source
    target = mapping.target
    baseline = dev_mappings.baseline_path(source)
    if not is_link(source):
        if os.path.isdir(source) and os.path.exists(baseline):
            return {
                "ok": False,
                "status": "conflict",
                "error": "原目录和隐藏基线同时存在",
            }
        if os.path.isdir(source):
            return {
                "ok": True,
                "status": "already_unmounted",
                "source": source,
            }
        if os.path.exists(baseline):
            try:
                os.rename(baseline, source)
            except OSError as exc:
                return {
                    "ok": False,
                    "status": "failed",
                    "error": str(exc),
                }
            return {
                "ok": True,
                "status": "restored",
                "source": source,
            }
        return {
            "ok": True,
            "status": "already_unmounted",
            "source": source,
        }
    if not _same_path(link_target(source), target):
        return {
            "ok": False,
            "status": "wrong_target",
            "error": "目录链接指向其他目标",
        }
    if not os.path.exists(baseline):
        return {
            "ok": True,
            "status": "retained_no_baseline",
            "source": source,
            "remove_link": remove_link,
        }
    if release_processes is not None:
        release = release_processes(source)
        if not release.get("released"):
            return {
                "ok": False,
                "status": "blocked",
                "error": "仍有进程占用本地目录",
                "blocking": release.get("blocking") or [],
            }
    try:
        remove_link(source)
        os.rename(baseline, source)
    except OSError as exc:
        try:
            if not os.path.exists(source):
                create_junction(source, target)
        except OSError:
            pass
        return {
            "ok": False,
            "status": "failed",
            "error": "恢复本地目录失败：{}".format(exc),
        }
    return {
        "ok": True,
        "status": "restored",
        "source": source,
        "target": target,
    }


def migrate_directory(source, target, backup,
                      create_link=create_junction,
                      validate_link=validate_junction):
    result = {
        "ok": False,
        "source": source,
        "target": target,
        "backup": backup,
        "steps": [],
    }
    if not os.path.isdir(source) or _is_link(source):
        result["error"] = "source is not a real directory"
        return result
    if os.path.exists(target) and os.listdir(target):
        result["error"] = "target is not empty"
        return result
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(target):
            shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
        else:
            shutil.copytree(source, target, symlinks=True)
        source_summary = tree_summary(source)
        target_summary = tree_summary(target)
        if source_summary != target_summary:
            raise OSError(
                "copy verification failed: {} != {}".format(
                    source_summary, target_summary))
        result["steps"].append("copied")
        os.makedirs(backup, exist_ok=True)
        shutil.copytree(source, backup, dirs_exist_ok=True, symlinks=True)
        result["steps"].append("backed_up")
        shutil.rmtree(source)
        result["steps"].append("source_removed")
        create_link(source, target)
        result["steps"].append("linked")
        if not validate_link(source, target):
            raise OSError("junction verification failed")
        result["steps"].append("verified")
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
        try:
            if os.path.islink(source):
                os.rmdir(source)
            if not os.path.exists(source) and os.path.isdir(backup):
                shutil.copytree(backup, source)
                result["steps"].append("rolled_back")
        except OSError as rollback_error:
            result["rollback_error"] = str(rollback_error)
    return result


def adopt_existing_target(
    source,
    target,
    backup,
    create_link=create_junction,
    validate_link=validate_junction,
):
    result = {
        "ok": False,
        "source": source,
        "target": target,
        "backup": backup,
        "steps": [],
    }
    if not os.path.isdir(source) or _is_link(source):
        result["error"] = "source is not a real directory"
        return result
    if not os.path.isdir(target) or not os.listdir(target):
        result["error"] = "target is not an existing non-empty directory"
        return result

    backup_ready = False
    try:
        os.makedirs(backup, exist_ok=True)
        if os.listdir(backup):
            raise OSError("backup directory is not empty")
        shutil.copytree(source, backup, dirs_exist_ok=True, symlinks=True)
        if tree_summary(source) != tree_summary(backup):
            raise OSError("backup verification failed")
        backup_ready = True
        result["steps"].append("backed_up")

        shutil.rmtree(source)
        result["steps"].append("source_removed")
        create_link(source, target)
        result["steps"].append("linked")
        if not validate_link(source, target):
            raise OSError("junction verification failed")
        result["steps"].append("verified")
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
        try:
            if _is_link(source):
                os.rmdir(source)
            elif backup_ready and os.path.exists(source):
                shutil.rmtree(source)
            if (backup_ready and not os.path.exists(source)
                    and os.path.isdir(backup)):
                shutil.copytree(backup, source)
                result["steps"].append("rolled_back")
        except OSError as rollback_error:
            result["rollback_error"] = str(rollback_error)
    return result


def restore_migrated_path(source, backup,
                          is_link=_is_link,
                          remove_link=None):
    if not os.path.isdir(backup):
        return False
    try:
        if is_link(source):
            if remove_link is None:
                os.rmdir(source)
            else:
                remove_link(source)
        elif os.path.exists(source):
            return False
        shutil.copytree(backup, source, symlinks=True)
        return True
    except OSError:
        return False
