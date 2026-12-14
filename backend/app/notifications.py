"""Customer and staff emails for CineBook events, queued in the email outbox (app/mail).

Each queue_* function writes in the caller's transaction and returns the new email ids; call
mail.dispatch(ids) after the transaction commits. Every email has a stable dedupe key, so an event that
is processed twice (payment callback + webhook, a retried worker) never sends a second email.
"""
import logging

import psycopg
from psycopg.rows import dict_row

from app import mail
from app.config import settings
from app.mail import templates

logger = logging.getLogger(__name__)
CODE_MINUTES = 15


def _details(connection, booking_ref):
    from app.routers.bookings import _booking_details
    booking = _booking_details(booking_ref, connection)
    row = connection.execute("SELECT id, user_id FROM bookings WHERE booking_ref = %s", (booking_ref,)).fetchone()
    booking["booking_id"], booking["owner_id"] = row["id"], row["user_id"]
    return booking


def _queue(connection, kind, booking, rendered, key):
    return mail.enqueue(connection, kind, booking["email"], rendered, key, to_name=booking["full_name"],
                        booking_id=booking["booking_id"], user_id=booking["owner_id"])


# ---------------------------------------------------------------- bookings
def queue_booking_confirmed(connection, booking_ref: str) -> list[int]:
    """Ticket confirmation (with QR code) and payment receipt, in the confirming transaction."""
    booking = _details(connection, booking_ref)
    return [i for i in (
        _queue(connection, "BOOKING_CONFIRMED", booking, templates.booking_confirmed(booking), f"booking-confirmed:{booking_ref}"),
        _queue(connection, "PAYMENT_RECEIPT", booking, templates.payment_receipt(booking), f"payment-receipt:{booking_ref}"),
    ) if i]


def queue_cancellation(connection, booking_ref: str, show_cancelled: bool = False, reason: str | None = None) -> list[int]:
    booking = _details(connection, booking_ref)
    if show_cancelled:
        rendered, kind = templates.show_changed(booking, reason), "SHOW_CHANGED"
    else:
        rendered, kind = templates.booking_cancelled(booking, reason), "BOOKING_CANCELLED"
    return [i for i in (_queue(connection, kind, booking, rendered, f"booking-cancelled:{booking_ref}"),) if i]


def queue_refund(connection, booking_ref: str, status: str, amount, refund_id: str) -> list[int]:
    booking = _details(connection, booking_ref)
    ids = [_queue(connection, "REFUND_STATUS", booking, templates.refund_status(booking, status, amount, refund_id),
                  f"refund:{refund_id}:{status}")]
    if status == "FAILED":
        ids += admin_alert(connection, f"Refund {refund_id} failed", "A refund could not be completed and needs a manual check.",
                           {"Booking": booking_ref, "Refund": refund_id, "Amount": f"INR {amount}"},
                           dedupe=f"refund-failed:{refund_id}", dispatch_now=False)
    return [i for i in ids if i]


def queue_due_reminders(limit: int = 50) -> int:
    """Maintenance step: remind confirmed customers a few hours before their show (once per booking)."""
    if not settings.email_enabled or settings.reminder_hours_before <= 0:
        return 0
    ids = []
    with psycopg.connect(settings.database_url, row_factory=dict_row) as connection:
        refs = [row["booking_ref"] for row in connection.execute(
            """SELECT b.booking_ref FROM bookings b JOIN shows s ON s.id = b.show_id
               WHERE b.status = 'CONFIRMED' AND s.status = 'SCHEDULED'
                 AND s.start_time > now() + interval '20 minutes'
                 AND s.start_time <= now() + make_interval(hours => %s)
                 AND NOT EXISTS (SELECT 1 FROM email_messages e WHERE e.dedupe_key = 'reminder:' || b.booking_ref)
               ORDER BY s.start_time LIMIT %s""", (settings.reminder_hours_before, limit))]
        for ref in refs:
            booking = _details(connection, ref)
            ids.append(_queue(connection, "SHOW_REMINDER", booking, templates.show_reminder(booking), f"reminder:{ref}"))
        connection.commit()
    mail.dispatch(ids)
    return len([i for i in ids if i])


# ---------------------------------------------------------------- accounts
def queue_welcome(connection, user_id: int, name: str, email: str) -> list[int]:
    return [i for i in (mail.enqueue(connection, "WELCOME", email, templates.welcome(name), f"welcome:{user_id}",
                                     to_name=name, user_id=user_id),) if i]


def queue_code(connection, purpose: str, user_id: int, name: str, email: str, code: str, code_id: int) -> list[int]:
    rendered = (templates.verify_email if purpose == "VERIFY_EMAIL" else templates.password_reset)(name, code, CODE_MINUTES)
    kind = "VERIFY_EMAIL" if purpose == "VERIFY_EMAIL" else "PASSWORD_RESET"
    return [i for i in (mail.enqueue(connection, kind, email, rendered, f"code:{code_id}", to_name=name,
                                     user_id=user_id, sensitive=True),) if i]


# ---------------------------------------------------------------- staff
def admin_recipients(connection) -> list[str]:
    rows = connection.execute("""SELECT DISTINCT lower(email) AS email FROM admin_users
                                 WHERE is_active AND role = 'SUPER_ADMIN' AND email IS NOT NULL""").fetchall()
    found = {row["email"] if isinstance(row, dict) else row[0] for row in rows}
    return sorted(found | {a.lower() for a in settings.admin_alert_list})


def admin_alert(connection, subject: str, message: str, details: dict | None = None, *, dedupe: str,
                dispatch_now: bool = True) -> list[int]:
    """Alert the super admins (and ADMIN_ALERT_EMAILS). Never raises."""
    ids = []
    try:
        for address in admin_recipients(connection):
            ids.append(mail.enqueue(connection, "ADMIN_ALERT", address, templates.admin_alert(subject, message, details),
                                    f"alert:{dedupe}:{address}"))
    except Exception:
        logger.exception("Could not queue admin alert %s", dedupe)
    ids = [i for i in ids if i]
    if dispatch_now:
        mail.dispatch(ids)
    return ids
