import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import Connection
from psycopg.errors import CheckViolation, UniqueViolation
from app.holds import get_hold_store
from app.holds.base import StoreUnavailable
from app import queue
from app.config import settings
from app.db import get_connection
from app.cinema_queries import CINEMA_FIELDS
from app.models import BookingAccepted, BookingDetails, CreateBookingRequest, CancelBookingRequest
from app.ratelimit import SlidingWindowLimiter, client_key
from app.cancellation import cancel_booking_row, email_cancellation
from app.user_auth import booking_user, optional_user
from app.phone import mask_phone, normalize_phone
from app.pricing import seat_price
from app.food import booking_food, price_food, save_food

router = APIRouter(prefix="/bookings", tags=["bookings"])
logger = logging.getLogger(__name__)
lookup_limiter = SlidingWindowLimiter(30, 60)
cancel_limiter = SlidingWindowLimiter(10, 15 * 60)


def _new_booking_ref() -> str:
    return "BK" + "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(6))


MAX_UNPAID_BOOKINGS = 2     # per account: stops one customer locking up seats without paying


def _mobile(request: CreateBookingRequest) -> str:
    """The customer's mobile number (the payment gateway needs it), checked before any seat hold is touched."""
    if not request.phone or not request.phone.strip():
        raise HTTPException(status_code=422, detail="Enter your mobile number")
    try:
        return normalize_phone(request.phone)
    except ValueError as error:
        raise HTTPException(status_code=422,
                            detail="Enter a valid mobile number, for example 9812345678 or +919812345678") from error


def _sms_phone_for(request: CreateBookingRequest, phone: str) -> str | None:
    """The number to send the booking SMS to, or None when the customer did not ask for one."""
    if not request.sms_consent:
        return None
    if phone not in settings.sms_demo_number_set:
        raise HTTPException(status_code=422,
                            detail="SMS updates are not available for this number yet. Untick the SMS option to continue.")
    return phone


def _release_claim(hold_id: str, booking_ref: str) -> None:
    try:
        get_hold_store().unclaim_hold(hold_id, booking_ref)
    except StoreUnavailable as error:
        logger.warning("Could not release booking hold claim: %s", error)


