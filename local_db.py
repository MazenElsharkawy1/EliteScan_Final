"""
طبقة قاعدة البيانات المحلية (SQLite) - دي بقت المصدر التشغيلي للبرنامج.
كل عمليات الواجهة (حجز/تعديل/تسجيل وصول/إلغاء/حذف) تتعامل مع SQLite مباشرة وفورًا،
سواء الإنترنت موجود أو لأ. المزامنة مع Supabase تحصل في الخلفية بمعرفة sync_manager.py.

- SQLite = قاعدة العمل المحلية (دايمًا موجودة، مايتعطلش عليها الفتح أبداً).
- Supabase = المصدر السحابي/الرسمي وقت الاتصال.
- JSON (backups/latest_backup.json) = نسخة احتياطية فقط، مش قاعدة بيانات تشغيلية.
"""
import os
import sys
import sqlite3
import threading
import uuid
import time
from datetime import datetime, timezone

_write_lock = threading.Lock()

SCHEMA_VERSION = 1


def get_db_path() -> str:
    """
    مكان ملف SQLite:
    - في نسخة exe على ويندوز: %LOCALAPPDATA%\\EliteScan\\data\\elitescan.db
      (مش جوه مجلد الـ exe نفسه، عشان ده ممكن يحتاج صلاحيات أدمن أو يكون للقراءة فقط،
      وممكن يُمسح لو المستخدم بنى نسخة جديدة من الـ exe في نفس المكان).
    - في وضع التطوير العادي: ./data/elitescan.db جنب الكود.
    """
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        data_dir = os.path.join(base, "EliteScan", "data")
    else:
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, "elitescan.db")


