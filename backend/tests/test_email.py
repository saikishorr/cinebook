"""The email outbox (migration 020): content, delivery, retries, duplicates, failures and administration.

No test talks to a real mail server: the demo provider writes .eml files, and the SMTP provider is
exercised against a stand-in for smtplib.SMTP.
"""
import re
import secrets
import smtplib
import threading
from datetime import timedelta
from email import policy
from email.parser import BytesParser

import psycopg
import pytest
from psycopg.rows import dict_row

from app import email as legacy_email, mail, notifications
from app.admin_auth import hash_password
from app.config import settings
from app.mail import providers
from tests.conftest import outbox_text, pay
from tests.test_theatres_food import _book, _hold, _ok, _seat, venue as venue  # noqa: F401  (fixture)

PASSWORD = "Email-Pass-2026"


def _rows(database_url, where, params=()):
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return conn.execute(f"SELECT * FROM email_messages WHERE {where} ORDER BY id", params).fetchall()


def _paid_booking(client, venue, database_url, food=True):
    pune = venue["pune"]["id"]
    seats = [_seat(database_url, venue["screens"]["pune_1"]["id"], label) for label in ("C3", "C4")]
    hold = _ok(_hold(client, venue["shows"]["pune_1"]["id"], seats), 201)["hold_id"]
    lines = [{"menu_item_id": venue["menu"][(pune, "Popcorn")], "quantity": 2},
             {"menu_item_id": venue["menu"][(pune, "Cola")], "quantity": 1}] if food else []
    ref = _ok(_book(client, venue, hold, lines), 202)["booking_ref"]
    pay(client, None, ref)
    return ref


def _message(path):
    return BytesParser(policy=policy.default).parsebytes(path.read_bytes())


# ---------------------------------------------------------------- content
def test_confirmation_email_has_every_detail_html_and_qr(client, venue, database_url):
    ref = _paid_booking(client, venue, database_url)
    [path] = list(venue["outbox"].glob(f"{ref}-booking_confirmed-*.eml"))
    message = _message(path)
    text = outbox_text(path)
    html = message.get_body(("html",)).get_content()
    when = venue["start"].strftime("%a %d %b %Y, %I:%M %p")
    for fact in (ref, venue["movie"] and "Movie:", f"Test Pune {venue['tag']}", "Screen 1", when, "C3, C4",
                 "2 x Popcorn @ INR 250.00 = INR 500.00", "1 x Cola @ INR 120.00 = INR 120.00",
                 "Tickets: INR 400.00", "Food & beverages: INR 620.00", "Grand total paid: INR 1020.00",
                 "Payment status: Paid"):
        assert fact in text, fact
    for fact in (ref, "Ticket subtotal", "Food subtotal", "Grand total paid", "INR 1020.00", "2 x Popcorn", "cid:booking-qr",
                 'name="viewport"'):
        assert fact in html, fact
    images = [part for part in message.walk() if part.get_content_type() == "image/png"]
    assert len(images) == 1 and images[0]["Content-ID"] == "<booking-qr>"
    assert images[0].get_content()[:8] == b"\x89PNG\r\n\x1a\n"
    receipt = outbox_text(next(venue["outbox"].glob(f"{ref}-payment_receipt-*.eml")))
    assert "Total paid: INR 1020.00" in receipt and "Food subtotal: INR 620.00" in receipt
    [row] = _rows(database_url, "kind = 'BOOKING_CONFIRMED' AND booking_id = (SELECT id FROM bookings WHERE booking_ref = %s)", (ref,))
    assert row["status"] == "SENT" and row["delivery_status"] == "ACCEPTED" and row["provider"] == "outbox"


def test_customer_text_is_escaped_in_html(client, venue, database_url):
    seat = _seat(database_url, venue["screens"]["pune_2"]["id"], "A1")
    hold = _ok(_hold(client, venue["shows"]["pune_2"]["id"], [seat]), 201)["hold_id"]
    address = f"esc-{venue['tag']}@example.com"
    venue["emails"].append(address)
    ref = _ok(client.post("/bookings", json={"hold_id": hold, "full_name": "<script>alert(1)</script>", "email": address,
                                             "phone": "9812345678"}), 202)["booking_ref"]
    pay(client, None, ref)
    html = _message(next(venue["outbox"].glob(f"{ref}-booking_confirmed-*.eml"))).get_body(("html",)).get_content()
    assert "<script>" not in html and "&lt;script&gt;" in html


