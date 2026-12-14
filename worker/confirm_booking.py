"""Confirm paid bookings, release their seat holds, write the SMS and email customers.

The API runs this once a payment succeeds. It passes in its own seat-hold release and email
functions, so this module has no storage or mail service of its own.
"""
import logging
from decimal import Decimal

try:
    from .demo_sms import write_demo_sms
except ImportError:
    from demo_sms import write_demo_sms

logger = logging.getLogger(__name__)


def confirm_paid_booking(connection, cursor, booking_id: int, payment_ref: str):
    """Inside the caller's transaction: mark a PENDING booking CONFIRMED and write its chat link and SMS.

    Returns the details needed after commit, or a "SKIPPED ..." note when there is nothing to confirm.
    """
    cursor.execute(
        """SELECT b.id, b.booking_ref, b.status, b.total_amount, b.food_amount, b.show_id,
                  COALESCE(b.customer_name, c.full_name) AS full_name, c.email, s.start_time, m.title AS movie_title,
                  sc.name AS screen_name, ci.name AS cinema_name, ci.area AS cinema_area, ci.address AS cinema_address,
                  (SELECT h.hold_id FROM seat_holds h WHERE h.booking_ref = b.booking_ref LIMIT 1) AS hold_id,
                  b.sms_phone, b.sms_consent
           FROM bookings AS b
           JOIN customers AS c ON c.id = b.customer_id
           JOIN shows AS s ON s.id = b.show_id
           JOIN movies AS m ON m.id = s.movie_id
           JOIN screens AS sc ON sc.id = s.screen_id JOIN cinemas ci ON ci.id = sc.cinema_id
           WHERE b.id = %s FOR UPDATE OF b""",
        (booking_id,),
    )
    booking = cursor.fetchone()
    if booking is None:
        raise ValueError(f"Booking {booking_id} was not found")
    if booking["status"] in ("CONFIRMED", "FAILED", "CANCELLED"):
        return f"SKIPPED {booking['booking_ref']} ({booking['status']})"
    if booking["status"] != "PENDING":
        raise ValueError(f"Unexpected booking status: {booking['status']}")
    cursor.execute(
        """SELECT seat.id, seat.row_label, seat.seat_number, seat.seat_type
           FROM booking_seats AS bs JOIN seats AS seat ON seat.id = bs.seat_id
           WHERE bs.booking_id = %s ORDER BY seat.row_label, seat.seat_number""",
        (booking_id,),
    )
    seat_rows = cursor.fetchall()
    seat_names = [f"{row['row_label']}{row['seat_number']}" + (" (Recliner)" if row["seat_type"] == "RECLINER" else "")
                  for row in seat_rows]
    # Food & beverages ordered with the tickets, at the prices paid.
    cursor.execute("""SELECT item_name AS name, quantity, unit_price FROM booking_items
                      WHERE booking_id = %s ORDER BY item_name""", (booking_id,))
    booking["food_items"] = cursor.fetchall()
    # The conditional update makes a repeated confirmation harmless.
    with connection.transaction():
        cursor.execute(
            """UPDATE bookings SET status = 'CONFIRMED', payment_ref = %s, confirmed_at = now()
               WHERE id = %s AND status = 'PENDING'""",
            (payment_ref, booking_id),
        )
        if cursor.rowcount != 1:
            return f"SKIPPED {booking['booking_ref']} (already processed)"
        # Chat link + SMS, committed together with the confirmation.
        sms_note = write_demo_sms(connection, cursor, booking, seat_names)
    booking["payment_ref"] = payment_ref
    return {"booking": booking, "seat_ids": [int(row["id"]) for row in seat_rows], "seat_names": seat_names,
            "sms_note": sms_note}


def after_confirmation(result: dict, *, release_hold, send_email) -> str:
    """After commit: free the hold row and send the email. Neither can undo the confirmation."""
    booking, seat_names = result["booking"], result["seat_names"]
    if booking.get("hold_id"):
        try:
            release_hold(booking["hold_id"], int(booking["show_id"]), result["seat_ids"])
        except Exception:
            logger.exception("Could not release the seat hold of %s", booking["booking_ref"])
    email_sent = False
    try:
        send_email(booking, seat_names)
        email_sent = True
    except Exception:
        logger.exception("Could not send confirmation email for %s", booking["booking_ref"])
    return (f"CONFIRMED {booking['booking_ref']} ({len(seat_names)} seats, "
            f"INR {Decimal(booking['total_amount']):.2f}) - email {'sent' if email_sent else 'failed'} - {result['sms_note']}")


def _process_record(connection, body: dict, *, release_hold, send_email) -> str:
    """Confirm one booking in its own transaction: body has booking_id and payment_ref."""
    with connection.transaction(), connection.cursor() as cursor:
        result = confirm_paid_booking(connection, cursor, body["booking_id"], body["payment_ref"])
    if isinstance(result, str):
        return result
    return after_confirmation(result, release_hold=release_hold, send_email=send_email)


def sweep_stale_pending(connection, default_minutes=10):
    """Expire unpaid bookings whose payment window has closed and free their seats.

    A payment that still succeeds later is handled by the API: it restores the seats if they are
    still free, or refunds the payment.
    """
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("""UPDATE bookings SET status = 'FAILED'
                          WHERE status = 'PENDING'
                            AND COALESCE(payment_expires_at, created_at + (%s * interval '1 minute')) < now()
                          RETURNING id, booking_ref""", (default_minutes,))
        stale = cursor.fetchall()
        if not stale:
            return 0
        cursor.execute("DELETE FROM booking_seats WHERE booking_id = ANY(%s)", ([row["id"] for row in stale],))
        cursor.execute("DELETE FROM seat_holds WHERE booking_ref = ANY(%s)", ([row["booking_ref"] for row in stale],))
        return len(stale)