_DB_PATH = get_db_path()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db() -> None:
    """يُنشئ الجداول لو أول مرة. سريعة جدًا ومش محتاجة إنترنت - بتشغّل البرنامج فورًا."""
    with _write_lock:
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bookings (
                    local_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_uuid TEXT UNIQUE NOT NULL,
                    remote_id INTEGER,
                    booking_group_id INTEGER NOT NULL,
                    patient_name TEXT NOT NULL,
                    patient_phone TEXT,
                    patient_age INTEGER,
                    patient_gender TEXT,
                    scan_type_id TEXT,
                    scan_area_id INTEGER,
                    scan_name TEXT,
                    scan_area_name TEXT,
                    appointment_date TEXT,
                    day_name TEXT,
                    price REAL,
                    doctor_name TEXT,
                    patient_source TEXT,
                    notes TEXT,
                    status TEXT DEFAULT 'confirmed',
                    queue_number INTEGER,
                    is_checked_in INTEGER DEFAULT 0,
                    check_in_time TEXT,
                    is_finished INTEGER DEFAULT 0,
                    created_at TEXT,
                    updated_at TEXT,
                    sync_status TEXT DEFAULT 'pending_create',
                    deleted INTEGER DEFAULT 0,
                    remote_updated_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_bookings_group ON bookings(booking_group_id);
                CREATE INDEX IF NOT EXISTS idx_bookings_date ON bookings(appointment_date);
                CREATE INDEX IF NOT EXISTS idx_bookings_sync ON bookings(sync_status);
                CREATE INDEX IF NOT EXISTS idx_bookings_remote ON bookings(remote_id);

                CREATE TABLE IF NOT EXISTS scan_types (
                    id TEXT PRIMARY KEY,
                    name TEXT,
                    category TEXT,
                    is_active INTEGER DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS scan_areas (
                    id INTEGER PRIMARY KEY,
                    scan_type_id TEXT,
                    area_name TEXT,
                    price REAL,
                    is_active INTEGER DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sync_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );

                CREATE TABLE IF NOT EXISTS sync_conflicts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_uuid TEXT,
                    remote_id INTEGER,
                    detected_at TEXT,
                    local_snapshot TEXT,
                    remote_snapshot TEXT,
                    resolved INTEGER DEFAULT 0
                );
                """
            )
            conn.commit()
            cur = conn.execute("SELECT value FROM sync_meta WHERE key='schema_version'")
            row = cur.fetchone()
            if row is None:
                conn.execute("INSERT INTO sync_meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
                conn.execute("INSERT OR IGNORE INTO sync_meta(key, value) VALUES ('first_run_completed', '0')")
                conn.commit()
        finally:
            conn.close()


def meta_get(key: str, default=None):
    conn = _connect()
    try:
        row = conn.execute("SELECT value FROM sync_meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def meta_set(key: str, value: str) -> None:
    with _write_lock:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO sync_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()


def _row_to_dict(row) -> dict:
    d = dict(row)
    d["is_checked_in"] = bool(d.get("is_checked_in"))
    d["is_finished"] = bool(d.get("is_finished"))
    # التوافق مع شكل البيانات القديم اللي الواجهة والـ API متعودة عليها (id = remote أو local لو لسه معلق).
    # local_id و remote_id كل واحد منهم عداد منفصل يبدأ من 1 - لو سيبناهم زي ما هم ممكن
    # حجز لسه معلق برقم id=5 يتلخبط بعدين مع حجز حقيقي من Supabase لما ياخد id=5 هو كمان.
    # فبنخلي أي id لسه معلق (مش متزامن) سالب دايمًا، عشان ميستحيلش يتداخل مع أي id حقيقي.
    d["id"] = d.get("remote_id") if d.get("remote_id") is not None else -d.get("local_id")
    return d


BOOKING_FIELDS = [
    "patient_name", "patient_phone", "patient_age", "patient_gender",
    "scan_type_id", "scan_area_id", "scan_name", "scan_area_name",
    "appointment_date", "day_name", "price", "doctor_name", "patient_source",
    "notes", "status", "queue_number", "is_checked_in", "check_in_time",
    "is_finished", "created_at",
]


def create_booking_group(scans: list, common: dict) -> list:
    """يضيف حجز جديد (ممكن يكون فيه أكتر من أشعة) في SQLite فورًا، ويعلّمه pending_create
    عشان يترفع لـ Supabase في الخلفية. بيرجع الصفوف اللي اتعملت (بشكل متوافق مع الـ API القديم)."""
    with _write_lock:
        conn = _connect()
        try:
            cur = conn.execute("SELECT MAX(booking_group_id) as m FROM bookings")
            max_group = cur.fetchone()["m"] or 0
            new_group_id = max_group + 1 if max_group > 0 else int(time.time() * 1000) % 1000000

            created = []
            ts = now_iso()
            for scan in scans:
                client_uuid = str(uuid.uuid4())
                row = {
                    "client_uuid": client_uuid,
                    "remote_id": None,
                    "booking_group_id": new_group_id,
                    "patient_name": common.get("patient_name"),
                    "patient_phone": common.get("patient_phone"),
                    "patient_age": common.get("patient_age"),
                    "patient_gender": common.get("patient_gender"),
                    "scan_type_id": scan.get("scan_type_id"),
                    "scan_area_id": scan.get("scan_area_id"),
                    "scan_name": scan.get("scan_name"),
                    "scan_area_name": scan.get("scan_area_name"),
                    "appointment_date": common.get("appointment_date"),
                    "day_name": common.get("day_name"),
                    "price": float(scan.get("price", 0) or 0),
                    "doctor_name": common.get("doctor_name"),
                    "patient_source": common.get("patient_source"),
                    "notes": common.get("notes"),
                    "status": "confirmed",
                    "queue_number": None,
                    "is_checked_in": 0,
                    "check_in_time": None,
                    "is_finished": 0,
                    "created_at": ts,
                    "updated_at": ts,
                    "sync_status": "pending_create",
                    "deleted": 0,
                }
                cols = ", ".join(row.keys())
                placeholders = ", ".join(["?"] * len(row))
                conn.execute(f"INSERT INTO bookings ({cols}) VALUES ({placeholders})", list(row.values()))
                local_id = conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
                row["local_id"] = local_id
                created.append(_row_to_dict(row))
            conn.commit()
            return created
        finally:
            conn.close()


def _apply_filters(rows: list, date_from=None, date_to=None, scan_type_id=None, status=None, search=None, source=None) -> list:
    result = rows
    if date_from:
        result = [r for r in result if (r.get("appointment_date") or "") >= date_from]
    if date_to:
        result = [r for r in result if (r.get("appointment_date") or "") <= date_to]
    if scan_type_id:
        result = [r for r in result if r.get("scan_type_id") == scan_type_id]
    if status:
        result = [r for r in result if r.get("status") == status]
    if source:
        result = [r for r in result if r.get("patient_source") == source]
    if search:
        s = search.lower()
        def matches(r):
            fields = [r.get("patient_name"), r.get("patient_phone"), r.get("scan_name"),
                      r.get("scan_area_name"), r.get("doctor_name"), r.get("notes")]
            return any(f and s in str(f).lower() for f in fields)
        result = [r for r in result if matches(r)]
    return result


def get_bookings(date_from=None, date_to=None, scan_type_id=None, status=None, search=None, source=None) -> list:
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM bookings WHERE deleted=0 ORDER BY local_id DESC").fetchall()
        result = [_row_to_dict(r) for r in rows]
        result = _apply_filters(result, date_from, date_to, scan_type_id, status, search, source)
        return result
    finally:
        conn.close()


def get_booking_by_id(booking_id: int):
    """id سالب = حجز لسه معلّق (ابحث بـ local_id)، id موجب = حجز متزامن (ابحث بـ remote_id).
    السالب/الموجب كفاية لتفرقتهم بدون أي احتمال تلاقي بينهم."""
    conn = _connect()
    try:
        if booking_id < 0:
            row = conn.execute(
                "SELECT * FROM bookings WHERE deleted=0 AND local_id=? AND remote_id IS NULL",
                (-booking_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM bookings WHERE deleted=0 AND remote_id=?",
                (booking_id,),
            ).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def get_booking_group(group_id: int) -> list:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM bookings WHERE booking_group_id=? AND deleted=0 ORDER BY local_id",
            (group_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def _mark_group_pending(conn, group_id: int, extra_status: str = "pending_update"):
    conn.execute(
        "UPDATE bookings SET sync_status = CASE WHEN sync_status='pending_create' THEN 'pending_create' ELSE ? END, "
        "updated_at=? WHERE booking_group_id=? AND deleted=0",
        (extra_status, now_iso(), group_id),
    )


def patch_group(group_id: int, patch: dict) -> list:
    """تعديل بسيط (حالة/تسجيل وصول/رقم دور...) على كل صفوف مجموعة حجز، فورًا في SQLite."""
    if not patch:
        return get_booking_group(group_id)
    with _write_lock:
        conn = _connect()
        try:
            set_clause = ", ".join(f"{k}=?" for k in patch.keys())
            values = list(patch.values())
            conn.execute(
                f"UPDATE bookings SET {set_clause}, updated_at=? WHERE booking_group_id=? AND deleted=0",
                values + [now_iso(), group_id],
            )
            _mark_group_pending(conn, group_id)
            conn.commit()
            rows = conn.execute(
                "SELECT * FROM bookings WHERE booking_group_id=? AND deleted=0 ORDER BY local_id", (group_id,)
            ).fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()


def patch_by_booking_id(booking_id: int, patch: dict):
    booking = get_booking_by_id(booking_id)
    if not booking:
        return None
    return patch_group(booking["booking_group_id"], patch)


def replace_group_scans(group_id: int, common_patch: dict, scans: list) -> list:
    """تعديل الأشعة بالكامل لمجموعة حجز: يحافظ على حالة تسجيل الوصول/رقم الدور، وبيعلّم
    الصفوف القديمة كمحذوفة محليًا (لو كانت متزامنة قبل كده) عشان نمسحها من Supabase وقت المزامنة،
    ويضيف صفوف جديدة pending_create/pending_update."""
    with _write_lock:
        conn = _connect()
        try:
            existing = conn.execute(
                "SELECT * FROM bookings WHERE booking_group_id=? AND deleted=0 ORDER BY local_id", (group_id,)
            ).fetchall()
            preserved = _row_to_dict(existing[0]) if existing else {}

            for r in existing:
                if r["remote_id"] is not None:
                    conn.execute(
                        "UPDATE bookings SET deleted=1, sync_status='pending_delete', updated_at=? WHERE local_id=?",
                        (now_iso(), r["local_id"]),
                    )
                else:
                    conn.execute("DELETE FROM bookings WHERE local_id=?", (r["local_id"],))

            ts = now_iso()
            new_rows = []
            for scan_data in scans:
                client_uuid = str(uuid.uuid4())
                row = {
                    "client_uuid": client_uuid,
                    "remote_id": None,
                    "booking_group_id": group_id,
                    "patient_name": preserved.get("patient_name"),
                    "patient_phone": preserved.get("patient_phone"),
                    "patient_age": preserved.get("patient_age"),
                    "patient_gender": preserved.get("patient_gender"),
                    "scan_type_id": scan_data.get("scan_type_id"),
                    "scan_area_id": scan_data.get("scan_area_id"),
                    "scan_name": scan_data.get("scan_name"),
                    "scan_area_name": scan_data.get("scan_area_name"),
                    "appointment_date": preserved.get("appointment_date"),
                    "day_name": preserved.get("day_name"),
                    "price": float(scan_data.get("price", 0) or 0),
                    "doctor_name": preserved.get("doctor_name"),
                    "patient_source": preserved.get("patient_source"),
                    "notes": preserved.get("notes"),
                    "status": preserved.get("status", "confirmed"),
                    "queue_number": scan_data.get("queue_number") or preserved.get("queue_number"),
                    "is_checked_in": int(preserved.get("is_checked_in") or 0),
                    "check_in_time": preserved.get("check_in_time"),
                    "is_finished": int(preserved.get("is_finished") or 0),
                    "created_at": ts,
                    "updated_at": ts,
                    "sync_status": "pending_create",
                    "deleted": 0,
                }
                row.update(common_patch or {})
                cols = ", ".join(row.keys())
                placeholders = ", ".join(["?"] * len(row))
                conn.execute(f"INSERT INTO bookings ({cols}) VALUES ({placeholders})", list(row.values()))
                new_rows.append(row)

            if common_patch:
                conn.execute(
                    f"UPDATE bookings SET {', '.join(f'{k}=?' for k in common_patch.keys())} "
                    f"WHERE booking_group_id=? AND deleted=0",
                    list(common_patch.values()) + [group_id],
                )
            conn.commit()
            rows = conn.execute(
                "SELECT * FROM bookings WHERE booking_group_id=? AND deleted=0 ORDER BY local_id", (group_id,)
            ).fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()


def delete_group(group_id: int) -> int:
    """حذف نهائي: لو المجموعة لسه pending_create (متزامنتش أونلاين خالص)، نمسحها فعليًا
    من SQLite من غير داعي نبعت حذف لـ Supabase أصلاً. لو كانت متزامنة، نعلّمها pending_delete."""
    with _write_lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM bookings WHERE booking_group_id=? AND deleted=0", (group_id,)).fetchall()
            if not rows:
                return 0
            count = len(rows)
            for r in rows:
                if r["remote_id"] is not None:
                    conn.execute(
                        "UPDATE bookings SET deleted=1, sync_status='pending_delete', updated_at=? WHERE local_id=?",
                        (now_iso(), r["local_id"]),
                    )
                else:
                    conn.execute("DELETE FROM bookings WHERE local_id=?", (r["local_id"],))
            conn.commit()
            return count
        finally:
            conn.close()


# ============================================
# دوال يستخدمها sync_manager فقط
# ============================================
def get_pending_rows() -> list:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM bookings WHERE sync_status != 'synced' ORDER BY local_id"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_row_synced(local_id: int, remote_id: int, remote_updated_at: str = None) -> None:
    with _write_lock:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE bookings SET remote_id=?, sync_status='synced', remote_updated_at=?, deleted=0 WHERE local_id=?",
                (remote_id, remote_updated_at, local_id),
            )
            conn.commit()
        finally:
            conn.close()


def reset_to_pending_create(local_id: int) -> None:
    """لو حاولنا نعدّل صف على Supabase ولقيناه مش موجود (اتمسح من مصدر خارجي)، التعديل
    المحلي ميتفقدش: نرجّع الصف pending_create عشان يتعمل من جديد في المرة الجاية بدل
    ما نعلّمه "متزامن" بالغلط وهو فعليًا ماوصلش."""
    with _write_lock:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE bookings SET remote_id=NULL, sync_status='pending_create', "
                "remote_updated_at=NULL, updated_at=? WHERE local_id=?",
                (now_iso(), local_id),
            )
            conn.commit()
        finally:
            conn.close()


def purge_deleted_row(local_id: int) -> None:
    with _write_lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM bookings WHERE local_id=?", (local_id,))
            conn.commit()
        finally:
            conn.close()


def upsert_remote_snapshot_rows(rows: list) -> None:
    """يستخدمها الـ pull من Supabase: يحدّث/يضيف صفوف اللي متزامنة بالفعل (remote_id) وملهاش
    تعديل محلي معلّق - عشان ميبوّظش تعديلات المستخدم اللي لسه محلية."""
    if not rows:
        return
    with _write_lock:
        conn = _connect()
        try:
            for row in rows:
                remote_id = row.get("id")
                existing = conn.execute("SELECT * FROM bookings WHERE remote_id=?", (remote_id,)).fetchone()
                if existing and existing["sync_status"] != "synced":
                    continue
                ts = now_iso()
                if existing:
                    conn.execute(
                        "UPDATE bookings SET patient_name=?, patient_phone=?, patient_age=?, patient_gender=?, "
                        "scan_type_id=?, scan_area_id=?, scan_name=?, scan_area_name=?, appointment_date=?, "
                        "day_name=?, price=?, doctor_name=?, patient_source=?, notes=?, status=?, queue_number=?, "
                        "is_checked_in=?, check_in_time=?, is_finished=?, sync_status='synced', "
                        "remote_updated_at=?, deleted=0, updated_at=? WHERE remote_id=?",
                        (
                            row.get("patient_name"), row.get("patient_phone"), row.get("patient_age"),
                            row.get("patient_gender"), row.get("scan_type_id"), row.get("scan_area_id"),
                            row.get("scan_name"), row.get("scan_area_name"), row.get("appointment_date"),
                            row.get("day_name"), row.get("price"), row.get("doctor_name"),
                            row.get("patient_source"), row.get("notes"), row.get("status"),
                            row.get("queue_number"), int(bool(row.get("is_checked_in"))),
                            row.get("check_in_time"), int(bool(row.get("is_finished"))),
                            row.get("updated_at"), ts, remote_id,
                        ),
                    )
                else:
                    client_uuid = row.get("client_uuid") or str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO bookings (client_uuid, remote_id, booking_group_id, patient_name, patient_phone, "
                        "patient_age, patient_gender, scan_type_id, scan_area_id, scan_name, scan_area_name, "
                        "appointment_date, day_name, price, doctor_name, patient_source, notes, status, queue_number, "
                        "is_checked_in, check_in_time, is_finished, created_at, updated_at, sync_status, deleted, remote_updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            client_uuid, remote_id, row.get("booking_group_id"), row.get("patient_name"),
                            row.get("patient_phone"), row.get("patient_age"), row.get("patient_gender"),
                            row.get("scan_type_id"), row.get("scan_area_id"), row.get("scan_name"),
                            row.get("scan_area_name"), row.get("appointment_date"), row.get("day_name"),
                            row.get("price"), row.get("doctor_name"), row.get("patient_source"), row.get("notes"),
                            row.get("status"), row.get("queue_number"), int(bool(row.get("is_checked_in"))),
                            row.get("check_in_time"), int(bool(row.get("is_finished"))), row.get("created_at"),
                            ts, "synced", 0, row.get("updated_at"),
                        ),
                    )
            conn.commit()
        finally:
            conn.close()


def record_conflict(client_uuid: str, remote_id, local_snapshot: dict, remote_snapshot: dict) -> None:
    with _write_lock:
        conn = _connect()
        try:
            import json as _json
            conn.execute(
                "INSERT INTO sync_conflicts (client_uuid, remote_id, detected_at, local_snapshot, remote_snapshot, resolved) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                (client_uuid, remote_id, now_iso(), _json.dumps(local_snapshot, ensure_ascii=False, default=str),
                 _json.dumps(remote_snapshot, ensure_ascii=False, default=str)),
            )
            conn.commit()
        finally:
            conn.close()


def get_unresolved_conflicts() -> list:
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM sync_conflicts WHERE resolved=0 ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def replace_reference_tables(scan_types: list, scan_areas: list) -> None:
    with _write_lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM scan_types")
            conn.execute("DELETE FROM scan_areas")
            for s in scan_types:
                conn.execute(
                    "INSERT OR REPLACE INTO scan_types (id, name, category, is_active) VALUES (?,?,?,?)",
                    (s.get("id"), s.get("name"), s.get("category"), int(bool(s.get("is_active", True)))),
                )
            for a in scan_areas:
                conn.execute(
                    "INSERT OR REPLACE INTO scan_areas (id, scan_type_id, area_name, price, is_active) VALUES (?,?,?,?,?)",
                    (a.get("id"), a.get("scan_type_id"), a.get("area_name"), a.get("price"), int(bool(a.get("is_active", True)))),
                )
            conn.commit()
        finally:
            conn.close()


def get_scan_types_with_areas() -> list:
    conn = _connect()
    try:
        types = [dict(r) for r in conn.execute("SELECT * FROM scan_types WHERE is_active=1 ORDER BY name").fetchall()]
        areas = [dict(r) for r in conn.execute("SELECT * FROM scan_areas WHERE is_active=1 ORDER BY price").fetchall()]
        for t in types:
            t["is_active"] = bool(t["is_active"])
            t["areas"] = [a for a in areas if a["scan_type_id"] == t["id"]]
            for a in t["areas"]:
                a["is_active"] = bool(a["is_active"])
        return types
    finally:
        conn.close()


def get_doctors() -> list:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT DISTINCT doctor_name FROM bookings WHERE deleted=0 AND doctor_name IS NOT NULL AND TRIM(doctor_name) != ''"
        ).fetchall()
        return sorted(r["doctor_name"].strip() for r in rows)
    finally:
        conn.close()