# ---------------------------------------------------------------- reliability
def test_duplicate_events_queue_one_email(client, venue, database_url):
    ref = _paid_booking(client, venue, database_url, food=False)
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        assert notifications.queue_booking_confirmed(conn, ref) == []       # same event again: nothing new
        conn.commit()
    assert len(_rows(database_url, "dedupe_key IN (%s, %s)", (f"booking-confirmed:{ref}", f"payment-receipt:{ref}"))) == 2


def test_email_failure_never_blocks_the_booking_and_is_retried(client, venue, database_url, monkeypatch):
    calls = []

    def down(self, message):
        calls.append(message["Subject"])
        raise providers.TemporaryFailure("Cannot reach smtp.example.com:587: timed out")

    monkeypatch.setattr(providers.OutboxProvider, "send", down)
    ref = _paid_booking(client, venue, database_url, food=False)
    assert _ok(client.get(f"/bookings/{ref}"))["status"] == "CONFIRMED"          # the payment and booking stand
    [row] = _rows(database_url, "dedupe_key = %s", (f"booking-confirmed:{ref}",))
    assert row["status"] == "PENDING" and row["attempts"] == 1 and "timed out" in row["last_error"]
    assert row["next_attempt_at"] > row["updated_at"] + timedelta(seconds=50)          # backs off ~1 minute
    # Keeps failing until the limit, then FAILED and the super admins are alerted.
    with psycopg.connect(database_url, autocommit=True) as conn:
        boss = conn.execute("""INSERT INTO admin_users (username, full_name, role, password_hash, email)
                               VALUES (%s, 'Boss', 'SUPER_ADMIN', 'x', %s) RETURNING id""",
                            (f"t-mail-boss-{venue['tag']}", f"boss-{venue['tag']}@example.com")).fetchone()[0]
    try:
        for _ in range(settings.email_max_attempts):
            with psycopg.connect(database_url, autocommit=True) as conn:
                conn.execute("UPDATE email_messages SET next_attempt_at = now() WHERE id = %s", (row["id"],))
            mail.deliver_due(ids=[row["id"]])
        [row] = _rows(database_url, "id = %s", (row["id"],))
        assert row["status"] == "FAILED" and row["attempts"] == settings.email_max_attempts
        alerts = _rows(database_url, "kind = 'ADMIN_ALERT' AND dedupe_key LIKE %s", (f"alert:email-failed:{row['id']}:%",))
        assert [a["to_address"] for a in alerts] == [f"boss-{venue['tag']}@example.com"]
        # The provider is back: an administrator retries it from the console.
        monkeypatch.undo()
        monkeypatch.setattr(legacy_email, "OUTBOX", venue["outbox"])
        monkeypatch.setattr(settings, "email_provider", "outbox")
        monkeypatch.setattr(settings, "email_dispatch", "inline")
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("UPDATE admin_users SET password_hash = %s WHERE id = %s", (hash_password(PASSWORD), boss))
        token = _ok(client.post("/admin/login", json={"username": f"t-mail-boss-{venue['tag']}", "password": PASSWORD}))["token"]
        retried = _ok(client.post(f"/admin/emails/{row['id']}/retry", headers={"Authorization": f"Bearer {token}"}))
        assert retried["status"] == "SENT"
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("DELETE FROM email_messages WHERE kind = 'ADMIN_ALERT' AND to_address = %s", (f"boss-{venue['tag']}@example.com",))
            conn.execute("DELETE FROM admin_audit_log WHERE admin_user_id = %s", (boss,))
            conn.execute("DELETE FROM admin_sessions WHERE admin_user_id = %s", (boss,))
            conn.execute("DELETE FROM admin_users WHERE id = %s", (boss,))


def test_refused_recipient_fails_at_once(client, venue, database_url, monkeypatch):
    def refused(self, message):
        raise providers.PermanentFailure("Recipient refused: 550 5.1.1 no such user")
    monkeypatch.setattr(providers.OutboxProvider, "send", refused)
    ref = _paid_booking(client, venue, database_url, food=False)
    [row] = _rows(database_url, "dedupe_key = %s", (f"booking-confirmed:{ref}",))
    assert row["status"] == "FAILED" and row["attempts"] == 1 and "550" in row["last_error"]


