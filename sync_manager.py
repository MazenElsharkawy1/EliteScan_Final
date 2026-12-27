"""
مدير المزامنة بين SQLite (المحلي) و Supabase (السحابي).

- Push: بيرفع الصفوف المعلّقة محليًا (pending_create/update/delete) لـ Supabase، بالترتيب،
  وبشكل idempotent (لو نفس العملية اتكررت، ما تعملش صف مكرر).
- Pull: بيسحب أي تغييرات جديدة من Supabase وينزلها في SQLite، من غير ما يلمس أي صف
  عنده تعديل محلي معلّق.
- Conflict: لو صف اتغيّر في Supabase من مصدر تاني وقت ما كان عندنا تعديل محلي معلّق عليه،
  نسجّل تعارض (sync_conflicts) ومنكتبش فوق أي حاجة بالغلط.

ملحوظة: الكود بيحاول يستخدم عمود `client_uuid` و `updated_at` في جدول bookings بـ Supabase
(migration_add_sync_columns.sql) عشان مزامنة أدق. لو العمودين دول لسه متضافين، الكود بيرجع
تلقائيًا لطريقة أضعف بس أمان برضه (فحص وجود booking_group_id قبل الإدراج).
"""
import threading
import time

import database
import local_db

_sync_lock = threading.Lock()
_HAS_SYNC_COLUMNS = {"checked": False, "value": False}


def _supabase_has_sync_columns(db) -> bool:
    if _HAS_SYNC_COLUMNS["checked"]:
        return _HAS_SYNC_COLUMNS["value"]
    try:
        db.table("bookings").select("client_uuid,updated_at").limit(1).execute()
        _HAS_SYNC_COLUMNS["value"] = True
    except Exception:
        _HAS_SYNC_COLUMNS["value"] = False
    _HAS_SYNC_COLUMNS["checked"] = True
    return _HAS_SYNC_COLUMNS["value"]


def _push_create(db, row: dict, has_sync_cols: bool):
    group_id = row["booking_group_id"]
    client_uuid = row["client_uuid"]

    if has_sync_cols:
        existing = db.table("bookings").select("id").eq("client_uuid", client_uuid).execute()
    else:
        existing = db.table("bookings").select("id").eq("booking_group_id", group_id).execute()

    if existing.data:
        remote_id = existing.data[0]["id"]
        local_db.mark_row_synced(row["local_id"], remote_id)
        return

    payload = {k: row[k] for k in local_db.BOOKING_FIELDS if k in row}
    payload["booking_group_id"] = group_id
    payload["is_checked_in"] = bool(row.get("is_checked_in"))
    payload["is_finished"] = bool(row.get("is_finished"))
    if has_sync_cols:
        payload["client_uuid"] = client_uuid

    result = db.table("bookings").insert(payload).execute()
    if result.data:
        remote_row = result.data[0]
        local_db.mark_row_synced(row["local_id"], remote_row["id"], remote_row.get("updated_at"))


def _push_update(db, row: dict, has_sync_cols: bool):
    remote_id = row.get("remote_id")
    if remote_id is None:
        _push_create(db, row, has_sync_cols)
        return

    # أول حاجة: الصف ده لسه موجود على Supabase أصلاً؟ (ممكن حد يكون مسحه من الداشبورد
    # مباشرة، مش من البرنامج). لو راح، التعديل المحلي ميتفقدش - نرجّعه pending_create
    # عشان يتعمل كصف جديد بدل ما نعلّمه "متزامن" بالغلط وهو فعليًا ماوصلش لحد.
    cols = "updated_at" if has_sync_cols else "id"
    current = db.table("bookings").select(cols).eq("id", remote_id).execute()
    if not current.data:
        local_db.reset_to_pending_create(row["local_id"])
        return

    if has_sync_cols:
        server_updated_at = current.data[0].get("updated_at")
        known_updated_at = row.get("remote_updated_at")
        if server_updated_at and known_updated_at and server_updated_at != known_updated_at:
            local_db.record_conflict(row["client_uuid"], remote_id, row, current.data[0])
            return

    payload = {k: row[k] for k in local_db.BOOKING_FIELDS if k in row}
    payload["is_checked_in"] = bool(row.get("is_checked_in"))
    payload["is_finished"] = bool(row.get("is_finished"))

    result = db.table("bookings").update(payload).eq("id", remote_id).execute()
    if not result.data:
        # نفس الحالة ممكن تحصل هنا كمان لو الصف اتمسح في اللحظة بين الفحص والتحديث (نادر جدًا)
        local_db.reset_to_pending_create(row["local_id"])
        return
    remote_updated_at = result.data[0].get("updated_at")
    local_db.mark_row_synced(row["local_id"], remote_id, remote_updated_at)


