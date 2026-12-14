"""Food & beverages ordered with tickets.

Rules (also enforced in PostgreSQL by the booking_items trigger, see db/migrations/016_theatres_food.sql):
  * only items on the menu of the booked show's own theatre can be ordered;
  * only items that are in stock (is_available) can be ordered;
  * the name and price are copied into booking_items, so later menu edits never change an old booking;
  * the caller inserts the booking and its food in ONE transaction, so a failed booking leaves no food behind.
"""
from decimal import Decimal

from fastapi import HTTPException

MENU_COLUMNS = "id, cinema_id, name, category, price, is_available, description"
CATEGORY_ORDER = "array_position(ARRAY['COMBO','POPCORN','SNACK','BEVERAGE','DESSERT'], category)"


def menu_for_cinema(cursor, cinema_id: int, available_only: bool = False) -> list[dict]:
    cursor.execute(f"""SELECT {MENU_COLUMNS} FROM menu_items WHERE cinema_id = %s AND deleted_at IS NULL
                       {'AND is_available' if available_only else ''}
                       ORDER BY {CATEGORY_ORDER}, name""", (cinema_id,))
    return cursor.fetchall()


def price_food(cursor, cinema_id: int, lines) -> tuple[list[dict], Decimal]:
    """Check an order against the theatre's menu (locking the items) and price it.

    Returns ([{menu_item_id, name, quantity, unit_price, line_total}], food_total).
    Raises 409 for an item that is out of stock or not on this theatre's menu.
    """
    quantities: dict[int, int] = {}
    for line in lines:
        quantities[line.menu_item_id] = quantities.get(line.menu_item_id, 0) + line.quantity
    if not quantities:
        return [], Decimal("0.00")
    if any(quantity > 20 for quantity in quantities.values()):
        raise HTTPException(status_code=422, detail="You can order at most 20 of one item")
    # FOR SHARE: an admin marking an item out of stock waits until this booking commits, or vice versa.
    cursor.execute(f"SELECT {MENU_COLUMNS} FROM menu_items WHERE id = ANY(%s) FOR SHARE", (list(quantities),))
    items = {row["id"]: row for row in cursor.fetchall()}
    order = []
    for item_id, quantity in quantities.items():
        item = items.get(item_id)
        if item is None or item["cinema_id"] != cinema_id:
            raise HTTPException(status_code=409, detail="One of the food items is not on this theatre's menu")
        if not item["is_available"]:
            raise HTTPException(status_code=409, detail=f"Sorry, {item['name']} is out of stock")
        price = Decimal(item["price"]).quantize(Decimal("0.01"))
        order.append({"menu_item_id": item_id, "name": item["name"], "quantity": quantity,
                      "unit_price": price, "line_total": price * quantity})
    order.sort(key=lambda line: line["name"])
    return order, sum((line["line_total"] for line in order), start=Decimal("0.00"))


def save_food(cursor, booking_id: int, order: list[dict]) -> None:
    for line in order:
        cursor.execute("""INSERT INTO booking_items (booking_id, menu_item_id, item_name, quantity, unit_price)
                          VALUES (%s, %s, %s, %s, %s)""",
                       (booking_id, line["menu_item_id"], line["name"], line["quantity"], line["unit_price"]))


def booking_food(cursor, booking_id: int) -> list[dict]:
    cursor.execute("""SELECT menu_item_id, item_name AS name, quantity, unit_price, quantity * unit_price AS line_total
                      FROM booking_items WHERE booking_id = %s ORDER BY item_name""", (booking_id,))
    return cursor.fetchall()


def food_labels(items: list[dict]) -> list[str]:
    """["2 x Salted Popcorn (Large)", ...] for emails and SMS."""
    return [f"{item['quantity']} x {item['name']}" for item in items]
