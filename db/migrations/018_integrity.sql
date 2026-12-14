-- Database-level integrity for screens, seats, shows and food orders (audit remediation).
--
--  * a longer film duration is refused when it would make a scheduled show overlap the next one
--  * every booked seat is on the show's screen, and belongs to that booking's show
--  * food lines are checked on INSERT and UPDATE: own theatre, in stock, menu price, immutable history
--  * bookings.food_amount always equals the sum of the booking's food lines (checked at COMMIT)
--  * the default theatre that holds pre-theatre data is switched on only while customers hold tickets there
BEGIN;

-- ---------------------------------------------------------------- film duration vs. the shows on screen
CREATE OR REPLACE FUNCTION movies_duration_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    screen BIGINT;
    clash RECORD;
BEGIN
    IF NEW.duration_minutes <= OLD.duration_minutes THEN
        RETURN NEW;                      -- a shorter film can never create an overlap
    END IF;
    -- Same per-screen lock as shows_prevent_overlap, taken in screen order so two writers cannot deadlock.
    FOR screen IN SELECT DISTINCT s.screen_id FROM shows s
                   WHERE s.movie_id = NEW.id AND s.status = 'SCHEDULED'
                     AND s.start_time + make_interval(mins => NEW.duration_minutes) + cinebook_cleaning_gap() > now()
                   ORDER BY 1 LOOP
        PERFORM pg_advisory_xact_lock(hashtext('cinebook.screen'), screen::int);
    END LOOP;
    SELECT mine.id AS show_id, mine.start_time, other.id AS other_id, other.start_time AS other_start, om.title
      INTO clash
      FROM shows mine
      JOIN shows other ON other.screen_id = mine.screen_id AND other.id <> mine.id AND other.status = 'SCHEDULED'
      JOIN movies om ON om.id = other.movie_id
     WHERE mine.movie_id = NEW.id AND mine.status = 'SCHEDULED'
       AND mine.start_time + make_interval(mins => NEW.duration_minutes) + cinebook_cleaning_gap() > now()
       AND other.start_time >= mine.start_time
       AND other.start_time < mine.start_time + make_interval(mins => NEW.duration_minutes) + cinebook_cleaning_gap()
     ORDER BY mine.start_time LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'A running time of % minutes would make show % (%) overlap "%" at % (show %)',
            NEW.duration_minutes, clash.show_id, clash.start_time, clash.title, clash.other_start, clash.other_id
            USING ERRCODE = 'exclusion_violation', CONSTRAINT = 'movies_duration_no_overlap';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS movies_duration_no_overlap ON movies;
CREATE TRIGGER movies_duration_no_overlap BEFORE UPDATE OF duration_minutes ON movies
    FOR EACH ROW EXECUTE FUNCTION movies_duration_check();

-- ---------------------------------------------------------------- booked seats
-- The seat row's show must be its booking's show: a composite foreign key, not just application code.
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_id_show_id_key;
ALTER TABLE bookings ADD CONSTRAINT bookings_id_show_id_key UNIQUE (id, show_id);
ALTER TABLE booking_seats DROP CONSTRAINT IF EXISTS booking_seats_booking_show_fkey;
ALTER TABLE booking_seats ADD CONSTRAINT booking_seats_booking_show_fkey
    FOREIGN KEY (booking_id, show_id) REFERENCES bookings (id, show_id) ON DELETE CASCADE;

-- And the seat must be on the show's screen (seat A1 of Screen 2 cannot be sold for a Screen 1 show).
CREATE OR REPLACE FUNCTION booking_seats_check_screen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM seats st JOIN shows s ON s.screen_id = st.screen_id
                    WHERE st.id = NEW.seat_id AND s.id = NEW.show_id) THEN
        RAISE EXCEPTION 'Seat % is not on the screen of show %', NEW.seat_id, NEW.show_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_seats_same_screen';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS booking_seats_screen_check ON booking_seats;
CREATE TRIGGER booking_seats_screen_check BEFORE INSERT OR UPDATE OF seat_id, show_id ON booking_seats
    FOR EACH ROW EXECUTE FUNCTION booking_seats_check_screen();

