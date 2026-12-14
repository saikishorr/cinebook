-- Add the two example screens. ON CONFLICT keeps this seed repeatable.
INSERT INTO screens (cinema_id, name, total_rows, seats_per_row)
SELECT c.id, v.name, v.rows, v.columns FROM cinemas c
CROSS JOIN (VALUES ('Screen 1', 8, 12), ('Screen 2', 6, 10)) v(name, rows, columns)
WHERE c.osm_id IS NULL AND c.name = 'CineBook Demo Cinema'
ON CONFLICT (cinema_id, name) DO UPDATE
SET total_rows = EXCLUDED.total_rows,
    seats_per_row = EXCLUDED.seats_per_row;

-- Build each screen's seat grid with generate_series; rear rows are premium.
INSERT INTO seats (screen_id, row_label, seat_number, seat_type)
SELECT s.id,
       chr(64 + r.row_no),
       n.seat_no,
       CASE
           WHEN s.name = 'Screen 1' AND r.row_no IN (7, 8) THEN 'PREMIUM'
           WHEN s.name = 'Screen 2' AND r.row_no = 6 THEN 'PREMIUM'
           ELSE 'REGULAR'
       END
FROM screens AS s
CROSS JOIN LATERAL generate_series(1, s.total_rows) AS r(row_no)
CROSS JOIN LATERAL generate_series(1, s.seats_per_row) AS n(seat_no)
WHERE s.name IN ('Screen 1', 'Screen 2') AND s.cinema_id IN (SELECT id FROM cinemas WHERE osm_id IS NULL AND name = 'CineBook Demo Cinema')
ON CONFLICT (screen_id, row_label, seat_number) DO UPDATE
SET seat_type = EXCLUDED.seat_type;

-- Three fictional films in a Hindi and English mix.
INSERT INTO movies (title, description, duration_minutes, language, certificate, poster_url)
SELECT v.title, v.description, v.duration_minutes, v.language, v.certificate, v.poster_url
FROM (VALUES
    ('Monsoon Junction', 'Two strangers uncover a family secret during a rain-soaked train journey.', 142, 'Hindi', 'UA', NULL),
    ('The Last Signal', 'A radio astronomer receives a message that may change life on Earth.', 128, 'English', 'UA', NULL),
    ('Chandni Chowk Express', 'A quick-witted chef races across Delhi to save her family restaurant.', 119, 'Hindi', 'U', NULL)
) AS v(title, description, duration_minutes, language, certificate, poster_url)
WHERE NOT EXISTS (SELECT 1 FROM movies AS m WHERE m.title = v.title);

-- Schedule four daily shows for each screen for the next seven Kolkata calendar days.
-- Movie selection rotates through the three sample films over the full schedule.
WITH movie_list AS (
    SELECT id, row_number() OVER (ORDER BY title) AS movie_no
    FROM movies
    WHERE title IN ('Monsoon Junction', 'The Last Signal', 'Chandni Chowk Express')
      -- Once real movies are imported (scripts/import_tmdb.py) the samples are hidden;
      -- then this seed must not hand the coming week's shows back to them.
      AND is_active
), schedule AS (
    SELECT s.id AS screen_id,
           ((now() AT TIME ZONE 'Asia/Kolkata')::date + d.day_offset + t.show_time)
               AT TIME ZONE 'Asia/Kolkata' AS start_time,
           row_number() OVER (ORDER BY d.day_offset, t.time_no, s.name) AS show_no
    FROM screens AS s
    CROSS JOIN generate_series(1, 7) AS d(day_offset)
    CROSS JOIN (VALUES
        (1, TIME '10:00'),
        (2, TIME '14:00'),
        (3, TIME '18:00'),
        (4, TIME '21:30')
    ) AS t(time_no, show_time)
    WHERE s.name IN ('Screen 1', 'Screen 2') AND s.cinema_id IN (SELECT id FROM cinemas WHERE osm_id IS NULL AND name = 'CineBook Demo Cinema')
)
INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price, status)
SELECT m.id, schedule.screen_id, schedule.start_time, 200.00, 350.00, 'SCHEDULED'
FROM schedule
JOIN movie_list AS m ON m.movie_no = ((schedule.show_no - 1) % 3) + 1
ON CONFLICT (screen_id, start_time) DO NOTHING;

-- Add catalog details to both new and previously seeded films.
UPDATE movies SET genres = ARRAY['Drama', 'Mystery'], release_date = DATE '2026-10-03'
WHERE title = 'Monsoon Junction';
UPDATE movies SET genres = ARRAY['Science Fiction', 'Thriller'], release_date = DATE '2026-10-10'
WHERE title = 'The Last Signal';
UPDATE movies SET genres = ARRAY['Comedy', 'Adventure'], release_date = DATE '2026-10-17'
WHERE title = 'Chandni Chowk Express';

