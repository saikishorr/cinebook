-- Theatre-scoped staff: a MANAGER or SUPPORT account can be limited to chosen theatres.
-- all_cinemas = TRUE keeps today's behaviour for existing staff; SUPER_ADMIN always has every theatre.
-- email: where administrative alerts are sent (optional).
BEGIN;
ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS all_cinemas BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS email TEXT;
ALTER TABLE admin_users DROP CONSTRAINT IF EXISTS admin_users_email_check;
ALTER TABLE admin_users ADD CONSTRAINT admin_users_email_check
    CHECK (email IS NULL OR email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$');
CREATE TABLE IF NOT EXISTS admin_user_cinemas (
    admin_user_id BIGINT NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    cinema_id BIGINT NOT NULL REFERENCES cinemas(id) ON DELETE CASCADE,
    PRIMARY KEY (admin_user_id, cinema_id)
);
CREATE INDEX IF NOT EXISTS idx_admin_user_cinemas_cinema ON admin_user_cinemas (cinema_id);
COMMIT;