-- ---------------------------------------------------------------- food lines
-- INSERT: the item is on the booked show's theatre menu, in stock, and charged at today's menu price.
-- UPDATE: the line is history; only the quantity of a still-unpaid booking may change, within the same rules.
CREATE OR REPLACE FUNCTION booking_items_check_menu() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    item RECORD;
    booking RECORD;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.booking_id <> OLD.booking_id OR NEW.menu_item_id <> OLD.menu_item_id
           OR NEW.unit_price <> OLD.unit_price OR NEW.item_name <> OLD.item_name THEN
            RAISE EXCEPTION 'A booked food line keeps its booking, item, name and price'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_immutable';
        END IF;
    END IF;
    SELECT cinema_id, is_available, price, name INTO item FROM menu_items WHERE id = NEW.menu_item_id FOR SHARE;
    SELECT sc.cinema_id, b.status INTO booking FROM bookings b JOIN shows s ON s.id = b.show_id
      JOIN screens sc ON sc.id = s.screen_id WHERE b.id = NEW.booking_id;
    IF TG_OP = 'UPDATE' AND booking.status <> 'PENDING' THEN
        RAISE EXCEPTION 'Food on a % booking cannot be changed', booking.status
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_immutable';
    END IF;
    IF item.cinema_id IS DISTINCT FROM booking.cinema_id THEN
        RAISE EXCEPTION 'Menu item % is not on this theatre''s menu', NEW.menu_item_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_same_theatre';
    END IF;
    IF NOT item.is_available THEN
        RAISE EXCEPTION 'Menu item % is out of stock', NEW.menu_item_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_in_stock';
    END IF;
    IF TG_OP = 'INSERT' AND NEW.unit_price <> item.price THEN
        RAISE EXCEPTION 'Menu item % costs %, not %', NEW.menu_item_id, item.price, NEW.unit_price
            USING ERRCODE = 'check_violation', CONSTRAINT = 'booking_items_menu_price';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS booking_items_menu_check ON booking_items;
CREATE TRIGGER booking_items_menu_check BEFORE INSERT OR UPDATE ON booking_items
    FOR EACH ROW EXECUTE FUNCTION booking_items_check_menu();

-- ---------------------------------------------------------------- booking totals
-- food_amount = sum of the food lines, checked when the transaction commits (the booking row is
-- written before its lines). total_amount >= food_amount is already a CHECK on bookings.
CREATE OR REPLACE FUNCTION bookings_check_food_total() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    target BIGINT;
    expected NUMERIC(10,2);
    actual NUMERIC(10,2);
BEGIN
    IF TG_TABLE_NAME = 'bookings' THEN
        target := NEW.id;
    ELSIF TG_OP = 'DELETE' THEN
        target := OLD.booking_id;
    ELSE
        target := NEW.booking_id;
    END IF;
    SELECT food_amount INTO actual FROM bookings WHERE id = target;
    IF NOT FOUND THEN
        RETURN NULL;                     -- the booking itself was deleted
    END IF;
    SELECT COALESCE(sum(quantity * unit_price), 0) INTO expected FROM booking_items WHERE booking_id = target;
    IF actual <> expected THEN
        RAISE EXCEPTION 'Booking % has food_amount % but its food lines add up to %', target, actual, expected
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bookings_food_total';
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS bookings_food_total ON bookings;
CREATE CONSTRAINT TRIGGER bookings_food_total AFTER INSERT OR UPDATE OF food_amount ON bookings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bookings_check_food_total();
DROP TRIGGER IF EXISTS booking_items_food_total ON booking_items;
CREATE CONSTRAINT TRIGGER booking_items_food_total AFTER INSERT OR UPDATE OR DELETE ON booking_items
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bookings_check_food_total();

-- ---------------------------------------------------------------- the default theatre
-- 009 moved pre-theatre screens into "CineBook Demo Cinema" and left it switched off. Switch it on
-- only when customers already hold tickets for its future shows, so those shows do not vanish;
-- otherwise it stays hidden (its unbooked demo shows are not exposed).
UPDATE cinemas c SET is_active = TRUE
 WHERE c.osm_id IS NULL AND c.name = 'CineBook Demo Cinema' AND NOT c.is_active
   AND EXISTS (SELECT 1 FROM bookings b JOIN shows s ON s.id = b.show_id JOIN screens sc ON sc.id = s.screen_id
                WHERE sc.cinema_id = c.id AND b.status IN ('PENDING', 'CONFIRMED')
                  AND s.status = 'SCHEDULED' AND s.start_time > now());

COMMIT;
