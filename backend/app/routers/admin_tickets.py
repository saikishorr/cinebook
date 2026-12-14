"""Door check-in for the ticket scanner app.

POST /admin/tickets/scan  {"code": "CINEBOOK:BKXXXXXX", "admit": true}

The QR on every confirmation email holds "CINEBOOK:<booking_ref>". A ticket is VALID only when the booking is
CONFIRMED, its show is not cancelled, the door is open (from ENTRY_OPENS_MINUTES before the start until the film
ends) and it has not been scanned in before. Admitting is a single conditional UPDATE, so two staff phones
scanning the same screenshot at once cannot both admit it.
"""
import re
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from psycopg import Connection
from pydantic import BaseModel, Field

from app import audit
from app.admin_auth import require_permission
from app.admin_scope import cinema_scope
from app.config import settings
from app.db import get_connection

router = APIRouter(prefix="/admin/tickets", tags=["ticket check-in"])

ENTRY_OPENS_MINUTES = 180
_CODE = re.compile(r"^\s*(?:CINEBOOK:)?([A-Z0-9]{4,20})\s*$", re.IGNORECASE)

Result = Literal["VALID", "ALREADY_ADMITTED", "NOT_FOUND", "NOT_PAID", "CANCELLED", "SHOW_CANCELLED",
                 "TOO_EARLY", "SHOW_OVER", "OTHER_THEATRE"]


class ScanRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200)
    admit: bool = True          # False = only look, do not mark as admitted


class ScanResult(BaseModel):
    result: Result
    ok: bool
    message: str
    booking_ref: str | None = None
    customer_name: str | None = None
    movie: str | None = None
    cinema: str | None = None
    screen: str | None = None
    start_time: datetime | None = None
    seats: list[str] = []
    food: list[str] = []
    checked_in_at: datetime | None = None


def _local(value):
    return value.astimezone(ZoneInfo(settings.app_timezone)) if value else value


def _when(value) -> str:
    return _local(value).strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


@router.post("/scan", response_model=ScanResult)
def scan(body: ScanRequest, admin=Depends(require_permission("tickets.scan")),
         connection: Connection = Depends(get_connection)):
    match = _CODE.match(body.code)
    if not match:
        return ScanResult(result="NOT_FOUND", ok=False, message="This is not a CineBook ticket QR code.")
    ref = match.group(1).upper()
    row = connection.execute(
        """SELECT b.id, b.booking_ref, b.status, b.checked_in_at, c.full_name, m.title, m.duration_minutes,
                  ci.id AS cinema_id, ci.name AS cinema, sc.name AS screen, s.start_time, s.status AS show_status,
                  now() AS now
           FROM bookings b JOIN customers c ON c.id = b.customer_id JOIN shows s ON s.id = b.show_id
           JOIN movies m ON m.id = s.movie_id JOIN screens sc ON sc.id = s.screen_id JOIN cinemas ci ON ci.id = sc.cinema_id
           WHERE b.booking_ref = %s""", (ref,)).fetchone()
    if not row:
        return ScanResult(result="NOT_FOUND", ok=False, booking_ref=ref, message=f"No booking {ref}. Do not admit.")
    seats = [r["label"] for r in connection.execute(
        """SELECT se.row_label || se.seat_number AS label FROM booking_seats bs JOIN seats se ON se.id = bs.seat_id
           WHERE bs.booking_id = %s ORDER BY se.row_label, se.seat_number""", (row["id"],))]
    food = [f"{r['quantity']} x {r['item_name']}" for r in connection.execute(
        "SELECT quantity, item_name FROM booking_items WHERE booking_id = %s ORDER BY id", (row["id"],))]
    info = dict(booking_ref=row["booking_ref"], customer_name=row["full_name"], movie=row["title"], cinema=row["cinema"],
                screen=row["screen"], start_time=_local(row["start_time"]), seats=seats, food=food,
                checked_in_at=_local(row["checked_in_at"]))

    def refuse(result, message):
        return ScanResult(result=result, ok=False, message=message, **info)

    scope = cinema_scope(connection, admin)
    if scope is not None and row["cinema_id"] not in scope:
        return refuse("OTHER_THEATRE", f"This ticket is for {row['cinema']}, not your theatre.")
    if row["status"] == "CANCELLED":
        return refuse("CANCELLED", "This booking was cancelled. Do not admit.")
    if row["status"] != "CONFIRMED":
        return refuse("NOT_PAID", "This booking was never paid. Do not admit.")
    if row["show_status"] != "SCHEDULED":
        return refuse("SHOW_CANCELLED", "This show was cancelled.")
    opens = row["start_time"] - timedelta(minutes=ENTRY_OPENS_MINUTES)
    ends = row["start_time"] + timedelta(minutes=row["duration_minutes"])
    if row["now"] < opens:
        return refuse("TOO_EARLY", f"Ticket is for {_when(row['start_time'])}. Entry opens 3 hours before.")
    if row["now"] > ends:
        return refuse("SHOW_OVER", f"This show ({_when(row['start_time'])}) has already ended.")
    if row["checked_in_at"]:
        return refuse("ALREADY_ADMITTED", f"Already scanned in at {_when(row['checked_in_at'])}. "
                                          "Possible copy of the ticket.")
    if not body.admit:
        return ScanResult(result="VALID", ok=True, message="Valid ticket (not admitted yet).", **info)
    admitted = connection.execute(
        """UPDATE bookings SET checked_in_at = now(), checked_in_by = %s
           WHERE id = %s AND checked_in_at IS NULL RETURNING checked_in_at""", (admin["id"], row["id"])).fetchone()
    if not admitted:   # another phone admitted it a moment ago
        connection.rollback()
        return refuse("ALREADY_ADMITTED", "Already scanned in on another device just now.")
    audit.record(connection, admin, "ticket.admit", "booking", row["booking_ref"], seats=len(seats))
    connection.commit()
    info["checked_in_at"] = _local(admitted["checked_in_at"])
    return ScanResult(result="VALID", ok=True, message=f"Admit {len(seats)} — enjoy the show.", **info)
