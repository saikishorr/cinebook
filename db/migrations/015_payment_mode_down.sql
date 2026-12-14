BEGIN;
DELETE FROM payments WHERE provider = 'LOCAL_TEST';
ALTER TABLE payments DROP COLUMN IF EXISTS access_token;
ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_provider_check;
ALTER TABLE payments ADD CONSTRAINT payments_provider_check CHECK (provider IN ('EASEBUZZ'));
DROP TABLE IF EXISTS app_settings;
COMMIT;
