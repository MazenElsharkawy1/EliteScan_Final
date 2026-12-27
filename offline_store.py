"""
أداة الكتابة الآمنة لملف الـ JSON الاحتياطي (backups/latest_backup.json).
دايمًا atomic (ملف مؤقت ثم استبدال) عشان لو البرنامج قفل وقت الكتابة، الملف الأصلي
يفضل سليم. دي دلوقتي نسخة احتياطية بس - مش قاعدة بيانات تشغيلية (SQLite هو ده).
"""
import json
import os
import threading
import time
from pathlib import Path

BACKUP_DIR = Path("backups")
BACKUP_DIR.mkdir(exist_ok=True)

CACHE_FILE = BACKUP_DIR / "latest_backup.json"
PENDING_FILE = BACKUP_DIR / "pending_sync.json"

_cache_lock = threading.RLock()

_EMPTY_TABLES = {"bookings": [], "scan_types": [], "scan_areas": []}


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_cache() -> dict:
    with _cache_lock:
        if not CACHE_FILE.exists():
            return {"last_updated": None, "tables": json.loads(json.dumps(_EMPTY_TABLES))}
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            data.setdefault("tables", {})
            for t in _EMPTY_TABLES:
                data["tables"].setdefault(t, [])
            return data
        except (json.JSONDecodeError, OSError):
            return {"last_updated": None, "tables": json.loads(json.dumps(_EMPTY_TABLES))}


def write_cache_full(tables: dict) -> None:
    with _cache_lock:
        data = {"last_updated": _now_str(), "tables": tables}
        _atomic_write_json(CACHE_FILE, data)


def upsert_rows(table_name: str, rows: list) -> None:
    if not rows:
        return
    with _cache_lock:
        data = read_cache()
        existing = data["tables"].setdefault(table_name, [])
        index_by_id = {r.get("id"): i for i, r in enumerate(existing) if r.get("id") is not None}
        for row in rows:
            rid = row.get("id")
            if rid is not None and rid in index_by_id:
                existing[index_by_id[rid]] = row
            else:
                existing.append(row)
                if rid is not None:
                    index_by_id[rid] = len(existing) - 1
        data["last_updated"] = _now_str()
        _atomic_write_json(CACHE_FILE, data)


def remove_rows_by_group(table_name: str, group_id) -> None:
    with _cache_lock:
        data = read_cache()
        rows = data["tables"].get(table_name, [])
        data["tables"][table_name] = [r for r in rows if r.get("booking_group_id") != group_id]
        data["last_updated"] = _now_str()
        _atomic_write_json(CACHE_FILE, data)


def get_rows(table_name: str) -> list:
    return read_cache()["tables"].get(table_name, [])
