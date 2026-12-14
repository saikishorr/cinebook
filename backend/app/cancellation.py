"""Cancelling a booking: one place, used by customers, staff, show cancellations and release-date changes."""
import logging

logger = logging.getLogger(__name__)


def cancel_booking_row(cursor, booking_id: int, cancelled_by: str) -> str | None:
    """Mark the booking CANCELLED, queue the refund of its payment and free its seats.

    The caller owns the transaction and must call after_cancellation() once it has committed.
    Returns the refund reference, or None when nothing had been paid.
    """
    from app.payments import queue_booking_refund
    cursor.execute("SELECT booking_ref FROM bookings WHERE id = %s", (booking_id,))
    booking_ref = cursor.fetchone()["booking_ref"]
    refund_ref = queue_booking_refund(cursor, booking_id, booking_ref)
    cursor.execute("""UPDATE bookings SET status = 'CANCELLED', cancelled_at = now(), refund_ref = %s, cancelled_by = %s
                      WHERE id = %s""", (refund_ref, cancelled_by, booking_id))
    # Deleting the seat rows is what lets the seats be sold again.
    cursor.execute("DELETE FROM booking_seats WHERE booking_id = %s", (booking_id,))
    return refund_ref


def email_cancellation(connection, booking_ref: str, show_id: int, show_cancelled: bool = False,
                       reason: str | None = None) -> None:
    """After commit: send the refund to the gateway, then queue and send the cancellation email.

    Neither step can undo the cancellation; a refund that fails here is retried in the background,
    and an email that fails is retried by the email outbox.
    """
    from app import mail, notifications
    from app.payments import process_refunds
    try:
        process_refunds(booking_ref=booking_ref)
    except Exception:
        logger.exception("Could not send the refund for %s; it will be retried", booking_ref)
    try:
        with connection.transaction():
            ids = notifications.queue_cancellation(connection, booking_ref, show_cancelled=show_cancelled, reason=reason)
        connection.commit()
        mail.dispatch(ids)
    except Exception:
        logger.exception("Could not queue the cancellation email for %s", booking_ref)
