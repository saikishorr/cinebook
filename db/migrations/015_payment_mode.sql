-- Site settings changed from the admin console, and a built-in test payment page.
BEGIN;

-- 1. Key/value site settings (payment_mode: EASEBUZZ or LOCAL_TEST).
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_by TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Payments can also go through CineBook's own test payment page (no money moves).
ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_provider_check;
ALTER TABLE payments ADD CONSTRAINT payments_provider_check CHECK (provider IN ('EASEBUZZ', 'LOCAL_TEST'));
-- Secret for the test payment page, so only the customer who started a payment can complete it.
ALTER TABLE payments ADD COLUMN IF NOT EXISTS access_token TEXT;

COMMIT;
