"""Paying for a booking: start a Razorpay payment, apply the verified result, reconcile and refund.

Life of a booking
  PENDING    seats reserved; the customer has until payment_expires_at to pay
  CONFIRMED  a verified successful payment arrived while the seats were still reserved
  FAILED     the payment window closed first (seats released)
  CANCELLED  cancelled by the customer, staff, or a cancelled show (payment refunded)

Payment modes (switched by a super admin in the admin console, stored in app_settings)
  RAZORPAY    the real gateway (rzp_test_ keys take test payments, rzp_live_ keys real ones)
  LOCAL_TEST  CineBook's own test payment page: the customer picks "success" or "failure", no money moves.
              It can be switched off for good with ALLOW_TEST_PAYMENTS=false.

Rules that keep money and seats consistent
  * Only a result signed by Razorpay, and read back from Razorpay's API, changes anything.
  * The amount is fixed by the server when the payment starts and checked again on return.
  * At most one payment pays for a booking (unique index); any other successful payment is refunded.
  * A payment that succeeds after its booking expired restores the same seats if nobody else took
    them, otherwise it is refunded. A payment for a cancelled booking or show is refunded.
  * Refunds use a fixed receipt (refund_id), so a retried refund can never pay out twice.
"""
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import psycopg
from fastapi import HTTPException
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from app import razorpay
from app.config import settings
from app.razorpay import GatewayError
from app.phone import normalize_phone

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5            # payment attempts per booking
MAX_REFUND_ATTEMPTS = 5     # then the refund is marked FAILED for staff to follow up
NOT_CONFIGURED = "Online payment is not available right now. Please try again later."
MODES = ("RAZORPAY", "LOCAL_TEST")
TEST_OUTCOMES = {"success": "success", "failure": "failure", "cancelled": "failure"}


def _connect():
    return psycopg.connect(settings.database_url, autocommit=True, row_factory=dict_row)


def return_url() -> str:
    return f"{settings.public_api_url.rstrip('/')}/payments/razorpay/callback"


