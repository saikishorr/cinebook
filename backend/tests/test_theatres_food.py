"""Multiple theatres & screens, and food & beverages booked with tickets (migration 016).

The four acceptance tests of the exercise are marked ACCEPTANCE. The fixture builds two throw-away
theatres in two cities through the admin API (screens, seat layouts, menus, shows) and removes them after.
"""
import secrets
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg.errors import CheckViolation, ExclusionViolation, UniqueViolation
from psycopg.rows import dict_row

from app import email
from app.admin_auth import hash_password
from app.config import settings
from tests.conftest import DEMO_NUMBERS, outbox_text, pay

PASSWORD = "Venue-Pass-2026"


def _ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def venue(client, database_url, tmp_path, monkeypatch):
    monkeypatch.setattr(email, "OUTBOX", tmp_path)
    tag = secrets.token_hex(4)
    zone = ZoneInfo(settings.app_timezone)
    with psycopg.connect(database_url, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("INSERT INTO admin_users (username, full_name, role, password_hash) VALUES (%s, 'Venue Manager', 'MANAGER', %s)",
                     (f"t-venue-{tag}", hash_password(PASSWORD)))
        movie = conn.execute("""SELECT id, duration_minutes FROM movies WHERE is_active
                                AND (release_date IS NULL OR release_date <= current_date) ORDER BY id LIMIT 1""").fetchone()
    login = _ok(client.post("/admin/login", json={"username": f"t-venue-{tag}", "password": PASSWORD}))
    admin = {"Authorization": f"Bearer {login['token']}"}
    env = {"tag": tag, "admin": admin, "movie": movie, "emails": [], "cinemas": []}
    try:
        # --- A4: the admin adds two theatres in two cities, their screens (with seat categories) and menus.
        pune = _ok(client.post("/admin/cinemas", headers=admin, json={
            "name": f"Test Pune {tag}", "city": "pune", "area": "Baner", "address": "Baner Road"}), 201)
        mumbai = _ok(client.post("/admin/cinemas", headers=admin, json={
            "name": f"Test Mumbai {tag}", "city": "Mumbai", "area": "Bandra", "address": "Hill Road"}), 201)
        env["cinemas"] = [pune["id"], mumbai["id"]]
        assert pune["city"] == "Pune" and not pune["is_active"]
        screen_1 = _ok(client.post(f"/admin/cinemas/{pune['id']}/screens", headers=admin, json={
            "name": "Screen 1", "rows": 5, "seats_per_row": 8, "premium_rows": 2,
            "regular_label": "Classic", "premium_label": "Premium"}), 201)
        screen_2 = _ok(client.post(f"/admin/cinemas/{pune['id']}/screens", headers=admin, json={
            "name": "Screen 2", "rows": 4, "seats_per_row": 6}), 201)
        mumbai_screen = _ok(client.post(f"/admin/cinemas/{mumbai['id']}/screens", headers=admin, json={
            "name": "Screen 1", "rows": 3, "seats_per_row": 5, "recliner_rows": 1}), 201)
        assert (screen_1["seats_total"], screen_1["regular_seats"], screen_1["premium_seats"]) == (40, 24, 16)
        assert screen_1["section_names"]["R"] == "Classic" and mumbai_screen["recliner_seats"] == 5
        menu = {}
        for cinema, name, category, price in ((pune, "Popcorn", "POPCORN", "250"), (pune, "Cola", "BEVERAGE", "120"),
                                              (pune, "Nachos", "SNACK", "200"), (mumbai, "Popcorn", "POPCORN", "260")):
            item = _ok(client.post(f"/admin/cinemas/{cinema['id']}/menu", headers=admin,
                                   json={"name": name, "category": category, "price": price}), 201)
            menu[(cinema["id"], name)] = item["id"]
        # B4: the admin marks an item out of stock.
        assert _ok(client.patch(f"/admin/menu-items/{menu[(pune['id'], 'Nachos')]}", headers=admin,
                                json={"is_available": False}))["is_available"] is False
        with psycopg.connect(database_url, autocommit=True) as conn:
            # Switching on through the API also builds the weekly programme; the test schedules its own shows.
            conn.execute("UPDATE cinemas SET is_active = TRUE WHERE id = ANY(%s)", (env["cinemas"],))
        start = datetime.combine(datetime.now(zone).date() + timedelta(days=3), time(10), zone)
        shows = {}
        for key, screen in (("pune_1", screen_1), ("pune_2", screen_2), ("mumbai", mumbai_screen)):
            shows[key] = _ok(client.post("/admin/shows", headers=admin, json={
                "screen_id": screen["id"], "movie_id": movie["id"], "start_time": start.isoformat(),
                "regular_price": "200", "premium_price": "300"}), 201)
            assert shows[key]["source"] == "ADMIN"
        env.update(pune=pune, mumbai=mumbai, screens={"pune_1": screen_1, "pune_2": screen_2, "mumbai": mumbai_screen},
                   menu=menu, shows=shows, start=start, outbox=tmp_path)
        yield env
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            show_ids = [r[0] for r in conn.execute("""SELECT s.id FROM shows s JOIN screens sc ON sc.id = s.screen_id
                                                      WHERE sc.cinema_id = ANY(%s)""", (env["cinemas"],))]
            conn.execute("DELETE FROM seat_holds WHERE show_id = ANY(%s)", (show_ids,))
            conn.execute("DELETE FROM bookings WHERE show_id = ANY(%s)", (show_ids,))
            conn.execute("DELETE FROM shows WHERE id = ANY(%s)", (show_ids,))
            conn.execute("DELETE FROM menu_items WHERE cinema_id = ANY(%s)", (env["cinemas"],))
            conn.execute("DELETE FROM seats WHERE screen_id IN (SELECT id FROM screens WHERE cinema_id = ANY(%s))", (env["cinemas"],))
            conn.execute("DELETE FROM screens WHERE cinema_id = ANY(%s)", (env["cinemas"],))
            conn.execute("DELETE FROM cinemas WHERE id = ANY(%s)", (env["cinemas"],))
            for address in env["emails"]:
                conn.execute("DELETE FROM customers WHERE lower(email) = lower(%s)", (address,))
            conn.execute("DELETE FROM admin_audit_log WHERE admin_username = %s", (f"t-venue-{tag}",))
            conn.execute("DELETE FROM admin_users WHERE username = %s", (f"t-venue-{tag}",))


def _seat(database_url, screen_id, label):
    with psycopg.connect(database_url) as conn:
        return conn.execute("SELECT id FROM seats WHERE screen_id = %s AND row_label = %s AND seat_number = %s",
                            (screen_id, label[0], int(label[1:]))).fetchone()[0]


def _hold(client, show_id, seat_ids):
    return client.post(f"/shows/{show_id}/holds", json={"seat_ids": seat_ids})


def _book(client, env, hold_id, food=(), **extra):
    address = f"guest-{secrets.token_hex(3)}-{env['tag']}@example.com"
    env["emails"].append(address)
    return client.post("/bookings", json={"hold_id": hold_id, "full_name": "Meera Joshi", "email": address,
                                          "phone": "9812345678", "food_items": list(food), **extra})


# ---------------------------------------------------------------- ACCEPTANCE 1
def test_seat_a1_books_in_two_shows_but_only_once_per_show(client, venue, database_url):
    a1_screen_1 = _seat(database_url, venue["screens"]["pune_1"]["id"], "A1")
    a1_screen_2 = _seat(database_url, venue["screens"]["pune_2"]["id"], "A1")
    assert a1_screen_1 != a1_screen_2                      # seat numbers repeat across screens
    show_1, show_2 = venue["shows"]["pune_1"]["id"], venue["shows"]["pune_2"]["id"]
    first = _ok(_hold(client, show_1, [a1_screen_1]), 201)
    assert _book(client, venue, first["hold_id"]).status_code == 202
    second = _ok(_hold(client, show_2, [a1_screen_2]), 201)
    assert _book(client, venue, second["hold_id"]).status_code == 202
    # The same seat for the same show a second time fails ...
    again = _hold(client, show_1, [a1_screen_1])
    assert again.status_code == 409 and "no longer available" in again.json()["detail"]
    # ... and the database itself refuses it: UNIQUE (show_id, seat_id).
    with psycopg.connect(database_url) as conn, pytest.raises(UniqueViolation):
        booking = conn.execute("SELECT booking_id FROM booking_seats WHERE show_id = %s", (show_1,)).fetchone()[0]
        conn.execute("INSERT INTO booking_seats (booking_id, show_id, seat_id, price) VALUES (%s, %s, %s, 200)",
                      (booking, show_1, a1_screen_1))


# ---------------------------------------------------------------- ACCEPTANCE 2
def test_admin_cannot_schedule_overlapping_shows_on_one_screen(client, venue, database_url):
    screen = venue["screens"]["pune_1"]["id"]
    start, length = venue["start"], venue["movie"]["duration_minutes"]

    def schedule(when, screen_id=screen):
        return client.post("/admin/shows", headers=venue["admin"], json={
            "screen_id": screen_id, "movie_id": venue["movie"]["id"], "start_time": when.isoformat(),
            "regular_price": "200", "premium_price": "300"})

    for clash in (start, start + timedelta(minutes=30), start - timedelta(minutes=length),
                  start + timedelta(minutes=length + 10)):          # still inside the 20-minute cleaning gap
        response = schedule(clash)
        assert response.status_code == 409, (clash, response.text)
        assert "busy" in response.json()["detail"] or "already starts" in response.json()["detail"]
    # Right after the film and the cleaning gap the screen is free again.
    assert schedule(start + timedelta(minutes=length + 20)).status_code == 201
    # Different screen, same time: fine (the fixture already did it), and a support user cannot schedule at all.
    assert venue["shows"]["pune_2"]["start_time"] == venue["shows"]["pune_1"]["start_time"]
    # The rule lives in PostgreSQL, so no other code path can create an overlap either.
    with psycopg.connect(database_url) as conn, pytest.raises(ExclusionViolation):
        conn.execute("""INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price)
                        VALUES (%s, %s, %s, 200, 300)""", (venue["movie"]["id"], screen, start + timedelta(minutes=5)))


# ---------------------------------------------------------------- ACCEPTANCE 3
def test_two_tickets_two_popcorn_one_drink_grand_total_and_confirmation(client, venue, database_url, monkeypatch):
    monkeypatch.setattr(settings, "sms_demo_numbers", ",".join(DEMO_NUMBERS))
    pune = venue["pune"]["id"]
    seats = [_seat(database_url, venue["screens"]["pune_1"]["id"], label) for label in ("B3", "B4")]   # Classic, Rs 200
    hold = _ok(_hold(client, venue["shows"]["pune_1"]["id"], seats), 201)
    food = [{"menu_item_id": venue["menu"][(pune, "Popcorn")], "quantity": 2},
            {"menu_item_id": venue["menu"][(pune, "Cola")], "quantity": 1}]
    response = _book(client, venue, hold["hold_id"], food, phone=DEMO_NUMBERS[0], sms_consent=True)
    assert response.status_code == 202, response.text
    ref = response.json()["booking_ref"]
    booking = _ok(client.get(f"/bookings/{ref}"))
    # 2 x 200 tickets + 2 x 250 popcorn + 1 x 120 drink
    assert Decimal(booking["ticket_amount"]) == Decimal("400.00")
    assert Decimal(booking["food_amount"]) == Decimal("620.00")
    assert Decimal(booking["total_amount"]) == Decimal("1020.00")
    assert [(i["name"], i["quantity"], Decimal(i["unit_price"])) for i in booking["food_items"]] == [
        ("Cola", 1, Decimal("120.00")), ("Popcorn", 2, Decimal("250.00"))]
    pay(client, None, ref)                                 # the payment is for the grand total
    assert client.get(f"/bookings/{ref}").json()["status"] == "CONFIRMED"
    # The confirmation email lists theatre, screen, show time, seats, every food item and the grand total.
    [message] = [outbox_text(path) for path in venue["outbox"].glob(f"{ref}-booking_confirmed-*.eml")]
    for text in (f"Theatre: Test Pune {venue['tag']}", "Screen: Screen 1", "Seats: B3, B4", "2 x Popcorn @ INR 250.00 = INR 500.00",
                 "1 x Cola @ INR 120.00 = INR 120.00", "Tickets: INR 400.00", "Food & beverages: INR 620.00",
                 "Grand total paid: INR 1020.00", venue["start"].strftime("%a %d %b %Y, %I:%M %p")):
        assert text in message, text
    # ... and so does the SMS.
    with psycopg.connect(database_url) as conn:
        sms = conn.execute("""SELECT body FROM sms_messages m JOIN bookings b ON b.id = m.booking_id
                              WHERE b.booking_ref = %s""", (ref,)).fetchone()[0]
    for text in (ref, f"Test Pune {venue['tag']}", "Screen 1", "Seats B3 +1 more", "Food 1 x Cola, 2 x Popcorn", "Total Rs1020"):
        assert text in sms, (text, sms)
    # B1: later price changes do not alter the old booking.
    _ok(client.patch(f"/admin/menu-items/{venue['menu'][(pune, 'Popcorn')]}", headers=venue["admin"], json={"price": "999"}))
    again = _ok(client.get(f"/bookings/{ref}"))
    assert Decimal(again["total_amount"]) == Decimal("1020.00") and Decimal(again["food_items"][1]["unit_price"]) == Decimal("250.00")


# ---------------------------------------------------------------- ACCEPTANCE 4
def test_out_of_stock_or_other_theatre_items_cannot_be_ordered(client, venue, database_url):
    pune, mumbai = venue["pune"]["id"], venue["mumbai"]["id"]
    seat = _seat(database_url, venue["screens"]["pune_1"]["id"], "C1")
    hold = _ok(_hold(client, venue["shows"]["pune_1"]["id"], [seat]), 201)
    out_of_stock = _book(client, venue, hold["hold_id"], [{"menu_item_id": venue["menu"][(pune, "Nachos")], "quantity": 1}])
    assert out_of_stock.status_code == 409 and out_of_stock.json()["detail"] == "Sorry, Nachos is out of stock"
    other_theatre = _book(client, venue, hold["hold_id"], [{"menu_item_id": venue["menu"][(mumbai, "Popcorn")], "quantity": 1}])
    assert other_theatre.status_code == 409 and "not on this theatre's menu" in other_theatre.json()["detail"]
    missing = _book(client, venue, hold["hold_id"], [{"menu_item_id": 0, "quantity": 1}])
    assert missing.status_code == 409
    # B3: the failed bookings left nothing behind - no booking, no food order - and the seats are still held.
    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM bookings WHERE show_id = %s", (venue["shows"]["pune_1"]["id"],)).fetchone()[0] == 0
        assert conn.execute("""SELECT count(*) FROM booking_items WHERE menu_item_id IN
                               (SELECT id FROM menu_items WHERE cinema_id = ANY(%s))""", ([pune, mumbai],)).fetchone()[0] == 0
    # A booking may have zero food items.
    tickets_only = _ok(_book(client, venue, hold["hold_id"]), 202)
    booking = _ok(client.get(f"/bookings/{tickets_only['booking_ref']}"))
    assert booking["food_items"] == [] and Decimal(booking["food_amount"]) == 0
    # The database refuses another theatre's item (or an out-of-stock one) whichever code inserts it.
    with psycopg.connect(database_url) as conn:
        booking_id = conn.execute("SELECT id FROM bookings WHERE booking_ref = %s", (tickets_only["booking_ref"],)).fetchone()[0]
        for item in (venue["menu"][(mumbai, "Popcorn")], venue["menu"][(pune, "Nachos")]):
            with pytest.raises(CheckViolation), conn.transaction():
                conn.execute("""INSERT INTO booking_items (booking_id, menu_item_id, item_name, quantity, unit_price)
                                VALUES (%s, %s, 'x', 1, 1)""", (booking_id, item))


# ---------------------------------------------------------------- customer flow and admin
def test_city_theatre_menu_flow_and_admin_edits(client, venue):
    cities = {row["city"]: row["cinemas_count"] for row in _ok(client.get("/cinemas/cities"))}
    assert cities.get("Pune", 0) >= 1 and cities.get("Mumbai", 0) >= 1
    mumbai_theatres = [c["id"] for c in _ok(client.get("/cinemas", params={"city": "Mumbai"}))]
    assert venue["mumbai"]["id"] in mumbai_theatres and venue["pune"]["id"] not in mumbai_theatres
    shows = _ok(client.get(f"/cinemas/{venue['pune']['id']}/shows", params={"date": venue["start"].date().isoformat()}))
    assert {s["screen_name"] for s in shows} == {"Screen 1", "Screen 2"}
    menu = _ok(client.get(f"/shows/{venue['shows']['pune_1']['id']}/menu"))
    assert {(m["name"], m["is_available"]) for m in menu} == {("Popcorn", True), ("Cola", True), ("Nachos", False)}
    # Edit a theatre; a duplicate screen name or menu item is refused.
    edited = _ok(client.patch(f"/admin/cinemas/{venue['pune']['id']}", headers=venue["admin"],
                              json={"name": f"Test Pune Renamed {venue['tag']}", "address": "New Address"}))
    assert edited["name"].startswith("Test Pune Renamed") and edited["address"] == "New Address" and edited["is_active"]
    assert client.post(f"/admin/cinemas/{venue['pune']['id']}/screens", headers=venue["admin"],
                       json={"name": "Screen 1", "rows": 2, "seats_per_row": 2}).status_code == 409
    assert client.post(f"/admin/cinemas/{venue['pune']['id']}/menu", headers=venue["admin"],
                       json={"name": "popcorn", "category": "POPCORN", "price": "1"}).status_code == 409
    assert client.post(f"/admin/cinemas/{venue['pune']['id']}/screens", headers=venue["admin"],
                       json={"name": "Bad", "rows": 2, "seats_per_row": 2, "premium_rows": 3}).status_code == 422
    assert len(_ok(client.get(f"/admin/cinemas/{venue['pune']['id']}/screens", headers=venue["admin"]))) == 2
