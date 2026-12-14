-- Payments move from Easebuzz to Razorpay. Old Easebuzz rows stay readable as history.
BEGIN;

ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_provider_check;
ALTER TABLE payments ADD CONSTRAINT payments_provider_check
    CHECK (provider IN ('RAZORPAY', 'LOCAL_TEST', 'EASEBUZZ'));
ALTER TABLE payments ALTER COLUMN provider SET DEFAULT 'RAZORPAY';
-- The Razorpay payment link (plink_...) created for this attempt; its status is read back from Razorpay.
ALTER TABLE payments ADD COLUMN IF NOT EXISTS gateway_order_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS payments_gateway_order_id ON payments (gateway_order_id) WHERE gateway_order_id IS NOT NULL;
-- A saved choice of Easebuzz now means Razorpay.
UPDATE app_settings SET value = 'RAZORPAY', updated_at = now() WHERE key = 'payment_mode' AND value = 'EASEBUZZ';

COMMIT;
