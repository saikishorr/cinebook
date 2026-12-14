"""Customer-facing food & beverage menus: the menu of the theatre where a show is playing."""
from fastapi import APIRouter, Depends, HTTPException
from psycopg import Connection

from app.db import get_connection
from app.food import menu_for_cinema
from app.models import MenuItem

router = APIRouter(tags=["food & beverages"])


@router.get("/shows/{show_id}/menu", response_model=list[MenuItem])
def show_menu(show_id: int, connection: Connection = Depends(get_connection)):
    """The theatre's whole menu; out-of-stock items come back with is_available false so they can be greyed out."""
    with connection.cursor() as cursor:
        cursor.execute("""SELECT sc.cinema_id FROM shows s JOIN screens sc ON sc.id = s.screen_id
                          JOIN cinemas ci ON ci.id = sc.cinema_id WHERE s.id = %s AND ci.is_active""", (show_id,))
        row = cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"Show {show_id} not found")
        return menu_for_cinema(cursor, row["cinema_id"])


@router.get("/cinemas/{cinema_id}/menu", response_model=list[MenuItem])
def cinema_menu(cinema_id: int, connection: Connection = Depends(get_connection)):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM cinemas WHERE id = %s AND is_active", (cinema_id,))
        if cursor.fetchone() is None:
            raise HTTPException(status_code=404, detail=f"Cinema {cinema_id} not found")
        return menu_for_cinema(cursor, cinema_id)
