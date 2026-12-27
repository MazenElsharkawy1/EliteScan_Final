from fastapi import APIRouter, HTTPException, Query
from typing import List, Optional
from datetime import datetime, timedelta, timezone
import csv, io, os, json, time
from fastapi.responses import Response, FileResponse
from pathlib import Path
from database import get_db
from schemas import (
    BookingCreate, BookingResponse, BookingUpdate, 
    StatsResponse, ScanType, ScanArea, GroupUpdateRequest
)

router = APIRouter(prefix="/api", tags=["Elite Center"])

# ============================================
# توقيت مصر (Africa/Cairo)
# ============================================
try:
    from zoneinfo import ZoneInfo
    CAIRO_TZ = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO_TZ = timezone(timedelta(hours=3))

def cairo_now():
    return datetime.now(CAIRO_TZ)


# ============================================
# إعدادات الـ Backup
# ============================================
BACKUP_DIR = Path("backups")
BACKUP_DIR.mkdir(exist_ok=True)

# أرشيف شهري دائم — لا يتم حذفه تلقائياً
MONTHLY_ARCHIVE_DIR = BACKUP_DIR / "monthly_archives"
MONTHLY_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

ARABIC_DAYS = {0: "الإثنين", 1: "الثلاثاء", 2: "الأربعاء", 3: "الخميس", 4: "الجمعة", 5: "السبت", 6: "الأحد"}

