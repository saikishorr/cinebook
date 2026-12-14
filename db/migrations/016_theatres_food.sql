-- Multiple theatres & screens, and food & beverages booked with tickets.
--
-- Theatres: CineBook stores theatres in the "cinemas" table (009 created it and moved every existing
-- screen into the default theatre "CineBook Demo Cinema", so no data is lost). screens.cinema_id is the
-- theatre_id, seats.screen_id links every seat to its screen, and a show is one movie on one screen.
-- The "theatres" view below gives the same rows under the exercise's names.
BEGIN;

-- ---------------------------------------------------------------- theatres
UPDATE cinemas SET city = 'Pune' WHERE city = 'pune';     -- one imported row used lower case
CREATE OR REPLACE VIEW theatres AS
    SELECT id, name, city, address, area, chain, is_active, created_at FROM cinemas;

-- ---------------------------------------------------------------- shows
-- Who created a show: the weekly programme generator (AUTO) or a manager in the admin console (ADMIN).
-- The generator never deletes or moves ADMIN shows.
ALTER TABLE shows ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'AUTO';
ALTER TABLE shows DROP CONSTRAINT IF EXISTS shows_source_check;
ALTER TABLE shows ADD CONSTRAINT shows_source_check CHECK (source IN ('AUTO', 'ADMIN'));

-- Two scheduled shows on one screen must not overlap: a show occupies the screen for the film's
-- running time plus a cleaning gap. (Two shows at exactly the same start are already stopped by
-- UNIQUE (screen_id, start_time); the generator relies on that with ON CONFLICT DO NOTHING.)
CREATE OR REPLACE FUNCTION cinebook_cleaning_gap() RETURNS interval
    LANGUAGE sql IMMUTABLE AS $$ SELECT interval '20 minutes' $$;

CREATE OR REPLACE FUNCTION shows_prevent_overlap() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    new_end TIMESTAMPTZ;
    clash RECORD;
BEGIN
    IF NEW.status <> 'SCHEDULED' THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.status = 'SCHEDULED' AND NEW.screen_id = OLD.screen_id
       AND NEW.start_time = OLD.start_time AND NEW.movie_id = OLD.movie_id THEN
        RETURN NEW;                      -- price or other changes do not move the show
    END IF;
    -- One writer per screen at a time, so two concurrent inserts cannot both pass the check.
    PERFORM pg_advisory_xact_lock(hashtext('cinebook.screen'), NEW.screen_id::int);
    SELECT NEW.start_time + make_interval(mins => m.duration_minutes) + cinebook_cleaning_gap()
      INTO new_end FROM movies m WHERE m.id = NEW.movie_id;
    SELECT s.id, s.start_time, m.title INTO clash
      FROM shows s JOIN movies m ON m.id = s.movie_id
     WHERE s.screen_id = NEW.screen_id AND s.status = 'SCHEDULED' AND s.id <> NEW.id
       AND s.start_time <> NEW.start_time
       AND s.start_time < new_end
       AND NEW.start_time < s.start_time + make_interval(mins => m.duration_minutes) + cinebook_cleaning_gap()
     ORDER BY s.start_time LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'This screen is busy: it overlaps "%" at % (show %)', clash.title, clash.start_time, clash.id
            USING ERRCODE = 'exclusion_violation', CONSTRAINT = 'shows_no_overlap';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS shows_no_overlap ON shows;
CREATE TRIGGER shows_no_overlap BEFORE INSERT OR UPDATE ON shows
    FOR EACH ROW EXECUTE FUNCTION shows_prevent_overlap();

-- ---------------------------------------------------------------- food & beverages
CREATE TABLE IF NOT EXISTS menu_items (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cinema_id BIGINT NOT NULL REFERENCES cinemas(id),          -- the theatre whose menu this is
    name TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
    category TEXT NOT NULL CHECK (category IN ('POPCORN', 'BEVERAGE', 'SNACK', 'COMBO', 'DESSERT')),
    price NUMERIC(10,2) NOT NULL CHECK (price > 0),
    is_available BOOLEAN NOT NULL DEFAULT TRUE,                -- FALSE = out of stock
    description TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS menu_items_cinema_name_key ON menu_items (cinema_id, lower(name));

-- Food ordered with a booking. Name and price are copied at booking time, so later menu
-- changes never alter an old booking.
CREATE TABLE IF NOT EXISTS booking_items (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    menu_item_id BIGINT NOT NULL REFERENCES menu_items(id),
    item_name TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 20),
    unit_price NUMERIC(10,2) NOT NULL CHECK (unit_price >= 0),
    UNIQUE (booking_id, menu_item_id)
);
CREATE INDEX IF NOT EXISTS idx_booking_items_menu_item ON booking_items (menu_item_id);

-- bookings.total_amount is the grand total (tickets + food); food_amount is the food part.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS food_amount NUMERIC(10,2) NOT NULL DEFAULT 0;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_food_amount_check;
ALTER TABLE bookings ADD CONSTRAINT bookings_food_amount_check CHECK (food_amount >= 0 AND food_amount <= total_amount);

-- Only an in-stock item from the booked show's own theatre can be ordered, whichever code inserts it.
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

COMMIT;
