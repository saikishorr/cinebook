"""Phase 2: the demo SMS with a chat link, written when a booking is confirmed.

Nothing is sent over the phone network. The SMS is stored in the sms_messages table and
shown on the website's Demo Phone page; the link in it opens /c/<code> on the website.
"""
import logging
import os
import re
import secrets
import string
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

SMS_LIMIT = 160                      # one standard SMS
LONG_SMS_LIMIT = 306                 # two-part SMS, used only when food was ordered
_ALPHABET = string.ascii_letters + string.digits


_E164 = re.compile(r"\+[1-9]\d{7,14}")


def normalize_phone(raw: str | None) -> str:
    """Return the number in +<country><number> form, or raise ValueError."""
    value = re.sub(r"[\s\-().]", "", raw or "")
    if value.startswith("00"):
        value = "+" + value[2:]
    if re.fullmatch(r"[6-9]\d{9}", value):          # 10-digit Indian mobile
        return "+91" + value
    if re.fullmatch(r"0[6-9]\d{9}", value):         # with a leading 0
        return "+91" + value[1:]
    if re.fullmatch(r"91[6-9]\d{9}", value):        # 91 without the +
        return "+" + value
    if _E164.fullmatch(value):
        return value
    raise ValueError("not a valid phone number")


def _allowed_numbers() -> set[str]:
    numbers = set()
    for value in os.getenv("SMS_DEMO_NUMBERS", "").split(","):
        try:
            numbers.add(normalize_phone(value))
        except ValueError:
            continue
    return numbers


def _site_url() -> str:
    return os.getenv("PUBLIC_SITE_URL", "http://localhost:5173").rstrip("/")


def _show_time(start_time, app_timezone=None) -> str:
    when = start_time.astimezone(ZoneInfo(app_timezone or os.getenv("APP_TIMEZONE", "Asia/Kolkata")))
    hour = when.strftime("%I").lstrip("0")
    return f"{when:%a} {when.day} {when:%b} {hour}:{when:%M} {when:%p}"      # Sun 12 Oct 7:30 PM


def _rupees(amount) -> str:
    text = f"{amount:.2f}"
    return "Rs" + (text[:-3] if text.endswith(".00") else text)


def build_sms_text(booking_ref: str, movie: str, start_time, screen: str, seats: list[str], link: str,
                   cinema_name: str = "CineBook Cinema", cinema_area: str = "Pune",
                   food: list[str] | None = None, total=None) -> str:
    """Keep the link and the grand total intact while shortening venue and movie text to one SMS
    (two when food was ordered).

    food is ["2 x Popcorn", ...]; total is the grand total (tickets + food).
    """
    limit = LONG_SMS_LIMIT if food else SMS_LIMIT
    when = _show_time(start_time).split(" ", 1)[-1].replace(" AM", "AM").replace(" PM", "PM")
    seats = sorted(seats, key=lambda label: "Recliner" not in label)
    seat_text = ",".join(seats)
    if len(seats) > 1:
        seat_text = f"{seats[0]} +{len(seats) - 1} more"
    venue = cinema_name
    area = cinema_area[:30]
    title = movie

    food_text = ", ".join(food or [])
    total_text = f"; Total {_rupees(total)}" if total is not None else ""

    def compose():
        food_part = f"; Food {food_text}" if food_text else ""
        return (f"CineBook {booking_ref}: {title}; {venue}, {area}; {when}; {screen}; Seats {seat_text}"
                f"{food_part}{total_text}. Chat: {link}")

    def shorten(value, room):
        return value if len(value) <= room else value[:room - 3].rstrip() + "..."

    # Preserve the venue and area wherever possible; film titles lose detail first.
    if len(compose()) > limit:
        title = shorten(movie, max(5, len(movie) - (len(compose()) - limit)))
    if len(compose()) > limit:
        venue = shorten(cinema_name, max(8, len(cinema_name) - (len(compose()) - limit)))
    if len(compose()) > limit:
        # Long configured URLs still keep their complete link; omit optional labels next.
        seat_text = seats[0] if seats else "-"
    if len(compose()) > limit and food:
        food_text = f"{sum(int(label.split(' x ', 1)[0]) for label in food)} items"
    # The grand total is never dropped: the area and the film title give way instead.
    if len(compose()) > limit:
        area = shorten(area, max(4, len(area) - (len(compose()) - limit)))
    if len(compose()) > limit:
        title = shorten(title, max(4, len(title) - (len(compose()) - limit)))
    if len(compose()) > limit:
        raise ValueError("PUBLIC_SITE_URL is too long to fit an SMS with its booking and cinema")
    return compose()


def _chat_link_code(cursor, booking_id: int) -> str:
    """Create the booking's permanent chat link (or return the one that already exists)."""
    for _ in range(5):
        code = "".join(secrets.choice(_ALPHABET) for _ in range(10))
        cursor.execute("""INSERT INTO chat_links (code, booking_id) VALUES (%s, %s)
                          ON CONFLICT DO NOTHING""", (code, booking_id))
        cursor.execute("SELECT code FROM chat_links WHERE booking_id = %s", (booking_id,))
        row = cursor.fetchone()
        if row:
            return row["code"]
        # Only reached if the random code was already used by another booking: try another one.
    raise RuntimeError("Could not create a unique chat link code")


def write_demo_sms(connection, cursor, booking: dict, seat_names: list[str]) -> str:
    """Create the chat link and the demo SMS for a just-confirmed booking. Returns a short log note.

    Runs inside the confirmation transaction, but in its own savepoint: if anything here fails,
    only the SMS part is undone - the booking stays confirmed.
    """
    phone = booking.get("sms_phone")
    if not booking.get("sms_consent") or not phone:
        return "no SMS requested"
    if phone not in _allowed_numbers():
        logger.warning("Demo SMS skipped for %s: number is no longer on the demo list", booking["booking_ref"])
        return "demo SMS skipped (number not registered)"
    try:
        with connection.transaction():                    # savepoint
            code = _chat_link_code(cursor, booking["id"])
            text = build_sms_text(booking["booking_ref"], booking["movie_title"], booking["start_time"],
                                  booking["screen_name"], seat_names, f"{_site_url()}/c/{code}",
                                  booking.get("cinema_name", "CineBook Cinema"), booking.get("cinema_area", "Pune"),
                                  food=[f"{item['quantity']} x {item['name']}" for item in booking.get("food_items") or []],
                                  total=booking.get("total_amount"))
            cursor.execute("""INSERT INTO sms_messages (booking_id, kind, to_phone, body)
                              VALUES (%s, 'BOOKING_CONFIRMED', %s, %s)
                              ON CONFLICT (booking_id, kind) DO NOTHING""",
                           (booking["id"], phone, text))
        return f"demo SMS written ({len(text)} chars)"
    except Exception:
        logger.exception("Could not write the demo SMS for %s", booking["booking_ref"])
        return "demo SMS FAILED"
