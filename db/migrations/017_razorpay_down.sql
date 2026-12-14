BEGIN;
UPDATE app_settings SET value = 'EASEBUZZ', updated_at = now() WHERE key = 'payment_mode' AND value = 'RAZORPAY';
DROP INDEX IF EXISTS payments_gateway_order_id;
ALTER TABLE payments DROP COLUMN IF EXISTS gateway_order_id;
DELETE FROM payments WHERE provider = 'RAZORPAY';
ALTER TABLE payments ALTER COLUMN provider SET DEFAULT 'EASEBUZZ';
ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_provider_check;
ALTER TABLE payments ADD CONSTRAINT payments_provider_check CHECK (provider IN ('EASEBUZZ', 'LOCAL_TEST'));
COMMIT;
