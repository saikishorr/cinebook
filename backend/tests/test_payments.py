"""Razorpay payments: only signed results count, money and seats always stay consistent."""
from datetime import date, timedelta

import psycopg
from psycopg.rows import dict_row

from app import payments
from app.config import settings
from tests.conftest import pay
from tests.test_local_contract import _book, _hold, show as show  # noqa: F401  (fixture)


def _q(database_url, sql, params=()):
    with psycopg.connect(database_url, autocommit=True, row_factory=dict_row) as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchall() if cursor.description else None


def _start(client, ref, headers=None):
    response = client.post(f"/bookings/{ref}/payment", headers=headers or {})
    assert response.status_code == 200, response.text
    return response.json()["txnid"]


def _return(client, params):
    return client.get("/payments/razorpay/callback", params=params, follow_redirects=False)


def test_forged_or_tampered_results_change_nothing(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    txnid = _start(client, ref)
    link_id = gateway.link_for(txnid)["id"]
    assert _return(client, gateway.callback(link_id, razorpay_signature="0" * 64)).status_code == 400
    # A browser that claims "paid" for a link that was never paid: the signature no longer matches.
    claimed = gateway.callback(link_id)
    claimed["razorpay_payment_link_status"] = "paid"
    assert _return(client, claimed).status_code == 400
    # A correctly signed callback still changes nothing until Razorpay's API says the link is paid.
    assert _return(client, gateway.callback(link_id)).status_code == 303
    body, headers = gateway.webhook(txnid, secret="WRONG")
    assert client.post("/payments/razorpay/webhook", content=body, headers=headers).status_code == 400
    assert client.get(f"/bookings/{ref}").json()["status"] == "PENDING"


def test_failed_payment_can_be_retried_and_replays_are_harmless(client, show, gateway, database_url, tmp_path, monkeypatch):
    from app import email
    monkeypatch.setattr(email, "OUTBOX", tmp_path)
    ref, _ = _book(client, show, pay_now=False)
    pay(client, gateway, ref, status="cancelled")
    booking = client.get(f"/bookings/{ref}").json()
    assert booking["status"] == "PENDING" and booking["payment_status"] == "FAILED"
    txnid = pay(client, gateway, ref)
    assert client.get(f"/bookings/{ref}").json()["status"] == "CONFIRMED"
    # Razorpay may deliver the same result again (browser refresh, webhook): nothing changes.
    assert _return(client, gateway.callback(gateway.link_for(txnid)["id"])).status_code == 303
    body, headers = gateway.webhook(txnid)
    assert client.post("/payments/razorpay/webhook", content=body, headers=headers).json() == {"status": "ok"}
    # Replays send nothing twice: exactly one confirmation and one receipt.
    kinds = sorted(path.name.split("-")[1] for path in tmp_path.glob("*.eml"))
    assert kinds == ["booking_confirmed", "payment_receipt"] and gateway.refunds == []
    assert client.post(f"/bookings/{ref}/payment").json() == {"detail": "This booking is already paid"}


def test_webhook_confirms_and_callback_survives_an_api_outage(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    txnid = _start(client, ref)
    gateway.fail_fetch = True
    assert _return(client, gateway.finish(txnid)).status_code == 303     # applied later, not lost
    assert client.get(f"/bookings/{ref}").json()["status"] == "PENDING"
    gateway.fail_fetch = False
    body, headers = gateway.webhook(txnid)
    assert client.post("/payments/razorpay/webhook", content=body, headers=headers).json() == {"status": "ok"}
    booking = client.get(f"/bookings/{ref}").json()
    assert booking["status"] == "CONFIRMED" and booking["payment_ref"] == "pay_" + txnid.replace("-", "")


def test_second_successful_payment_is_refunded(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    first, second = _start(client, ref), _start(client, ref)          # two tabs
    assert _return(client, gateway.finish(first)).status_code == 303
    assert _return(client, gateway.finish(second)).status_code == 303
    rows = _q(database_url, "SELECT txnid, status, refund_status FROM payments WHERE txnid = ANY(%s) ORDER BY id",
              ([first, second],))
    assert [(r["status"], r["refund_status"]) for r in rows] == [("SUCCESS", None), ("SUCCESS", "INITIATED")]
    assert len(gateway.refunds) == 1 and gateway.refunds[0]["payment_id"] == "pay_" + second.replace("-", "")
    assert client.get(f"/bookings/{ref}").json()["status"] == "CONFIRMED"


def test_amount_mismatch_is_refunded_not_confirmed(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    txnid = _start(client, ref)
    assert _return(client, gateway.finish(txnid, amount_paise=100)).status_code == 303   # Razorpay says ₹1 was paid
    assert client.get(f"/bookings/{ref}").json()["status"] == "PENDING"
    assert len(gateway.refunds) == 1


def test_late_payment_restores_free_seats_or_is_refunded(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    txnid = _start(client, ref)
    _q(database_url, "UPDATE bookings SET payment_expires_at = now() - interval '1 second' WHERE booking_ref = %s", (ref,))
    from app.queue import sweep_local
    sweep_local()
    assert client.get(f"/bookings/{ref}").json()["status"] == "FAILED"
    assert _return(client, gateway.finish(txnid)).status_code == 303
    restored = client.get(f"/bookings/{ref}").json()
    assert restored["status"] == "CONFIRMED" and len(restored["seats"]) == 1 and gateway.refunds == []

    late, _ = _book(client, show, index=1, pay_now=False)
    late_txn = _start(client, late)
    _q(database_url, "UPDATE bookings SET payment_expires_at = now() - interval '1 second' WHERE booking_ref = %s", (late,))
    sweep_local()
    _book(client, show, index=1)                               # someone else buys the freed seat
    assert _return(client, gateway.finish(late_txn)).status_code == 303
    assert client.get(f"/bookings/{late}").json()["status"] == "FAILED"
    assert len(gateway.refunds) == 1


def test_payment_for_a_cancelled_show_is_refunded(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    txnid = _start(client, ref)
    _q(database_url, "UPDATE shows SET status = 'CANCELLED' WHERE id = %s", (show["id"],))
    _q(database_url, "UPDATE bookings SET status = 'CANCELLED' WHERE booking_ref = %s", (ref,))
    assert _return(client, gateway.finish(txnid)).status_code == 303
    assert client.get(f"/bookings/{ref}").json()["status"] == "CANCELLED"
    assert len(gateway.refunds) == 1


def test_reconcile_confirms_when_the_customer_never_came_back(client, show, gateway, database_url):
    ref, _ = _book(client, show, pay_now=False)
    txnid = _start(client, ref)
    gateway.finish(txnid)                      # paid on Razorpay, but the browser never came back
    _q(database_url, "UPDATE payments SET created_at = now() - interval '5 minutes' WHERE txnid = %s", (txnid,))
    assert payments.reconcile_payments() >= 1
    assert client.get(f"/bookings/{ref}").json()["status"] == "CONFIRMED"


def test_refund_failures_are_retried(client, show, gateway, database_url):
    ref, _ = _book(client, show)
    gateway.fail_refunds = True
    response = client.post(f"/bookings/{ref}/cancel", json={"email": show["email"]})
    assert response.json()["status"] == "CANCELLED" and response.json()["refund_status"] == "PENDING"
    gateway.fail_refunds = False
    assert payments.process_refunds() >= 1
    assert client.get(f"/bookings/{ref}").json()["refund_status"] == "INITIATED"
    assert len(gateway.refunds) == 1


def test_payment_needs_configuration_and_a_live_booking(client, show, gateway, database_url, monkeypatch):
    ref, _ = _book(client, show, pay_now=False)
    monkeypatch.setattr(settings, "razorpay_key_secret", "")
    assert client.post(f"/bookings/{ref}/payment").status_code == 503
    monkeypatch.setattr(settings, "razorpay_key_secret", "TESTSECRET01")
    _q(database_url, "UPDATE bookings SET payment_expires_at = now() - interval '1 second' WHERE booking_ref = %s", (ref,))
    assert client.post(f"/bookings/{ref}/payment").status_code == 409
    assert client.post("/bookings/NOSUCH/payment").status_code == 404


def test_holds_and_bookings_belong_to_their_account(client, show, gateway, database_url, monkeypatch):
    from tests.test_accounts_admin import PASSWORD
    monkeypatch.setattr(settings, "require_login_for_booking", True)
    headers = []
    for name in ("one", "two"):
        email = f"owner-{name}-{show['id']}@example.com"
        response = client.post("/auth/register", json={"full_name": "Owner Test", "email": email, "password": PASSWORD,
                                                        "phone": "9812345678"})
        assert response.status_code == 201, response.text
        headers.append({"Authorization": f"Bearer {response.json()['token']}"})
    try:
        hold = client.post(f"/shows/{show['id']}/holds", json={"seat_ids": [show["seats"][3]]}, headers=headers[0]).json()
        assert client.get(f"/holds/{hold['hold_id']}", headers=headers[1]).status_code == 404
        assert client.delete(f"/holds/{hold['hold_id']}", headers=headers[1]).status_code == 404
        body = {"hold_id": hold["hold_id"], "full_name": "Owner Test", "email": "x@example.com", "phone": "9812345678"}
        assert client.post("/bookings", json=body, headers=headers[1]).status_code == 404
        ref = client.post("/bookings", json=body, headers=headers[0]).json()["booking_ref"]
        assert client.post(f"/bookings/{ref}/payment", headers=headers[1]).status_code == 404
        assert client.get(f"/bookings/{ref}", headers=headers[1]).json()["email"] is None
        # A new hold replaces the account's earlier unbooked hold, so seats cannot be hoarded.
        first = client.post(f"/shows/{show['id']}/holds", json={"seat_ids": [show["seats"][4]]}, headers=headers[0]).json()
        client.post(f"/shows/{show['id']}/holds", json={"seat_ids": [show["seats"][5]]}, headers=headers[0])
        assert client.get(f"/holds/{first['hold_id']}", headers=headers[0]).status_code == 404
        # At most two unpaid bookings per account.
        second = client.post(f"/shows/{show['id']}/holds", json={"seat_ids": [show["seats"][6]]}, headers=headers[0]).json()
        assert client.post("/bookings", json={**body, "hold_id": second["hold_id"]}, headers=headers[0]).status_code == 202
        third = client.post(f"/shows/{show['id']}/holds", json={"seat_ids": [show["seats"][7]]}, headers=headers[0]).json()
        assert client.post("/bookings", json={**body, "hold_id": third["hold_id"]}, headers=headers[0]).status_code == 429
    finally:
        _q(database_url, "DELETE FROM seat_holds WHERE show_id = %s", (show["id"],))
        _q(database_url, "DELETE FROM bookings WHERE show_id = %s", (show["id"],))
        _q(database_url, "DELETE FROM users WHERE email LIKE %s", (f"owner-%-{show['id']}@example.com",))


def test_no_seats_before_the_release_date(client, show, database_url):
    film = _q(database_url, "SELECT release_date FROM movies WHERE id = %s", (show["movie_id"],))[0]["release_date"]
    try:
        _q(database_url, "UPDATE movies SET release_date = %s WHERE id = %s",
           (date.today() + timedelta(days=30), show["movie_id"]))
        response = client.post(f"/shows/{show['id']}/holds", json={"seat_ids": [show["seats"][0]]})
        assert response.status_code == 409 and "not been released" in response.json()["detail"]
    finally:
        _q(database_url, "UPDATE movies SET release_date = %s WHERE id = %s", (film, show["movie_id"]))


def test_postponed_release_cancels_and_refunds_booked_shows(client, show, gateway, database_url, tmp_path, monkeypatch):
    from app import email
    from app.scheduling import cancel_prerelease_shows, _notify_cancelled
    monkeypatch.setattr(email, "OUTBOX", tmp_path)
    ref, _ = _book(client, show)
    film = _q(database_url, "SELECT release_date FROM movies WHERE id = %s", (show["movie_id"],))[0]["release_date"]
    try:
        _q(database_url, "UPDATE movies SET release_date = %s WHERE id = %s",
           (date.today() + timedelta(days=30), show["movie_id"]))
        with psycopg.connect(database_url, row_factory=dict_row) as conn:
            with conn.transaction(), conn.cursor() as cursor:
                # Limit the sweep to this test's show by moving "now" just before it.
                notify = [n for n in cancel_prerelease_shows(cursor, show["start"] - timedelta(minutes=1), settings.app_timezone)]
        _notify_cancelled(notify)
        assert (ref, show["id"]) in notify
        booking = client.get(f"/bookings/{ref}").json()
        assert booking["status"] == "CANCELLED" and booking["refund_status"] == "INITIATED"
        assert any(r["receipt"] == booking["refund_ref"] for r in gateway.refunds)
        assert _q(database_url, "SELECT status FROM shows WHERE id = %s", (show["id"],))[0]["status"] == "CANCELLED"
    finally:
        _q(database_url, "UPDATE movies SET release_date = %s WHERE id = %s", (film, show["movie_id"]))


def _test_mode(monkeypatch):
    monkeypatch.setattr(payments, "payment_mode", lambda connection: "LOCAL_TEST")


def test_local_test_payments_flow(client, show, gateway, database_url, monkeypatch):
    from urllib.parse import parse_qs, urlparse
    _test_mode(monkeypatch)
    ref, _ = _book(client, show, pay_now=False)
    assert client.get(f"/bookings/{ref}").json()["payment_mode"] == "LOCAL_TEST"
    started = client.post(f"/bookings/{ref}/payment").json()
    url = urlparse(started["payment_url"])
    txnid, token = url.path.rsplit("/", 1)[-1], parse_qs(url.query)["token"][0]
    assert url.path == f"/test-payment/{txnid}" and gateway.links == {}       # Razorpay never called
    # Only the holder of the secret token can see or complete the payment.
    assert client.get(f"/payments/test/{txnid}", params={"token": "wrong"}).status_code == 404
    assert client.post(f"/payments/test/{txnid}/complete", json={"token": "wrong", "outcome": "success"}).status_code == 404
    details = client.get(f"/payments/test/{txnid}", params={"token": token}).json()
    assert details["booking_ref"] == ref and details["status"] == "INITIATED" and "access_token" not in details
    result = client.post(f"/payments/test/{txnid}/complete", json={"token": token, "outcome": "failure"}).json()
    assert result == {"booking_ref": ref, "payment": "failed"}
    assert client.get(f"/bookings/{ref}").json()["status"] == "PENDING"
    second = urlparse(client.post(f"/bookings/{ref}/payment").json()["payment_url"])
    txn2, token2 = second.path.rsplit("/", 1)[-1], parse_qs(second.query)["token"][0]
    # A signed Razorpay callback for a link CineBook never created cannot complete a test payment.
    gateway.links["plink_FORGED"] = {"id": "plink_FORGED", "reference_id": txn2, "status": "paid", "amount": 1,
                                     "amount_paid": 1, "payments": [{"payment_id": "pay_X", "status": "captured"}]}
    assert _return(client, gateway.callback("plink_FORGED")).status_code == 400
    assert client.post(f"/payments/test/{txn2}/complete", json={"token": token2, "outcome": "success"}).json()["payment"] == "success"
    booking = client.get(f"/bookings/{ref}").json()
    assert booking["status"] == "CONFIRMED" and booking["payment_ref"].startswith("TEST")
    # Refunds of test payments need no gateway.
    cancelled = client.post(f"/bookings/{ref}/cancel", json={"email": show["email"]}).json()
    assert cancelled["status"] == "CANCELLED" and cancelled["refund_status"] == "INITIATED" and gateway.refunds == []


def test_test_payments_can_be_switched_off(client, show, monkeypatch):
    _test_mode(monkeypatch)
    monkeypatch.setattr(settings, "allow_test_payments", False)
    ref, _ = _book(client, show, pay_now=False)
    assert client.get(f"/bookings/{ref}").json()["payments_enabled"] is False
    assert client.post(f"/bookings/{ref}/payment").status_code == 503


def test_admin_payment_mode_toggle(client, database_url, monkeypatch):
    import secrets
    from app.admin_auth import hash_password
    from tests.conftest import REAL_PAYMENT_MODE
    from tests.test_accounts_admin import PASSWORD
    monkeypatch.setattr(payments, "payment_mode", REAL_PAYMENT_MODE)   # read from app_settings
    tag = secrets.token_hex(4)
    saved = _q(database_url, "SELECT value, updated_by FROM app_settings WHERE key = 'payment_mode'")
    headers = {}
    try:
        for role in ("SUPER_ADMIN", "MANAGER"):
            _q(database_url, "INSERT INTO admin_users (username, full_name, role, password_hash) VALUES (%s, %s, %s, %s)",
               (f"t-{role.lower()}-{tag}", "Test", role, hash_password(PASSWORD)))
            token = client.post("/admin/login", json={"username": f"t-{role.lower()}-{tag}", "password": PASSWORD}).json()["token"]
            headers[role] = {"Authorization": f"Bearer {token}"}
        assert client.get("/admin/settings/payments", headers=headers["MANAGER"]).status_code == 403
        changed = client.put("/admin/settings/payments", json={"mode": "LOCAL_TEST"}, headers=headers["SUPER_ADMIN"]).json()
        assert changed["mode"] == "LOCAL_TEST" and changed["updated_by"] == f"t-super_admin-{tag}"
        changed = client.put("/admin/settings/payments", json={"mode": "RAZORPAY"}, headers=headers["SUPER_ADMIN"]).json()
        assert changed["mode"] == "RAZORPAY"
        monkeypatch.setattr(settings, "razorpay_key_secret", "")
        refused = client.put("/admin/settings/payments", json={"mode": "RAZORPAY"}, headers=headers["SUPER_ADMIN"])
        assert refused.status_code == 409 and "RAZORPAY_KEY_ID" in refused.json()["detail"]
        options = {o["mode"]: o for o in client.get("/admin/settings/payments", headers=headers["SUPER_ADMIN"]).json()["options"]}
        assert options["RAZORPAY"]["available"] is False and options["LOCAL_TEST"]["available"] is True
        audit = _q(database_url, "SELECT details FROM admin_audit_log WHERE action = 'settings.payment_mode' AND admin_username = %s",
                   (f"t-super_admin-{tag}",))
        assert [a["details"]["mode"] for a in audit] == ["LOCAL_TEST", "RAZORPAY"]
    finally:
        if saved:
            _q(database_url, "UPDATE app_settings SET value = %s, updated_by = %s WHERE key = 'payment_mode'",
               (saved[0]["value"], saved[0]["updated_by"]))
        else:
            _q(database_url, "DELETE FROM app_settings WHERE key = 'payment_mode'")
        _q(database_url, "DELETE FROM admin_audit_log WHERE admin_username LIKE %s", (f"%-{tag}",))
        _q(database_url, "DELETE FROM admin_users WHERE username LIKE %s", (f"%-{tag}",))
