"""Admin console: add and edit theatres, add screens with their seat layout, schedule shows, manage menus.

A theatre is a row in the cinemas table (see db/migrations/016_theatres_food.sql).
Every change writes an audit row in the same transaction as the change.
"""
import json
import re
import secrets
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from psycopg import Connection
from psycopg.errors import CheckViolation, ExclusionViolation, UniqueViolation
from pydantic import BaseModel, Field, model_validator

from app import audit
from app.admin_auth import require_permission
from app.admin_scope import cinema_of_menu_item, cinema_of_screen, ensure_cinema, require_all_cinemas
from app.config import settings
from app.db import get_connection
from app.food import MENU_COLUMNS, menu_for_cinema
from app.models import MenuCategory, MenuItem
from app.routers.admin_console import _CINEMA_SELECT, _SHOW_SELECT, AdminCinema, AdminShow, _show_rows

router = APIRouter(prefix="/admin", tags=["admin console"])

SCHEDULER_LOCK = 641902109          # the weekly programme generator holds this lock while it plans
# Map pins for a new theatre when the manager does not enter coordinates.
CITY_CENTRES = {"pune": (18.5204, 73.8567), "mumbai": (19.0760, 72.8777), "bengaluru": (12.9716, 77.5946),
                "bangalore": (12.9716, 77.5946), "delhi": (28.6139, 77.2090), "new delhi": (28.6139, 77.2090),
                "hyderabad": (17.3850, 78.4867), "chennai": (13.0827, 80.2707), "kolkata": (22.5726, 88.3639),
                "pimpri chinchwad": (18.6298, 73.7997), "ahmedabad": (23.0225, 72.5714), "nagpur": (21.1458, 79.0882)}
ScreenFormat = Literal["2D", "3D", "IMAX", "4DX", "ICE", "Dolby Atmos"]


