"""Confirmation and cancellation emails, saved as .eml files in backend/outbox/."""
import logging
from email.message import EmailMessage
from pathlib import Path
from uuid import uuid4

from app.config import settings

logger = logging.getLogger(__name__)
OUTBOX = Path(__file__).resolve().parents[1] / "outbox"


def _send(booking, subject, body):
    message = EmailMessage()
    message["From"] = settings.sender_email or "cinebook@localhost"
    message["To"] = booking["email"]
    message["Subject"] = subject
    message.set_content(body)
    OUTBOX.mkdir(parents=True, exist_ok=True)
    (OUTBOX / f"{booking['booking_ref']}-{uuid4().hex}.eml").write_bytes(message.as_bytes())
    logger.info("Email: %s\n%s", subject, body)


def confirmation_text(booking, seats):
    """The confirmation email body: theatre, screen, show time, seats, food and the grand total."""
    from decimal import Decimal
    from zoneinfo import ZoneInfo
    when = booking["start_time"].astimezone(ZoneInfo(settings.app_timezone))
    food = booking.get("food_items") or []
    total = Decimal(booking["total_amount"])
    food_total = sum((Decimal(item["unit_price"]) * item["quantity"] for item in food), start=Decimal("0"))
    lines = [f"Hello {booking['full_name']},", "", "Your tickets are confirmed.", "",
             f"Booking: {booking['booking_ref']}", f"Movie: {booking['movie_title']}",
             f"Theatre: {booking['cinema_name']} ({booking['cinema_area']})", f"Screen: {booking['screen_name']}",
             f"Show: {when:%a %d %b %Y, %I:%M %p}", f"Seats: {', '.join(seats)}", ""]
    if food:
        lines.append("Food & beverages (collect at the counter with your booking reference):")
        for item in food:
            price = Decimal(item["unit_price"])
            lines.append(f"  {item['quantity']} x {item['name']} @ INR {price:.2f} = INR {price * item['quantity']:.2f}")
        lines += ["", f"Tickets: INR {total - food_total:.2f}", f"Food & beverages: INR {food_total:.2f}"]
    lines += [f"Grand total paid: INR {total:.2f}", f"Payment reference: {booking['payment_ref']}", "",
              "Show your booking reference at the cinema. Enjoy the movie!", "CineBook"]
    return "\n".join(lines)


def send_confirmation(booking, seats):
    _send(booking, f"Your CineBook booking {booking['booking_ref']} is confirmed", confirmation_text(booking, seats))


def send_cancellation(booking):
    if booking.get("refund_ref"):
        refund = (f"A refund of INR {booking['total_amount']:.2f} has been started to your original payment method "
                  f"(refund reference {booking['refund_ref']}). Banks usually take 5-7 working days to show it.")
    else:
        refund = "No payment was taken for this booking."
    _send(booking, f"Your CineBook booking {booking['booking_ref']} is cancelled",
          f"Hello {booking['full_name']},\n\nBooking {booking['booking_ref']} for {booking['movie_title']} at "
          f"{booking['cinema_name']} ({booking['cinema_area']}) has been cancelled.\n\n{refund}\n\nCineBook")
