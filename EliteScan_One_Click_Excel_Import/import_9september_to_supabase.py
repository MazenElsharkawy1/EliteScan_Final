"""
EliteScan - One-click Excel -> Supabase importer
=================================================

Put this file in C:\\elitescan beside:
    - database.py
    - 9سبتمبر.xlsx

Then double-click this Python file (or run it with Python).
It will:
    1) Read 9سبتمبر.xlsx
    2) Show a confirmation
    3) Insert the old records into Supabase
    4) NEVER delete existing Supabase records
    5) Skip exact duplicates
    6) Keep multiple scans of the same old Patient ID in one booking_group_id

The script uses your existing EliteScan database.py, so your existing
SUPABASE_URL / SUPABASE_KEY configuration is reused.

Important:
- This workbook is treated as September 2020 based on its day labels.
- Run a backup before importing.
"""

from pathlib import Path
from datetime import date
import re
import sys

import pandas as pd

try:
    from database import get_db
except Exception as e:
    print("ERROR: Could not import EliteScan database.py")
    print(e)
    input("\nPress Enter to close...")
    raise SystemExit(1)


BASE_DIR = Path(__file__).resolve().parent
EXCEL_FILE = BASE_DIR / "9سبتمبر.xlsx"

YEAR = 2020
MONTH = 9

DAY_NAMES = {
    1: "الثلاثاء",
    2: "الأربعاء",
    3: "الخميس",
    4: "الجمعة",
    5: "السبت",
    6: "الأحد",
    7: "الاثنين",
    8: "الثلاثاء",
    9: "الأربعاء",
    10: "الخميس",
    11: "الجمعة",
    12: "السبت",
    13: "الأحد",
    14: "الاثنين",
    15: "الثلاثاء",
    16: "الأربعاء",
    17: "الخميس",
    18: "الجمعة",
    19: "السبت",
    20: "الأحد",
    21: "الاثنين",
    22: "الثلاثاء",
    23: "الأربعاء",
    24: "الخميس",
    25: "الجمعة",
    26: "السبت",
    27: "الأحد",
    28: "الاثنين",
    29: "الثلاثاء",
    30: "الأربعاء",
}


def clean_text(value):
    if pd.isna(value):
        return ""
    return str(value).strip()


def phone_to_string(value):
    if pd.isna(value):
        return ""

    s = str(value).strip()

    # Excel may turn 01012345678 into 1012345678.0
    if re.fullmatch(r"\d+\.0", s):
        s = s[:-2]

    digits = re.sub(r"\D", "", s)

    if not digits:
        return ""

    # Egypt international format: 2010xxxxxxx -> 010xxxxxxx
    if digits.startswith("20") and len(digits) == 12:
        return "0" + digits[2:]

    # Local Egyptian mobile number without leading zero
    if len(digits) == 10 and digits.startswith("1"):
        return "0" + digits

    return digits


def get_day_map():
    # Patient ID blocks as represented by the workbook's day labels.
    blocks = [
        (1, 1, 10),
        (3, 11, 16),
        (5, 17, 25),
        (6, 26, 36),
        (7, 37, 46),
        (9, 47, 55),
        (10, 56, 57),
        (13, 58, 64),
    ]

    result = {}
    for day, start_id, end_id in blocks:
        for patient_id in range(start_id, end_id + 1):
            result[patient_id] = day
    return result


def detect_scan_type(description):
    d = clean_text(description).lower().replace(" ", "")

    if "ct" in d:
        return "ct"

    if any(x in d for x in [
        "echo", "ecg", "4d", "5d", "breast",
        "ultrasound", "سونار", "تليفزي"
    ]):
        return "ultrasound"

    if "doppler" in d or "دوبلر" in d:
        return "doppler"

    return "xray"


def read_excel():
    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Excel file not found:\n{EXCEL_FILE}\n\n"
            "Put 9سبتمبر.xlsx beside this Python file."
        )

    df = pd.read_excel(EXCEL_FILE, sheet_name="patient list", header=2)

    required = {
        "Patient ID",
        "Name",
        "Description",
        "Price",
        "Age",
        "Telephone No.",
        "Physican",
    }

    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Missing Excel columns: {sorted(missing)}")

    day_map = get_day_map()
    rows = []

    for _, r in df.iterrows():
        name = clean_text(r["Name"])
        if not name:
            continue

        try:
            patient_id = int(float(r["Patient ID"]))
        except Exception:
            continue

        if patient_id not in day_map:
            raise ValueError(
                f"Cannot determine date for Patient ID {patient_id}"
            )

        age = None
        if not pd.isna(r["Age"]):
            try:
                age = int(float(r["Age"]))
            except Exception:
                pass

        price = 0.0
        if not pd.isna(r["Price"]):
            try:
                price = float(r["Price"])
            except Exception:
                pass

        description = clean_text(r["Description"])

        rows.append({
            "old_patient_id": patient_id,
            "patient_name": name,
            "patient_phone": phone_to_string(r["Telephone No."]),
            "patient_age": age,
            "patient_gender": "غير محدد",
            "appointment_date": date(
                YEAR, MONTH, day_map[patient_id]
            ).isoformat(),
            "day_name": DAY_NAMES[day_map[patient_id]],
            "doctor_name": clean_text(r["Physican"]),
            "scan_name": description or "فحص قديم",
            "scan_type_id": detect_scan_type(description),
            "scan_area_id": None,
            "scan_area_name": "",
            "price": price,
        })

    return rows


