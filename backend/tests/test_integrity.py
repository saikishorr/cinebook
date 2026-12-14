"""Database-level integrity added by migration 018 (audit remediation).

Each rule is tested straight against PostgreSQL, the way a buggy script or a direct SQL session would
hit it, so the guarantee does not depend on the API code. Uses the throw-away theatres of `venue`.
"""
import secrets
import threading
from datetime import timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.errors import CheckViolation, ExclusionViolation, ForeignKeyViolation, UniqueViolation
from psycopg.rows import dict_row

from tests.test_theatres_food import _seat, venue as venue  # noqa: F401  (fixture)


def _connect(database_url):
    return psycopg.connect(database_url, row_factory=dict_row)


def _customer(conn, env):
    address = f"integrity-{secrets.token_hex(3)}-{env['tag']}@example.com"
    env["emails"].append(address)
    return conn.execute("INSERT INTO customers (full_name, email) VALUES ('Integrity', %s) RETURNING id",
                        (address,)).fetchone()["id"]


def _booking(conn, customer, show_id, total="200", food="0"):
    return conn.execute("""INSERT INTO bookings (booking_ref, customer_id, show_id, status, total_amount, food_amount)
                           VALUES (%s, %s, %s, 'PENDING', %s, %s) RETURNING id""",
                        ("BKI" + secrets.token_hex(3).upper(), customer, show_id, total, food)).fetchone()["id"]


# ---------------------------------------------------------------- film running time
def test_longer_running_time_cannot_make_shows_overlap(venue, database_url):
    screen = venue["screens"]["pune_2"]["id"]
    with _connect(database_url) as conn:
        film = conn.execute("""INSERT INTO movies (title, duration_minutes, language, certificate)
                               VALUES (%s, 100, 'English', 'U') RETURNING id""", (f"Runtime {venue['tag']}",)).fetchone()["id"]
        start = venue["start"] + timedelta(days=1)
        first = conn.execute("""INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price)
                                VALUES (%s, %s, %s, 200, 300) RETURNING id""", (film, screen, start)).fetchone()["id"]
        # 100 min + 20 min cleaning: the next show may start 120 minutes later.
        conn.execute("""INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price)
                        VALUES (%s, %s, %s, 200, 300)""", (film, screen, start + timedelta(minutes=120)))
        conn.commit()
        try:
            with pytest.raises(ExclusionViolation, match="overlap"):
                conn.execute("UPDATE movies SET duration_minutes = 101 WHERE id = %s", (film,))
            conn.rollback()
            conn.execute("UPDATE movies SET duration_minutes = 90 WHERE id = %s", (film,))      # shorter: fine
            conn.execute("UPDATE movies SET duration_minutes = 100 WHERE id = %s", (film,))     # back up to the gap: fine
            conn.commit()
            # A cancelled show no longer occupies the screen.
            conn.execute("UPDATE shows SET status = 'CANCELLED' WHERE screen_id = %s AND movie_id = %s AND id <> %s",
                         (screen, film, first))
            conn.execute("UPDATE movies SET duration_minutes = 150 WHERE id = %s", (film,))
            conn.commit()
        finally:
            conn.rollback()
            conn.execute("DELETE FROM shows WHERE movie_id = %s", (film,))
            conn.execute("DELETE FROM movies WHERE id = %s", (film,))
            conn.commit()


# ---------------------------------------------------------------- booked seats
def test_booked_seat_must_be_on_the_shows_screen_and_the_bookings_show(venue, database_url):
    show_1, show_2 = venue["shows"]["pune_1"]["id"], venue["shows"]["pune_2"]["id"]
    seat_screen_1 = _seat(database_url, venue["screens"]["pune_1"]["id"], "A1")
    seat_screen_2 = _seat(database_url, venue["screens"]["pune_2"]["id"], "A1")
    with _connect(database_url) as conn:
        customer = _customer(conn, venue)
        booking = _booking(conn, customer, show_1)
        conn.commit()
        with pytest.raises(CheckViolation, match="not on the screen"):        # Screen 2's A1 for a Screen 1 show
            conn.execute("INSERT INTO booking_seats (booking_id, show_id, seat_id, price) VALUES (%s, %s, %s, 200)",
                         (booking, show_1, seat_screen_2))
        conn.rollback()
        with pytest.raises(ForeignKeyViolation):                               # seat row for another show
            conn.execute("INSERT INTO booking_seats (booking_id, show_id, seat_id, price) VALUES (%s, %s, %s, 200)",
                         (booking, show_2, seat_screen_2))
        conn.rollback()
        conn.execute("INSERT INTO booking_seats (booking_id, show_id, seat_id, price) VALUES (%s, %s, %s, 200)",
                     (booking, show_1, seat_screen_1))
        conn.commit()
        with pytest.raises(CheckViolation):                                    # and cannot be moved there later
            conn.execute("UPDATE booking_seats SET seat_id = %s WHERE booking_id = %s", (seat_screen_2, booking))
        conn.rollback()