def _cinema(connection, cinema_id, admin=None):
    if admin is not None:
        ensure_cinema(connection, admin, cinema_id)       # another theatre answers 404, like a missing one
    row = connection.execute(f"{_CINEMA_SELECT} WHERE ci.id = %s", (cinema_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Theatre not found")
    return row


def _clean(text):
    return " ".join(text.split()) if isinstance(text, str) else text


# ---------------------------------------------------------------- theatres
class TheatreCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    city: str = Field(min_length=2, max_length=60)
    area: str | None = Field(default=None, max_length=80)
    address: str | None = Field(default=None, max_length=300)
    chain: str = Field(default="Independent", min_length=2, max_length=60)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)


@router.post("/cinemas", response_model=AdminCinema, status_code=201)
def create_theatre(body: TheatreCreate, admin=Depends(require_permission("cinemas.manage")),
                   connection: Connection = Depends(get_connection)):
    """A new theatre starts switched off: add its screens (and menu), then switch it on."""
    require_all_cinemas(connection, admin)               # a theatre-scoped manager cannot open new theatres
    city = _clean(body.city).title()
    latitude, longitude = body.latitude, body.longitude
    if latitude is None or longitude is None:
        if city.lower() not in CITY_CENTRES:
            raise HTTPException(status_code=422, detail=f"Enter the latitude and longitude for a theatre in {city}")
        latitude, longitude = CITY_CENTRES[city.lower()]
    with connection.transaction():
        row = connection.execute(
            """INSERT INTO cinemas (name, chain, area, address, city, latitude, longitude, is_active,
                                    source_key, location_precision)
               VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE, %s, %s) RETURNING id""",
            (_clean(body.name), _clean(body.chain), _clean(body.area) or city, _clean(body.address) or None, city,
             latitude, longitude, f"admin:{secrets.token_hex(6)}",
             "building" if body.latitude is not None else "area")).fetchone()
        audit.record(connection, admin, "cinema.create", "cinema", row["id"], name=body.name, city=city)
    connection.commit()
    return _cinema(connection, row["id"])


# ---------------------------------------------------------------- screens
class AdminScreen(BaseModel):
    id: int
    cinema_id: int
    name: str
    format: str
    total_rows: int
    seats_per_row: int
    seats_total: int
    regular_seats: int
    premium_seats: int
    recliner_seats: int
    section_names: dict[str, str]
    upcoming_shows: int
    is_active: bool = True
    blocked_seats: int = 0


class ScreenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    format: ScreenFormat = "2D"
    rows: int = Field(ge=1, le=26)                     # rows are lettered A-Z
    seats_per_row: int = Field(ge=1, le=40)
    premium_rows: int = Field(default=0, ge=0, le=26)  # rear rows, behind the classic rows
    recliner_rows: int = Field(default=0, ge=0, le=26) # the very back rows
    regular_label: str = Field(default="Classic", min_length=1, max_length=30)
    premium_label: str = Field(default="Premium", min_length=1, max_length=30)
    recliner_label: str = Field(default="Recliner", min_length=1, max_length=30)

    @model_validator(mode="after")
    def rows_fit(self):
        if self.premium_rows + self.recliner_rows > self.rows:
            raise ValueError("Premium and recliner rows cannot be more than the total rows")
        return self


_SCREEN_SELECT = """SELECT sc.id, sc.cinema_id, sc.name, sc.format, sc.total_rows, sc.seats_per_row, sc.section_names, sc.is_active,
    count(st.id) FILTER (WHERE st.is_blocked) AS blocked_seats,
    count(st.id) AS seats_total,
    count(st.id) FILTER (WHERE st.seat_type = 'REGULAR') AS regular_seats,
    count(st.id) FILTER (WHERE st.seat_type = 'PREMIUM') AS premium_seats,
    count(st.id) FILTER (WHERE st.seat_type = 'RECLINER') AS recliner_seats,
    (SELECT count(*) FROM shows s WHERE s.screen_id = sc.id AND s.status = 'SCHEDULED' AND s.start_time > now()) AS upcoming_shows
    FROM screens sc LEFT JOIN seats st ON st.screen_id = sc.id"""


@router.get("/cinemas/{cinema_id}/screens", response_model=list[AdminScreen])
def list_screens(cinema_id: int, admin=Depends(require_permission("dashboard.view")),
                 connection: Connection = Depends(get_connection)):
    _cinema(connection, cinema_id, admin)
    return connection.execute(f"{_SCREEN_SELECT} WHERE sc.cinema_id = %s GROUP BY sc.id ORDER BY sc.name",
                              (cinema_id,)).fetchall()


@router.post("/cinemas/{cinema_id}/screens", response_model=AdminScreen, status_code=201)
def create_screen(cinema_id: int, body: ScreenCreate, admin=Depends(require_permission("cinemas.manage")),
                  connection: Connection = Depends(get_connection)):
    """Add a screen and build its seat grid: rows x seats per row, rear rows Premium / Recliner."""
    _cinema(connection, cinema_id, admin)
    sections = {"R": body.regular_label.strip(), "P": body.premium_label.strip(), "L": body.recliner_label.strip()}
    try:
        with connection.transaction():
            screen = connection.execute(
                """INSERT INTO screens (cinema_id, name, total_rows, seats_per_row, format, section_names)
                   VALUES (%s, %s, %s, %s, %s, %s::jsonb) RETURNING id""",
                (cinema_id, _clean(body.name), body.rows, body.seats_per_row, body.format, json.dumps(sections))).fetchone()
            connection.execute(
                """INSERT INTO seats (screen_id, row_label, seat_number, seat_type)
                   SELECT %(screen)s, chr(64 + r), n,
                          CASE WHEN r > %(rows)s - %(recliner)s THEN 'RECLINER'
                               WHEN r > %(rows)s - %(recliner)s - %(premium)s THEN 'PREMIUM' ELSE 'REGULAR' END
                   FROM generate_series(1, %(rows)s) AS r CROSS JOIN generate_series(1, %(cols)s) AS n""",
                {"screen": screen["id"], "rows": body.rows, "cols": body.seats_per_row,
                 "premium": body.premium_rows, "recliner": body.recliner_rows})
            audit.record(connection, admin, "screen.create", "screen", screen["id"], cinema_id=cinema_id,
                         name=body.name, rows=body.rows, seats_per_row=body.seats_per_row,
                         premium_rows=body.premium_rows, recliner_rows=body.recliner_rows)
        connection.commit()
    except UniqueViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail=f"This theatre already has a screen called {body.name}") from error
    return connection.execute(f"{_SCREEN_SELECT} WHERE sc.id = %s GROUP BY sc.id", (screen["id"],)).fetchone()


# ---------------------------------------------------------------- shows
class SchedulableFilm(BaseModel):
    id: int
    title: str
    language: str
    duration_minutes: int
    release_date: date | None = None