@router.post("", response_model=BookingAccepted, status_code=202)
def create_booking(request: CreateBookingRequest, connection: Connection = Depends(get_connection),
                   user=Depends(booking_user)):
    if user is not None:
        # The ticket belongs to the signed-in account: its email receives the confirmation.
        request = request.model_copy(update={"email": user["email"]})
    phone = _mobile(request)
    sms_phone = _sms_phone_for(request, phone)
    queue.sweep_local()
    try:
        hold = get_hold_store().get_hold(request.hold_id)
    except StoreUnavailable as error:
        raise HTTPException(status_code=503, detail="Seat hold service is unavailable") from error
    # A hold that belongs to another account looks exactly like a missing one.
    if hold is None or (hold.get("user_id") is not None and (user is None or user["id"] != hold["user_id"])):
        raise HTTPException(status_code=404, detail="Hold not found")
    if int(hold["expires_at"]) <= time.time():
        raise HTTPException(status_code=409, detail="Your hold has expired")

    # Price is always calculated from PostgreSQL's current show and seat records.
    for attempt in range(3):
        # Claim first so concurrent clicks cannot create two bookings from the same hold.
        booking_ref = _new_booking_ref()
        try:
            claim_status, existing_ref = get_hold_store().claim_hold(request.hold_id, booking_ref)
        except StoreUnavailable as error:
            raise HTTPException(status_code=503, detail="Seat hold service is unavailable") from error
        if claim_status == "EXPIRED_OR_MISSING":
            raise HTTPException(status_code=409, detail="Your hold has expired")
        if claim_status == "ALREADY_CLAIMED":
            with connection.cursor() as cursor:
                cursor.execute("""SELECT b.status, b.payment_expires_at, s.start_time FROM bookings AS b
                                  JOIN shows AS s ON s.id = b.show_id WHERE b.booking_ref = %s""", (existing_ref,))
                row = cursor.fetchone()
            if row and row["start_time"] <= datetime.now(timezone.utc):
                raise HTTPException(status_code=409, detail="This show has already started")
            return {"booking_ref": existing_ref, "status": row["status"] if row else "PENDING",
                    "payment_expires_at": _local(row["payment_expires_at"]) if row else None}

        try:
            # One transaction keeps the customer, booking, and all seat rows together.
            with connection.transaction():
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT s.id, s.screen_id, s.regular_price, s.premium_price, s.recliner_price, s.start_time,
                                             s.status, sc.cinema_id FROM shows AS s JOIN screens sc ON sc.id = s.screen_id
                                      WHERE s.id = %s""", (hold["show_id"],))
                    show = cursor.fetchone()
                    if show is None:
                        raise HTTPException(status_code=409, detail="Your hold has expired")
                    if show["status"] != "SCHEDULED":
                        raise HTTPException(status_code=409, detail="This show has been cancelled by the cinema")
                    if show["start_time"] <= datetime.now(timezone.utc):
                        raise HTTPException(status_code=409, detail="This show has already started")
                    cursor.execute("""SELECT id, row_label, seat_number, seat_type FROM seats
                                      WHERE screen_id = %s AND id = ANY(%s) ORDER BY row_label, seat_number""",
                                   (show["screen_id"], hold["seat_ids"]))
                    seats = cursor.fetchall()
                    if len(seats) != len(hold["seat_ids"]):
                        raise HTTPException(status_code=409, detail="Your hold has expired")
                    priced_seats = [(seat, seat_price(show, seat["seat_type"])) for seat in seats]
                    ticket_total = sum((price for _, price in priced_seats), start=0)
                    # Food comes only from this show's theatre and only while in stock; priced from the menu now.
                    food_order, food_total = price_food(cursor, show["cinema_id"], request.food_items)
                    total = ticket_total + food_total
                    if user is not None:
                        cursor.execute("SELECT count(*) AS n FROM bookings WHERE user_id = %s AND status = 'PENDING'",
                                       (user["id"],))
                        if cursor.fetchone()["n"] >= MAX_UNPAID_BOOKINGS:
                            raise HTTPException(status_code=429, detail="You already have unpaid bookings. Pay for them "
                                                "or wait for them to expire before booking again.")
                    cursor.execute("""INSERT INTO customers (full_name, email, phone)
                                      VALUES (%s, %s, %s)
                                      ON CONFLICT (email) DO UPDATE SET email = customers.email
                                      RETURNING id""", (request.full_name, request.email, phone))
                    customer_id = cursor.fetchone()["id"]
                    snapshot = [{"seat_id": seat["id"], "price": str(price)} for seat, price in priced_seats]
                    cursor.execute("""INSERT INTO bookings (booking_ref, customer_id, show_id, status, total_amount,
                                                          sms_phone, sms_consent, customer_name, customer_phone, user_id,
                                                          payment_expires_at, seat_snapshot, food_amount)
                                      VALUES (%s, %s, %s, 'PENDING', %s, %s, %s, %s, %s, %s,
                                              now() + (%s * interval '1 minute'), %s, %s)
                                      RETURNING id, payment_expires_at""",
                                   (booking_ref, customer_id, hold["show_id"], total,
                                    sms_phone, sms_phone is not None, request.full_name, phone,
                                    user["id"] if user else None, settings.payment_window_minutes, json.dumps(snapshot),
                                    food_total))
                    created = cursor.fetchone()
                    booking_id, payment_expires_at = created["id"], created["payment_expires_at"]
                    for seat, price in priced_seats:
                        cursor.execute("""INSERT INTO booking_seats (booking_id, show_id, seat_id, price)
                                          VALUES (%s, %s, %s, %s)""",
                                       (booking_id, hold["show_id"], seat["id"], price))
                    # Same transaction: if anything above fails, no food order is left behind.
                    save_food(cursor, booking_id, food_order)
                    # Run the commit-time total check now, inside this error handling (food_amount = food lines).
                    cursor.execute("SET CONSTRAINTS bookings_food_total, booking_items_food_total IMMEDIATE")
            break
        except CheckViolation as error:
            # The database's own checks: a food item from another theatre, out of stock or repriced since
            # we read it, or (never expected) a seat that is not on the show's screen.
            _release_claim(request.hold_id, booking_ref)
            if getattr(error.diag, "constraint_name", None) == "booking_seats_same_screen":
                raise HTTPException(status_code=409, detail="Your hold has expired") from error
            raise HTTPException(status_code=409, detail="One of the food items can no longer be ordered") from error
        except UniqueViolation as error:
            constraint = getattr(error.diag, "constraint_name", None)
            if constraint == "bookings_booking_ref_key" and attempt < 2:
                # Free the old reference before trying the next random value.
                _release_claim(request.hold_id, booking_ref)
                continue
            _release_claim(request.hold_id, booking_ref)
            if constraint == "bookings_booking_ref_key":
                raise HTTPException(status_code=503, detail="Could not create booking") from error
            if constraint in ("booking_seats_show_id_seat_id_key", "booking_seats_show_id_seat_id_key1"):
                raise HTTPException(status_code=409, detail="One or more seats have already been sold") from error
            raise
        except HTTPException:
            _release_claim(request.hold_id, booking_ref)
            raise
        except Exception:
            _release_claim(request.hold_id, booking_ref)
            raise
    else:
        _release_claim(request.hold_id, booking_ref)
        raise HTTPException(status_code=503, detail="Could not create booking")

    connection.commit()
    # The seats stay reserved for this booking until it is paid or payment_expires_at passes.
    return {"booking_ref": booking_ref, "status": "PENDING", "payment_expires_at": _local(payment_expires_at)}


def _local(value):
    return value.astimezone(ZoneInfo(settings.app_timezone)) if value else None


@router.get("/{booking_ref}", response_model=BookingDetails)
def read_booking(booking_ref: str, request: Request, user=Depends(optional_user),
                 connection: Connection = Depends(get_connection)):
    if not lookup_limiter.allow(client_key(request)):
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a minute and try again.")
    return for_viewer(_booking_details(booking_ref, connection), user)


def for_viewer(booking: dict, user) -> dict:
    """Anyone with the reference sees the ticket; only the owning account sees the contact details."""
    booking["is_owner"] = user is not None and booking.get("user_id") == user["id"]
    if not booking["is_owner"]:
        booking["email"] = None
        booking["phone"] = None
    return booking


def _booking_details(booking_ref, connection):
    with connection.cursor() as cursor:
        cursor.execute(f"""SELECT {CINEMA_FIELDS}, sc.format AS screen_format, b.booking_ref, b.status, COALESCE(b.customer_name, c.full_name) AS full_name, c.email,
                                 COALESCE(b.customer_phone, c.phone) AS phone,
                                 m.title AS movie_title, sc.name AS screen_name, s.start_time,
                                 b.total_amount, b.payment_ref, b.created_at, b.confirmed_at,
                                 b.sms_consent, b.sms_phone, b.cancelled_at, b.refund_ref, b.refund_status,
                                 b.payment_expires_at, b.user_id, b.id AS booking_id, b.food_amount,
                                 (SELECT p.status FROM payments p WHERE p.booking_id = b.id
                                  ORDER BY p.id DESC LIMIT 1) AS payment_status,
                                 m.language AS movie_language, m.duration_minutes
                          FROM bookings AS b JOIN customers AS c ON c.id = b.customer_id
                          JOIN shows AS s ON s.id = b.show_id JOIN movies AS m ON m.id = s.movie_id
                          JOIN screens AS sc ON sc.id = s.screen_id JOIN cinemas ci ON ci.id = sc.cinema_id WHERE b.booking_ref = %s""", (booking_ref,))
        booking = cursor.fetchone()
        if booking is None:
            raise HTTPException(status_code=404, detail="Booking not found")
        cursor.execute("""SELECT seat.row_label, seat.seat_number, seat.seat_type, bs.price
                          FROM booking_seats AS bs JOIN seats AS seat ON seat.id = bs.seat_id
                          WHERE bs.booking_id = (SELECT id FROM bookings WHERE booking_ref = %s)
                          ORDER BY seat.row_label, seat.seat_number""", (booking_ref,))
        booking["seats"] = cursor.fetchall()
        booking["food_items"] = booking_food(cursor, booking.pop("booking_id"))
    booking["ticket_amount"] = booking["total_amount"] - booking["food_amount"]
    booking["sms_phone_masked"] = mask_phone(booking.pop("sms_phone"))
    zone = ZoneInfo(settings.app_timezone)
    booking["start_time"] = booking["start_time"].astimezone(zone)
    booking["created_at"] = booking["created_at"].astimezone(zone)
    if booking["confirmed_at"] is not None:
        booking["confirmed_at"] = booking["confirmed_at"].astimezone(zone)
    booking["email_masked"] = booking["email"][:1] + "***@" + booking["email"].split("@", 1)[-1]
    phone = booking["phone"]
    try:
        phone = normalize_phone(phone) if phone else None
    except ValueError:
        pass
    booking["phone_masked"] = mask_phone(phone)
    deadline = booking["start_time"] - timedelta(minutes=settings.cancel_cutoff_minutes)
    booking["cancel_deadline"] = deadline if booking["status"] == "CONFIRMED" else None
    booking["cancellable"] = booking["status"] == "CONFIRMED" and datetime.now(timezone.utc) < deadline
    if booking["cancelled_at"]:
        booking["cancelled_at"] = booking["cancelled_at"].astimezone(zone)
    expires = booking.pop("payment_expires_at")
    pending = booking["status"] == "PENDING" and expires is not None
    booking["payment_expires_at"] = expires.astimezone(zone) if pending else None
    booking["payment_seconds_remaining"] = (max(0, int((expires - datetime.now(timezone.utc)).total_seconds()))
                                            if pending else None)
    from app.payments import mode_problem, payment_mode
    booking["payment_mode"] = payment_mode(connection)
    booking["payments_enabled"] = mode_problem(booking["payment_mode"]) is None
    return booking


@router.post("/{booking_ref}/cancel", response_model=BookingDetails)
def cancel_booking(booking_ref: str, body: CancelBookingRequest, request: Request,
                   connection: Connection = Depends(get_connection)):
    if not cancel_limiter.allow(client_key(request)):
        raise HTTPException(status_code=429, detail="Too many attempts. Please try again in 15 minutes.")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("""SELECT b.id, b.status, b.show_id, s.start_time FROM bookings b
                          JOIN customers c ON c.id = b.customer_id JOIN shows s ON s.id = b.show_id
                          WHERE b.booking_ref = %s AND lower(c.email) = lower(%s) FOR UPDATE OF b""",
                       (booking_ref, body.email))
        booking = cursor.fetchone()
        if booking is None:
            raise HTTPException(status_code=404, detail="Booking not found")
        if booking["status"] != "CONFIRMED":
            raise HTTPException(status_code=409, detail="Only confirmed bookings can be cancelled")
        if datetime.now(timezone.utc) >= booking["start_time"] - timedelta(minutes=settings.cancel_cutoff_minutes):
            minutes = settings.cancel_cutoff_minutes
            period = f"{minutes // 60} hour{'s' if minutes != 60 else ''}" if minutes % 60 == 0 else f"{minutes} minutes"
            raise HTTPException(status_code=409, detail=f"Bookings can only be cancelled up to {period} before the show")
        cancel_booking_row(cursor, booking["id"], "CUSTOMER")
    connection.commit()
    email_cancellation(connection, booking_ref, booking["show_id"])
    return for_viewer(_booking_details(booking_ref, connection), None)
