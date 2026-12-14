-- Door check-in: staff scan the ticket QR (CINEBOOK:<booking_ref>) and the booking is marked admitted once.
BEGIN;

ALTER TABLE bookings
    ADD COLUMN IF NOT EXISTS checked_in_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS checked_in_by BIGINT REFERENCES admin_users(id) ON DELETE SET NULL;

COMMIT;