def _gateway_phone(raw: str | None) -> str:
    try:
        phone = normalize_phone(raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Add a valid mobile number to pay for this booking") from error
    return phone


def _gateway_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9&'\-._ ()/,@]", "", name or "").strip()[:150]
    return cleaned or "Customer"


def new_refund_id(booking_ref: str) -> str:
    return f"RF{booking_ref}{secrets.token_hex(3).upper()}"


# ---------------------------------------------------------------- payment mode
def mode_problem(mode: str) -> str | None:
    """Why a payment mode cannot be used right now, or None when it can."""
    if mode == "RAZORPAY" and not settings.payments_configured:
        return "Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET in backend/.env first."
    if mode == "LOCAL_TEST" and not settings.allow_test_payments:
        return "Test payments are switched off (ALLOW_TEST_PAYMENTS=false)."
    return None


def payment_mode(connection) -> str:
    """The mode chosen in the admin console; until one is chosen, Razorpay when it has keys, else test payments."""
    row = connection.execute("SELECT value FROM app_settings WHERE key = 'payment_mode'").fetchone()
    mode = row["value"] if row else None
    if mode not in MODES:
        mode = "RAZORPAY" if settings.payments_configured else "LOCAL_TEST"
    return mode


def set_payment_mode(connection, mode: str, username: str) -> None:
    connection.execute("""INSERT INTO app_settings (key, value, updated_by) VALUES ('payment_mode', %s, %s)
                          ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                                                          updated_at = now()""", (mode, username))


# ---------------------------------------------------------------- starting a payment
def start_payment(connection, booking_ref: str, user) -> dict:
    mode = payment_mode(connection)
    if mode_problem(mode):
        raise HTTPException(status_code=503, detail=NOT_CONFIGURED)
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("""SELECT b.id, b.booking_ref, b.status, b.total_amount, b.user_id, b.payment_expires_at,
                                 COALESCE(b.customer_name, c.full_name) AS full_name, c.email,
                                 COALESCE(b.customer_phone, c.phone) AS phone, s.status AS show_status, s.start_time
                          FROM bookings b JOIN customers c ON c.id = b.customer_id JOIN shows s ON s.id = b.show_id
                          WHERE b.booking_ref = %s FOR UPDATE OF b""", (booking_ref,))
        booking = cursor.fetchone()
        # Another customer's booking looks exactly like a missing one.
        if booking is None or (booking["user_id"] is not None and (user is None or user["id"] != booking["user_id"])):
            raise HTTPException(status_code=404, detail="Booking not found")
        if booking["status"] == "CONFIRMED":
            raise HTTPException(status_code=409, detail="This booking is already paid")
        now = datetime.now(timezone.utc)
        expires = booking["payment_expires_at"]
        if booking["status"] != "PENDING" or expires is None or expires <= now:
            raise HTTPException(status_code=409, detail="The time to pay for this booking has run out. Please choose your seats again.")
        if booking["show_status"] != "SCHEDULED":
            raise HTTPException(status_code=409, detail="This show has been cancelled by the cinema")
        if booking["start_time"] <= now:
            raise HTTPException(status_code=409, detail="This show has already started")
        cursor.execute("SELECT count(*) AS n FROM payments WHERE booking_id = %s", (booking["id"],))
        if cursor.fetchone()["n"] >= MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many payment attempts for this booking. Please book again.")
        phone = _gateway_phone(booking["phone"])
        txnid = f"{booking_ref}-{secrets.token_hex(5).upper()}"
        token = secrets.token_urlsafe(24) if mode == "LOCAL_TEST" else None
        cursor.execute("""INSERT INTO payments (booking_id, txnid, amount, provider, access_token)
                          VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                       (booking["id"], txnid, booking["total_amount"], mode, token))
        payment_id = cursor.fetchone()["id"]
    connection.commit()
    if mode == "LOCAL_TEST":
        site = settings.public_site_url.rstrip("/")
        return {"payment_url": f"{site}/test-payment/{txnid}?token={token}", "txnid": txnid}
    try:
        link = razorpay.create_payment_link(
            reference_id=txnid, amount=booking["total_amount"], description=f"CineBook booking {booking_ref}",
            name=_gateway_name(booking["full_name"]), email=booking["email"], phone=phone,
            callback_url=return_url(), booking_ref=booking_ref)
    except GatewayError as error:
        logger.warning("Payment start failed for %s: %s", booking_ref, error)
        with connection.transaction():
            connection.execute("""UPDATE payments SET status = 'FAILED', error_message = %s, updated_at = now()
                                  WHERE id = %s AND status = 'INITIATED'""", (str(error)[:300], payment_id))
        connection.commit()
        raise HTTPException(status_code=502, detail="The payment gateway could not start your payment. Please try again.") from error
    with connection.transaction():
        connection.execute("UPDATE payments SET gateway_order_id = %s WHERE id = %s", (link["id"], payment_id))
    connection.commit()
    return {"payment_url": link["short_url"], "txnid": txnid}


# ---------------------------------------------------------------- applying a verified result
def _queue_refund(cursor, payment_id: int, booking_ref: str, reason: str) -> None:
    cursor.execute("""UPDATE payments SET refund_status = 'PENDING', refund_id = COALESCE(refund_id, %s),
                             error_message = COALESCE(error_message, %s), updated_at = now()
                      WHERE id = %s AND refund_status IS NULL""", (new_refund_id(booking_ref), reason, payment_id))
    logger.warning("Payment %s for %s will be refunded: %s", payment_id, booking_ref, reason)


def _restore_seats(connection, cursor, booking) -> bool:
    """Put an expired booking back to PENDING with the same seats, if they are all still free."""
    snapshot = booking["seat_snapshot"] or []
    if not snapshot or booking["show_status"] != "SCHEDULED" or booking["start_time"] <= datetime.now(timezone.utc):
        return False
    cursor.execute("""SELECT count(*) AS n FROM seat_hold_seats
                      WHERE show_id = %s AND seat_id = ANY(%s) AND expires_at > now()""",
                   (booking["show_id"], [int(item["seat_id"]) for item in snapshot]))
    if cursor.fetchone()["n"]:
        return False
    try:
        with connection.transaction():      # savepoint: a taken seat undoes only this attempt
            for item in snapshot:
                cursor.execute("""INSERT INTO booking_seats (booking_id, show_id, seat_id, price)
                                  VALUES (%s, %s, %s, %s)""",
                               (booking["id"], booking["show_id"], int(item["seat_id"]), Decimal(str(item["price"]))))
            cursor.execute("UPDATE bookings SET status = 'PENDING' WHERE id = %s AND status = 'FAILED'", (booking["id"],))
    except UniqueViolation:
        return False
    return True


def apply_link(link_id: str) -> str | None:
    """Read a payment link back from Razorpay and apply its state. Returns the booking reference.

    Links we did not create change nothing and return None. Repeats are harmless.
    """
    with _connect() as connection:
        known = connection.execute("SELECT txnid FROM payments WHERE gateway_order_id = %s AND provider = 'RAZORPAY'",
                                   (link_id,)).fetchone()
    if known is None:
        logger.warning("Razorpay result for unknown payment link %r", link_id)
        return None
    result = razorpay.link_result(razorpay.fetch_link(link_id))
    if result["link_id"] != link_id or result["txnid"] != known["txnid"]:
        logger.warning("Razorpay payment link %r did not match payment %s", link_id, known["txnid"])
        return None
    return _apply_result(result, "RAZORPAY")


def apply_callback(params: dict) -> str | None:
    """The customer's browser came back from Razorpay. Returns the booking reference, or None if unsigned."""
    params = {name: str(value) for name, value in params.items() if value is not None}
    if not razorpay.verify_callback(params):
        logger.warning("Rejected a Razorpay callback with an invalid signature (link %r)",
                       params.get("razorpay_payment_link_id"))
        return None
    link_id = params["razorpay_payment_link_id"]
    try:
        return apply_link(link_id)
    except GatewayError as error:
        # Razorpay's API is unreachable for a moment: the background check applies the result shortly.
        logger.warning("Could not read payment link %s back from Razorpay: %s", link_id, error)
        with _connect() as connection:
            row = connection.execute("""SELECT b.booking_ref FROM payments p JOIN bookings b ON b.id = p.booking_id
                                        WHERE p.gateway_order_id = %s""", (link_id,)).fetchone()
        return row["booking_ref"] if row else None


def queue_confirmation_emails(connection, booking_ref: str) -> list[int]:
    """Queue the ticket and receipt emails in the confirming transaction, inside a savepoint:
    an email problem is logged, never allowed to undo a paid booking."""
    from app import notifications
    try:
        with connection.transaction():
            return notifications.queue_booking_confirmed(connection, booking_ref)
    except Exception:
        logger.exception("Could not queue the confirmation emails for %s", booking_ref)
        return []


def _apply_result(params: dict, provider: str) -> str | None:
    """Apply a result whose origin has already been checked (read from Razorpay, or the test page's token)."""
    txnid = params.get("txnid", "")
    gateway_status = (params.get("gateway_status") or params.get("status", "")).strip()
    status = params.get("status", "").strip().lower()
    from app.queue import local_worker
    confirmed = None
    refund_payment = None
    email_ids = []
    with _connect() as connection:
        with connection.transaction(), connection.cursor() as cursor:
            # Lock the booking before its payment, the same order cancellations use.
            cursor.execute("""SELECT b.id, b.booking_ref, b.status, b.show_id, b.seat_snapshot,
                                     s.status AS show_status, s.start_time
                              FROM bookings b JOIN shows s ON s.id = b.show_id
                              WHERE b.id = (SELECT booking_id FROM payments WHERE txnid = %s) FOR UPDATE OF b""", (txnid,))
            booking = cursor.fetchone()
            if booking is None:
                logger.warning("Payment result for unknown txnid %r", txnid)
                return None
            cursor.execute("""SELECT id, status, amount, booking_id, provider FROM payments WHERE txnid = %s FOR UPDATE""",
                           (txnid,))
            payment = cursor.fetchone()
            ref = booking["booking_ref"]
            if payment["provider"] != provider:
                logger.warning("A %s result arrived for %s payment %s", provider, payment["provider"], txnid)
                return None
            if payment["status"] == "SUCCESS" or (payment["status"] == "FAILED" and status != razorpay.SUCCESS):
                return ref                                   # already applied
            if status != razorpay.SUCCESS:
                if status == razorpay.FAILURE:
                    cursor.execute("""UPDATE payments SET status = 'FAILED', gateway_status = %s, gateway_id = %s,
                                             error_message = %s, updated_at = now() WHERE id = %s""",
                                   (gateway_status, params.get("gateway_id") or None,
                                    (params.get("error") or "")[:300] or None, payment["id"]))
                else:
                    cursor.execute("UPDATE payments SET gateway_status = %s, updated_at = now() WHERE id = %s",
                                   (gateway_status, payment["id"]))
                return ref
            # A success: record it first, then decide what it pays for.
            cursor.execute("""UPDATE payments SET status = 'SUCCESS', gateway_status = %s, gateway_id = %s,
                                     payment_mode = %s, error_message = NULL, updated_at = now()
                              WHERE id = %s AND NOT EXISTS (SELECT 1 FROM payments o WHERE o.booking_id = %s
                                    AND o.id <> %s AND o.status = 'SUCCESS' AND o.refund_status IS NULL)""",
                           (gateway_status, params.get("gateway_id") or None, params.get("mode") or None,
                            payment["id"], payment["booking_id"], payment["id"]))
            if cursor.rowcount != 1:
                # The booking is already paid by another payment: refund this one.
                cursor.execute("""UPDATE payments SET status = 'SUCCESS', gateway_status = %s, gateway_id = %s,
                                         payment_mode = %s, refund_status = 'PENDING', refund_id = %s,
                                         error_message = 'Booking already paid by another payment', updated_at = now()
                                  WHERE id = %s""",
                               (gateway_status, params.get("gateway_id") or None, params.get("mode") or None,
                                new_refund_id(ref), payment["id"]))
                refund_payment = payment["id"]
            else:
                try:
                    paid = Decimal(params.get("amount", ""))
                except InvalidOperation:
                    paid = None
                if paid != payment["amount"] or params.get("booking_ref") != ref:
                    _queue_refund(cursor, payment["id"], ref, "Amount or booking did not match")
                    refund_payment = payment["id"]
                elif booking["status"] == "PENDING" or (booking["status"] == "FAILED"
                                                        and _restore_seats(connection, cursor, booking)):
                    result = local_worker().confirm_paid_booking(connection, cursor, booking["id"],
                                                                 params.get("gateway_id") or txnid)
                    if isinstance(result, str):
                        _queue_refund(cursor, payment["id"], ref, result)
                        refund_payment = payment["id"]
                    else:
                        confirmed = result
                        email_ids = queue_confirmation_emails(connection, ref)
                else:
                    reason = ("Seats were no longer available after the payment window closed"
                              if booking["status"] == "FAILED" else f"Booking was {booking['status'].lower()}")
                    _queue_refund(cursor, payment["id"], ref, reason)
                    refund_payment = payment["id"]
    if confirmed:
        from app import mail
        from app.holds import get_hold_store
        # The emails were queued with the confirmation; now hand them to the sender (never raises).
        logger.info(local_worker().after_confirmation(confirmed, release_hold=get_hold_store().release_hold,
                                                      send_email=lambda booking, seats: mail.dispatch(email_ids)))
    if refund_payment:
        process_refunds(payment_id=refund_payment)
    return ref


# ---------------------------------------------------------------- cancellations and refunds
def queue_booking_refund(cursor, booking_id: int, booking_ref: str) -> str | None:
    """Inside a cancellation: queue the refund of the payment that paid for this booking.

    Returns the refund reference, or None when nothing was paid (for example an unpaid booking).
    """
    cursor.execute("""SELECT id FROM payments WHERE booking_id = %s AND status = 'SUCCESS' AND refund_status IS NULL
                      FOR UPDATE""", (booking_id,))
    payment = cursor.fetchone()
    if payment is None:
        cursor.execute("UPDATE bookings SET refund_status = 'NOT_REQUIRED' WHERE id = %s", (booking_id,))
        return None
    refund_id = new_refund_id(booking_ref)
    cursor.execute("""UPDATE payments SET refund_status = 'PENDING', refund_id = %s, updated_at = now()
                      WHERE id = %s""", (refund_id, payment["id"]))
    cursor.execute("UPDATE bookings SET refund_status = 'PENDING' WHERE id = %s", (booking_id,))
    return refund_id


def process_refunds(payment_id: int | None = None, booking_ref: str | None = None) -> int:
    """Send queued refunds to Razorpay (test payments are refunded at once). Safe to repeat, from several processes."""
    done = 0
    with _connect() as connection:
        where, params = ["p.refund_status = 'PENDING'"], []
        if payment_id is not None:
            where.append("p.id = %s")
            params.append(payment_id)
        if booking_ref is not None:
            where.append("b.booking_ref = %s")
            params.append(booking_ref)
        ids = [row["id"] for row in connection.execute(
            f"""SELECT p.id FROM payments p JOIN bookings b ON b.id = p.booking_id WHERE {' AND '.join(where)}
                ORDER BY p.id LIMIT 20""", params)]
        for pid in ids:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute("""SELECT p.*, b.refund_ref AS booking_refund_ref FROM payments p
                                  JOIN bookings b ON b.id = p.booking_id
                                  WHERE p.id = %s AND p.refund_status = 'PENDING' FOR UPDATE OF p SKIP LOCKED""", (pid,))
                row = cursor.fetchone()
                if row is None:
                    continue
                if row["provider"] == "LOCAL_TEST":
                    new_status, error = "INITIATED", None      # no money moved, nothing to send
                elif not settings.payments_configured:
                    continue                                   # retried once the Razorpay keys are back
                elif not row["gateway_id"]:
                    new_status, error = "FAILED", "No Razorpay payment id to refund"
                else:
                    try:
                        razorpay.refund(payment_id=row["gateway_id"], amount=row["amount"], receipt=row["refund_id"])
                        new_status, error = "INITIATED", None
                    except GatewayError as gateway_error:
                        attempts = row["refund_attempts"] + 1
                        new_status = "FAILED" if attempts >= MAX_REFUND_ATTEMPTS else "PENDING"
                        error = str(gateway_error)[:300]
                        logger.warning("Refund %s attempt %s failed: %s", row["refund_id"], attempts, gateway_error)
                cursor.execute("""UPDATE payments SET refund_status = %s, refund_error = %s,
                                         refund_attempts = refund_attempts + %s, updated_at = now() WHERE id = %s""",
                               (new_status, error, 0 if new_status == "INITIATED" else 1, pid))
            # Separate step, so this never holds a payment lock while waiting for a booking lock.
            connection.execute("""UPDATE bookings SET refund_status = %s
                                  WHERE id = %s AND refund_ref = %s AND refund_status IN ('PENDING', 'FAILED')""",
                               (new_status, row["booking_id"], row["refund_id"]))
            if new_status in ("INITIATED", "FAILED"):
                _refund_email(connection, row, new_status)
            done += new_status == "INITIATED"
    return done


def _refund_email(connection, row, status) -> None:
    """Tell the customer the refund went out (or that staff are on it). Never raises."""
    from app import mail, notifications
    try:
        ref = connection.execute("SELECT booking_ref FROM bookings WHERE id = %s", (row["booking_id"],)).fetchone()["booking_ref"]
        with connection.transaction():
            ids = notifications.queue_refund(connection, ref, status, row["amount"], row["refund_id"])
        mail.dispatch(ids)
    except Exception:
        logger.exception("Could not queue the refund email for %s", row["refund_id"])


# ---------------------------------------------------------------- background reconciliation
def reconcile_payments(limit: int = 20) -> int:
    """Ask Razorpay about unfinished payments (customer closed the tab, callback never arrived)."""
    if not settings.payments_configured:
        return 0
    checked = 0
    with _connect() as connection:
        rows = connection.execute("""SELECT id, txnid, gateway_order_id, created_at FROM payments WHERE status = 'INITIATED'
                                     AND provider = 'RAZORPAY' AND created_at < now() - interval '2 minutes'
                                     AND (checked_at IS NULL OR checked_at < now() - interval '3 minutes')
                                     ORDER BY created_at LIMIT %s""", (limit,)).fetchall()
        for row in rows:
            connection.execute("UPDATE payments SET checked_at = now() WHERE id = %s", (row["id"],))
            if row["gateway_order_id"]:
                try:
                    apply_link(row["gateway_order_id"])
                except GatewayError as error:
                    logger.warning("Could not check payment %s: %s", row["txnid"], error)
                    continue
            checked += 1
            # A payment that never reached a final state within two hours is abandoned.
            if row["created_at"] < datetime.now(timezone.utc) - timedelta(hours=2):
                connection.execute("""UPDATE payments SET status = 'FAILED', error_message = 'Abandoned', updated_at = now()
                                      WHERE id = %s AND status = 'INITIATED'""", (row["id"],))
    return checked


# ---------------------------------------------------------------- the built-in test payment page
def _test_payment(connection, txnid: str, token: str):
    if not settings.allow_test_payments:
        raise HTTPException(status_code=404, detail="Payment not found")
    row = connection.execute("""SELECT p.txnid, p.status, p.amount, p.access_token, b.booking_ref, b.status AS booking_status,
                                       b.payment_expires_at, m.title AS movie_title, ci.name AS cinema_name, s.start_time
                                FROM payments p JOIN bookings b ON b.id = p.booking_id JOIN shows s ON s.id = b.show_id
                                JOIN movies m ON m.id = s.movie_id JOIN screens sc ON sc.id = s.screen_id
                                JOIN cinemas ci ON ci.id = sc.cinema_id
                                WHERE p.txnid = %s AND p.provider = 'LOCAL_TEST'""", (txnid,)).fetchone()
    if row is None or not token or not hmac.compare_digest(row["access_token"] or "", token):
        raise HTTPException(status_code=404, detail="Payment not found")
    return row


def test_payment_details(connection, txnid: str, token: str) -> dict:
    row = _test_payment(connection, txnid, token)
    row.pop("access_token")
    return row


def complete_test_payment(connection, txnid: str, token: str, outcome: str) -> dict:
    """The customer chose an outcome on the test payment page: apply it like a gateway result."""
    if outcome not in TEST_OUTCOMES:
        raise HTTPException(status_code=422, detail="Choose success, failure or cancelled")
    row = _test_payment(connection, txnid, token)
    params = {"txnid": txnid, "status": TEST_OUTCOMES[outcome], "gateway_status": outcome,
              "amount": razorpay.amount_text(row["amount"]), "booking_ref": row["booking_ref"],
              "gateway_id": "TEST" + txnid.replace("-", ""), "mode": "TEST"}
    _apply_result(params, "LOCAL_TEST")
    return {"booking_ref": row["booking_ref"], "payment": "success" if outcome == "success" else "failed"}
