-- Undo 018_integrity (the default theatre's is_active is left as it is).
BEGIN;
DROP TRIGGER IF EXISTS booking_items_food_total ON booking_items;
DROP TRIGGER IF EXISTS bookings_food_total ON bookings;
DROP FUNCTION IF EXISTS bookings_check_food_total();
-- Back to the 016 food check (INSERT only).
CREATE OR REPLACE FUNCTION booking_items_check_menu() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    item RECORD;
    theatre BIGINT;
BEGIN
    SELECT cinema_id, is_available INTO item FROM menu_items WHERE id = NEW.menu_item_id FOR SHARE;
    SELECT sc.cinema_id INTO theatre FROM bookings b JOIN shows s ON s.id = b.show_id
      JOIN screens sc ON sc.id = s.screen_id WHERE b.id = NEW.booking_id;
    IF item.cinema_id IS DISTINCT FROM theatre THEN
        RAISE EXCEPTION 'Menu item % is not on this theatre''s menu', NEW.menu_item_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_same_theatre';
    END IF;
    IF NOT item.is_available THEN
        RAISE EXCEPTION 'Menu item % is out of stock', NEW.menu_item_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_in_stock';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS booking_items_menu_check ON booking_items;
CREATE TRIGGER booking_items_menu_check BEFORE INSERT ON booking_items
    FOR EACH ROW EXECUTE FUNCTION booking_items_check_menu();
DROP TRIGGER IF EXISTS booking_seats_screen_check ON booking_seats;
DROP FUNCTION IF EXISTS booking_seats_check_screen();
ALTER TABLE booking_seats DROP CONSTRAINT IF EXISTS booking_seats_booking_show_fkey;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_id_show_id_key;
DROP TRIGGER IF EXISTS movies_duration_no_overlap ON movies;
DROP FUNCTION IF EXISTS movies_duration_check();
COMMIT;