-- ---------------------------------------------------------------- Theatres, screens and food (migration 016)
-- Two CineBook theatres in two cities, each with its own screens, seat categories and food menu.
-- source_key 'seed:...' keeps them switched on when the curated Pune import runs.
INSERT INTO cinemas (source_key, name, chain, area, address, city, latitude, longitude, location_precision, is_active)
VALUES
    ('seed:cinebook-pune-central', 'CineBook Pune Central', 'CineBook', 'Shivajinagar',
     'FC Road, Shivajinagar, Pune 411005', 'Pune', 18.5236, 73.8411, 'area', TRUE),
    ('seed:cinebook-mumbai-andheri', 'CineBook Andheri West', 'CineBook', 'Andheri West',
     'Link Road, Andheri West, Mumbai 400053', 'Mumbai', 19.1364, 72.8296, 'area', TRUE)
ON CONFLICT (source_key) DO UPDATE SET is_active = TRUE, city = EXCLUDED.city;

-- Screens: rows x seats per row; the rear rows are Premium and the very back rows Recliner.
INSERT INTO screens (cinema_id, name, format, total_rows, seats_per_row, section_names)
SELECT c.id, v.name, v.format, v.total_rows, v.seats_per_row,
       '{"R":"Classic","P":"Premium","L":"Recliner"}'::jsonb
FROM cinemas c
JOIN (VALUES
    ('seed:cinebook-pune-central',   'Screen 1', 'Dolby Atmos', 10, 14),
    ('seed:cinebook-pune-central',   'Screen 2', '2D',           8, 12),
    ('seed:cinebook-pune-central',   'Screen 3', '3D',           6, 10),
    ('seed:cinebook-mumbai-andheri', 'Screen 1', 'IMAX',        12, 16),
    ('seed:cinebook-mumbai-andheri', 'Screen 2', '2D',           8, 12)
) AS v(source_key, name, format, total_rows, seats_per_row) ON v.source_key = c.source_key
ON CONFLICT (cinema_id, name) DO NOTHING;

INSERT INTO seats (screen_id, row_label, seat_number, seat_type)
SELECT sc.id, chr(64 + r.row_no), n.seat_no,
       CASE WHEN sc.total_rows >= 10 AND r.row_no = sc.total_rows THEN 'RECLINER'
            WHEN r.row_no > sc.total_rows - (CASE WHEN sc.total_rows >= 10 THEN 3 ELSE 2 END) THEN 'PREMIUM'
            ELSE 'REGULAR' END
FROM screens sc JOIN cinemas c ON c.id = sc.cinema_id
CROSS JOIN LATERAL generate_series(1, sc.total_rows) AS r(row_no)
CROSS JOIN LATERAL generate_series(1, sc.seats_per_row) AS n(seat_no)
WHERE c.source_key IN ('seed:cinebook-pune-central', 'seed:cinebook-mumbai-andheri')
ON CONFLICT (screen_id, row_label, seat_number) DO NOTHING;

-- Menus: 8 items per seeded theatre (Mumbai prices are a little higher).
INSERT INTO menu_items (cinema_id, name, category, price, description)
SELECT c.id, v.name, v.category,
       CASE WHEN c.source_key = 'seed:cinebook-mumbai-andheri' THEN v.price + 20 ELSE v.price END, v.description
FROM cinemas c
CROSS JOIN (VALUES
    ('Salted Popcorn (Regular)',  'POPCORN',  180.00, 'Freshly popped, lightly salted'),
    ('Caramel Popcorn (Large)',   'POPCORN',  290.00, 'Crunchy caramel coating'),
    ('Cheese Nachos',             'SNACK',    220.00, 'Tortilla chips with warm cheese dip'),
    ('Veg Samosa (2 pcs)',        'SNACK',    120.00, 'With mint chutney'),
    ('Coca-Cola (500 ml)',        'BEVERAGE', 130.00, 'Chilled fountain drink'),
    ('Cold Coffee',               'BEVERAGE', 170.00, 'Iced, with a scoop of vanilla'),
    ('Chocolate Brownie',         'DESSERT',  150.00, 'Served warm'),
    ('Movie Combo',               'COMBO',    399.00, 'Large salted popcorn + 2 drinks')
) AS v(name, category, price, description)
WHERE c.source_key IN ('seed:cinebook-pune-central', 'seed:cinebook-mumbai-andheri')
ON CONFLICT (cinema_id, lower(name)) WHERE deleted_at IS NULL DO NOTHING;
-- One item out of stock in Pune, so the "cannot order out-of-stock items" rule can be tried at once.
UPDATE menu_items SET is_available = FALSE
WHERE name = 'Chocolate Brownie'
  AND cinema_id = (SELECT id FROM cinemas WHERE source_key = 'seed:cinebook-pune-central');

