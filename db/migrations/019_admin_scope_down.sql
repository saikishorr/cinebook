-- Undo 019_admin_scope.
BEGIN;
DROP TABLE IF EXISTS admin_user_cinemas;
ALTER TABLE admin_users DROP CONSTRAINT IF EXISTS admin_users_email_check;
ALTER TABLE admin_users DROP COLUMN IF EXISTS email;
ALTER TABLE admin_users DROP COLUMN IF EXISTS all_cinemas;
COMMIT;
