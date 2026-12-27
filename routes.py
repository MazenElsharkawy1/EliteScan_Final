from fastapi import APIRouter, HTTPException, Query
from typing import List, Optional
from datetime import datetime, timedelta, timezone
import csv, io, json
from fastapi.responses import Response, FileResponse
from pathlib import Path

import database
import local_db
import offline_store
from schemas import (
    BookingCreate, BookingResponse, BookingUpdate,
    StatsResponse, ScanType, ScanArea, GroupUpdateRequest
)


def safe_print(*args):
    try:
        print(*args)
    except UnicodeEncodeError:
        safe_args = [str(a).encode("ascii", "replace").decode("ascii") for a in args]
        print(*safe_args)


router = APIRouter(prefix="/api", tags=["Elite Center"])

try:
    from zoneinfo import ZoneInfo
    CAIRO_TZ = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO_TZ = timezone(timedelta(hours=3))


def cairo_now():
    return datetime.now(CAIRO_TZ)


BACKUP_DIR = Path("backups")
BACKUP_DIR.mkdir(exist_ok=True)
MONTHLY_ARCHIVE_DIR = BACKUP_DIR / "monthly_archives"
MONTHLY_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

ARABIC_DAYS = {0: "الإثنين", 1: "الثلاثاء", 2: "الأربعاء", 3: "الخميس", 4: "الجمعة", 5: "السبت", 6: "الأحد"}


