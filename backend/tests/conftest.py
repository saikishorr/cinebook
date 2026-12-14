"""Shared test setup.

The tests use the database in backend/.env (your LOCAL PostgreSQL). Each test that needs
data creates its own throw-away booking and deletes it again, so your data is not changed.
"""
import hashlib
import hmac
import json
import os
import secrets
import string
from urllib.parse import parse_qs, urlparse

# No background maintenance thread in tests: each test drives expiry and refunds itself.
os.environ["MAINTENANCE_INTERVAL_SECONDS"] = "0"

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app import chat_llm, payments, razorpay
from app.routers import chat, chat_links, demo_phone
from app.routers import bookings
from app.routers import holds as holds_routes, payments as payments_routes
from app.routers import admin

DEMO_NUMBERS = ["+919800000001", "+919800000002"]
TEST_KEY, TEST_SECRET = "rzp_test_TESTKEY01", "TESTSECRET01"
WEBHOOK_SECRET = "TESTWEBHOOK01"
REAL_PAYMENT_MODE = payments.payment_mode      # tests pin the mode; the admin toggle test uses the real one
ACCESS_CODE = "TestCode123"
_ALPHABET = string.ascii_letters + string.digits


@pytest.fixture(autouse=True)
def demo_settings(monkeypatch):
    """Use fixed test numbers and code instead of the real ones, and start every test with clean limits."""
    monkeypatch.setattr(settings, "sms_demo_numbers", ",".join(DEMO_NUMBERS))
    monkeypatch.setattr(settings, "demo_phone_access_code", ACCESS_CODE)
    # Older booking tests predate customer accounts; tests/test_accounts.py switches login back on.
    monkeypatch.setattr(settings, "require_login_for_booking", False)
    # Email: demo provider (.eml files) and delivery inside the request, so tests are deterministic and
    # never contact a real mail server, whatever backend/.env says.
    monkeypatch.setattr(settings, "email_enabled", True)
    monkeypatch.setattr(settings, "email_provider", "outbox")
    monkeypatch.setattr(settings, "email_dispatch", "inline")
    monkeypatch.setattr(settings, "email_redirect_to", "")
    monkeypatch.setattr(settings, "admin_alert_emails", "")
    chat_links.limiter.reset()
    demo_phone.failures.reset()
    bookings.lookup_limiter.reset()
    bookings.cancel_limiter.reset()
    payments_routes.start_limiter.reset()
    holds_routes.hold_limiter.reset()
    admin.login_failures.reset()
    # Phase 3: the tests never call a real AI model - a stand-in answers instead.
    chat.limiter.reset()
    monkeypatch.setattr(settings, "chat_provider", "fake")
    monkeypatch.setattr(settings, "chat_model_id", "fake-model")
    monkeypatch.setattr(chat_llm, "fake_responder", chat_llm._default_fake)
    # A regression must fail locally instead of contacting a live model or the network.
    import urllib.request
    def no_network(*args, **kwargs):
        raise AssertionError("Tests must not contact the network")
    monkeypatch.setattr(urllib.request, "urlopen", no_network)


