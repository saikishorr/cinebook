-- Undo 016_theatres_food (food orders are deleted; theatres, screens and shows stay).
BEGIN;
DROP TRIGGER IF EXISTS booking_items_menu_check ON booking_items;
DROP FUNCTION IF EXISTS booking_items_check_menu();
DROP TABLE IF EXISTS booking_items;
DROP TABLE IF EXISTS menu_items;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_food_amount_check;
ALTER TABLE bookings DROP COLUMN IF EXISTS food_amount;
DROP TRIGGER IF EXISTS shows_no_overlap ON shows;
DROP FUNCTION IF EXISTS shows_prevent_overlap();
DROP FUNCTION IF EXISTS cinebook_cleaning_gap();
ALTER TABLE shows DROP CONSTRAINT IF EXISTS shows_source_check;
ALTER TABLE shows DROP COLUMN IF EXISTS source;
DROP VIEW IF EXISTS theatres;
COMMIT;
