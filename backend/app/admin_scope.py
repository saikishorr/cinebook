"""Which theatres a staff member may see and change.

SUPER_ADMIN, and any account with all_cinemas = TRUE, covers every theatre. Other accounts cover only the
theatres listed for them in admin_user_cinemas (migration 019). A theatre outside the scope answers 404, the
same as a missing one, so a scoped account cannot probe which theatres exist.
"""
from fastapi import HTTPException


def cinema_scope(connection, admin) -> list[int] | None:
    """None = every theatre; otherwise the ids this account may work with (possibly empty)."""
    if (admin.get("role") or "SUPER_ADMIN") == "SUPER_ADMIN" or admin.get("all_cinemas", True):
        return None
    rows = connection.execute("SELECT cinema_id FROM admin_user_cinemas WHERE admin_user_id = %s ORDER BY cinema_id",
                              (admin["id"],)).fetchall()
    return [row["cinema_id"] for row in rows]


def scope_sql(connection, admin, column: str) -> tuple[str, list]:
    """A WHERE fragment limiting `column` (a cinema id) to the account's theatres, and its parameters."""
    scope = cinema_scope(connection, admin)
    if scope is None:
        return "TRUE", []
    return f"{column} = ANY(%s)", [scope]


def ensure_cinema(connection, admin, cinema_id: int | None, missing: str = "Theatre not found") -> None:
    scope = cinema_scope(connection, admin)
    if cinema_id is None or (scope is not None and cinema_id not in scope):
        raise HTTPException(status_code=404, detail=missing)


def require_all_cinemas(connection, admin) -> None:
    if cinema_scope(connection, admin) is not None:
        raise HTTPException(status_code=403, detail="Your account is limited to particular theatres")


def _lookup(connection, sql, key):
    row = connection.execute(sql, (key,)).fetchone()
    return row["cinema_id"] if row else None


def cinema_of_screen(connection, screen_id):
    return _lookup(connection, "SELECT cinema_id FROM screens WHERE id = %s", screen_id)


def cinema_of_show(connection, show_id):
    return _lookup(connection, "SELECT sc.cinema_id FROM shows s JOIN screens sc ON sc.id = s.screen_id WHERE s.id = %s",
                   show_id)


def cinema_of_menu_item(connection, item_id):
    return _lookup(connection, "SELECT cinema_id FROM menu_items WHERE id = %s", item_id)


def cinema_of_booking(connection, booking_ref):
    return _lookup(connection, """SELECT sc.cinema_id FROM bookings b JOIN shows s ON s.id = b.show_id
                                  JOIN screens sc ON sc.id = s.screen_id WHERE b.booking_ref = %s""", booking_ref)


def scope_literal(connection, admin, column: str) -> str:
    """Like scope_sql, but inline (the ids are integers read from the database), for queries with many parts."""
    scope = cinema_scope(connection, admin)
    if scope is None:
        return "TRUE"
    return f"{column} = ANY(ARRAY[{','.join(str(int(i)) for i in scope)}]::bigint[])" if scope else "FALSE"


def booking_scope_literal(connection, admin, alias: str = "b") -> str:
    """Limits a bookings alias to bookings at the account's theatres."""
    inner = scope_literal(connection, admin, "sc_.cinema_id")
    if inner == "TRUE":
        return "TRUE"
    return (f"{alias}.show_id IN (SELECT s_.id FROM shows s_ JOIN screens sc_ ON sc_.id = s_.screen_id "
            f"WHERE {inner})")