class ShowCreate(BaseModel):
    screen_id: int
    movie_id: int
    start_time: datetime          # without a time zone it is read as the cinema's local time
    regular_price: Decimal = Field(ge=0, le=10000)
    premium_price: Decimal = Field(ge=0, le=10000)
    recliner_price: Decimal | None = Field(default=None, ge=0, le=10000)


@router.get("/schedule/films", response_model=list[SchedulableFilm])
def schedulable_films(admin=Depends(require_permission("shows.manage")), connection: Connection = Depends(get_connection)):
    rows = connection.execute("""SELECT id, title, language, duration_minutes, release_date
                                 FROM movies WHERE is_active ORDER BY title""").fetchall()
    return rows


@router.post("/shows", response_model=AdminShow, status_code=201)
def create_show(body: ShowCreate, admin=Depends(require_permission("shows.manage")),
                connection: Connection = Depends(get_connection)):
    """Schedule one show on one screen. Overlapping shows (running time + cleaning gap) are refused."""
    zone = ZoneInfo(settings.app_timezone)
    start = body.start_time if body.start_time.tzinfo else body.start_time.replace(tzinfo=zone)
    ensure_cinema(connection, admin, cinema_of_screen(connection, body.screen_id), "Screen not found")
    if start <= datetime.now(timezone.utc):
        raise HTTPException(status_code=422, detail="Choose a start time in the future")
    try:
        with connection.transaction():
            # Wait for a running programme generator, so it never plans around a show it cannot see.
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEDULER_LOCK,))
            screen = connection.execute("SELECT id, cinema_id FROM screens WHERE id = %s", (body.screen_id,)).fetchone()
            if screen is None:
                raise HTTPException(status_code=404, detail="Screen not found")
            movie = connection.execute("SELECT title, is_active, release_date FROM movies WHERE id = %s",
                                       (body.movie_id,)).fetchone()
            if movie is None or not movie["is_active"]:
                raise HTTPException(status_code=404, detail="Film not found or switched off")
            if movie["release_date"] and start.astimezone(zone).date() < movie["release_date"]:
                raise HTTPException(status_code=422, detail=f"{movie['title']} is released on {movie['release_date']:%d %b %Y}")
            show = connection.execute(
                """INSERT INTO shows (movie_id, screen_id, start_time, regular_price, premium_price, recliner_price, source)
                   VALUES (%s, %s, %s, %s, %s, %s, 'ADMIN') RETURNING id""",
                (body.movie_id, body.screen_id, start, body.regular_price, body.premium_price, body.recliner_price)).fetchone()
            audit.record(connection, admin, "show.create", "show", show["id"], screen_id=body.screen_id,
                         movie=movie["title"], start_time=start.isoformat())
        connection.commit()
    except ExclusionViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail=error.diag.message_primary or "This screen is busy at that time") from error
    except UniqueViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail="Another show already starts at that time on this screen") from error
    except CheckViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail="This screen is closed: reopen it before scheduling shows") from error
    return _show_rows(connection.execute(f"{_SHOW_SELECT} WHERE s.id = %s", (show["id"],)).fetchall())[0]


# ---------------------------------------------------------------- menus
class MenuItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: MenuCategory
    price: Decimal = Field(gt=0, le=10000)
    description: str | None = Field(default=None, max_length=200)
    is_available: bool = True


class MenuItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    category: MenuCategory | None = None
    price: Decimal | None = Field(default=None, gt=0, le=10000)
    description: str | None = Field(default=None, max_length=200)
    is_available: bool | None = None


@router.get("/cinemas/{cinema_id}/menu", response_model=list[MenuItem])
def admin_menu(cinema_id: int, admin=Depends(require_permission("dashboard.view")),
               connection: Connection = Depends(get_connection)):
    _cinema(connection, cinema_id, admin)
    with connection.cursor() as cursor:
        return menu_for_cinema(cursor, cinema_id)


