-- ============================================================
-- Migration: add sync support columns to bookings
-- Run this ONCE in the Supabase SQL editor (Dashboard -> SQL Editor).
-- Safe to run on a live table - does not touch/remove existing data.
-- ============================================================

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS client_uuid TEXT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();

UPDATE bookings SET updated_at = now() WHERE updated_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS bookings_client_uuid_key
    ON bookings (client_uuid)
    WHERE client_uuid IS NOT NULL;

CREATE OR REPLACE FUNCTION set_bookings_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_bookings_updated_at ON bookings;
CREATE TRIGGER trg_bookings_updated_at
    BEFORE UPDATE ON bookings
    FOR EACH ROW
    EXECUTE FUNCTION set_bookings_updated_at();
