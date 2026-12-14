"""Theatre-scoped staff (migration 019): a manager limited to one theatre cannot read or change another.

Uses the two throw-away theatres of `venue` (Pune and Mumbai). Another theatre answers 404, like a
missing one, so a scoped account cannot tell which theatres exist.
"""
import secrets

import psycopg
from psycopg.rows import dict_row

from app.admin_auth import hash_password
from tests.test_theatres_food import _ok, venue as venue  # noqa: F401  (fixture)

PASSWORD = "Scope-Pass-2026"


def _login(client, database_url, role, env, cinema_ids=None):
    name = f"t-scope-{role.lower()}-{secrets.token_hex(3)}"
    with psycopg.connect(database_url, autocommit=True, row_factory=dict_row) as conn:
        staff = conn.execute("""INSERT INTO admin_users (username, full_name, role, password_hash, all_cinemas)
                                VALUES (%s, 'Scope Tester', %s, %s, %s) RETURNING id""",
                             (name, role, hash_password(PASSWORD), cinema_ids is None)).fetchone()["id"]
        for cinema_id in cinema_ids or ():
            conn.execute("INSERT INTO admin_user_cinemas VALUES (%s, %s)", (staff, cinema_id))
    env.setdefault("scope_users", []).append(name)
    token = _ok(client.post("/admin/login", json={"username": name, "password": PASSWORD}))["token"]
    return {"Authorization": f"Bearer {token}"}, staff


def _cleanup(database_url, env):
    with psycopg.connect(database_url, autocommit=True) as conn:
        for name in env.get("scope_users", []):
            conn.execute("DELETE FROM admin_audit_log WHERE admin_username = %s", (name,))
            conn.execute("DELETE FROM admin_users WHERE username = %s", (name,))


def test_scoped_manager_cannot_touch_another_theatre(client, venue, database_url):
    pune, mumbai = venue["pune"]["id"], venue["mumbai"]["id"]
    try:
        headers, _ = _login(client, database_url, "MANAGER", venue, [pune])
        assert _ok(client.get("/admin/me", headers=headers))["cinema_ids"] == [pune]
        listed = {c["id"] for c in _ok(client.get("/admin/cinemas", headers=headers))}
        assert pune in listed and mumbai not in listed
        mumbai_item = venue["menu"][(mumbai, "Popcorn")]
        mumbai_screen = venue["screens"]["mumbai"]["id"]
        mumbai_show = venue["shows"]["mumbai"]["id"]
        refused = [
            client.get(f"/admin/cinemas/{mumbai}/screens", headers=headers),
            client.post(f"/admin/cinemas/{mumbai}/screens", headers=headers, json={"name": "X", "rows": 2, "seats_per_row": 2}),
            client.get(f"/admin/cinemas/{mumbai}/menu", headers=headers),
            client.post(f"/admin/cinemas/{mumbai}/menu", headers=headers, json={"name": "X", "category": "SNACK", "price": "10"}),
            client.patch(f"/admin/menu-items/{mumbai_item}", headers=headers, json={"price": "1"}),
            client.patch(f"/admin/cinemas/{mumbai}", headers=headers, json={"name": "Hijacked"}),
            client.get(f"/admin/shows?cinema_id={mumbai}&date={venue['start'].date().isoformat()}", headers=headers),
            client.post("/admin/shows", headers=headers, json={
                "screen_id": mumbai_screen, "movie_id": venue["movie"]["id"],
                "start_time": venue["start"].replace(hour=22).isoformat(), "regular_price": "1", "premium_price": "1"}),
            client.post(f"/admin/shows/{mumbai_show}/cancel", headers=headers, json={"reason": "Not my theatre"}),
        ]
        assert [r.status_code for r in refused] == [404] * len(refused), [r.text for r in refused]
        # Opening a new theatre needs an all-theatres account.
        assert client.post("/admin/cinemas", headers=headers, json={"name": "New", "city": "Pune"}).status_code == 403
        # Nothing on the Mumbai side changed.
        with psycopg.connect(database_url, row_factory=dict_row) as conn:
            assert conn.execute("SELECT price FROM menu_items WHERE id = %s", (mumbai_item,)).fetchone()["price"] == 260
            assert conn.execute("SELECT status FROM shows WHERE id = %s", (mumbai_show,)).fetchone()["status"] == "SCHEDULED"
            assert conn.execute("SELECT name FROM cinemas WHERE id = %s", (mumbai,)).fetchone()["name"].startswith("Test Mumbai")
        # Its own theatre works as before.
        pune_item = venue["menu"][(pune, "Cola")]
        assert _ok(client.patch(f"/admin/menu-items/{pune_item}", headers=headers, json={"price": "130"}))["price"] == "130.00"
        assert len(_ok(client.get(f"/admin/cinemas/{pune}/screens", headers=headers))) == 2
    finally:
        _cleanup(database_url, venue)


def test_scoped_support_sees_only_its_theatres_bookings(client, venue, database_url):
    pune, mumbai = venue["pune"]["id"], venue["mumbai"]["id"]
    try:
        headers, _ = _login(client, database_url, "SUPPORT", venue, [mumbai])
        page = _ok(client.get(f"/admin/bookings?cinema_id={pune}", headers=headers))
        assert page["total"] == 0                                  # filter outside the scope finds nothing
        dashboard = _ok(client.get("/admin/dashboard", headers=headers))
        assert dashboard["kpis"] is not None
    finally:
        _cleanup(database_url, venue)


def test_super_admin_assigns_theatres_and_cannot_be_scoped(client, venue, database_url):
    pune = venue["pune"]["id"]
    try:
        boss, _ = _login(client, database_url, "SUPER_ADMIN", venue)
        name = f"t-scope-new-{secrets.token_hex(3)}"
        venue["scope_users"].append(name)
        created = _ok(client.post("/admin/staff", headers=boss, json={
            "username": name, "full_name": "Pune Manager", "role": "MANAGER", "password": PASSWORD,
            "email": "pune.manager@example.com", "cinema_ids": [pune]}), 201)
        assert created["all_cinemas"] is False and created["cinema_ids"] == [pune]
        widened = _ok(client.patch(f"/admin/staff/{created['id']}", headers=boss, json={"all_cinemas": True}))
        assert widened["all_cinemas"] is True
        assert client.patch(f"/admin/staff/{created['id']}", headers=boss,
                            json={"role": "SUPER_ADMIN", "cinema_ids": [pune]}).status_code == 422
        assert client.post("/admin/staff", headers=boss, json={
            "username": name + "x", "full_name": "Bad", "role": "MANAGER", "password": PASSWORD,
            "cinema_ids": [987654321]}).status_code == 422
    finally:
        _cleanup(database_url, venue)
