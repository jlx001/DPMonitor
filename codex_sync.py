"""Two-way sync of Codex config and history through a cloud-synced folder.

The folder is only a transport: each machine runs the same merge logic
against it, so OneDrive / 坚果云 / a LAN share all work without a server,
an account, or a listening port.

Synced: config.toml, AGENTS.md, prompts/, skills/, sessions/,
archived_sessions/, history.jsonl (plus the union-merged session index).
Never synced: auth.json, *.sqlite, logs, caches — credentials stay local
and the big databases are per-machine state.
"""
import hashlib
import json
import os
import socket
import time

import codex_db_sync

SYNC_SUBDIR = "codex-sync"
MANIFEST_NAME = "manifest.json"
CONFLICT_DIR = "conflicts"
STATE_FILE = "codex_sync_state.json"
MAX_FILE_BYTES = 128 * 1024 * 1024

SINGLE_FILES = ("config.toml", "AGENTS.md", "history.jsonl")
SYNC_DIRS = ("sessions", "archived_sessions", "prompts", "skills")
UNION_FILES = ("session_index.jsonl",)
EXCLUDED_SUFFIXES = (".lock", ".tmp", ".part", ".swp", ".crdownload",
                     ".sqlite", ".sqlite-wal", ".sqlite-shm")
SKIP_DIRS = (".git", "__pycache__", "node_modules", ".tmp", "cache",
             "tmp")


def codex_home() -> str:
    """Codex home, honouring CODEX_HOME the same way Codex itself does."""
    return os.environ.get("CODEX_HOME") or os.path.join(
        os.path.expanduser("~"), ".codex")


def default_state_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "DeepSeekMonitor", STATE_FILE)


