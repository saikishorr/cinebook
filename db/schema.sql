DROP TABLE IF EXISTS booking_items CASCADE;
DROP TABLE IF EXISTS email_messages CASCADE;
DROP TABLE IF EXISTS user_email_codes CASCADE;
DROP TABLE IF EXISTS admin_user_cinemas CASCADE;
DROP TABLE IF EXISTS menu_items CASCADE;
DROP TABLE IF EXISTS app_settings CASCADE;
DROP TABLE IF EXISTS payments CASCADE;
DROP TABLE IF EXISTS admin_audit_log CASCADE;
DROP TABLE IF EXISTS user_sessions CASCADE;
DROP TABLE IF EXISTS users CASCADE;
DROP TABLE IF EXISTS admin_sessions;
DROP TABLE IF EXISTS cinemas CASCADE;
DROP TABLE IF EXISTS seat_hold_seats CASCADE;
DROP TABLE IF EXISTS seat_holds CASCADE;
-- Reset the application schema in dependency order so this file can be rerun.
DROP TABLE IF EXISTS chat_messages CASCADE;
DROP TABLE IF EXISTS sms_messages CASCADE;
DROP TABLE IF EXISTS chat_links CASCADE;
DROP TABLE IF EXISTS booking_seats CASCADE;
DROP TABLE IF EXISTS bookings CASCADE;
DROP TABLE IF EXISTS shows CASCADE;
DROP TABLE IF EXISTS seats CASCADE;
DROP TABLE IF EXISTS customers CASCADE;
DROP TABLE IF EXISTS admin_users CASCADE;
DROP TABLE IF EXISTS movies CASCADE;
DROP TABLE IF EXISTS screens CASCADE;

-- Films available for scheduling.
CREATE TABLE movies (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT,
    duration_minutes INTEGER NOT NULL CHECK (duration_minutes > 0),
    language TEXT NOT NULL,
    certificate TEXT NOT NULL CHECK (certificate IN ('U', 'UA', 'A')),
    poster_url TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Auditoriums and their seat-grid dimensions.
CREATE TABLE screens (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    total_rows INTEGER NOT NULL CHECK (total_rows > 0),
    seats_per_row INTEGER NOT NULL CHECK (seats_per_row > 0)
);

-- Physical seats belonging to each screen.
CREATE TABLE seats (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    screen_id BIGINT NOT NULL REFERENCES screens(id),
    row_label TEXT NOT NULL CHECK (row_label ~ '^[A-Z]+$'),
    seat_number INTEGER NOT NULL CHECK (seat_number > 0),
    seat_type TEXT NOT NULL CHECK (seat_type IN ('REGULAR', 'PREMIUM')),
    UNIQUE (screen_id, row_label, seat_number)
);

-- Scheduled movie performances in a screen.
CREATE TABLE shows (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    movie_id BIGINT NOT NULL REFERENCES movies(id),
    screen_id BIGINT NOT NULL REFERENCES screens(id),
    start_time TIMESTAMPTZ NOT NULL,
    regular_price NUMERIC(10,2) NOT NULL CHECK (regular_price >= 0),
    premium_price NUMERIC(10,2) NOT NULL CHECK (premium_price >= 0),
    status TEXT NOT NULL DEFAULT 'SCHEDULED' CHECK (status IN ('SCHEDULED', 'CANCELLED')),
    UNIQUE (screen_id, start_time)
);

-- People who can make ticket bookings.
CREATE TABLE customers (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    phone TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A customer's order for one scheduled show.
CREATE TABLE bookings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    booking_ref TEXT NOT NULL UNIQUE,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    show_id BIGINT NOT NULL REFERENCES shows(id),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'CONFIRMED', 'FAILED', 'CANCELLED')),
    total_amount NUMERIC(10,2) NOT NULL CHECK (total_amount >= 0),
    payment_ref TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at TIMESTAMPTZ
);

-- Seats reserved in a booking; uniqueness prevents a seat being sold twice for a show.
CREATE TABLE booking_seats (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    show_id BIGINT NOT NULL REFERENCES shows(id),
    seat_id BIGINT NOT NULL REFERENCES seats(id),
    price NUMERIC(10,2) NOT NULL CHECK (price >= 0),
    UNIQUE (show_id, seat_id)
);