def _push_delete(db, row: dict):
    remote_id = row.get("remote_id")
    if remote_id is not None:
        db.table("bookings").delete().eq("id", remote_id).execute()
    local_db.purge_deleted_row(row["local_id"])


def push_pending_to_supabase() -> dict:
    if not database.check_online(force=True):
        return {"pushed": 0, "failed": 0, "reason": "offline"}

    db = database.get_db()
    has_sync_cols = _supabase_has_sync_columns(db)
    pending = local_db.get_pending_rows()

    pushed, failed = 0, 0
    for row in pending:
        try:
            status = row["sync_status"]
            if status == "pending_create":
                _push_create(db, row, has_sync_cols)
            elif status == "pending_update":
                _push_update(db, row, has_sync_cols)
            elif status == "pending_delete":
                _push_delete(db, row)
            else:
                continue
            pushed += 1
        except Exception as e:
            from routes import safe_print
            safe_print(f"[SYNC PUSH ERROR] local_id={row.get('local_id')} status={row.get('sync_status')}: {e}")
            failed += 1
            break

    return {"pushed": pushed, "failed": failed, "remaining": len(local_db.get_pending_rows())}


def pull_from_supabase(bounded: bool = True) -> dict:
    if not database.check_online(force=True):
        return {"pulled": 0, "reason": "offline"}

    db = database.get_db()
    has_sync_cols = _supabase_has_sync_columns(db)

    scan_types = db.table("scan_types").select("*").execute().data or []
    scan_areas = db.table("scan_areas").select("*").execute().data or []
    local_db.replace_reference_tables(scan_types, scan_areas)

    query = db.table("bookings").select("*")
    last_pull_at = local_db.meta_get("last_pull_at")
    if has_sync_cols and last_pull_at:
        query = query.gte("updated_at", last_pull_at)
    elif bounded and not last_pull_at:
        import datetime
        today = datetime.date.today().isoformat()
        query = query.gte("appointment_date", today)

    result = query.execute()
    rows = result.data or []
    local_db.upsert_remote_snapshot_rows(rows)
    local_db.meta_set("last_pull_at", local_db.now_iso())
    return {"pulled": len(rows)}


def first_run_setup() -> dict:
    if local_db.meta_get("first_run_completed") == "1":
        return {"status": "already_initialized"}

    if not database.check_online(force=True):
        return {"status": "offline_first_run",
                "message": "No internet on first run - starting with an empty local database until connection is available."}

    db = database.get_db()
    bookings = db.table("bookings").select("*").execute().data or []
    scan_types = db.table("scan_types").select("*").execute().data or []
    scan_areas = db.table("scan_areas").select("*").execute().data or []

    local_db.upsert_remote_snapshot_rows(bookings)
    local_db.replace_reference_tables(scan_types, scan_areas)
    local_db.meta_set("first_run_completed", "1")
    local_db.meta_set("last_pull_at", local_db.now_iso())
    return {"status": "initialized", "bookings": len(bookings)}


def sync_once() -> dict:
    if not _sync_lock.acquire(blocking=False):
        return {"reason": "sync_already_running"}
    try:
        push_result = push_pending_to_supabase()
        pull_result = pull_from_supabase() if push_result.get("failed", 0) == 0 else {"pulled": 0, "reason": "skipped_after_push_failure"}
        return {"push": push_result, "pull": pull_result}
    finally:
        _sync_lock.release()


_BACKUP_INTERVAL_SECONDS = 24 * 60 * 60  # مرة كل يوم - يكفي للأرشيف الشهري والنسخة الاحتياطية الكاملة


def _maybe_run_daily_backup():
    """الأرشيف الشهري والنسخة الاحتياطية الكاملة كانوا قبل كده بيشتغلوا بس لو حد ضغط
    زرار Backup يدويًا - يعني ممكن ما يحصلوا أبدًا في تشغيل عادي بدون تدخل. دلوقتي
    بيشتغلوا تلقائيًا مرة واحدة يوميًا من الخلفية."""
    try:
        last_run = local_db.meta_get("last_daily_backup_at")
        if last_run:
            last_ts = time.mktime(time.strptime(last_run[:19], "%Y-%m-%dT%H:%M:%S"))
            if time.time() - last_ts < _BACKUP_INTERVAL_SECONDS:
                return
        from routes import update_backup_file  # استيراد محلي لتفادي دورة استيراد دائرية
        update_backup_file()
        local_db.meta_set("last_daily_backup_at", local_db.now_iso())
    except Exception:
        pass


def start_background_sync_loop(interval_seconds: int = 20):
    def loop():
        try:
            first_run_setup()
        except Exception:
            pass
        while True:
            try:
                sync_once()
                _maybe_run_daily_backup()
            except Exception:
                pass
            time.sleep(interval_seconds)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
