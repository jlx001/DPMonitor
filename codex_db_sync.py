"""Row-level sync for Codex's living SQLite databases.

Copying a live WAL database between machines corrupts it, so the shared
folder carries one JSONL snapshot per table instead: rows are merged by
their primary key and written back with INSERT OR REPLACE. Nothing is ever
deleted from a local database, and paths pointing into the other machine's
Codex home are rewritten to this machine's home on import.
"""
import base64
import json
import os
import sqlite3
from collections import namedtuple

TableSpec = namedtuple("TableSpec", "db table keys ts")

# Only additive, user-meaningful tables. Runtime state (jobs, queues, logs,
# read receipts, scan checkpoints) stays local on purpose.
TABLES = (
    TableSpec("memories_1.sqlite", "stage1_outputs", ("thread_id",),
              "generated_at"),
    TableSpec("state_5.sqlite", "projects", ("id",), "updated_at_ms"),
    TableSpec("state_5.sqlite", "project_roots", ("project_id", "position"),
              None),
    TableSpec("state_5.sqlite", "threads", ("id",), "updated_at_ms"),
)
PATH_COLUMNS = ("cwd", "rollout_path", "agent_path", "path")
SNAPSHOT_DIR = "db"
META_KEY = "_snapshot"


def snapshot_name(spec) -> str:
    stem = spec.db.rsplit(".", 1)[0]
    return "{}.{}.jsonl".format(stem, spec.table)


def _encode(row):
    out = {}
    for key, value in row.items():
        if isinstance(value, (bytes, bytearray)):
            out[key] = {"__blob__": base64.b64encode(bytes(value)).decode()}
        else:
            out[key] = value
    return out


def _decode(row):
    out = {}
    for key, value in row.items():
        if isinstance(value, dict) and "__blob__" in value:
            out[key] = base64.b64decode(value["__blob__"])
        else:
            out[key] = value
    return out


def _key(spec, row) -> str:
    return json.dumps([row.get(k) for k in spec.keys], ensure_ascii=False,
                      sort_keys=True)


def _rewrite(row, source_home, local_home):
    """Point paths inside the exporter's Codex home at this machine's home."""
    if not source_home or not local_home:
        return row
    if os.path.normcase(source_home) == os.path.normcase(local_home):
        return row
    out = dict(row)
    needle = source_home.lower()
    for column in PATH_COLUMNS:
        value = out.get(column)
        if not isinstance(value, str):
            continue
        lowered = value.lower()
        if needle in lowered:
            index = lowered.index(needle)
            out[column] = (value[:index] + local_home
                           + value[index + len(needle):])
    return out


def _comparable(row, source_home, local_home):
    """Row identity ignoring which machine's home its paths point at."""
    flat = {}
    for key, value in row.items():
        if key == "__home":
            continue
        if key in PATH_COLUMNS and isinstance(value, str):
            lowered = value.lower()
            for home in (source_home, local_home):
                if home and home.lower() in lowered:
                    index = lowered.index(home.lower())
                    value = value[:index] + "<home>" + value[index + len(home):]
                    lowered = value.lower()
        flat[key] = value
    return json.dumps(flat, ensure_ascii=False, sort_keys=True)


def read_snapshot(path):
    meta, rows = {}, {}
    if not os.path.isfile(path):
        return meta, rows
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if META_KEY in data:
                meta = data[META_KEY]
                continue
            key = data.pop("_key", None)
            home = data.pop("_home", "")
            if key:
                row = _decode(data)
                if home:
                    row["__home"] = home
                rows[key] = row
    return meta, rows