class FakeRazorpay:
    """Stands in for Razorpay's API: records payment links and refunds; tests decide how each link ends."""

    def __init__(self):
        self.links, self.refunds, self.fail_refunds, self.fail_fetch = {}, [], False, False

    def request(self, method, path, body=None, timeout=20):
        if method == "POST" and path == "/payment_links":
            assert body["currency"] == "INR" and isinstance(body["amount"], int) and body["amount"] > 0
            assert body["accept_partial"] is False and body["callback_method"] == "get"
            assert body["customer"]["contact"].startswith("+91")
            link_id = f"plink_T{len(self.links) + 1:05d}{body['reference_id'][-4:]}"
            self.links[link_id] = {**body, "id": link_id, "status": "created", "amount_paid": 0, "payments": []}
            return {"id": link_id, "short_url": f"https://rzp.io/rzp/{link_id}"}
        if method == "GET" and path.startswith("/payment_links/"):
            if self.fail_fetch:
                raise razorpay.GatewayError("Razorpay could not be reached: test")
            return self.links[path.rsplit("/", 1)[-1]]
        if path.startswith("/payments/") and path.endswith("/refunds") and method == "GET":
            payment_id = path.split("/")[2]
            return {"items": [r for r in self.refunds if r["payment_id"] == payment_id]}
        if path.startswith("/payments/") and path.endswith("/refund") and method == "POST":
            if self.fail_refunds:
                raise razorpay.GatewayError("Razorpay refused the request: refund refused")
            refund = {"id": f"rfnd_{len(self.refunds) + 1}", "payment_id": path.split("/")[2], **body}
            self.refunds.append(refund)
            return refund
        raise AssertionError(f"unexpected gateway call {method} {path}")

    def link_for(self, txnid):
        return next(link for link in self.links.values() if link["reference_id"] == txnid)

    def finish(self, txnid, status="success", amount_paise=None):
        """The customer finishes on Razorpay's page. Returns the signed callback query Razorpay sends back."""
        link = self.link_for(txnid)
        payment_id = "pay_" + txnid.replace("-", "")
        if status == "success":
            link.update(status="paid", amount_paid=link["amount"] if amount_paise is None else amount_paise,
                        payments=[{"payment_id": payment_id, "amount": link["amount"], "method": "upi", "status": "captured"}])
        else:
            link.update(status="cancelled")
            payment_id = ""
        return self.callback(link["id"])

    def callback(self, link_id, **override):
        link = self.links[link_id]
        payment = (link["payments"] or [{}])[-1]
        params = {"razorpay_payment_id": payment.get("payment_id", ""), "razorpay_payment_link_id": link_id,
                  "razorpay_payment_link_reference_id": link["reference_id"],
                  "razorpay_payment_link_status": link["status"]}
        message = "|".join(params[k] for k in ("razorpay_payment_link_id", "razorpay_payment_link_reference_id",
                                               "razorpay_payment_link_status", "razorpay_payment_id"))
        params["razorpay_signature"] = hmac.new(TEST_SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()
        params.update(override)
        return params

    def webhook(self, txnid, secret=WEBHOOK_SECRET):
        body = json.dumps({"event": "payment_link.paid",
                           "payload": {"payment_link": {"entity": {"id": self.link_for(txnid)["id"]}}}}).encode()
        return body, {"X-Razorpay-Signature": hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
                      "Content-Type": "application/json"}


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_key_id", TEST_KEY)
    monkeypatch.setattr(settings, "razorpay_key_secret", TEST_SECRET)
    monkeypatch.setattr(settings, "razorpay_webhook_secret", WEBHOOK_SECRET)
    fake = FakeRazorpay.current = FakeRazorpay()
    monkeypatch.setattr(razorpay, "_request", fake.request)
    # Pin the mode: the admin console's choice in your own database must not change what the tests exercise.
    monkeypatch.setattr(payments, "payment_mode", lambda connection: "RAZORPAY")
    return fake


def pay(client, gateway, booking_ref, headers=None, status="success", **override):
    """Start the payment as the website does, then come back from Razorpay with the given result."""
    gateway = gateway or FakeRazorpay.current
    started = client.post(f"/bookings/{booking_ref}/payment", headers=headers or {})
    assert started.status_code == 200, started.text
    txnid = started.json()["txnid"]
    assert started.json()["payment_url"].startswith("https://rzp.io/rzp/plink_")
    back = client.get("/payments/razorpay/callback", params=gateway.finish(txnid, status, **override),
                      follow_redirects=False)
    assert back.status_code == 303, back.text
    assert parse_qs(urlparse(back.headers["location"]).query)["payment"] == ["success" if status == "success" else "failed"]
    return txnid


@pytest.fixture(scope="session")
def database_url():
    try:
        psycopg.connect(settings.database_url, connect_timeout=3).close()
    except Exception as error:
        pytest.skip(f"Local database not reachable ({error.__class__.__name__}); start PostgreSQL first")
    return settings.database_url


@pytest.fixture(scope="session")
def client(database_url):
    with TestClient(app) as test_client:
        yield test_client


def new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(10))