def test_twenty_concurrent_sales_of_one_seat_sell_it_once(venue, database_url):
    show = venue["shows"]["pune_1"]["id"]
    seat = _seat(database_url, venue["screens"]["pune_1"]["id"], "B3")
    with _connect(database_url) as conn:
        customer = _customer(conn, venue)
        conn.commit()
    barrier, sold, refused = threading.Barrier(20), [], []

    def buy():
        with _connect(database_url) as conn:
            try:
                booking = _booking(conn, customer, show)
                barrier.wait()
                conn.execute("INSERT INTO booking_seats (booking_id, show_id, seat_id, price) VALUES (%s, %s, %s, 200)",
                             (booking, show, seat))
                conn.commit()
                sold.append(booking)
            except UniqueViolation:
                conn.rollback()
                refused.append(1)

    threads = [threading.Thread(target=buy) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(sold) == 1 and len(refused) == 19
    with _connect(database_url) as conn:
        # The 19 losers rolled back their whole transaction: no booking rows were left behind.
        assert conn.execute("SELECT count(*) AS n FROM bookings WHERE customer_id = %s", (customer,)).fetchone()["n"] == 1


# ---------------------------------------------------------------- food lines and totals
def _food_line(conn, booking, item, quantity=1, price=None):
    if price is None:
        price = conn.execute("SELECT price FROM menu_items WHERE id = %s", (item,)).fetchone()["price"]
    conn.execute("""INSERT INTO booking_items (booking_id, menu_item_id, item_name, quantity, unit_price)
                    VALUES (%s, %s, 'Line', %s, %s)""", (booking, item, quantity, price))
    return Decimal(price) * quantity


def test_food_lines_are_checked_on_insert_and_update(venue, database_url):
    popcorn = venue["menu"][(venue["pune"]["id"], "Popcorn")]          # 250
    cola = venue["menu"][(venue["pune"]["id"], "Cola")]
    mumbai_popcorn = venue["menu"][(venue["mumbai"]["id"], "Popcorn")]
    show = venue["shows"]["pune_1"]["id"]
    with _connect(database_url) as conn:
        customer = _customer(conn, venue)
        booking = _booking(conn, customer, show, total="700", food="500")
        _food_line(conn, booking, popcorn, 2)
        conn.commit()
        with pytest.raises(CheckViolation, match="costs"):                    # client-chosen price
            _food_line(conn, booking, cola, 1, "0.01")
        conn.rollback()
        for change in ("menu_item_id = %s" % mumbai_popcorn, "unit_price = 1", "item_name = 'Other'"):
            with pytest.raises(CheckViolation, match="keeps its booking"):    # history is immutable
                conn.execute(f"UPDATE booking_items SET {change} WHERE booking_id = %s", (booking,))
            conn.rollback()
        # The quantity of an unpaid booking may change, but the total must follow at commit.
        conn.execute("UPDATE booking_items SET quantity = 3 WHERE booking_id = %s", (booking,))
        with pytest.raises(CheckViolation, match="add up to"):
            conn.commit()
        conn.execute("UPDATE booking_items SET quantity = 3 WHERE booking_id = %s", (booking,))
        conn.execute("UPDATE bookings SET food_amount = 750, total_amount = 950 WHERE id = %s", (booking,))
        conn.commit()
        conn.execute("UPDATE bookings SET status = 'CONFIRMED' WHERE id = %s", (booking,))
        conn.commit()
        with pytest.raises(CheckViolation, match="CONFIRMED"):                # a paid order is final
            conn.execute("UPDATE booking_items SET quantity = 1 WHERE booking_id = %s", (booking,))
        conn.rollback()


def test_food_amount_must_match_food_lines(venue, database_url):
    show = venue["shows"]["pune_1"]["id"]
    with _connect(database_url) as conn:
        customer = _customer(conn, venue)
        conn.commit()
        _booking(conn, customer, show, total="500", food="300")              # claims food, has none
        with pytest.raises(CheckViolation, match="add up to"):
            conn.commit()
        conn.rollback()
        booking = _booking(conn, customer, show, total="450", food="250")
        _food_line(conn, booking, venue["menu"][(venue["pune"]["id"], "Popcorn")])
        conn.commit()
        conn.execute("DELETE FROM booking_items WHERE booking_id = %s", (booking,))  # removing food alone
        with pytest.raises(CheckViolation, match="add up to"):
            conn.commit()


def test_menu_item_that_was_ordered_cannot_be_deleted(venue, database_url):
    popcorn = venue["menu"][(venue["pune"]["id"], "Popcorn")]
    with _connect(database_url) as conn:
        customer = _customer(conn, venue)
        booking = _booking(conn, customer, venue["shows"]["pune_1"]["id"], total="450", food="250")
        _food_line(conn, booking, popcorn)
        conn.commit()
        with pytest.raises(ForeignKeyViolation):
            conn.execute("DELETE FROM menu_items WHERE id = %s", (popcorn,))
        conn.rollback()