@router.post("/cinemas/{cinema_id}/menu", response_model=MenuItem, status_code=201)
def add_menu_item(cinema_id: int, body: MenuItemCreate, admin=Depends(require_permission("cinemas.manage")),
                  connection: Connection = Depends(get_connection)):
    _cinema(connection, cinema_id, admin)
    try:
        with connection.transaction():
            item = connection.execute(
                f"""INSERT INTO menu_items (cinema_id, name, category, price, description, is_available)
                    VALUES (%s, %s, %s, %s, %s, %s) RETURNING {MENU_COLUMNS}""",
                (cinema_id, _clean(body.name), body.category, body.price, _clean(body.description) or None,
                 body.is_available)).fetchone()
            audit.record(connection, admin, "menu.create", "menu_item", item["id"], cinema_id=cinema_id,
                         name=item["name"], price=item["price"])
        connection.commit()
    except UniqueViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail=f"The menu already has {body.name}") from error
    return item


@router.patch("/menu-items/{item_id}", response_model=MenuItem)
def update_menu_item(item_id: int, body: MenuItemUpdate, admin=Depends(require_permission("cinemas.manage")),
                     connection: Connection = Depends(get_connection)):
    """Edit an item or mark it out of stock. Old bookings keep the name and price they were booked at."""
    ensure_cinema(connection, admin, cinema_of_menu_item(connection, item_id), "Menu item not found")
    if connection.execute("SELECT 1 FROM menu_items WHERE id = %s AND deleted_at IS NOT NULL", (item_id,)).fetchone():
        raise HTTPException(status_code=409, detail="This item was removed from the menu; restore it first")
    changes = {key: _clean(value) for key, value in body.model_dump(exclude_unset=True).items()}
    if any(value is None for key, value in changes.items() if key != "description"):
        raise HTTPException(status_code=422, detail="Only the description can be cleared")
    try:
        with connection.transaction():
            if changes:
                assignments = ", ".join(f"{column} = %({column})s" for column in changes)
                item = connection.execute(f"UPDATE menu_items SET {assignments} WHERE id = %(id)s RETURNING {MENU_COLUMNS}",
                                          {**changes, "id": item_id}).fetchone()
            else:
                item = connection.execute(f"SELECT {MENU_COLUMNS} FROM menu_items WHERE id = %s", (item_id,)).fetchone()
            if item is None:
                raise HTTPException(status_code=404, detail="Menu item not found")
            if changes:
                action = ("menu.in_stock" if changes["is_available"] else "menu.out_of_stock") \
                    if set(changes) == {"is_available"} else "menu.update"
                audit.record(connection, admin, action, "menu_item", item_id, **changes)
        connection.commit()
    except UniqueViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail=f"The menu already has {changes.get('name')}") from error
    return item


# ---------------------------------------------------------------- screen and seat changes (migration 021)
class ScreenUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    format: ScreenFormat | None = None
    regular_label: str | None = Field(default=None, min_length=1, max_length=30)
    premium_label: str | None = Field(default=None, min_length=1, max_length=30)
    recliner_label: str | None = Field(default=None, min_length=1, max_length=30)
    is_active: bool | None = None


def _screen(connection, admin, screen_id):
    from app.admin_scope import cinema_of_screen
    ensure_cinema(connection, admin, cinema_of_screen(connection, screen_id), "Screen not found")
    return connection.execute(f"{_SCREEN_SELECT} WHERE sc.id = %s GROUP BY sc.id", (screen_id,)).fetchone()