@pytest.fixture
def sample(database_url):
    """A confirmed booking with a chat link and one demo SMS. Removed after the test."""
    tag = secrets.token_hex(3).upper()
    code = new_code()
    with psycopg.connect(database_url, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT id, screen_id FROM shows ORDER BY id LIMIT 1")
        show_id, screen_id = cursor.fetchone()
        cursor.execute("""SELECT id FROM seats WHERE screen_id = %s
                          AND id NOT IN (SELECT seat_id FROM booking_seats WHERE show_id = %s)
                          ORDER BY id LIMIT 2""", (screen_id, show_id))
        seat_ids = [row[0] for row in cursor.fetchall()]
        cursor.execute("""INSERT INTO customers (full_name, email, phone) VALUES (%s, %s, %s) RETURNING id""",
                       ("Test Person", f"pytest-{tag.lower()}@example.com", DEMO_NUMBERS[0]))
        customer_id = cursor.fetchone()[0]
        cursor.execute("""INSERT INTO bookings (booking_ref, customer_id, show_id, status, total_amount,
                                                sms_phone, sms_consent, confirmed_at)
                          VALUES (%s, %s, %s, 'CONFIRMED', 500, %s, TRUE, now()) RETURNING id""",
                       (f"PT{tag}", customer_id, show_id, DEMO_NUMBERS[0]))
        booking_id = cursor.fetchone()[0]
        for seat_id in seat_ids:
            cursor.execute("""INSERT INTO booking_seats (booking_id, show_id, seat_id, price)
                              VALUES (%s, %s, %s, 250)""", (booking_id, show_id, seat_id))
        cursor.execute("INSERT INTO chat_links (code, booking_id) VALUES (%s, %s)", (code, booking_id))
        cursor.execute("""INSERT INTO sms_messages (booking_id, to_phone, body) VALUES (%s, %s, %s)""",
                       (booking_id, DEMO_NUMBERS[0], f"CineBook: Booking PT{tag} confirmed. Chat: /c/{code}"))
    yield {"booking_id": booking_id, "booking_ref": f"PT{tag}", "code": code, "phone": DEMO_NUMBERS[0],
           "seat_count": len(seat_ids)}
    with psycopg.connect(database_url, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute("DELETE FROM bookings WHERE id = %s", (booking_id,))   # cascades to seats, link, SMS
        cursor.execute("DELETE FROM customers WHERE id = %s", (customer_id,))


def run_sql(database_url: str, sql: str, params: tuple = ()):
    with psycopg.connect(database_url, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone() if cursor.description else None


def free_start(conn, screen_id, movie_id, start):
    """The first time from `start` when the screen is free for this film.

    Migration 016 refuses overlapping shows on a screen (running time + 20 minute cleaning gap), and the
    weekly programme already fills real screens, so a test show is moved to the next gap.
    """
    from datetime import timedelta
    from psycopg.rows import tuple_row
    gap = timedelta(minutes=20)
    with conn.cursor(row_factory=tuple_row) as cursor:
        cursor.execute("SELECT duration_minutes FROM movies WHERE id = %s", (movie_id,))
        length = timedelta(minutes=cursor.fetchone()[0]) + gap
        cursor.execute("""SELECT s.start_time, s.start_time + make_interval(mins => m.duration_minutes) + interval '20 minutes'
                          FROM shows s JOIN movies m ON m.id = s.movie_id
                          WHERE s.screen_id = %s AND s.status = 'SCHEDULED' AND s.start_time < %s
                          ORDER BY s.start_time""", (screen_id, start + timedelta(days=7)))
        busy = cursor.fetchall()
    candidate = start
    for begin, end in busy:              # sorted by start: one pass pushes the candidate past each clash
        if begin < candidate + length and candidate < end:
            candidate = end + timedelta(minutes=1, microseconds=start.microsecond)
    return candidate


def outbox_text(path) -> str:
    """The plain-text part of an .eml written by the demo email provider."""
    from email import policy
    from email.parser import BytesParser
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    return message.get_body(("plain",)).get_content()