def get_day_name(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return ARABIC_DAYS[dt.weekday()]
    except:
        return ""

def get_previous_month_range():
    """إرجاع بداية ونهاية الشهر السابق حسب توقيت مصر."""
    now = cairo_now()
    first_current = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if first_current.month == 1:
        previous_year = first_current.year - 1
        previous_month = 12
    else:
        previous_year = first_current.year
        previous_month = first_current.month - 1

    start = f"{previous_year:04d}-{previous_month:02d}-01"
    end = first_current.strftime("%Y-%m-%d")
    label = f"{previous_year:04d}-{previous_month:02d}"
    return start, end, label


def fetch_bookings_for_month(db, start_date, end_date):
    """جلب كل حجوزات الشهر مع pagination لتجنب حد Supabase."""
    all_bookings = []
    page_size = 1000
    offset = 0

    while True:
        response = (
            db.table("bookings")
            .select("*")
            .gte("appointment_date", start_date)
            .lt("appointment_date", end_date)
            .order("id")
            .range(offset, offset + page_size - 1)
            .execute()
        )

        rows = response.data or []
        all_bookings.extend(rows)

        if len(rows) < page_size:
            break
        offset += page_size

    return all_bookings


def archive_previous_month_if_needed():
    """
    يحفظ حجوزات الشهر السابق في ملف JSON مرة واحدة فقط.
    لا يحذف أي بيانات من Supabase.
    """
    try:
        db = get_db()
        start_date, end_date, month_label = get_previous_month_range()
        archive_file = MONTHLY_ARCHIVE_DIR / f"bookings_{month_label}.json"

        # لو الأرشيف موجود بالفعل، لا نعيد إنشاؤه ولا نغيره.
        if archive_file.exists():
            return {
                "created": False,
                "file": str(archive_file),
                "month": month_label,
                "count": None
            }

        bookings = fetch_bookings_for_month(db, start_date, end_date)

        archive_data = {
            "archive_month": month_label,
            "period_start": start_date,
            "period_end_exclusive": end_date,
            "created_at": cairo_now().isoformat(),
            "count": len(bookings),
            "bookings": bookings
        }

        temp_file = archive_file.with_suffix(".tmp")
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(archive_data, f, ensure_ascii=False, indent=2)
        temp_file.replace(archive_file)

        print(f"[ARCHIVE] Saved {len(bookings)} bookings for {month_label}")
        return {
            "created": True,
            "file": str(archive_file),
            "month": month_label,
            "count": len(bookings)
        }

    except Exception as e:
        # فشل الأرشيف لا يمنع الحجز أو تحديث الـ backup.
        print(f"[ARCHIVE ERROR] {e}")
        return {"created": False, "error": str(e)}


def update_backup_file():
    """تحديث latest_backup مع التأكد من إنشاء أرشيف الشهر السابق عند الحاجة."""
    try:
        # يتم فحص الأرشيف في كل عملية backup، والملف لا يُنشأ إلا مرة واحدة.
        archive_previous_month_if_needed()

        db = get_db()

        backup_data = {
            "last_updated": cairo_now().strftime("%Y-%m-%d %H:%M:%S"),
            "tables": {}
        }
        
        for table_name in ["bookings", "scan_types", "scan_areas"]:
            response = db.table(table_name).select("*").execute()
            backup_data["tables"][table_name] = response.data
        
        backup_file = BACKUP_DIR / "latest_backup.json"
        
        with open(backup_file, "w", encoding="utf-8") as f:
            json.dump(backup_data, f, ensure_ascii=False, indent=2)
        
        print(f"[BACKUP] Updated - {cairo_now().strftime('%H:%M:%S')}")
        
    except Exception as e:
        print(f"[BACKUP ERROR] {e}")

# ============================================
# Scan Types
# ============================================
@router.get("/scan-types", response_model=List[ScanType])
def get_scan_types():
    db = get_db()
    types_result = db.table("scan_types").select("*").eq("is_active", True).order("name").execute()
    scan_types = types_result.data
    for scan_type in scan_types:
        areas_result = db.table("scan_areas").select("*").eq("scan_type_id", scan_type["id"]).eq("is_active", True).order("price").execute()
        scan_type["areas"] = areas_result.data
    return scan_types

# ============================================
# Bookings - Create
# ============================================
@router.post("/bookings")
def create_booking(booking: BookingCreate):
    db = get_db()
    try:
        print("📥 Received booking data:")
        print(f"  patient_name: {booking.patient_name}")
        print(f"  patient_phone: {booking.patient_phone}")
        print(f"  patient_age: {booking.patient_age}")
        print(f"  doctor_name: {booking.doctor_name}")
        print(f"  scans count: {len(booking.scans)}")
        
        existing_groups = db.table("bookings").select("booking_group_id").order("booking_group_id", desc=True).limit(1).execute()
        last_group_id = (existing_groups.data[0].get("booking_group_id") or 0) if existing_groups.data else 0
        new_group_id = int(last_group_id) + 1 if int(last_group_id or 0) > 0 else int(time.time() * 1000) % 1000000
        
        created_bookings = []
        day_name = booking.day_name or get_day_name(booking.appointment_date)
        
        for scan in booking.scans:
            booking_dict = {
                "patient_name": booking.patient_name,
                "patient_phone": booking.patient_phone,
                "patient_age": booking.patient_age,
                "patient_gender": booking.patient_gender,
                "scan_type_id": scan.scan_type_id,
                "scan_area_id": scan.scan_area_id,
                "scan_name": scan.scan_name,
                "scan_area_name": scan.scan_area_name,
                "appointment_date": booking.appointment_date,
                "day_name": day_name,
                "price": float(scan.price),
                "doctor_name": booking.doctor_name,
                "patient_source": booking.patient_source,
                "notes": booking.notes,
                "booking_group_id": new_group_id
            }
            
            result = db.table("bookings").insert(booking_dict).execute()
            if result.data:
                created_bookings.append(result.data[0])
        
        # تحديث الـ backup
        update_backup_file()
        
        return created_bookings
    except Exception as e:
        print("Booking error:", e)
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# Bookings - Get (مع group_by)
# ============================================
@router.get("/bookings")
def get_bookings(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    scan_type_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    group_by: Optional[bool] = Query(False)
):
    db = get_db()
    query = db.table("bookings").select("*")
    
    if date_from: query = query.gte("appointment_date", date_from)
    if date_to: query = query.lte("appointment_date", date_to)
    if scan_type_id: query = query.eq("scan_type_id", scan_type_id)
    if status: query = query.eq("status", status)
    if source: query = query.eq("patient_source", source)
    
    if search:
        search_term = f"%{search}%"
        query = query.or_(
            f"patient_name.ilike.{search_term},"
            f"patient_phone.ilike.{search_term},"
            f"scan_name.ilike.{search_term},"
            f"scan_area_name.ilike.{search_term},"
            f"doctor_name.ilike.{search_term},"
            f"notes.ilike.{search_term}"
        )
    
    result = query.order("id", desc=True).execute()
    bookings = result.data
    
    if group_by:
        groups = {}
        for booking in bookings:
            group_id = booking.get("booking_group_id")
            if not group_id:
                continue
            
            if group_id not in groups:
                groups[group_id] = {
                    "booking": booking,
                    "all_scans": []
                }
            groups[group_id]["all_scans"].append(booking)
        
        grouped_bookings = []
        for group_id, data in groups.items():
            booking = data["booking"].copy()
            booking["all_scans"] = data["all_scans"]
            booking["total_price"] = sum(float(s.get("price", 0)) for s in data["all_scans"])
            grouped_bookings.append(booking)
        
        return grouped_bookings
    
    return bookings

# ============================================
# Bookings - Get Single
# ============================================
@router.get("/bookings/{booking_id}")
def get_booking(booking_id: int):
    db = get_db()
    result = db.table("bookings").select("*").eq("id", booking_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    return result.data[0]

# ============================================
# Bookings - Get Group
# ============================================
@router.get("/bookings/group/{group_id}")
def get_booking_group(group_id: int):
    db = get_db()
    result = db.table("bookings").select("*").eq("booking_group_id", group_id).order("id").execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")
    return result.data

# ============================================
# Bookings - Update Group
# ============================================
@router.patch("/bookings/group/{group_id}")
def update_booking_group(group_id: int, updates: GroupUpdateRequest):
    db = get_db()
    try:
        if updates.common:
            common_dict = updates.common.model_dump(exclude_unset=True)
            if "appointment_date" in common_dict:
                common_dict["day_name"] = get_day_name(common_dict["appointment_date"])
            common_dict = {k: v for k, v in common_dict.items() if v is not None}
            if common_dict:
                db.table("bookings").update(common_dict).eq("booking_group_id", group_id).execute()
        
        if updates.scans is not None:
            existing_rows = db.table("bookings").select("queue_number,is_checked_in,check_in_time,is_finished").eq("booking_group_id", group_id).order("id").execute()
            preserved = existing_rows.data[0] if existing_rows.data else {}
            db.table("bookings").delete().eq("booking_group_id", group_id).execute()
            
            if updates.scans:
                for scan_data in updates.scans:
                    scan_dict = {
                        "booking_group_id": group_id,
                        "scan_type_id": scan_data.get("scan_type_id"),
                        "scan_area_id": scan_data.get("scan_area_id"),
                        "scan_name": scan_data.get("scan_name"),
                        "scan_area_name": scan_data.get("scan_area_name"),
                        "price": float(scan_data.get("price", 0) or 0),
                        "queue_number": scan_data.get("queue_number"),
                        "is_checked_in": preserved.get("is_checked_in", False),
                        "check_in_time": preserved.get("check_in_time"),
                        "is_finished": preserved.get("is_finished", False)
                    }
                    
                    if updates.common:
                        common_data = updates.common.model_dump(exclude_unset=True)
                        scan_dict.update({k: v for k, v in common_data.items() if v is not None})
                    if scan_dict.get("queue_number") is None:
                        scan_dict["queue_number"] = preserved.get("queue_number")
                    db.table("bookings").insert(scan_dict).execute()
        
        result = db.table("bookings").select("*").eq("booking_group_id", group_id).order("id").execute()
        
        # تحديث الـ backup
        update_backup_file()
        
        return result.data
    except Exception as e:
        print("Update error:", e)
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# Bookings - Cancel Group
# ============================================
@router.patch("/bookings/group/{group_id}/cancel")
def cancel_booking_group(group_id: int):
    db = get_db()
    result = db.table("bookings").update({"status": "cancelled"}).eq("booking_group_id", group_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")
    
    # تحديث الـ backup
    update_backup_file()
    
    return {"message": "تم إلغاء المجموعة"}

# ============================================
# Bookings - Delete Group
# ============================================
@router.delete("/bookings/group/{group_id}")
def delete_booking_group(group_id: int):
    """حذف مجموعة الحجز بالكامل من قاعدة البيانات."""
    db = get_db()
    try:
        existing = db.table("bookings").select("id").eq("booking_group_id", group_id).execute()
        if not existing.data:
            raise HTTPException(status_code=404, detail="مجموعة الحجز غير موجودة")
        result = db.table("bookings").delete().eq("booking_group_id", group_id).execute()
        update_backup_file()
        return {"message": "تم حذف الحجز نهائياً", "deleted": len(result.data or existing.data)}
    except HTTPException:
        raise
    except Exception as e:
        print("Delete error:", e)
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# Bookings - Undo Cancel
# ============================================
@router.patch("/bookings/{booking_id}/undo-cancel")
def undo_cancel_booking(booking_id: int):
    db = get_db()
    booking = db.table("bookings").select("*").eq("id", booking_id).execute()
    if not booking.data:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    
    group_id = booking.data[0].get("booking_group_id")
    if group_id:
        result = db.table("bookings").update({"status": "confirmed"}).eq("booking_group_id", group_id).execute()
    else:
        result = db.table("bookings").update({"status": "confirmed"}).eq("id", booking_id).execute()
    
    # تحديث الـ backup
    update_backup_file()
    
    return {"message": "تم التراجع"}

# ============================================
# Bookings - Check-in
# ============================================
@router.patch("/bookings/{booking_id}/checkin")
def check_in_booking(booking_id: int):
    db = get_db()
    booking_check = db.table("bookings").select("*").eq("id", booking_id).execute()
    if not booking_check.data:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")

    booking = booking_check.data[0]
    existing_queue = booking.get("queue_number")
    group_id = booking.get("booking_group_id")

    # لو الحالة أخذت رقم قبل كده، لا نغيره عند التعديل أو إعادة التسجيل.
    if existing_queue:
        new_queue_number = int(existing_queue)
        now = booking.get("check_in_time") or cairo_now().isoformat()
    else:
        today = cairo_now().strftime("%Y-%m-%d")
        rows = db.table("bookings").select("queue_number").eq("appointment_date", today).execute()
        used = sorted({int(r.get("queue_number")) for r in rows.data if r.get("queue_number") is not None and int(r.get("queue_number")) > 0})
        new_queue_number = 1
        for number in used:
            if number == new_queue_number:
                new_queue_number += 1
            elif number > new_queue_number:
                break
        now = cairo_now().isoformat()

    payload = {
        "is_checked_in": True,
        "check_in_time": now,
        "queue_number": new_queue_number
    }
    if group_id:
        result = db.table("bookings").update(payload).eq("booking_group_id", group_id).execute()
    else:
        result = db.table("bookings").update(payload).eq("id", booking_id).execute()

    update_backup_file()
    return {"message": "تم", "queue_number": new_queue_number, "check_in_time": now}

# ============================================
# Bookings - Undo Check-in
# ============================================
@router.patch("/bookings/{booking_id}/undo-checkin")
def undo_check_in(booking_id: int):
    db = get_db()
    booking = db.table("bookings").select("*").eq("id", booking_id).execute()
    if not booking.data:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    
    group_id = booking.data[0].get("booking_group_id")
    if group_id:
        result = db.table("bookings").update({"is_checked_in": False}).eq("booking_group_id", group_id).execute()
    else:
        result = db.table("bookings").update({"is_checked_in": False}).eq("id", booking_id).execute()
    
    # تحديث الـ backup
    update_backup_file()
    
    return {"message": "تم التراجع"}

# ============================================
# Bookings - Finish
# ============================================
@router.patch("/bookings/{booking_id}/finish")
def finish_booking(booking_id: int):
    db = get_db()
    booking = db.table("bookings").select("*").eq("id", booking_id).execute()
    if not booking.data:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    
    group_id = booking.data[0].get("booking_group_id")
    if group_id:
        result = db.table("bookings").update({"is_finished": True}).eq("booking_group_id", group_id).execute()
    else:
        result = db.table("bookings").update({"is_finished": True}).eq("id", booking_id).execute()
    
    # تحديث الـ backup
    update_backup_file()
    
    return {"message": "تم"}

# ============================================
# Bookings - Undo Finish
# ============================================
@router.patch("/bookings/{booking_id}/undo-finish")
def undo_finish(booking_id: int):
    db = get_db()
    booking = db.table("bookings").select("*").eq("id", booking_id).execute()
    if not booking.data:
        raise HTTPException(status_code=404, detail="الحجز غير موجود")
    
    group_id = booking.data[0].get("booking_group_id")
    if group_id:
        result = db.table("bookings").update({"is_finished": False}).eq("booking_group_id", group_id).execute()
    else:
        result = db.table("bookings").update({"is_finished": False}).eq("id", booking_id).execute()
    
    # تحديث الـ backup
    update_backup_file()
    
    return {"message": "تم التراجع"}

# ============================================
# Stats
# ============================================
@router.get("/stats", response_model=StatsResponse)
def get_stats():
    db = get_db()
    today = cairo_now().strftime("%Y-%m-%d")
    tomorrow = (cairo_now() + timedelta(days=1)).strftime("%Y-%m-%d")
    
    all_bookings = db.table("bookings").select("booking_group_id").execute()
    unique_groups = set(b["booking_group_id"] for b in all_bookings.data if b.get("booking_group_id"))
    total = len(unique_groups)
    
    today_bookings = db.table("bookings").select("*").eq("appointment_date", today).neq("status", "cancelled").execute()
    today_groups = set(b["booking_group_id"] for b in today_bookings.data if b.get("booking_group_id"))
    today_count = len(today_groups)
    
    revenue = sum(float(b["price"]) for b in today_bookings.data)
    
    pending = db.table("bookings").select("id", count="exact").eq("status", "pending").execute().count
    waiting = db.table("bookings").select("id", count="exact").eq("appointment_date", today).eq("is_checked_in", True).eq("is_finished", False).execute().count
    
    future_bookings_data = db.table("bookings").select("*").gte("appointment_date", tomorrow).neq("status", "cancelled").execute()
    future_groups = set(b["booking_group_id"] for b in future_bookings_data.data if b.get("booking_group_id"))
    future_bookings = len(future_groups)
    
    return {"total": total, "today_count": today_count, "revenue_today": revenue, "pending": pending, "waiting": waiting, "checked_in": waiting, "future_bookings": future_bookings}

# ============================================
# Export CSV
# ============================================
@router.get("/export/csv")
def export_csv(date_from: Optional[str] = Query(None), date_to: Optional[str] = Query(None)):
    db = get_db()
    query = db.table("bookings").select("*")
    if date_from: query = query.gte("appointment_date", date_from)
    if date_to: query = query.lte("appointment_date", date_to)
    result = query.order("booking_group_id", desc=True).execute()
    bookings = result.data
    
    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output)
    writer.writerow(["رقم الحجز", "مجموعة الحجز", "اسم المريض", "التليفون", "السن", "النوع", "الأشعة", "المنطقة", "سعر الأشعة", "اليوم", "التاريخ", "الدكتور", "مصدر المريض", "ملاحظات", "الحالة"])
    
    for b in bookings:
        writer.writerow([
            b["id"], b.get("booking_group_id", "-"), b["patient_name"], b["patient_phone"], b["patient_age"], 
            b["patient_gender"], b["scan_name"], b.get("scan_area_name", "-"), b["price"],
            b.get("day_name", "-"), b["appointment_date"],
            b.get("doctor_name", "-"), b.get("patient_source", "-"),
            b.get("notes", "-"), b["status"]
        ])
    
    return Response(content=output.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename=report_{cairo_now().strftime('%Y-%m-%d')}.csv"})

# ============================================
# Backup API Endpoints
# ============================================
@router.post("/backup/create")
async def create_backup_api():
    """API لعمل backup"""
    try:
        update_backup_file()
        backup_file = BACKUP_DIR / "latest_backup.json"
        
        with open(backup_file, "r", encoding="utf-8") as f:
            backup_data = json.load(f)
        
        total_records = sum(len(data) for data in backup_data.get("tables", {}).values())
        
        return {
            "message": "تم عمل Backup بنجاح",
            "file": str(backup_file),
            "count": total_records
        }
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/backup/download")
async def download_backup_api():
    """تحميل backup"""
    try:
        update_backup_file()
        backup_file = BACKUP_DIR / "latest_backup.json"
        
        return FileResponse(
            backup_file,
            media_type="application/json",
            filename=f"backup_{cairo_now().strftime('%Y-%m-%d')}.json"
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/backup/cleanup")
async def cleanup_old_backups_api():
    """تنظيف latest_backup فقط إذا كان قديماً — الأرشيفات الشهرية لا تُحذف أبداً."""
    try:
        backup_file = BACKUP_DIR / "latest_backup.json"
        deleted_count = 0

        if backup_file.exists():
            cutoff_date = cairo_now().timestamp() - (30 * 24 * 60 * 60)
            if backup_file.stat().st_mtime < cutoff_date:
                backup_file.unlink()
                deleted_count = 1

        return {
            "message": "تم التنظيف بنجاح",
            "deleted": deleted_count,
            "monthly_archives_preserved": True
        }
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
