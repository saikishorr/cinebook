-- Online payments (Easebuzz), refunds, hold ownership and a payment deadline on bookings.
BEGIN;

-- 1. A booking waits for payment until payment_expires_at; its seats stay reserved until then.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_expires_at TIMESTAMPTZ;
-- The seats and prices that were sold, kept so a late payment can restore them after expiry.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS seat_snapshot JSONB;
-- NULL = nothing to refund, PENDING = refund queued, INITIATED = accepted by the gateway, FAILED = needs staff.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS refund_status TEXT;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_refund_status_check;
ALTER TABLE bookings ADD CONSTRAINT bookings_refund_status_check
    CHECK (refund_status IS NULL OR refund_status IN ('PENDING', 'INITIATED', 'FAILED', 'NOT_REQUIRED'));
CREATE INDEX IF NOT EXISTS idx_bookings_pending ON bookings (payment_expires_at) WHERE status = 'PENDING';

-- 2. Every attempt to pay for a booking. txnid is the merchant transaction id sent to the gateway.
CREATE TABLE IF NOT EXISTS payments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT 'EASEBUZZ' CHECK (provider IN ('EASEBUZZ')),
    txnid TEXT NOT NULL UNIQUE CHECK (txnid ~ '^[A-Za-z0-9-]{1,40}$'),
    amount NUMERIC(10,2) NOT NULL CHECK (amount > 0),
    status TEXT NOT NULL DEFAULT 'INITIATED' CHECK (status IN ('INITIATED', 'SUCCESS', 'FAILED')),
    gateway_id TEXT,                      -- Easebuzz "easepayid", needed for refunds
    gateway_status TEXT,                  -- raw status text from the gateway (success, failure, userCancelled, ...)
    payment_mode TEXT,
    error_message TEXT,
    checked_at TIMESTAMPTZ,               -- last status check with the gateway (for unfinished payments)
    -- Refund of this payment: queued when the booking is cancelled, or when the payment cannot be used
    -- (a second payment for the same booking, a booking that expired or was cancelled meanwhile).
    refund_status TEXT CHECK (refund_status IS NULL OR refund_status IN ('PENDING', 'INITIATED', 'FAILED')),
    refund_id TEXT UNIQUE,                -- merchant_refund_id: stable, so a retried refund is never paid twice
    refund_attempts INTEGER NOT NULL DEFAULT 0,
    refund_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_payments_booking ON payments (booking_id);
CREATE INDEX IF NOT EXISTS idx_payments_refund ON payments (refund_status) WHERE refund_status IN ('PENDING', 'FAILED');
-- At most one payment pays for a booking; any other successful payment is refunded.
CREATE UNIQUE INDEX IF NOT EXISTS payments_one_success_per_booking
    ON payments (booking_id) WHERE status = 'SUCCESS' AND refund_status IS NULL;

-- 3. A seat hold belongs to the customer who made it.
ALTER TABLE seat_holds ADD COLUMN IF NOT EXISTS user_id BIGINT REFERENCES users(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS idx_seat_holds_user ON seat_holds (user_id) WHERE user_id IS NOT NULL;

COMMIT;
