-- Undo 020_email (queued and sent email history is deleted).
BEGIN;
DROP TABLE IF EXISTS user_email_codes;
ALTER TABLE users DROP COLUMN IF EXISTS email_verified_at;
DROP TABLE IF EXISTS email_messages;
COMMIT;
