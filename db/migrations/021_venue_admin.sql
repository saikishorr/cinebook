-- Venue administration without touching history:
--  * screens.is_active: a closed screen takes no new shows (its past shows and bookings stay)
--  * seats.is_blocked: a broken seat is not sold for any show; it keeps its id and its past bookings
--  * menu_items.deleted_at: a removed menu item disappears from menus and cannot be ordered, but old
--    bookings keep pointing at it (and keep their own copied name and price)
BEGIN;
ALTER TABLE screens ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE seats ADD COLUMN IF NOT EXISTS is_blocked BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE menu_items ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
-- A deleted item never counts as in stock, so the food trigger (018) refuses it like an out-of-stock one.
ALTER TABLE menu_items DROP CONSTRAINT IF EXISTS menu_items_deleted_unavailable;
ALTER TABLE menu_items ADD CONSTRAINT menu_items_deleted_unavailable CHECK (deleted_at IS NULL OR NOT is_available);
-- The same name may be added again after the old item was removed.
DROP INDEX IF EXISTS menu_items_cinema_name_key;
CREATE UNIQUE INDEX menu_items_cinema_name_key ON menu_items (cinema_id, lower(name)) WHERE deleted_at IS NULL;

-- No new or moved show on a closed screen.
CREATE OR REPLACE FUNCTION shows_check_screen_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = 'SCHEDULED' AND (TG_OP = 'INSERT' OR NEW.screen_id <> OLD.screen_id OR OLD.status <> 'SCHEDULED')
       AND NOT (SELECT is_active FROM screens WHERE id = NEW.screen_id) THEN
        RAISE EXCEPTION 'Screen % is closed', NEW.screen_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'shows_screen_open';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shows_screen_open ON shows;
CREATE TRIGGER shows_screen_open BEFORE INSERT OR UPDATE ON shows
    FOR EACH ROW EXECUTE FUNCTION shows_check_screen_open();

-- A blocked seat cannot be sold (bookings that already hold it are not touched).
CREATE OR REPLACE FUNCTION booking_seats_check_screen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM seats st JOIN shows s ON s.screen_id = st.screen_id
                    WHERE st.id = NEW.seat_id AND s.id = NEW.show_id) THEN
        RAISE EXCEPTION 'Seat % is not on the screen of show %', NEW.seat_id, NEW.show_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_seats_same_screen';
    END IF;
    IF TG_OP = 'INSERT' AND (SELECT is_blocked FROM seats WHERE id = NEW.seat_id) THEN
        RAISE EXCEPTION 'Seat % is out of service', NEW.seat_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_seats_seat_in_service';
    END IF;
    RETURN NEW;
END $$;
COMMIT;