def test_two_senders_never_send_the_same_email_twice(client, venue, database_url, monkeypatch):
    monkeypatch.setattr(settings, "email_dispatch", "queue")              # leave it to the background senders
    ref = _paid_booking(client, venue, database_url, food=False)
    sent, barrier = [], threading.Barrier(4)
    original = providers.OutboxProvider.send

    def counting(self, message):
        sent.append(message["X-CineBook-Kind"])
        return original(self, message)

    monkeypatch.setattr(providers.OutboxProvider, "send", counting)
    ids = [r["id"] for r in _rows(database_url, "booking_id = (SELECT id FROM bookings WHERE booking_ref = %s)", (ref,))]

    def sender():
        barrier.wait()
        mail.deliver_due(ids=ids)

    threads = [threading.Thread(target=sender) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(sent) == ["BOOKING_CONFIRMED", "PAYMENT_RECEIPT"]
    assert {r["status"] for r in _rows(database_url, "id = ANY(%s)", (ids,))} == {"SENT"}


# ---------------------------------------------------------------- show emails
def test_show_cancellation_and_reminder_emails(client, venue, database_url):
    ref = _paid_booking(client, venue, database_url, food=False)
    show_id = venue["shows"]["pune_1"]["id"]
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("UPDATE shows SET start_time = now() + interval '2 hours' WHERE id = %s", (show_id,))
    assert notifications.queue_due_reminders() >= 1
    assert notifications.queue_due_reminders() == 0                         # once per booking
    reminder = outbox_text(next(venue["outbox"].glob(f"{ref}-show_reminder-*.eml")))
    assert "Reminder:" in reminder and ref in reminder
    _ok(client.post(f"/admin/shows/{show_id}/cancel", headers=venue["admin"], json={"reason": "Projector failure"}))
    changed = outbox_text(next(venue["outbox"].glob(f"{ref}-show_changed-*.eml")))
    assert "Projector failure" in changed and "full refund" in changed


# ---------------------------------------------------------------- accounts
def _code(path):
    return re.search(r"\b(\d{6})\b", outbox_text(path)).group(1)


def test_sign_up_welcome_verify_and_password_reset(client, database_url, tmp_path, monkeypatch):
    monkeypatch.setattr(legacy_email, "OUTBOX", tmp_path)
    address = f"reset-{secrets.token_hex(4)}@example.com"
    try:
        session = _ok(client.post("/auth/register", json={"full_name": "Asha Rao", "email": address,
                                                          "password": "first-password"}), 201)
        assert session["user"]["email_verified"] is False
        names = sorted(p.name.split("-")[1] for p in tmp_path.glob("*.eml"))
        assert names == ["verify_email", "welcome"]
        headers = {"Authorization": f"Bearer {session['token']}"}
        code = _code(next(tmp_path.glob("*-verify_email-*.eml")))
        assert client.post("/auth/verify-email", headers=headers, json={"code": "000000" if code != "000000" else "111111"}).status_code == 400
        assert _ok(client.post("/auth/verify-email", headers=headers, json={"code": code}))["email_verified"] is True
        # The code was scrubbed from the database once sent.
        row = _rows(database_url, "kind = 'VERIFY_EMAIL' AND to_address = %s", (address,))[0]
        assert row["sensitive"] and code not in row["text_body"] and code not in row["html_body"]

        # Forgot password: same answer for a known and an unknown address; only the known one gets a code.
        known = _ok(client.post("/auth/password/forgot", json={"email": address.upper()}), 202)
        unknown = _ok(client.post("/auth/password/forgot", json={"email": "nobody-" + address}), 202)
        assert known == unknown
        [reset_mail] = list(tmp_path.glob("*-password_reset-*.eml"))
        code = _code(reset_mail)
        for _ in range(5):                                              # wrong guesses use up the code
            assert client.post("/auth/password/reset", json={"email": address, "code": "999999" if code != "999999" else "888888",
                                                             "new_password": "second-password"}).status_code == 400
        assert client.post("/auth/password/reset", json={"email": address, "code": code,
                                                         "new_password": "second-password"}).status_code == 400
        reset_mail.unlink()
        _ok(client.post("/auth/password/forgot", json={"email": address}), 202)
        code = _code(next(tmp_path.glob("*-password_reset-*.eml")))
        assert client.post("/auth/password/reset", json={"email": address, "code": code,
                                                         "new_password": "second-password"}).status_code == 204
        assert client.get("/auth/me", headers=headers).status_code == 401           # old sessions signed out
        assert client.post("/auth/login", json={"email": address, "password": "second-password"}).status_code == 200
        assert client.post("/auth/password/reset", json={"email": address, "code": code,
                                                         "new_password": "third-password"}).status_code == 400  # used
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("DELETE FROM email_messages WHERE to_address = %s", (address,))
            conn.execute("DELETE FROM users WHERE email = %s", (address,))


# ---------------------------------------------------------------- administration
def test_admin_email_console(client, venue, database_url):
    ref = _paid_booking(client, venue, database_url, food=False)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("INSERT INTO admin_users (username, full_name, role, password_hash) VALUES (%s, 'Mail Admin', 'SUPER_ADMIN', %s)",
                     (f"t-mail-{venue['tag']}", hash_password(PASSWORD)))
    try:
        token = _ok(client.post("/admin/login", json={"username": f"t-mail-{venue['tag']}", "password": PASSWORD}))["token"]
        boss = {"Authorization": f"Bearer {token}"}
        assert client.get("/admin/emails", headers=venue["admin"]).status_code == 403      # managers cannot
        page = _ok(client.get(f"/admin/emails?q={ref}", headers=boss))
        assert page["total"] == 2 and set(page["counts"]) == {"PENDING", "SENDING", "SENT", "FAILED"}
        first = page["items"][0]
        assert "***@example.com" in first["to"] and "guest-" not in first["to"]           # address masked
        config = _ok(client.get("/admin/emails/config", headers=boss))
        assert config["provider"] == "outbox" and config["mode"] == "demo" and "password" not in str(config).lower().replace("password_set", "")
        assert _ok(client.post("/admin/emails/test-connection", headers=boss))["ok"] is True
        test = _ok(client.post("/admin/emails/test", headers=boss, json={"to": "ops@example.com"}))
        assert test["status"] == "SENT" and test["kind"] == "TEST"
        copy = _ok(client.post(f"/admin/emails/{first['id']}/resend", headers=boss))
        assert copy["status"] == "SENT" and copy["resend_of"] == first["id"]
        assert client.post(f"/admin/emails/{first['id']}/retry", headers=boss).status_code == 409      # already sent
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("DELETE FROM email_messages WHERE kind = 'TEST' AND to_address = 'ops@example.com'")
            conn.execute("DELETE FROM admin_audit_log WHERE admin_username = %s", (f"t-mail-{venue['tag']}",))
            conn.execute("DELETE FROM admin_users WHERE username = %s", (f"t-mail-{venue['tag']}",))


class FakeSMTP:
    """Stands in for smtplib.SMTP: accepts one username/password pair, records what was sent."""
    sent = []

    def __init__(self, host, port, timeout):
        assert (host, port, timeout) == ("smtp.gmail.com", 587, 30)
        self.tls = False

    def ehlo(self):
        return 250, b"ok"

    def starttls(self, context):
        assert context.verify_mode.name == "CERT_REQUIRED" and context.check_hostname
        self.tls = True

    def login(self, user, password):
        if not self.tls:
            raise smtplib.SMTPNotSupportedError("AUTH needs STARTTLS")
        if (user, password) != ("cinebook.test@gmail.com", "abcdabcdabcdabcd"):
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted. BadCredentials")

    def send_message(self, message):
        FakeSMTP.sent.append(message)
        return {}

    def noop(self):
        return 250, b"ok"

    def quit(self):
        pass


def test_smtp_provider_starttls_valid_and_invalid_login(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    for key, value in {"smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_use_tls": True, "smtp_use_ssl": False,
                       "smtp_timeout": 30, "smtp_username": "cinebook.test@gmail.com", "smtp_password": "abcdabcdabcdabcd",
                       "email_provider": "smtp", "email_from_address": "", "email_from_name": "CineBook"}.items():
        monkeypatch.setattr(settings, key, value)
    provider = providers.get_provider()
    assert "signed in as ci***@gmail.com" in provider.check_connection()
    row = {"id": 1, "kind": "TEST", "to_address": "x@example.com", "to_name": None, "subject": "Hi", "text_body": "t",
           "html_body": "<p>h</p>", "attachments": []}
    result = provider.send(mail.build_message(row))
    assert result.provider == "smtp" and "accepted" in result.response
    assert FakeSMTP.sent[-1]["From"] == "CineBook <cinebook.test@gmail.com>" and "X-CineBook-File" not in FakeSMTP.sent[-1]
    monkeypatch.setattr(settings, "smtp_password", "wrong-password-1")
    with pytest.raises(providers.TemporaryFailure) as error:
        provider.check_connection()
    assert "535" in str(error.value) and "wrong-password-1" not in str(error.value)
    # Demo safety net on a live provider: everything goes to one inbox, real recipient in the subject.
    monkeypatch.setattr(settings, "email_redirect_to", "qa@example.com")
    redirected = mail.build_message(row)
    assert redirected["To"] == "qa@example.com" and redirected["Subject"] == "[to x@example.com] Hi"


def test_masking_helpers():
    assert providers.mask_address("rasala@gmail.com") == "ra***@gmail.com"
    assert "abcd" not in providers.mask_secret("abcdefghijklmnop")
