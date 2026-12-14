-- Undo 021_venue_admin.
BEGIN;
CREATE OR REPLACE FUNCTION booking_seats_check_screen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM seats st JOIN shows s ON s.screen_id = st.screen_id
                    WHERE st.id = NEW.seat_id AND s.id = NEW.show_id) THEN
        RAISE EXCEPTION 'Seat % is not on the screen of show %', NEW.seat_id, NEW.show_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_seats_same_screen';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shows_screen_open ON shows;
DROP FUNCTION IF EXISTS shows_check_screen_open();
DROP INDEX IF EXISTS menu_items_cinema_name_key;
DELETE FROM menu_items m WHERE deleted_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM booking_items b WHERE b.menu_item_id = m.id);
UPDATE menu_items SET name = left(name, 60) || ' (removed ' || id || ')' WHERE deleted_at IS NOT NULL;   -- booked: keep, renamed
CREATE UNIQUE INDEX menu_items_cinema_name_key ON menu_items (cinema_id, lower(name));
ALTER TABLE menu_items DROP CONSTRAINT IF EXISTS menu_items_deleted_unavailable;
ALTER TABLE menu_items DROP COLUMN IF EXISTS deleted_at;
ALTER TABLE seats DROP COLUMN IF EXISTS is_blocked;
ALTER TABLE screens DROP COLUMN IF EXISTS is_active;
COMMIT;