def _sha256(path: str):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _digest(path: str):
    """Content digest plus the mtime that decides conflict winners."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    if not os.path.isfile(path) or stat.st_size > MAX_FILE_BYTES:
        return None
    sha = _sha256(path)
    if sha is None:
        return None
    return {"sha256": sha, "size": stat.st_size, "mtime": stat.st_mtime}


def _keep(rel: str) -> bool:
    parts = rel.split("/")
    if any(part in SKIP_DIRS for part in parts):
        return False
    base = parts[-1]
    if base.startswith("."):
        return False
    if base in UNION_FILES:
        return True
    return not base.endswith(EXCLUDED_SUFFIXES)


def list_rel_files(root: str) -> list:
    """Every syncable file under a Codex home, as forward-slash paths."""
    found = []
    for name in SINGLE_FILES + UNION_FILES:
        if os.path.isfile(os.path.join(root, name)):
            found.append(name)
    for dirname in SYNC_DIRS:
        base = os.path.join(root, dirname)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for filename in filenames:
                rel = os.path.relpath(
                    os.path.join(dirpath, filename), root).replace(os.sep, "/")
                if _keep(rel):
                    found.append(rel)
    return sorted(set(found))


class SyncEngine:
    """Merges one Codex home with a shared folder."""

    def __init__(self, sync_dir: str, home: str = "", state_path: str = "",
                 host_name: str = ""):
        self.sync_dir = os.path.expanduser(os.path.expandvars(
            str(sync_dir or "").strip()))
        self.home = home or codex_home()
        self.state_path = state_path or default_state_path()
        self.host = host_name or socket.gethostname()

    # -- layout ---------------------------------------------------------
    @property
    def root(self) -> str:
        return os.path.join(self.sync_dir, SYNC_SUBDIR)

    def _local_path(self, rel: str) -> str:
        return os.path.join(self.home, *rel.split("/"))

    def _remote_path(self, rel: str) -> str:
        return os.path.join(self.root, *rel.split("/"))

    def _db_dir(self) -> str:
        return os.path.join(self.root, codex_db_sync.SNAPSHOT_DIR)

    def _conflict_path(self, rel: str) -> str:

        flat = rel.replace("/", "__")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return os.path.join(self.root, CONFLICT_DIR,
                            "{}.{}.{}.bak".format(flat, self.host, stamp))

    # -- state ----------------------------------------------------------
    def _read_json(self, path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}

    def _write_json(self, path, data):
        self._ensure_dir(os.path.dirname(path))
        tmp = os.path.join(os.path.dirname(path),
                           ".{}.tmp".format(os.path.basename(path)))
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def _read_manifest(self):
        data = self._read_json(os.path.join(self.root, MANIFEST_NAME))
        files = data.get("files")
        return files if isinstance(files, dict) else {}

    def _write_manifest(self, files):
        self._write_json(os.path.join(self.root, MANIFEST_NAME), {
            "version": 1,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": files,
        })

    def _read_state(self):
        return self._read_json(self.state_path)

    def _write_state(self, files):
        self._write_json(self.state_path, {
            "version": 1,
            "host": self.host,
            "last_sync": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": files,
        })

    # -- io -------------------------------------------------------------
    @staticmethod
    def _ensure_dir(path):
        if path:
            os.makedirs(path, exist_ok=True)

    def _write_bytes(self, path, data, mtime=None):
        directory = os.path.dirname(path)
        self._ensure_dir(directory)
        tmp = os.path.join(directory,
                           ".{}.sync-tmp".format(os.path.basename(path)))
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
        if mtime:
            try:
                os.utime(path, (mtime, mtime))
            except OSError:
                pass

    def _copy(self, src, dst):
        """Copy preserving mtime so both sides agree on age."""
        with open(src, "rb") as handle:
            data = handle.read()
        self._write_bytes(dst, data, os.path.getmtime(src))
        return True

    def _index(self, root, known=None):
        """Digest every syncable file, reusing state for unchanged ones."""
        result = {}
        known = known or {}
        for rel in list_rel_files(root):
            path = os.path.join(root, *rel.split("/"))
            cached = known.get(rel)
            if cached:
                try:
                    stat = os.stat(path)
                except OSError:
                    cached = None
                else:
                    if (cached.get("size") == stat.st_size
                            and abs(cached.get("mtime", -1)
                                    - stat.st_mtime) < 0.001):
                        result[rel] = cached
                        continue
            info = _digest(path)
            if info:
                result[rel] = info
        return result

    # -- status ---------------------------------------------------------
    def status(self):
        """Cheap overview for the panel: counts only, no hashing."""
        manifest = self._read_manifest()
        state = self._read_state()
        local_count = 0
        if os.path.isdir(self.home):
            local_count = len(list_rel_files(self.home))
        conflict_root = os.path.join(self.root, CONFLICT_DIR)
        conflicts = 0
        if os.path.isdir(conflict_root):
            conflicts = len([n for n in os.listdir(conflict_root)
                             if os.path.isfile(os.path.join(
                                 conflict_root, n))])
        db_counts = codex_db_sync.count_rows(self._db_dir())
        return {
            "dir": self.sync_dir,
            "root": self.root,
            "exists": bool(self.sync_dir) and os.path.isdir(self.root),
            "files": len(manifest),
            "local_files": local_count,
            "conflicts": conflicts,
            "last_sync": state.get("last_sync") or "",
            "codex_home": self.home,
            "host": self.host,
            "db_counts": db_counts,
            "memories": db_counts.get("stage1_outputs", 0),
        }

    # -- merge ----------------------------------------------------------
    def merge(self):
        """Bidirectional merge; returns counters for the UI."""
        self._ensure_root()
        base = self._read_state().get("files") or {}
        local = self._index(self.home, base)
        remote = self._read_manifest()
        stats = self._new_stats()
        final = {}
        for rel in sorted(set(local) | set(remote) | set(base)):
            try:
                info = self._merge_one(
                    rel, local.get(rel), remote.get(rel), base.get(rel),
                    stats)
            except OSError as exc:
                stats["errors"].append("{}: {}".format(rel, exc))
                info = local.get(rel) or remote.get(rel)
            if info:
                final[rel] = info
        self._write_manifest(final)
        self._write_state(final)
        stats["files"] = len(final)
        stats["db"] = codex_db_sync.merge_databases(
            self.home, self._db_dir(), self.host)
        return stats

    def push(self):
        """Force local state into the folder (no deletions)."""
        self._ensure_root()
        local = self._index(self.home, self._read_state().get("files"))
        stats = self._new_stats()
        for rel, info in local.items():
            try:
                if rel in UNION_FILES:
                    final = self._merge_union(rel, stats)
                    if final:
                        local[rel] = final
                    continue
                self._copy(self._local_path(rel), self._remote_path(rel))
                stats["pushed"] += 1
            except OSError as exc:
                stats["errors"].append("{}: {}".format(rel, exc))
        self._write_manifest(local)
        self._write_state(local)
        stats["files"] = len(local)
        stats["db"] = codex_db_sync.export_databases(
            self.home, self._db_dir(), self.host)
        return stats

    def pull(self):
        """Force the folder's state down to this machine (no deletions)."""
        self._ensure_root()
        remote = self._read_manifest()
        stats = self._new_stats()
        final = {}
        for rel, info in remote.items():
            try:
                if rel in UNION_FILES:
                    merged = self._merge_union(rel, stats)
                    final[rel] = merged or info
                    continue
                self._copy(self._remote_path(rel), self._local_path(rel))
                final[rel] = info
                stats["pulled"] += 1
            except OSError as exc:
                stats["errors"].append("{}: {}".format(rel, exc))
                final[rel] = info
        self._write_state(final)
        stats["files"] = len(final)
        stats["db"] = codex_db_sync.import_databases(
            self.home, self._db_dir(), self.host)
        return stats

    def _new_stats(self):
        return {"pushed": 0, "pulled": 0, "merged": 0,
                "removed": 0, "conflicts": [], "errors": [], "db": {}}

    def _ensure_root(self):
        if not self.sync_dir:
            raise ValueError("no sync dir configured")
        self._ensure_dir(self.root)

    def _merge_one(self, rel, local, remote, base, stats):
        if rel in UNION_FILES:
            return self._merge_union(rel, stats)
        if local and remote:
            if local["sha256"] == remote["sha256"]:
                return local
            if base and base.get("sha256") == local["sha256"]:
                self._copy(self._remote_path(rel), self._local_path(rel))
                stats["pulled"] += 1
                return remote
            if base and base.get("sha256") == remote["sha256"]:
                self._copy(self._local_path(rel), self._remote_path(rel))
                stats["pushed"] += 1
                return local
            return self._conflict(rel, local, remote, stats)
        if local and not remote:
            if base and base.get("sha256") == local["sha256"]:
                # The other machine deleted it; follow the deletion.
                self._remove(self._local_path(rel))
                stats["removed"] += 1
                return None
            self._copy(self._local_path(rel), self._remote_path(rel))
            stats["pushed"] += 1
            return local
        if remote and not local:
            if base and base.get("sha256") == remote["sha256"]:
                self._remove(self._remote_path(rel))
                stats["removed"] += 1
                return None
            self._copy(self._remote_path(rel), self._local_path(rel))
            stats["pulled"] += 1
            return remote
        return None

    def _conflict(self, rel, local, remote, stats):
        """Both sides changed: newer wins, the loser is kept aside."""
        local_newer = local["mtime"] >= remote["mtime"]
        loser = self._remote_path(rel) if local_newer else self._local_path(rel)
        self._stash_conflict(rel, loser)
        stats["conflicts"].append(rel)
        if local_newer:
            self._copy(self._local_path(rel), self._remote_path(rel))
            stats["pushed"] += 1
            return local
        self._copy(self._remote_path(rel), self._local_path(rel))
        stats["pulled"] += 1
        return remote

    def _stash_conflict(self, rel, loser_path):
        target = self._conflict_path(rel)
        if os.path.exists(target):
            return
        try:
            self._copy(loser_path, target)
        except OSError:
            pass

    def _merge_union(self, rel, stats):
        """Append-only indexes: keep the union of unique lines."""
        local_path = self._local_path(rel)
        remote_path = self._remote_path(rel)
        lines = []
        seen = set()
        for path in (local_path, remote_path):
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "r", encoding="utf-8",
                          errors="replace") as handle:
                    for line in handle:
                        text = line.rstrip("\r\n")
                        if text and text not in seen:
                            seen.add(text)
                            lines.append(text)
            except OSError as exc:
                stats["errors"].append("{}: {}".format(rel, exc))
                return None
        if not lines:
            return None
        # A stable order keeps both machines byte-identical, so the next
        # merge sees no change instead of rewriting in the other order.
        lines = sorted(set(lines))
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        wrote = False
        for path in (local_path, remote_path):
            if _sha256(path) != digest:
                self._write_bytes(path, payload)
                wrote = True
        if wrote:
            stats["merged"] += 1
        mtime = 0.0
        for path in (local_path, remote_path):
            try:
                mtime = max(mtime, os.path.getmtime(path))
            except OSError:
                pass
        return {"sha256": digest, "size": len(payload), "mtime": mtime}

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except OSError:
            pass