def get_existing_keys(db):
    response = db.table("bookings").select(
        "patient_name,appointment_date,scan_name,price"
    ).execute()

    keys = set()

    for row in response.data or []:
        try:
            price = round(float(row.get("price") or 0), 2)
        except Exception:
            price = 0.0

        keys.add((
            clean_text(row.get("patient_name")),
            clean_text(row.get("appointment_date")),
            clean_text(row.get("scan_name")).lower(),
            price,
        ))

    return keys


def row_key(row):
    return (
        row["patient_name"],
        row["appointment_date"],
        row["scan_name"].lower(),
        round(float(row["price"] or 0), 2),
    )


def get_next_group_id(db):
    try:
        response = (
            db.table("bookings")
            .select("booking_group_id")
            .order("booking_group_id", desc=True)
            .limit(1)
            .execute()
        )

        if response.data:
            value = response.data[0].get("booking_group_id")
            if value is not None:
                return max(900000, int(value) + 1)
    except Exception:
        pass

    return 900000


def insert_rows(rows):
    db = get_db()
    existing = get_existing_keys(db)
    next_group_id = get_next_group_id(db)

    group_ids = {}
    imported = 0
    skipped = 0

    for row in rows:
        key = row_key(row)

        if key in existing:
            skipped += 1
            continue

        old_patient_id = row["old_patient_id"]

        if old_patient_id not in group_ids:
            group_ids[old_patient_id] = next_group_id
            next_group_id += 1

        payload = {
            "patient_name": row["patient_name"],
            "patient_phone": row["patient_phone"],
            "patient_age": row["patient_age"],
            "patient_gender": row["patient_gender"],
            "scan_type_id": row["scan_type_id"],
            "scan_area_id": row["scan_area_id"],
            "scan_name": row["scan_name"],
            "scan_area_name": row["scan_area_name"],
            "doctor_name": row["doctor_name"],
            "notes": (
                "Imported from 9سبتمبر.xlsx | "
                f"Old Patient ID: {old_patient_id}"
            ),
            "appointment_date": row["appointment_date"],
            "day_name": row["day_name"],
            "price": row["price"],
            "status": "completed",
            "queue_number": None,
            "is_checked_in": False,
            "is_finished": True,
            "check_in_time": None,
            "booking_group_id": group_ids[old_patient_id],
            "patient_source": "old_excel",
        }

        try:
            result = db.table("bookings").insert(payload).execute()
        except Exception as e:
            print(
                f"\nERROR inserting patient: {row['patient_name']}\n{e}"
            )
            raise

        if not result.data:
            raise RuntimeError(
                f"Supabase did not return inserted data for "
                f"{row['patient_name']}"
            )

        existing.add(key)
        imported += 1

        print(
            f"[{imported}] {row['patient_name']} | "
            f"{row['appointment_date']} | "
            f"{row['scan_name']} | {row['price']}"
        )

    return imported, skipped


def main():
    print("=" * 60)
    print("EliteScan - Excel -> Supabase Import")
    print("=" * 60)
    print(f"Excel: {EXCEL_FILE.name}")
    print(f"Period: September {YEAR}")
    print("Existing Supabase data will NOT be deleted.")
    print("Existing duplicate records will be skipped.")
    print()

    try:
        rows = read_excel()
    except Exception as e:
        print("ERROR:", e)
        input("\nPress Enter to close...")
        return

    print(f"Records found in Excel: {len(rows)}")
    print()

    answer = input(
        "Start importing these records into Supabase? "
        "Type YES: "
    ).strip()

    if answer != "YES":
        print("Import cancelled.")
        input("\nPress Enter to close...")
        return

    print("\nConnecting to Supabase...")
    try:
        imported, skipped = insert_rows(rows)
    except Exception as e:
        print("\nIMPORT STOPPED.")
        print("Error:", e)
        input("\nPress Enter to close...")
        return

    print("\n" + "=" * 60)
    print("IMPORT COMPLETED")
    print("=" * 60)
    print(f"Imported: {imported}")
    print(f"Skipped duplicates: {skipped}")
    print("No existing Supabase records were deleted.")
    print("=" * 60)

    input("\nPress Enter to close...")


if __name__ == "__main__":
    main()