-- Every other theatre gets a standard starter menu the first time (managers edit it in the admin console).
INSERT INTO menu_items (cinema_id, name, category, price, description)
SELECT c.id, v.name, v.category, v.price, v.description
FROM cinemas c
CROSS JOIN (VALUES
    ('Salted Popcorn (Regular)', 'POPCORN',  180.00, 'Freshly popped, lightly salted'),
    ('Caramel Popcorn (Large)',  'POPCORN',  290.00, 'Crunchy caramel coating'),
    ('Cheese Nachos',            'SNACK',    220.00, 'Tortilla chips with warm cheese dip'),
    ('Coca-Cola (500 ml)',       'BEVERAGE', 130.00, 'Chilled fountain drink'),
    ('Mineral Water',            'BEVERAGE',  60.00, '1 litre'),
    ('Movie Combo',              'COMBO',    399.00, 'Large salted popcorn + 2 drinks')
) AS v(name, category, price, description)
WHERE NOT EXISTS (SELECT 1 FROM menu_items m WHERE m.cinema_id = c.id)
ON CONFLICT (cinema_id, lower(name)) WHERE deleted_at IS NULL DO NOTHING;

-- Shows for the two seeded theatres, so a fresh database can be booked end to end straight away:
-- four shows a day on every seeded screen for the next seven days, rotating through the active, released
-- films that fit a 3.5-hour slot (210 min >= film + 20 min cleaning gap). A slot that would overlap a show
-- already on that screen (from an earlier run or the weekly programme) is skipped, so this stays repeatable.
WITH films AS (
    SELECT id, duration_minutes, release_date, row_number() OVER (ORDER BY id) AS film_no, count(*) OVER () AS films
    FROM movies WHERE is_active AND duration_minutes <= 190
), slots AS (
    SELECT sc.id AS screen_id, c.source_key,
           ((now() AT TIME ZONE 'Asia/Kolkata')::date + d.day_offset + t.show_time) AT TIME ZONE 'Asia/Kolkata' AS start_time,
           (now() AT TIME ZONE 'Asia/Kolkata')::date + d.day_offset AS show_day,
           row_number() OVER (ORDER BY d.day_offset, t.time_no, c.source_key, sc.name) AS slot_no
    FROM screens sc JOIN cinemas c ON c.id = sc.cinema_id
    CROSS JOIN generate_series(0, 6) AS d(day_offset)
    CROSS JOIN (VALUES (1, TIME '10:00'), (2, TIME '13:30'), (3, TIME '17:00'), (4, TIME '20:30')) AS t(time_no, show_time)
    WHERE c.source_key IN ('seed:cinebook-pune-central', 'seed:cinebook-mumbai-andheri')
), planned AS (
    SELECT slots.screen_id, slots.start_time, f.id AS movie_id, f.duration_minutes,
           CASE WHEN slots.source_key LIKE '%mumbai%' THEN 230 ELSE 200 END AS regular_price,
           CASE WHEN slots.source_key LIKE '%mumbai%' THEN 380 ELSE 350 END AS premium_price,
           CASE WHEN slots.source_key LIKE '%mumbai%' THEN 650 ELSE 600 END AS recliner_price
    FROM slots JOIN films f ON f.film_no = ((slots.slot_no - 1) % f.films) + 1
    WHERE slots.start_time > now() + interval '1 hour'
      AND (f.release_date IS NULL OR f.release_date <= slots.show_day)
)
INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price, recliner_price, status)
SELECT p.movie_id, p.screen_id, p.start_time, p.regular_price, p.premium_price, p.recliner_price, 'SCHEDULED'
FROM planned p
WHERE NOT EXISTS (
    SELECT 1 FROM shows s JOIN movies m ON m.id = s.movie_id
    WHERE s.screen_id = p.screen_id AND s.status = 'SCHEDULED'
      AND s.start_time < p.start_time + make_interval(mins => p.duration_minutes) + interval '20 minutes'
      AND p.start_time < s.start_time + make_interval(mins => m.duration_minutes) + interval '20 minutes')
ON CONFLICT (screen_id, start_time) DO NOTHING;
