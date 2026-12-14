"""Screen editing and closing, seat changes and menu removal (migration 021) never alter history."""
from decimal import Decimal

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.conftest import pay
from tests.test_theatres_food import _book, _hold, _ok, _seat, venue as venue  # noqa: F401  (fixture)


def test_screen_edit_close_and_reopen(client, venue, database_url):
    admin, screen = venue["admin"], venue["screens"]["pune_2"]
    show = venue["shows"]["pune_2"]
    hold = _ok(_hold(client, show["id"], [_seat(database_url, screen["id"], "A1")]), 201)["hold_id"]
    ref = _ok(_book(client, venue, hold), 202)["booking_ref"]
    pay(client, None, ref)
    edited = _ok(client.patch(f"/admin/screens/{screen['id']}", headers=admin,
                              json={"name": "Audi 2", "format": "3D", "premium_label": "Gold"}))
    assert (edited["name"], edited["format"], edited["section_names"]["P"]) == ("Audi 2", "3D", "Gold")
    # A sold show keeps the screen open until the show is cancelled.
    refused = client.patch(f"/admin/screens/{screen['id']}", headers=admin, json={"is_active": False})
    assert refused.status_code == 409 and "bookings" in refused.json()["detail"]
    _ok(client.post(f"/admin/shows/{show['id']}/cancel", headers=admin, json={"reason": "Screen maintenance"}))
    closed = _ok(client.patch(f"/admin/screens/{screen['id']}", headers=admin, json={"is_active": False}))
    assert closed["is_active"] is False and closed["upcoming_shows"] == 0
    new_show = {"screen_id": screen["id"], "movie_id": venue["movie"]["id"], "regular_price": "200", "premium_price": "300",
                "start_time": (venue["start"].replace(hour=18)).isoformat()}
    assert client.post("/admin/shows", headers=admin, json=new_show).status_code == 409
    with psycopg.connect(database_url) as conn, pytest.raises(CheckViolation, match="closed"):
        conn.execute("""INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price)
                        VALUES (%s, %s, now() + interval '9 days', 200, 300)""", (venue["movie"]["id"], screen["id"]))
    # History intact: the cancelled booking still reads back with its seat and price.
    booking = _ok(client.get(f"/bookings/{ref}"))
    assert booking["status"] == "CANCELLED" and booking["screen_name"] == "Audi 2"
    assert _ok(client.patch(f"/admin/screens/{screen['id']}", headers=admin, json={"is_active": True}))["is_active"]
    assert client.post("/admin/shows", headers=admin, json=new_show).status_code == 201


def test_seat_changes_keep_ids_and_past_prices(client, venue, database_url):
    admin, screen, show = venue["admin"], venue["screens"]["pune_1"], venue["shows"]["pune_1"]
    sold, spare = _seat(database_url, screen["id"], "A1"), _seat(database_url, screen["id"], "A2")
    hold = _ok(_hold(client, show["id"], [sold]), 201)["hold_id"]
    ref = _ok(_book(client, venue, hold), 202)["booking_ref"]
    pay(client, None, ref)
    # A sold seat cannot be put out of service; a spare one can, and then it cannot be held.
    assert client.patch(f"/admin/screens/{screen['id']}/seats", headers=admin,
                        json={"seat_ids": [sold], "is_blocked": True}).status_code == 409
    blocked = _ok(client.patch(f"/admin/screens/{screen['id']}/seats", headers=admin, json={"seat_ids": [spare], "is_blocked": True}))
    assert blocked["blocked_seats"] == 1
    seat_map = _ok(client.get(f"/shows/{show['id']}/seats"))
    assert next(s for s in seat_map["seats"] if s["id"] == spare)["status"] == "BLOCKED"
    assert _hold(client, show["id"], [spare]).status_code == 400
    # Upgrading row A to Premium changes future prices only; seat ids and the paid price stay.
    _ok(client.patch(f"/admin/screens/{screen['id']}/seats", headers=admin, json={"seat_ids": [sold, spare], "seat_type": "PREMIUM"}))
    seat_map = _ok(client.get(f"/shows/{show['id']}/seats"))
    assert next(s for s in seat_map["seats"] if s["id"] == sold)["seat_type"] == "PREMIUM"
    assert Decimal(_ok(client.get(f"/bookings/{ref}"))["seats"][0]["price"]) == Decimal("200.00")
    # Rows can be added at the back without renumbering anything.
    before = {s["id"] for s in seat_map["seats"]}
    grown = _ok(client.post(f"/admin/screens/{screen['id']}/rows", headers=admin, json={"rows": 1, "seat_type": "RECLINER"}), 201)
    assert grown["total_rows"] == 6 and grown["recliner_seats"] == 8
    after = {s["id"] for s in _ok(client.get(f"/shows/{show['id']}/seats"))["seats"]}
    assert before < after and len(after - before) == 8


def test_menu_item_removal_is_soft(client, venue, database_url):
    admin, pune = venue["admin"], venue["pune"]["id"]
    popcorn = venue["menu"][(pune, "Popcorn")]
    show = venue["shows"]["pune_1"]["id"]
    hold = _ok(_hold(client, show, [_seat(database_url, venue["screens"]["pune_1"]["id"], "D1")]), 201)["hold_id"]
    ref = _ok(_book(client, venue, hold, [{"menu_item_id": popcorn, "quantity": 1}]), 202)["booking_ref"]
    assert client.delete(f"/admin/menu-items/{popcorn}", headers=admin).status_code == 204
    assert popcorn not in {i["id"] for i in _ok(client.get(f"/shows/{show}/menu"))}
    assert popcorn not in {i["id"] for i in _ok(client.get(f"/admin/cinemas/{pune}/menu", headers=admin))}
    hold = _ok(_hold(client, show, [_seat(database_url, venue["screens"]["pune_1"]["id"], "D2")]), 201)["hold_id"]
    assert _book(client, venue, hold, [{"menu_item_id": popcorn, "quantity": 1}]).status_code == 409
    assert client.patch(f"/admin/menu-items/{popcorn}", headers=admin, json={"price": "1"}).status_code == 409
    # The old booking keeps the item, its name and its price.
    assert [(i["name"], i["unit_price"]) for i in _ok(client.get(f"/bookings/{ref}"))["food_items"]] == [("Popcorn", "250.00")]
    # The name can be used again; the removed one then cannot come back under the same name.
    _ok(client.post(f"/admin/cinemas/{pune}/menu", headers=admin, json={"name": "Popcorn", "category": "POPCORN", "price": "275"}), 201)
    assert client.post(f"/admin/menu-items/{popcorn}/restore", headers=admin).status_code == 409


def test_seats_can_be_chosen_by_label_or_row(client, venue):
    admin, screen = venue["admin"], venue["screens"]["mumbai"]
    saved = _ok(client.patch(f"/admin/screens/{screen['id']}/seats", headers=admin, json={"labels": ["a1", "B"], "is_blocked": True}))
    assert saved["blocked_seats"] == 1 + 5                      # seat A1 and the whole of row B (5 seats)
    assert client.patch(f"/admin/screens/{screen['id']}/seats", headers=admin,
                        json={"labels": ["Z9"], "is_blocked": True}).status_code == 404
    assert client.patch(f"/admin/screens/{screen['id']}/seats", headers=admin,
                        json={"labels": ["1A"], "is_blocked": True}).status_code == 422