@router.patch("/screens/{screen_id}", response_model=AdminScreen)
def update_screen(screen_id: int, body: ScreenUpdate, admin=Depends(require_permission("cinemas.manage")),
                  connection: Connection = Depends(get_connection)):
    """Rename a screen, change its format or section names, or close / reopen it.

    Closing is refused while customers hold tickets for its future shows (cancel those shows first);
    its unbooked future shows are cancelled. Past shows and bookings are never touched.
    """
    _screen(connection, admin, screen_id)
    try:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEDULER_LOCK,))
            current = connection.execute("SELECT * FROM screens WHERE id = %s FOR UPDATE", (screen_id,)).fetchone()
            changes = {}
            if body.name is not None and _clean(body.name) != current["name"]:
                changes["name"] = _clean(body.name)
            if body.format is not None and body.format != current["format"]:
                changes["format"] = body.format
            labels = dict(current["section_names"])
            for code, value in (("R", body.regular_label), ("P", body.premium_label), ("L", body.recliner_label)):
                if value is not None:
                    labels[code] = value.strip()
            if labels != current["section_names"]:
                changes["section_names"] = json.dumps(labels)
            if changes:
                sets = ", ".join(f"{k} = %({k})s" + ("::jsonb" if k == "section_names" else "") for k in changes)
                connection.execute(f"UPDATE screens SET {sets} WHERE id = %(id)s", {**changes, "id": screen_id})
            cancelled = 0
            if body.is_active is not None and body.is_active != current["is_active"]:
                if not body.is_active:
                    booked = connection.execute(
                        """SELECT count(DISTINCT s.id) AS n FROM shows s JOIN bookings b ON b.show_id = s.id
                           WHERE s.screen_id = %s AND s.status = 'SCHEDULED' AND s.start_time > now()
                             AND b.status IN ('PENDING', 'CONFIRMED')""", (screen_id,)).fetchone()["n"]
                    if booked:
                        raise HTTPException(status_code=409, detail=f"{booked} upcoming show(s) on this screen have bookings. "
                                            "Cancel those shows first (customers are refunded), then close the screen.")
                    cancelled = connection.execute(
                        """UPDATE shows SET status = 'CANCELLED', cancelled_reason = 'Screen closed'
                           WHERE screen_id = %s AND status = 'SCHEDULED' AND start_time > now()""", (screen_id,)).rowcount
                    connection.execute("DELETE FROM seat_holds WHERE show_id IN (SELECT id FROM shows WHERE screen_id = %s "
                                       "AND cancelled_reason = 'Screen closed')", (screen_id,))
                connection.execute("UPDATE screens SET is_active = %s WHERE id = %s", (body.is_active, screen_id))
                changes["is_active"] = body.is_active
            if changes:
                audit.record(connection, admin, "screen.update", "screen", screen_id,
                             **{k: v for k, v in changes.items() if k != "section_names"},
                             section_names=labels if "section_names" in changes else None, cancelled_unbooked_shows=cancelled)
        connection.commit()
    except UniqueViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail=f"This theatre already has a screen called {body.name}") from error
    return _screen(connection, admin, screen_id)


class SeatChange(BaseModel):
    seat_ids: list[int] = Field(default_factory=list, max_length=500)
    # Or by label: "A1" is one seat, "C" is the whole row C.
    labels: list[str] = Field(default_factory=list, max_length=200)
    seat_type: Literal["REGULAR", "PREMIUM", "RECLINER"] | None = None
    is_blocked: bool | None = None


@router.patch("/screens/{screen_id}/seats", response_model=AdminScreen)
def update_seats(screen_id: int, body: SeatChange, admin=Depends(require_permission("cinemas.manage")),
                 connection: Connection = Depends(get_connection)):
    """Change seats in place: their category (prices of future sales follow it) or put them out of service.

    Seat ids never change, so every past booking keeps pointing at the same seat with the price it paid.
    A seat sold or held for an upcoming show cannot be put out of service.
    """
    _screen(connection, admin, screen_id)
    if body.seat_type is None and body.is_blocked is None:
        raise HTTPException(status_code=422, detail="Nothing to change")
    ids = set(body.seat_ids)
    for label in (value.strip().upper() for value in body.labels):
        match = re.fullmatch(r"([A-Z]+)(\d*)", label)
        if not match:
            raise HTTPException(status_code=422, detail=f"{label!r} is not a seat (A1) or a row (A)")
        rows = connection.execute("SELECT id FROM seats WHERE screen_id = %s AND row_label = %s"
                                  + (" AND seat_number = %s" if match[2] else ""),
                                  (screen_id, match[1], *([int(match[2])] if match[2] else []))).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail=f"There is no seat or row {label} on this screen")
        ids.update(row["id"] for row in rows)
    if not ids:
        raise HTTPException(status_code=422, detail="Choose the seats to change")
    ids = sorted(ids)
    with connection.transaction():
        found = connection.execute("SELECT id FROM seats WHERE screen_id = %s AND id = ANY(%s) FOR UPDATE",
                                   (screen_id, ids)).fetchall()
        if len(found) != len(ids):
            raise HTTPException(status_code=404, detail="Some seats are not on this screen")
        if body.is_blocked:
            taken = connection.execute(
                """SELECT count(*) AS n FROM seats st WHERE st.id = ANY(%s) AND (
                       EXISTS (SELECT 1 FROM booking_seats bs JOIN bookings b ON b.id = bs.booking_id JOIN shows s ON s.id = bs.show_id
                               WHERE bs.seat_id = st.id AND b.status IN ('PENDING', 'CONFIRMED') AND s.start_time > now())
                    OR EXISTS (SELECT 1 FROM seat_hold_seats h WHERE h.seat_id = st.id AND h.expires_at > now()))""",
                (ids,)).fetchone()["n"]
            if taken:
                raise HTTPException(status_code=409, detail=f"{taken} of these seats are sold or held for an upcoming show")
        if body.seat_type is not None:
            connection.execute("UPDATE seats SET seat_type = %s WHERE id = ANY(%s)", (body.seat_type, ids))
        if body.is_blocked is not None:
            connection.execute("UPDATE seats SET is_blocked = %s WHERE id = ANY(%s)", (body.is_blocked, ids))
        audit.record(connection, admin, "seats.update", "screen", screen_id, seats=len(ids), seat_type=body.seat_type,
                     is_blocked=body.is_blocked)
    connection.commit()
    return _screen(connection, admin, screen_id)


