"""Door check-in (migration 022): the scanner app's POST /admin/tickets/scan."""
import psycopg

from tests.conftest import pay
from tests.test_admin_scope import _cleanup, _login
from tests.test_theatres_food import _book, _hold, _ok, _seat, venue as venue  # noqa: F401  (fixture)


def _scan(client, headers, code, admit=True):
    return _ok(client.post("/admin/tickets/scan", headers=headers, json={"code": code, "admit": admit}))


def _start_in(database_url, show_id, minutes):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("UPDATE shows SET start_time = now() + make_interval(mins => %s) WHERE id = %s", (minutes, show_id))


def test_ticket_is_admitted_once_and_copies_are_refused(client, venue, database_url):
    admin, screen, show = venue["admin"], venue["screens"]["pune_2"], venue["shows"]["pune_2"]
    seats = [_seat(database_url, screen["id"], "B1"), _seat(database_url, screen["id"], "B2")]
    ref = _ok(_book(client, venue, _ok(_hold(client, show["id"], seats), 201)["hold_id"]), 202)["booking_ref"]

    _start_in(database_url, show["id"], 60 * 24)          # tomorrow: the door is not open yet
    early = _scan(client, admin, f"CINEBOOK:{ref}")
    assert early["result"] == "NOT_PAID"                   # unpaid is refused before anything else
    pay(client, None, ref)
    early = _scan(client, admin, f"CINEBOOK:{ref}")
    assert early["result"] == "TOO_EARLY" and not early["ok"] and early["checked_in_at"] is None

    _start_in(database_url, show["id"], 30)
    look = _scan(client, admin, f"cinebook:{ref.lower()}", admit=False)
    assert look["result"] == "VALID" and look["checked_in_at"] is None and look["seats"] == ["B1", "B2"]
    first = _scan(client, admin, f"CINEBOOK:{ref}")
    assert first["result"] == "VALID" and first["ok"] and first["checked_in_at"]
    assert first["movie"] and first["cinema"] and first["customer_name"]
    again = _scan(client, admin, ref)                      # a screenshot of the same ticket
    assert again["result"] == "ALREADY_ADMITTED" and not again["ok"]

    _start_in(database_url, show["id"], -60 * 24)          # yesterday's show
    assert _scan(client, admin, ref)["result"] == "SHOW_OVER"


def test_unknown_cancelled_and_other_theatre_tickets(client, venue, database_url):
    admin, screen, show = venue["admin"], venue["screens"]["pune_1"], venue["shows"]["pune_1"]
    assert _scan(client, admin, "https://example.com/not-a-ticket")["result"] == "NOT_FOUND"
    assert _scan(client, admin, "CINEBOOK:BKNOSUCH1")["result"] == "NOT_FOUND"
    ref = _ok(_book(client, venue, _ok(_hold(client, show["id"], [_seat(database_url, screen["id"], "C1")]), 201)["hold_id"]),
              202)["booking_ref"]
    pay(client, None, ref)
    try:
        mumbai_staff, _ = _login(client, database_url, "SUPPORT", venue, [venue["mumbai"]["id"]])
        other = _scan(client, mumbai_staff, ref)
        assert other["result"] == "OTHER_THEATRE" and other["checked_in_at"] is None
    finally:
        _cleanup(database_url, venue)
    _ok(client.post(f"/admin/bookings/{ref}/cancel", headers=admin, json={"reason": "Customer asked"}))
    assert _scan(client, admin, ref)["result"] == "CANCELLED"


def test_scan_needs_a_staff_login(client):
    assert client.post("/admin/tickets/scan", json={"code": "CINEBOOK:BKANY"}).status_code == 401
