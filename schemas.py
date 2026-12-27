from pydantic import BaseModel
from typing import Optional, List

class ScanArea(BaseModel):
    id: int
    scan_type_id: str
    area_name: str
    price: float
    is_active: bool = True
    class Config:
        from_attributes = True

class ScanType(BaseModel):
    id: str
    name: str
    category: str = "عام"
    is_active: bool = True
    areas: Optional[List[ScanArea]] = []
    class Config:
        from_attributes = True

class ScanItem(BaseModel):
    scan_type_id: str
    scan_area_id: Optional[int] = None
    scan_name: str
    scan_area_name: Optional[str] = None
    price: float

class BookingCreate(BaseModel):
    patient_name: str
    patient_phone: Optional[str] = None
    patient_age: Optional[int] = None
    patient_gender: str = "ذكر"
    appointment_date: str
    day_name: Optional[str] = ""
    doctor_name: Optional[str] = ""
    patient_source: Optional[str] = "phone"
    notes: Optional[str] = ""
    scans: List[ScanItem]

class BookingResponse(BaseModel):
    id: int
    patient_name: str
    patient_phone: Optional[str] = None
    patient_age: Optional[int] = None
    patient_gender: str
    scan_type_id: str
    scan_area_id: Optional[int] = None
    scan_name: str
    scan_area_name: Optional[str] = None
    appointment_date: str
    day_name: Optional[str] = ""
    price: float
    doctor_name: Optional[str] = ""
    patient_source: Optional[str] = "phone"
    notes: Optional[str] = ""
    status: str
    queue_number: Optional[int] = None
    is_checked_in: Optional[bool] = False
    is_finished: Optional[bool] = False
    check_in_time: Optional[str] = None
    booking_group_id: Optional[int] = None
    created_at: str
    class Config:
        from_attributes = True

class BookingUpdate(BaseModel):
    patient_name: Optional[str] = None
    patient_phone: Optional[str] = None
    patient_age: Optional[int] = None
    patient_gender: Optional[str] = None
    appointment_date: Optional[str] = None
    day_name: Optional[str] = None
    doctor_name: Optional[str] = None
    patient_source: Optional[str] = None
    notes: Optional[str] = None
    queue_number: Optional[int] = None

class ScanUpdate(BaseModel):
    id: Optional[int] = None
    scan_type_id: Optional[str] = None
    scan_area_id: Optional[int] = None
    scan_name: Optional[str] = None
    scan_area_name: Optional[str] = None
    price: Optional[float] = None

class GroupUpdateRequest(BaseModel):
    common: Optional[BookingUpdate] = None
    scans: Optional[List[dict]] = None

class StatsResponse(BaseModel):
    total: int
    today_count: int
    revenue_today: float
    pending: int
    waiting: int = 0
    checked_in: int = 0
    future_bookings: int = 0