-- Staff login credentials; the application stores password hashes here.
CREATE TABLE admin_users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Index foreign-key lookups and showtime queries.
CREATE INDEX idx_seats_screen_id ON seats(screen_id);
CREATE INDEX idx_shows_movie_id ON shows(movie_id);
CREATE INDEX idx_shows_screen_id ON shows(screen_id);
CREATE INDEX idx_shows_start_time ON shows(start_time);
CREATE INDEX idx_bookings_customer_id ON bookings(customer_id);
CREATE INDEX idx_bookings_show_id ON bookings(show_id);
CREATE INDEX idx_booking_seats_booking_id ON booking_seats(booking_id);
CREATE INDEX idx_booking_seats_show_id ON booking_seats(show_id);
CREATE INDEX idx_booking_seats_seat_id ON booking_seats(seat_id);

-- ---------------------------------------------------------------- Phase 2: demo SMS with a chat link
-- (identical to migrations/002_sms_chat_links.sql, so a fresh database gets everything in one run)
-- 1. Bookings remember the SMS choice made at checkout.
--    The phone is copied onto the booking (the customer's own phone can change on a later booking).
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS sms_phone TEXT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS sms_consent BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_sms_phone_format;
ALTER TABLE bookings ADD CONSTRAINT bookings_sms_phone_format
    CHECK (sms_phone IS NULL OR sms_phone ~ '^\+[1-9][0-9]{7,14}$');          -- international form, e.g. +919812345678

ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_sms_consent_needs_phone;
ALTER TABLE bookings ADD CONSTRAINT bookings_sms_consent_needs_phone
    CHECK (NOT sms_consent OR sms_phone IS NOT NULL);                         -- consent without a number is meaningless

-- 2. One permanent chat link per booking. The code is random, so it cannot be guessed.
CREATE TABLE IF NOT EXISTS chat_links (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code TEXT NOT NULL UNIQUE CHECK (code ~ '^[A-Za-z0-9]{10}$'),
    booking_id BIGINT NOT NULL UNIQUE REFERENCES bookings(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,                                                   -- set to switch one link off; NULL = active
    open_count INTEGER NOT NULL DEFAULT 0 CHECK (open_count >= 0),
    last_opened_at TIMESTAMPTZ
);

-- 3. The demo SMS "sent" for a booking, shown in the Demo Phone inbox.
CREATE TABLE IF NOT EXISTS sms_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'BOOKING_CONFIRMED' CHECK (kind IN ('BOOKING_CONFIRMED')),
    to_phone TEXT NOT NULL CHECK (to_phone ~ '^\+[1-9][0-9]{7,14}$'),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 480),            -- up to 3 SMS segments
    channel TEXT NOT NULL DEFAULT 'DEMO_INBOX' CHECK (channel IN ('DEMO_INBOX')),
    status TEXT NOT NULL DEFAULT 'DELIVERED' CHECK (status IN ('DELIVERED', 'FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (booking_id, kind)                                                 -- a retried worker never sends twice
);

-- The Demo Phone inbox lists one number's messages, newest first.
CREATE INDEX IF NOT EXISTS idx_sms_messages_to_phone_created ON sms_messages (to_phone, created_at DESC);

-- ---------------------------------------------------------------- Phase 3: chat assistant conversations
-- (identical to migrations/003_chat_messages.sql)
-- One row per message in a chat. A conversation belongs to a chat link, and so to one booking.
CREATE TABLE IF NOT EXISTS chat_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_link_id BIGINT NOT NULL REFERENCES chat_links(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),               -- who wrote it
    content TEXT NOT NULL CHECK (char_length(content) BETWEEN 1 AND 4000),
    -- For assistant messages: how the question was handled.
    --   ANSWERED = answered from the booking / website information
    --   REFUSED  = politely declined (outside what the assistant is for)
    --   ERROR    = the model could not be reached; a fallback message was shown
    outcome TEXT CHECK (outcome IN ('ANSWERED', 'REFUSED', 'ERROR')),
    model TEXT,                                                             -- which model answered
    input_tokens INTEGER CHECK (input_tokens >= 0),                         -- usage, for cost tracking
    output_tokens INTEGER CHECK (output_tokens >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Customer messages have no outcome; assistant messages always have one.
    CONSTRAINT chat_messages_outcome_matches_role
        CHECK ((role = 'user' AND outcome IS NULL) OR (role = 'assistant' AND outcome IS NOT NULL))
);

-- Reading a conversation in order, and counting a link's recent messages for the hourly limit.
CREATE INDEX IF NOT EXISTS idx_chat_messages_link_id ON chat_messages (chat_link_id, id);
CREATE INDEX IF NOT EXISTS idx_chat_messages_link_created ON chat_messages (chat_link_id, created_at);

-- 004_seat_holds

CREATE TABLE IF NOT EXISTS seat_holds (
    hold_id TEXT PRIMARY KEY,
    show_id BIGINT NOT NULL REFERENCES shows(id),
    seat_ids BIGINT[] NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    booking_ref TEXT
);
CREATE TABLE IF NOT EXISTS seat_hold_seats (
    show_id BIGINT NOT NULL,
    seat_id BIGINT NOT NULL REFERENCES seats(id),
    hold_id TEXT NOT NULL REFERENCES seat_holds(hold_id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (show_id, seat_id)
);
CREATE INDEX IF NOT EXISTS idx_seat_holds_expires ON seat_holds (expires_at);


-- 005_movie_details

ALTER TABLE movies ADD COLUMN IF NOT EXISTS genres TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE movies ADD COLUMN IF NOT EXISTS backdrop_url TEXT;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS trailer_url TEXT;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS release_date DATE;


-- 006_booking_cancellation

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS refund_ref TEXT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS customer_name TEXT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS customer_phone TEXT;


-- 007_schema_migrations

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ---------------------------------------------------------------- Movies imported from TMDB
-- (identical to migrations/008_movie_tmdb.sql)
ALTER TABLE movies ADD COLUMN IF NOT EXISTS tmdb_id BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS movies_tmdb_id_key ON movies (tmdb_id);

-- 009_cinemas

CREATE TABLE IF NOT EXISTS cinemas (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    osm_id TEXT UNIQUE,
    name TEXT NOT NULL,
    chain TEXT NOT NULL,
    area TEXT NOT NULL,
    address TEXT,
    city TEXT NOT NULL DEFAULT 'Pune',
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO cinemas (name, chain, area, latitude, longitude, is_active)
SELECT 'CineBook Demo Cinema', 'Independent', 'Pune', 18.5204, 73.8567, FALSE
WHERE NOT EXISTS (SELECT 1 FROM cinemas WHERE osm_id IS NULL AND name = 'CineBook Demo Cinema');
ALTER TABLE screens ADD COLUMN IF NOT EXISTS cinema_id BIGINT REFERENCES cinemas(id);
UPDATE screens SET cinema_id = (SELECT id FROM cinemas WHERE osm_id IS NULL AND name = 'CineBook Demo Cinema' ORDER BY id LIMIT 1)
WHERE cinema_id IS NULL;
ALTER TABLE screens ALTER COLUMN cinema_id SET NOT NULL;
ALTER TABLE screens ADD COLUMN IF NOT EXISTS format TEXT NOT NULL DEFAULT '2D'
    CHECK (format IN ('2D', '3D', 'IMAX', '4DX', 'ICE', 'Dolby Atmos'));
ALTER TABLE screens DROP CONSTRAINT IF EXISTS screens_name_key;
ALTER TABLE screens DROP CONSTRAINT IF EXISTS screens_cinema_name_key;
ALTER TABLE screens ADD CONSTRAINT screens_cinema_name_key UNIQUE (cinema_id, name);
CREATE INDEX IF NOT EXISTS idx_screens_cinema_id ON screens (cinema_id);
CREATE INDEX IF NOT EXISTS idx_cinemas_active ON cinemas (is_active);


-- 010_cinema_source

ALTER TABLE cinemas ADD COLUMN IF NOT EXISTS source_key TEXT UNIQUE;
ALTER TABLE cinemas ADD COLUMN IF NOT EXISTS location_precision TEXT
    CHECK (location_precision IN ('building', 'area'));


-- 011_seat_layouts

ALTER TABLE seats DROP CONSTRAINT IF EXISTS seats_seat_type_check;
ALTER TABLE seats ADD CONSTRAINT seats_seat_type_check CHECK (seat_type IN ('REGULAR', 'PREMIUM', 'RECLINER'));
ALTER TABLE seats ADD COLUMN IF NOT EXISTS row_index INTEGER;
ALTER TABLE seats ADD COLUMN IF NOT EXISTS col INTEGER;
ALTER TABLE seats ADD COLUMN IF NOT EXISTS accessible BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE screens ADD COLUMN IF NOT EXISTS layout_name TEXT;
-- Persist editable section labels so the API never needs the layout files at runtime.
ALTER TABLE screens ADD COLUMN IF NOT EXISTS section_names JSONB NOT NULL
    DEFAULT '{"R":"Regular","P":"Prime","L":"Recliner"}';
ALTER TABLE shows ADD COLUMN IF NOT EXISTS recliner_price NUMERIC(10,2) CHECK (recliner_price >= 0);


-- 012_admin_sessions

CREATE TABLE IF NOT EXISTS admin_sessions (
    token_hash TEXT PRIMARY KEY,
    admin_user_id BIGINT REFERENCES admin_users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_admin_sessions_expires ON admin_sessions (expires_at);


-- ---------------------------------------------------------------- Accounts, staff roles, audit log
-- (identical to migrations/013_accounts_roles_audit.sql)
-- Customer accounts (sign-in to book), staff roles, and an audit log of admin actions.

-- 1. Customers sign in with email + password. Emails are unique regardless of case.
CREATE TABLE IF NOT EXISTS users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    full_name TEXT NOT NULL CHECK (char_length(full_name) BETWEEN 2 AND 100),
    email TEXT NOT NULL CHECK (char_length(email) BETWEEN 3 AND 254),
    phone TEXT,
    password_hash TEXT NOT NULL,
    is_blocked BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_key ON users (lower(email));

CREATE TABLE IF NOT EXISTS user_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_user_sessions_user ON user_sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_user_sessions_expires ON user_sessions (expires_at);

-- A booking made while signed in belongs to that account (older bookings have none).
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS user_id BIGINT REFERENCES users(id);
CREATE INDEX IF NOT EXISTS idx_bookings_user_id ON bookings (user_id);
CREATE INDEX IF NOT EXISTS idx_bookings_created_at ON bookings (created_at);

-- 2. Staff roles. Existing staff accounts become super admins so nobody is locked out.
ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'SUPER_ADMIN';
ALTER TABLE admin_users DROP CONSTRAINT IF EXISTS admin_users_role_check;
ALTER TABLE admin_users ADD CONSTRAINT admin_users_role_check CHECK (role IN ('SUPER_ADMIN', 'MANAGER', 'SUPPORT'));
ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS full_name TEXT;
ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ;

-- 3. Every admin change is recorded: who, what, on which record, and when.
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    admin_user_id BIGINT REFERENCES admin_users(id) ON DELETE SET NULL,
    admin_username TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit_log (created_at DESC);

-- 4. Why a show or booking was cancelled by staff.
ALTER TABLE shows ADD COLUMN IF NOT EXISTS cancelled_reason TEXT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancelled_by TEXT;   -- 'CUSTOMER' or 'ADMIN:<username>'


-- ---------------------------------------------------------------- Online payments, refunds, hold ownership
-- (identical to migrations/014_payments.sql)

-- 1. A booking waits for payment until payment_expires_at; its seats stay reserved until then.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_expires_at TIMESTAMPTZ;
-- The seats and prices that were sold, kept so a late payment can restore them after expiry.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS seat_snapshot JSONB;
-- NULL = nothing to refund, PENDING = refund queued, INITIATED = accepted by the gateway, FAILED = needs staff.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS refund_status TEXT;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_refund_status_check;
ALTER TABLE bookings ADD CONSTRAINT bookings_refund_status_check
    CHECK (refund_status IS NULL OR refund_status IN ('PENDING', 'INITIATED', 'FAILED', 'NOT_REQUIRED'));
CREATE INDEX IF NOT EXISTS idx_bookings_pending ON bookings (payment_expires_at) WHERE status = 'PENDING';

-- 2. Every attempt to pay for a booking. txnid is the merchant transaction id sent to the gateway.
CREATE TABLE IF NOT EXISTS payments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT 'EASEBUZZ' CHECK (provider IN ('EASEBUZZ')),
    txnid TEXT NOT NULL UNIQUE CHECK (txnid ~ '^[A-Za-z0-9-]{1,40}$'),
    amount NUMERIC(10,2) NOT NULL CHECK (amount > 0),
    status TEXT NOT NULL DEFAULT 'INITIATED' CHECK (status IN ('INITIATED', 'SUCCESS', 'FAILED')),
    gateway_id TEXT,                      -- Easebuzz "easepayid", needed for refunds
    gateway_status TEXT,                  -- raw status text from the gateway (success, failure, userCancelled, ...)
    payment_mode TEXT,
    error_message TEXT,
    checked_at TIMESTAMPTZ,               -- last status check with the gateway (for unfinished payments)
    -- Refund of this payment: queued when the booking is cancelled, or when the payment cannot be used
    -- (a second payment for the same booking, a booking that expired or was cancelled meanwhile).
    refund_status TEXT CHECK (refund_status IS NULL OR refund_status IN ('PENDING', 'INITIATED', 'FAILED')),
    refund_id TEXT UNIQUE,                -- merchant_refund_id: stable, so a retried refund is never paid twice
    refund_attempts INTEGER NOT NULL DEFAULT 0,
    refund_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_payments_booking ON payments (booking_id);
CREATE INDEX IF NOT EXISTS idx_payments_refund ON payments (refund_status) WHERE refund_status IN ('PENDING', 'FAILED');
-- At most one payment pays for a booking; any other successful payment is refunded.
CREATE UNIQUE INDEX IF NOT EXISTS payments_one_success_per_booking
    ON payments (booking_id) WHERE status = 'SUCCESS' AND refund_status IS NULL;

-- 3. A seat hold belongs to the customer who made it.
ALTER TABLE seat_holds ADD COLUMN IF NOT EXISTS user_id BIGINT REFERENCES users(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS idx_seat_holds_user ON seat_holds (user_id) WHERE user_id IS NOT NULL;


-- ---------------------------------------------------------------- Payment mode setting, test payment page
-- (identical to migrations/015_payment_mode.sql)

-- 1. Key/value site settings (payment_mode: EASEBUZZ or LOCAL_TEST).
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_by TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Payments can also go through CineBook's own test payment page (no money moves).
ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_provider_check;
ALTER TABLE payments ADD CONSTRAINT payments_provider_check CHECK (provider IN ('EASEBUZZ', 'LOCAL_TEST'));
-- Secret for the test payment page, so only the customer who started a payment can complete it.
ALTER TABLE payments ADD COLUMN IF NOT EXISTS access_token TEXT;


-- ---------------------------------------------------------------- Theatres & screens, food & beverages
-- (identical to migrations/016_theatres_food.sql)

-- Multiple theatres & screens, and food & beverages booked with tickets.
--
-- Theatres: CineBook stores theatres in the "cinemas" table (009 created it and moved every existing
-- screen into the default theatre "CineBook Demo Cinema", so no data is lost). screens.cinema_id is the
-- theatre_id, seats.screen_id links every seat to its screen, and a show is one movie on one screen.
-- The "theatres" view below gives the same rows under the exercise's names.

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


-- ---------------------------------------------------------------- Razorpay payments
-- (identical to migrations/017_razorpay.sql)

-- Payments move from Easebuzz to Razorpay. Old Easebuzz rows stay readable as history.

ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_provider_check;
ALTER TABLE payments ADD CONSTRAINT payments_provider_check
    CHECK (provider IN ('RAZORPAY', 'LOCAL_TEST', 'EASEBUZZ'));
ALTER TABLE payments ALTER COLUMN provider SET DEFAULT 'RAZORPAY';
-- The Razorpay payment link (plink_...) created for this attempt; its status is read back from Razorpay.
ALTER TABLE payments ADD COLUMN IF NOT EXISTS gateway_order_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS payments_gateway_order_id ON payments (gateway_order_id) WHERE gateway_order_id IS NOT NULL;
-- A saved choice of Easebuzz now means Razorpay.
UPDATE app_settings SET value = 'RAZORPAY', updated_at = now() WHERE key = 'payment_mode' AND value = 'EASEBUZZ';



-- ---------------------------------------------------------------- Database integrity
-- (identical to migrations/018_integrity.sql)
-- Database-level integrity for screens, seats, shows and food orders (audit remediation).
--
--  * a longer film duration is refused when it would make a scheduled show overlap the next one
--  * every booked seat is on the show's screen, and belongs to that booking's show
--  * food lines are checked on INSERT and UPDATE: own theatre, in stock, menu price, immutable history
--  * bookings.food_amount always equals the sum of the booking's food lines (checked at COMMIT)
--  * the default theatre that holds pre-theatre data is switched on only while customers hold tickets there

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



-- ---------------------------------------------------------------- Theatre-scoped staff
-- (identical to migrations/019_admin_scope.sql)
-- Theatre-scoped staff: a MANAGER or SUPPORT account can be limited to chosen theatres.
-- all_cinemas = TRUE keeps today's behaviour for existing staff; SUPER_ADMIN always has every theatre.
-- email: where administrative alerts are sent (optional).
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


-- ---------------------------------------------------------------- Email platform
-- (identical to migrations/020_email.sql)
-- Email platform: a transactional outbox of every email, one-time codes for email verification and
-- password reset, and the verified flag on customer accounts.
--
-- email_messages: a row is written in the same transaction as the event it reports (a confirmed booking
-- cannot lose its email). dedupe_key is UNIQUE, so a repeated event never queues a second email.
-- status: PENDING -> SENDING -> SENT | FAILED (PENDING again after a temporary failure, with backoff).
-- SENT means the provider ACCEPTED the message; delivery_status records what is known about the inbox
-- (SMTP cannot confirm delivery: it stays ACCEPTED unless a bounce or provider event says otherwise).
CREATE TABLE IF NOT EXISTS email_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('VERIFY_EMAIL', 'WELCOME', 'PASSWORD_RESET', 'BOOKING_CONFIRMED',
        'PAYMENT_RECEIPT', 'BOOKING_CANCELLED', 'REFUND_STATUS', 'SHOW_REMINDER', 'SHOW_CHANGED',
        'ADMIN_ALERT', 'TEST')),
    dedupe_key TEXT NOT NULL UNIQUE CHECK (char_length(dedupe_key) BETWEEN 1 AND 200),
    to_address TEXT NOT NULL CHECK (to_address ~ '^[^@\s]+@[^@\s]+$'),
    to_name TEXT,
    subject TEXT NOT NULL CHECK (char_length(subject) BETWEEN 1 AND 300),
    html_body TEXT NOT NULL,
    text_body TEXT NOT NULL,
    attachments JSONB NOT NULL DEFAULT '[]',            -- inline images: [{cid, mime, filename, base64}]
    booking_id BIGINT REFERENCES bookings(id) ON DELETE SET NULL,
    user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,           -- one-time codes: body scrubbed after sending, never resent
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENDING', 'SENT', 'FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_until TIMESTAMPTZ,
    provider TEXT,
    provider_message_id TEXT,
    provider_response TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK (delivery_status IN ('UNKNOWN', 'ACCEPTED', 'DELIVERED', 'BOUNCED', 'COMPLAINED')),
    last_error TEXT,
    resend_of BIGINT REFERENCES email_messages(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ,
    CHECK (status <> 'SENT' OR sent_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_email_messages_due ON email_messages (next_attempt_at) WHERE status IN ('PENDING', 'SENDING');
CREATE INDEX IF NOT EXISTS idx_email_messages_status ON email_messages (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_messages_booking ON email_messages (booking_id);

ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;

-- One-time codes (6 digits, stored only as a hash) for email verification and password reset.
CREATE TABLE IF NOT EXISTS user_email_codes (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK (purpose IN ('VERIFY_EMAIL', 'RESET_PASSWORD')),
    code_hash TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_user_email_codes_user ON user_email_codes (user_id, purpose, created_at DESC);


-- ---------------------------------------------------------------- Venue administration
-- (identical to migrations/021_venue_admin.sql)
-- Venue administration without touching history:
--  * screens.is_active: a closed screen takes no new shows (its past shows and bookings stay)
--  * seats.is_blocked: a broken seat is not sold for any show; it keeps its id and its past bookings
--  * menu_items.deleted_at: a removed menu item disappears from menus and cannot be ordered, but old
--    bookings keep pointing at it (and keep their own copied name and price)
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

-- 022_ticket_checkin
ALTER TABLE bookings
    ADD COLUMN IF NOT EXISTS checked_in_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS checked_in_by BIGINT REFERENCES admin_users(id) ON DELETE SET NULL;