def write_snapshot(path, meta, rows):
    payload = [json.dumps({META_KEY: meta}, ensure_ascii=False)]
    for key in sorted(rows):
        row = rows[key]
        entry = {"_key": key}
        entry.update(_encode({k: v for k, v in row.items() if k != "__home"}))
        if row.get("__home"):
            entry["_home"] = row["__home"]
        payload.append(json.dumps(entry, ensure_ascii=False))
    data = ("\n".join(payload) + "\n").encode("utf-8")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def read_table(db_path, spec):
    """Rows of one table, or None when the database/table is absent."""
    if not os.path.isfile(db_path):
        return None
    try:
        conn = sqlite3.connect(db_path, timeout=5)
    except sqlite3.Error:
        return None
    try:
        cursor = conn.execute('select * from "%s"' % spec.table)
        columns = [item[0] for item in cursor.description]
        rows = {}
        for values in cursor:
            row = dict(zip(columns, values))
            rows[_key(spec, row)] = row
        return rows
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def write_rows(db_path, spec, rows) -> int:
    """INSERT OR REPLACE the given rows, tolerating schema drift."""
    if not rows:
        return 0
    conn = sqlite3.connect(db_path, timeout=5)
    written = 0
    try:
        conn.execute("PRAGMA busy_timeout=4000")
        columns = [item[1] for item in
                   conn.execute('pragma table_info("%s")' % spec.table)]
        if not columns:
            return 0
        for row in rows:
            values = {k: v for k, v in _decode(row).items() if k in columns}
            if not values:
                continue
            statement = 'INSERT OR REPLACE INTO "%s" (%s) VALUES (%s)' % (
                spec.table, ",".join('"%s"' % k for k in values),
                ",".join("?" for _ in values))
            conn.execute(statement, list(values.values()))
            written += 1
        conn.commit()
        return written
    except sqlite3.Error:
        conn.rollback()
        raise
    finally:
        conn.close()


def _newer(local_row, remote_row, ts_column) -> bool:
    if not ts_column:
        return False
    local_ts = local_row.get(ts_column)
    remote_ts = remote_row.get(ts_column)
    if not isinstance(local_ts, (int, float)):
        return False
    if not isinstance(remote_ts, (int, float)):
        return True
    return local_ts >= remote_ts


def merge_table(spec, home, snapshot_path, host="", do_export=True,
                do_import=True):
    """Merge one table between this machine and the shared snapshot."""
    meta, remote = read_snapshot(snapshot_path)
    db_path = os.path.join(home, spec.db)
    local = read_table(db_path, spec)
    if local is None:
        return {"rows": len(remote), "imported": 0, "pushed": 0,
                "skipped": "no local {}".format(spec.db)}
    source_home = meta.get("home") or ""
    result = dict(remote)
    to_import, pushed = [], 0
    for key, local_row in local.items():
        remote_row = remote.get(key)
        if remote_row is None:
            result[key] = dict(local_row, __home=home)
            pushed += 1
            continue
        if (_comparable(local_row, source_home, home)
                == _comparable(remote_row, source_home, home)):
            continue
        if not spec.ts:
            continue
        if _newer(local_row, remote_row, spec.ts):
            result[key] = dict(local_row, __home=home)
            pushed += 1
        else:
            to_import.append(_rewrite(
                remote_row, remote_row.get("__home") or source_home, home))
    for key, remote_row in remote.items():
        if key not in local:
            to_import.append(_rewrite(
                remote_row, remote_row.get("__home") or source_home, home))
    imported = 0
    if do_import and to_import:
        imported = write_rows(db_path, spec, to_import)
    if do_export and (pushed or not os.path.isfile(snapshot_path)):
        write_snapshot(snapshot_path, {
            "home": home,
            "host": host or meta.get("host") or "",
            "db": spec.db,
            "table": spec.table,
            "exported_at": _now(),
        }, result)
    return {"rows": len(result), "imported": imported, "pushed": pushed}


def _now() -> str:
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _run(home, db_dir, host, **flags):
    if not home or not os.path.isdir(home):
        return {}
    os.makedirs(db_dir, exist_ok=True)
    stats = {}
    for spec in TABLES:
        path = os.path.join(db_dir, snapshot_name(spec))
        try:
            info = merge_table(spec, home, path, host, **flags)
        except (OSError, sqlite3.Error) as exc:
            info = {"error": "{}: {}".format(type(exc).__name__, exc)}
        info["table"] = "{}.{}".format(spec.db, spec.table)
        stats[spec.table] = info
    return stats


def merge_databases(home, db_dir, host=""):
    return _run(home, db_dir, host)


def export_databases(home, db_dir, host=""):
    return _run(home, db_dir, host, do_import=False)


def import_databases(home, db_dir, host=""):
    return _run(home, db_dir, host, do_export=False)


def count_rows(db_dir):
    """Cheap per-table row counts for the panel."""
    counts = {}
    for spec in TABLES:
        meta, rows = read_snapshot(os.path.join(db_dir, snapshot_name(spec)))
        counts[spec.table] = len(rows)
    return counts