def get_day_name(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return ARABIC_DAYS[dt.weekday()]
    except Exception:
        return ""


def get_previous_month_range():
    now = cairo_now()
    first_current = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if first_current.month == 1:
        previous_year, previous_month = first_current.year - 1, 12
    else:
        previous_year, previous_month = first_current.year, first_current.month - 1
    start = f"{previous_year:04d}-{previous_month:02d}-01"
    end = first_current.strftime("%Y-%m-%d")
    label = f"{previous_year:04d}-{previous_month:02d}"
    return start, end, label


def archive_previous_month_if_needed():
    """يحفظ حجوزات الشهر السابق في ملف JSON مرة واحدة فقط. بيقرا من SQLite المحلي
    (مش من Supabase) عشان يشتغل حتى بدون إنترنت."""
    try:
        start_date, end_date, month_label = get_previous_month_range()
        archive_file = MONTHLY_ARCHIVE_DIR / f"bookings_{month_label}.json"
        if archive_file.exists():
            return {"created": False, "file": str(archive_file), "month": month_label}

        all_bookings = local_db.get_bookings()
        bookings = [b for b in all_bookings if start_date <= (b.get("appointment_date") or "") < end_date]

        archive_data = {
            "archive_month": month_label,
            "period_start": start_date,
            "period_end_exclusive": end_date,
            "created_at": cairo_now().isoformat(),
            "count": len(bookings),
            "bookings": bookings,
        }
        temp_file = archive_file.with_suffix(".tmp")
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(archive_data, f, ensure_ascii=False, indent=2)
        temp_file.replace(archive_file)
        safe_print(f"[ARCHIVE] Saved {len(bookings)} bookings for {month_label}")
        return {"created": True, "file": str(archive_file), "month": month_label, "count": len(bookings)}
    except Exception as e:
        safe_print(f"[ARCHIVE ERROR] {e}")
        return {"created": False, "error": str(e)}


def update_backup_file():
    """نسخة احتياطية كاملة (JSON) من الحالة المحلية الحالية (SQLite) - تُستخدم عند
    الطلب اليدوي فقط، مش بعد كل عملية حجز عادية."""
    try:
        archive_previous_month_if_needed()
        tables = {
            "bookings": local_db.get_bookings(),
            "scan_types": local_db.get_scan_types_with_areas(),
            "scan_areas": [],
        }
        offline_store.write_cache_full(tables)
        safe_print(f"[BACKUP] Full refresh - {cairo_now().strftime('%H:%M:%S')}")
    except Exception as e:
        safe_print(f"[BACKUP ERROR] {e}")


@router.get("/scan-types", response_model=List[ScanType])
def get_scan_types():
    return local_db.get_scan_types_with_areas()


@router.get("/doctors")
def get_doctors():
    return local_db.get_doctors()


@router.post("/bookings")
def create_booking(booking: BookingCreate):
    day_name = booking.day_name or get_day_name(booking.appointment_date)
    common = {
        "patient_name": booking.patient_name,
        "patient_phone": booking.patient_phone,
        "patient_age": booking.patient_age,
        "patient_gender": booking.patient_gender,
        "appointment_date": booking.appointment_date,
        "day_name": day_name,
        "doctor_name": booking.doctor_name,
        "patient_source": booking.patient_source,
        "notes": booking.notes,
    }
    scans = [
        {"scan_type_id": s.scan_type_id, "scan_area_id": s.scan_area_id, "scan_name": s.scan_name,
         "scan_area_name": s.scan_area_name, "price": s.price}
        for s in booking.scans
    ]
    try:
        created = local_db.create_booking_group(scans, common)
        return created
    except Exception as e:
        safe_print("Booking error:", e)
        raise HTTPException(status_code=500, detail=str(e))


def _group_bookings(bookings: list) -> list:
    groups = {}
    for booking in bookings:
        group_id = booking.get("booking_group_id")
        if not group_id:
            continue
        if group_id not in groups:
            groups[group_id] = {"booking": booking, "all_scans": []}
        groups[group_id]["all_scans"].append(booking)

    grouped_bookings = []
    for group_id, data in groups.items():
        booking = data["booking"].copy()
        booking["all_scans"] = data["all_scans"]
        booking["total_price"] = sum(float(s.get("price", 0)) for s in data["all_scans"])
        grouped_bookings.append(booking)
    return grouped_bookings


@router.get("/bookings")
def get_bookings(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    scan_type_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    group_by: Optional[bool] = Query(False),
):
    bookings = local_db.get_bookings(date_from, date_to, scan_type_id, status, search, source)
    if group_by:
        return _group_bookings(bookings)
    return bookings


@router.get("/bookings/{booking_id}")
def get_booking(booking_id: int):
    booking = local_db.get_booking_by_id(booking_id)
    if not booking:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    return booking


@router.get("/bookings/group/{group_id}")
def get_booking_group(group_id: int):
    rows = local_db.get_booking_group(group_id)
    if not rows:
        raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")
    return rows


@router.patch("/bookings/group/{group_id}")
def update_booking_group(group_id: int, updates: GroupUpdateRequest):
    try:
        common_dict = {}
        if updates.common:
            common_dict = updates.common.model_dump(exclude_unset=True)
            if "appointment_date" in common_dict:
                common_dict["day_name"] = get_day_name(common_dict["appointment_date"])
            common_dict = {k: v for k, v in common_dict.items() if v is not None}

        if updates.scans is not None:
            rows = local_db.replace_group_scans(group_id, common_dict, updates.scans)
        else:
            rows = local_db.patch_group(group_id, common_dict) if common_dict else local_db.get_booking_group(group_id)

        if not rows:
            raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")

        return rows
    except HTTPException:
        raise
    except Exception as e:
        safe_print("Update error:", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.patch("/bookings/group/{group_id}/cancel")
def cancel_booking_group(group_id: int):
    rows = local_db.patch_group(group_id, {"status": "cancelled"})
    if not rows:
        raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")
    return {"message": "تم إلغاء المجموعة"}


@router.patch("/bookings/{booking_id}/undo-cancel")
def undo_cancel_booking(booking_id: int):
    booking = local_db.get_booking_by_id(booking_id)
    if not booking:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    local_db.patch_group(booking["booking_group_id"], {"status": "confirmed"})
    return {"message": "تم التراجع"}


@router.delete("/bookings/group/{group_id}")
def delete_booking_group(group_id: int):
    count = local_db.delete_group(group_id)
    if not count:
        raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")
    offline_store.remove_rows_by_group("bookings", group_id)
    return {"message": "تم حذف الحجز نهائياً", "deleted": count}


def _compute_new_queue_number(rows_today: list) -> int:
    used = sorted({int(r.get("queue_number")) for r in rows_today
                   if r.get("queue_number") is not None and int(r.get("queue_number")) > 0})
    new_queue_number = 1
    for number in used:
        if number == new_queue_number:
            new_queue_number += 1
        elif number > new_queue_number:
            break
    return new_queue_number


@router.patch("/bookings/{booking_id}/checkin")
def check_in_booking(booking_id: int):
    booking = local_db.get_booking_by_id(booking_id)
    if not booking:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")

    existing_queue = booking.get("queue_number")
    group_id = booking["booking_group_id"]

    if existing_queue:
        new_queue_number = int(existing_queue)
        now = booking.get("check_in_time") or cairo_now().isoformat()
    else:
        today = cairo_now().strftime("%Y-%m-%d")
        rows_today = local_db.get_bookings(date_from=today, date_to=today)
        new_queue_number = _compute_new_queue_number(rows_today)
        now = cairo_now().isoformat()

    local_db.patch_group(group_id, {"is_checked_in": 1, "check_in_time": now, "queue_number": new_queue_number})
    return {"message": "تم", "queue_number": new_queue_number, "check_in_time": now}


@router.patch("/bookings/{booking_id}/undo-checkin")
def undo_check_in(booking_id: int):
    booking = local_db.get_booking_by_id(booking_id)
    if not booking:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    local_db.patch_group(booking["booking_group_id"], {"is_checked_in": 0})
    return {"message": "تم التراجع"}


@router.patch("/bookings/{booking_id}/finish")
def finish_booking(booking_id: int):
    booking = local_db.get_booking_by_id(booking_id)
    if not booking:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    local_db.patch_group(booking["booking_group_id"], {"is_finished": 1})
    return {"message": "تم"}


@router.patch("/bookings/{booking_id}/undo-finish")
def undo_finish(booking_id: int):
    booking = local_db.get_booking_by_id(booking_id)
    if not booking:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    local_db.patch_group(booking["booking_group_id"], {"is_finished": 0})
    return {"message": "تم التراجع"}


@router.patch("/bookings/group/{group_id}/queue-number")
def update_queue_number(group_id: int, queue_number: int = Query(..., description="رقم الدور الجديد")):
    if queue_number < 1:
        raise HTTPException(status_code=400, detail="رقم الدور غير صحيح")

    existing = local_db.get_booking_group(group_id)
    if not existing:
        raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")

    date_ = existing[0].get("appointment_date")
    same_day = local_db.get_bookings(date_from=date_, date_to=date_)
    conflict = [r for r in same_day if r.get("is_checked_in") and r.get("queue_number") == queue_number
                and r.get("booking_group_id") != group_id]
    if conflict:
        raise HTTPException(status_code=400, detail="رقم الدور ده متاخد بالفعل")

    local_db.patch_group(group_id, {"queue_number": queue_number})
    return {"message": "تم تعديل رقم الدور", "queue_number": queue_number}


@router.get("/stats", response_model=StatsResponse)
def get_stats():
    today = cairo_now().strftime("%Y-%m-%d")
    tomorrow = (cairo_now() + timedelta(days=1)).strftime("%Y-%m-%d")

    rows = local_db.get_bookings()
    unique_groups = {b["booking_group_id"] for b in rows if b.get("booking_group_id")}
    total = len(unique_groups)

    today_rows = [b for b in rows if b.get("appointment_date") == today and b.get("status") != "cancelled"]
    today_groups = {b["booking_group_id"] for b in today_rows if b.get("booking_group_id")}
    today_count = len(today_groups)
    revenue = sum(float(b.get("price", 0)) for b in today_rows)

    pending = len([b for b in rows if b.get("status") == "pending"])
    waiting = len([b for b in today_rows if b.get("is_checked_in") and not b.get("is_finished")])

    future_rows = [b for b in rows if (b.get("appointment_date") or "") >= tomorrow and b.get("status") != "cancelled"]
    future_groups = {b["booking_group_id"] for b in future_rows if b.get("booking_group_id")}
    future_bookings = len(future_groups)

    return {"total": total, "today_count": today_count, "revenue_today": revenue, "pending": pending,
            "waiting": waiting, "checked_in": waiting, "future_bookings": future_bookings}


@router.get("/sync-status")
def sync_status():
    return {
        "online": database.check_online(),
        "pending_count": len(local_db.get_pending_rows()),
        "first_run_completed": local_db.meta_get("first_run_completed") == "1",
        "unresolved_conflicts": len(local_db.get_unresolved_conflicts()),
    }


@router.post("/sync-now")
def sync_now():
    import sync_manager
    return sync_manager.sync_once()


@router.get("/export/csv")
def export_csv(date_from: Optional[str] = Query(None), date_to: Optional[str] = Query(None)):
    bookings = local_db.get_bookings(date_from=date_from, date_to=date_to)
    bookings.sort(key=lambda b: b.get("booking_group_id", 0), reverse=True)

    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output)
    writer.writerow(["رقم الحجز", "مجموعة الحجز", "اسم المريض", "التليفون", "السن", "النوع", "الأشعة", "المنطقة", "سعر الأشعة", "اليوم", "التاريخ", "الدكتور", "مصدر المريض", "ملاحظات", "الحالة"])
    for b in bookings:
        writer.writerow([
            b["id"], b.get("booking_group_id", "-"), b["patient_name"], b["patient_phone"], b["patient_age"],
            b["patient_gender"], b["scan_name"], b.get("scan_area_name", "-"), b["price"],
            b.get("day_name", "-"), b["appointment_date"], b.get("doctor_name", "-"),
            b.get("patient_source", "-"), b.get("notes", "-"), b["status"],
        ])
    return Response(content=output.getvalue(), media_type="text/csv; charset=utf-8",
                     headers={"Content-Disposition": f"attachment; filename=report_{cairo_now().strftime('%Y-%m-%d')}.csv"})


@router.post("/backup/create")
async def create_backup_api():
    try:
        update_backup_file()
        backup_file = BACKUP_DIR / "latest_backup.json"
        with open(backup_file, "r", encoding="utf-8") as f:
            backup_data = json.load(f)
        total_records = sum(len(data) for data in backup_data.get("tables", {}).values())
        return {"message": "تم عمل Backup بنجاح", "file": str(backup_file), "count": total_records}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/backup/download")
async def download_backup_api():
    try:
        update_backup_file()
        backup_file = BACKUP_DIR / "latest_backup.json"
        return FileResponse(backup_file, media_type="application/json", filename=f"backup_{cairo_now().strftime('%Y-%m-%d')}.json")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/backup/cleanup")
async def cleanup_old_backups_api():
    try:
        backup_file = BACKUP_DIR / "latest_backup.json"
        deleted_count = 0
        if backup_file.exists():
            cutoff_date = cairo_now().timestamp() - (30 * 24 * 60 * 60)
            if backup_file.stat().st_mtime < cutoff_date:
                backup_file.unlink()
                deleted_count = 1
        return {"message": "تم التنظيف بنجاح", "deleted": deleted_count, "monthly_archives_preserved": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