class RowsAdd(BaseModel):
    rows: int = Field(ge=1, le=10)
    seat_type: Literal["REGULAR", "PREMIUM", "RECLINER"] = "REGULAR"


@router.post("/screens/{screen_id}/rows", response_model=AdminScreen, status_code=201)
def add_rows(screen_id: int, body: RowsAdd, admin=Depends(require_permission("cinemas.manage")),
             connection: Connection = Depends(get_connection)):
    """Add rows at the back of a rectangular screen. Existing seats (and their ids) are not changed."""
    screen = _screen(connection, admin, screen_id)
    if screen["total_rows"] + body.rows > 26:
        raise HTTPException(status_code=422, detail="A screen has at most 26 rows (A to Z)")
    if connection.execute("SELECT layout_name FROM screens WHERE id = %s", (screen_id,)).fetchone()["layout_name"]:
        raise HTTPException(status_code=409, detail="This screen uses a designed seat layout; change it in its layout file")
    with connection.transaction():
        first = screen["total_rows"] + 1
        connection.execute(
            """INSERT INTO seats (screen_id, row_label, seat_number, seat_type)
               SELECT %s, chr(64 + r), n, %s FROM generate_series(%s::int, %s::int) AS r CROSS JOIN generate_series(1, %s::int) AS n""",
            (screen_id, body.seat_type, first, first + body.rows - 1, screen["seats_per_row"]))
        connection.execute("UPDATE screens SET total_rows = total_rows + %s WHERE id = %s", (body.rows, screen_id))
        audit.record(connection, admin, "seats.add_rows", "screen", screen_id, rows=body.rows, seat_type=body.seat_type)
    connection.commit()
    return _screen(connection, admin, screen_id)


@router.delete("/menu-items/{item_id}", status_code=204)
def remove_menu_item(item_id: int, admin=Depends(require_permission("cinemas.manage")),
                     connection: Connection = Depends(get_connection)):
    """Take an item off the menu. It stays in the database so old bookings keep their history."""
    ensure_cinema(connection, admin, cinema_of_menu_item(connection, item_id), "Menu item not found")
    with connection.transaction():
        row = connection.execute("""UPDATE menu_items SET deleted_at = now(), is_available = FALSE
                                    WHERE id = %s AND deleted_at IS NULL RETURNING name""", (item_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=409, detail="This item was already removed")
        audit.record(connection, admin, "menu.remove", "menu_item", item_id, name=row["name"])
    connection.commit()
    from fastapi import Response
    return Response(status_code=204)


@router.post("/menu-items/{item_id}/restore", response_model=MenuItem)
def restore_menu_item(item_id: int, admin=Depends(require_permission("cinemas.manage")),
                      connection: Connection = Depends(get_connection)):
    """Put a removed item back on the menu (out of stock until switched on)."""
    ensure_cinema(connection, admin, cinema_of_menu_item(connection, item_id), "Menu item not found")
    try:
        with connection.transaction():
            item = connection.execute(f"""UPDATE menu_items SET deleted_at = NULL WHERE id = %s AND deleted_at IS NOT NULL
                                          RETURNING {MENU_COLUMNS}""", (item_id,)).fetchone()
            if item is None:
                raise HTTPException(status_code=409, detail="This item is on the menu")
            audit.record(connection, admin, "menu.restore", "menu_item", item_id)
        connection.commit()
    except UniqueViolation as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail="The menu already has an item with this name") from error
    return item
