"""Unified path mapping configuration and validation."""
import hashlib
import os
from dataclasses import dataclass


STRATEGY_JUNCTION = "junction"
STRATEGY_GIT_SYNC = "git_sync"
MOUNT_MODE_SWITCH = "switch"
SOURCE_MODE_PATH = "path"
SOURCE_MODE_VSCODE = "vscode_workspaces"
BASELINE_SUFFIX = ".portable-baseline"


def expand_path(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if text == "~":
        text = os.path.expanduser("~")
    elif text.startswith(("~/", "~\\")):
        text = os.path.join(os.path.expanduser("~"), text[2:])
    text = os.path.expandvars(text)
    return os.path.normpath(text)


def normalize_path_key(value):
    return os.path.normcase(expand_path(value))


def path_is_within(child, parent):
    child_key = normalize_path_key(child)
    parent_key = normalize_path_key(parent)
    if child_key == parent_key:
        return True
    try:
        return os.path.commonpath([child_key, parent_key]) == parent_key
    except ValueError:
        return False


def baseline_path(source):
    normalized = os.path.normpath(expand_path(source))
    return normalized.rstrip("\\/") + BASELINE_SUFFIX


def dependency_id(source):
    identity = os.path.normcase(expand_path(source))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return "dependency-" + digest[:12]


@dataclass(frozen=True)
class MappingSpec:
    id: str
    name: str
    source_template: str
    target_template: str
    strategy: str
    mount_mode: str
    enabled: bool
    source_mode: str

    @classmethod
    def from_dict(cls, item):
        strategy = str(item.get("strategy") or STRATEGY_JUNCTION)
        mount_mode = str(item.get("mount_mode") or MOUNT_MODE_SWITCH)
        source_mode = str(item.get("source_mode") or SOURCE_MODE_PATH)
        return cls(
            id=str(item.get("id") or "").strip(),
            name=str(item.get("name") or "").strip(),
            source_template=str(item.get("source") or "").strip(),
            target_template=str(item.get("target") or "").strip(),
            strategy=strategy,
            mount_mode=mount_mode,
            enabled=bool(item.get("enabled", True)),
            source_mode=source_mode,
        )

    @property
    def source(self):
        return expand_path(self.source_template)

    @property
    def target(self):
        return expand_path(self.target_template)

    def as_dict(self):
        result = {
            "id": self.id,
            "name": self.name,
            "target": self.target_template,
            "strategy": self.strategy,
            "enabled": self.enabled,
        }
        if self.source_mode != SOURCE_MODE_PATH:
            result["source_mode"] = self.source_mode
        else:
            result["source"] = self.source_template
        if self.strategy == STRATEGY_JUNCTION:
            result["mount_mode"] = MOUNT_MODE_SWITCH
        return result


def _portable_path(portable_root, *parts):
    return os.path.join(expand_path(portable_root), *parts)


def migrate_legacy_mappings(config):
    existing = config.get("dev_mappings")
    if isinstance(existing, list) and existing:
        return [MappingSpec.from_dict(item).as_dict() for item in existing]

    portable_root = (
        config.get("dev_portable_root") or r"E:\PortableDev")
    mappings = [
        {
            "id": "codex-home",
            "name": "Codex 配置",
            "source": r"%USERPROFILE%\.codex",
            "target": (
                config.get("dev_codex_home_target")
                or _portable_path(portable_root, "CodexHome")),
            "strategy": STRATEGY_JUNCTION,
            "mount_mode": MOUNT_MODE_SWITCH,
            "enabled": True,
        },
        {
            "id": "work",
            "name": "Work 文档",
            "source": r"D:\Work",
            "target": (
                config.get("dev_work_target")
                or _portable_path(portable_root, "Work")),
            "strategy": STRATEGY_JUNCTION,
            "mount_mode": MOUNT_MODE_SWITCH,
            "enabled": True,
        },
        {
            "id": "test-data",
            "name": "测试数据",
            "source": r"D:\data",
            "target": _portable_path(portable_root, "data"),
            "strategy": STRATEGY_JUNCTION,
            "mount_mode": MOUNT_MODE_SWITCH,
            "enabled": True,
        },
        {
            "id": "vscode-project-config",
            "name": "项目配置",
            "source_mode": SOURCE_MODE_VSCODE,
            "target": _portable_path(
                portable_root, "GitRepos", "VSCode"),
            "strategy": STRATEGY_GIT_SYNC,
            "enabled": True,
        },
    ]
    raw_dependencies = config.get("dev_dependency_roots", None)
    if isinstance(raw_dependencies, str):
        dependency_items = [raw_dependencies]
    elif isinstance(raw_dependencies, (list, tuple)):
        dependency_items = list(raw_dependencies)
    else:
        dependency_items = []
    standard_dependency = r"D:\Code\__depends"
    if (not dependency_items
            and isinstance(raw_dependencies, (list, tuple))
            and os.path.isdir(standard_dependency)):
        dependency_items = [standard_dependency]
    for item in dependency_items:
        source = str(item.get("path") if isinstance(item, dict) else item)
        if not source:
            continue
        mappings.append({
            "id": dependency_id(source),
            "name": "依赖 - " + os.path.basename(os.path.normpath(source)),
            "source": source,
            "target": _portable_path(
                portable_root, "GitRepos", "Dependencies"),
            "strategy": STRATEGY_GIT_SYNC,
            "enabled": True,
        })
    return mappings


def validate_mappings(items):
    errors = []
    normalized = []
    seen_ids = set()
    for item in items or []:
        try:
            mapping = MappingSpec.from_dict(item)
        except (TypeError, ValueError) as exc:
            errors.append({
                "code": "invalid_mapping",
                "message": str(exc),
            })
            continue
        if not mapping.id or not mapping.name:
            errors.append({
                "code": "missing_identity",
                "id": mapping.id,
                "message": "映射必须包含 id 和名称",
            })
        if mapping.id in seen_ids:
            errors.append({
                "code": "duplicate_id",
                "id": mapping.id,
                "message": "映射 id 重复",
            })
        seen_ids.add(mapping.id)
        if mapping.strategy not in (
                STRATEGY_JUNCTION, STRATEGY_GIT_SYNC):
            errors.append({
                "code": "invalid_strategy",
                "id": mapping.id,
                "message": "未知映射策略",
            })
        if mapping.source_mode == SOURCE_MODE_VSCODE:
            if mapping.strategy != STRATEGY_GIT_SYNC:
                errors.append({
                    "code": "invalid_vscode_strategy",
                    "id": mapping.id,
                    "message": "项目配置必须使用 Git 同步",
                })
        elif not mapping.source:
            errors.append({
                "code": "missing_source",
                "id": mapping.id,
                "message": "本地目录不能为空",
            })
        if not mapping.target:
            errors.append({
                "code": "missing_target",
                "id": mapping.id,
                "message": "E 盘目录不能为空",
            })
        normalized.append(mapping)

    sources = {}
    targets = {}
    for mapping in normalized:
        if mapping.source_mode != SOURCE_MODE_PATH:
            continue
        source_key = normalize_path_key(mapping.source)
        target_key = normalize_path_key(mapping.target)
        if source_key in sources:
            errors.append({
                "code": "duplicate_source",
                "id": mapping.id,
                "message": "本地目录被重复映射",
            })
        sources[source_key] = mapping
        if mapping.strategy == STRATEGY_JUNCTION:
            if target_key in targets:
                errors.append({
                    "code": "duplicate_target",
                    "id": mapping.id,
                    "message": "Junction 目标目录不能共享",
                })
            targets[target_key] = mapping
            if (path_is_within(mapping.source, mapping.target)
                    or path_is_within(mapping.target, mapping.source)):
                errors.append({
                    "code": "source_target_overlap",
                    "id": mapping.id,
                    "message": "源目录和目标目录不能互相包含",
                })

    junction_mappings = [
        mapping for mapping in normalized
        if mapping.strategy == STRATEGY_JUNCTION
    ]
    for index, left in enumerate(junction_mappings):
        for right in junction_mappings[index + 1:]:
            if (path_is_within(left.source, right.source)
                    or path_is_within(right.source, left.source)):
                errors.append({
                    "code": "overlapping_source",
                    "id": right.id,
                    "message": "Junction 本地目录不能互相包含",
                })
    return errors
