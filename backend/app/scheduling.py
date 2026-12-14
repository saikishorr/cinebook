"""Persist generated weekly programmes; shared by import scripts and the film admin.

Films are scheduled only from their release date. A film releasing within ADVANCE_BOOKING_DAYS gets
its opening-week shows early, so customers can book in advance.
"""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from psycopg.rows import dict_row
from app.programme import expand_plan, observed_plan, plan_week, week_start
from collections import defaultdict


def clear_hidden_shows(connection, now=None):
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""SELECT s.id FROM shows s JOIN movies m ON m.id = s.movie_id
                          JOIN screens sc ON sc.id = s.screen_id JOIN cinemas ci ON ci.id = sc.cinema_id
                          WHERE (NOT m.is_active OR NOT ci.is_active) AND s.start_time > COALESCE(%s::timestamptz,now())
                          AND NOT EXISTS (SELECT 1 FROM bookings b WHERE b.show_id = s.id)
                          AND NOT EXISTS (SELECT 1 FROM seat_holds h WHERE h.show_id = s.id AND h.expires_at > now())
                          FOR UPDATE OF s""",(now,))
        ids = [r["id"] for r in cursor.fetchall()]
        cursor.execute("DELETE FROM seat_holds WHERE show_id = ANY(%s) AND expires_at <= now()", (ids,))
        cursor.execute("DELETE FROM shows WHERE id = ANY(%s)", (ids,))
        return cursor.rowcount


def _load_shows(cursor, start, end):
    cursor.execute("""SELECT s.id, s.screen_id, s.movie_id, s.start_time, m.duration_minutes,
                      (s.source='ADMIN' OR EXISTS (SELECT 1 FROM bookings b WHERE b.show_id=s.id)
                       OR EXISTS (SELECT 1 FROM seat_holds h WHERE h.show_id=s.id AND h.expires_at>now())) AS protected
                      FROM shows s JOIN screens sc ON sc.id=s.screen_id JOIN cinemas ci ON ci.id=sc.cinema_id
                      JOIN movies m ON m.id=s.movie_id WHERE ci.is_active AND s.status='SCHEDULED'
                      AND s.start_time >= %s AND s.start_time < %s FOR UPDATE OF s""", (start,end))
    return cursor.fetchall()


def cancel_prerelease_shows(cursor, now, zone_name):
    """Shows dated before their film's release (for example after a postponement).

    Unbooked ones are deleted; booked ones are cancelled and their bookings refunded.
    Returns [(booking_ref, show_id)] whose customers must be told after commit.
    """
    from app.cancellation import cancel_booking_row
    cursor.execute("""SELECT s.id, EXISTS (SELECT 1 FROM bookings b WHERE b.show_id = s.id) AS has_bookings
                      FROM shows s JOIN movies m ON m.id = s.movie_id
                      WHERE s.status = 'SCHEDULED' AND s.start_time > %s AND m.release_date IS NOT NULL
                        AND (s.start_time AT TIME ZONE %s)::date < m.release_date
                      FOR UPDATE OF s""", (now, zone_name))
    rows = cursor.fetchall()
    cursor.execute("DELETE FROM seat_holds WHERE show_id = ANY(%s)", ([r["id"] for r in rows],))
    cursor.execute("DELETE FROM shows WHERE id = ANY(%s)", ([r["id"] for r in rows if not r["has_bookings"]],))
    notify = []
    booked = [r["id"] for r in rows if r["has_bookings"]]
    if booked:
        cursor.execute("""UPDATE shows SET status = 'CANCELLED', cancelled_reason = 'Film release date changed'
                          WHERE id = ANY(%s)""", (booked,))
        cursor.execute("""SELECT id, booking_ref, show_id FROM bookings
                          WHERE show_id = ANY(%s) AND status IN ('CONFIRMED', 'PENDING') FOR UPDATE""", (booked,))
        for booking in cursor.fetchall():
            cancel_booking_row(cursor, booking["id"], "SYSTEM:release-date")
            notify.append((booking["booking_ref"], booking["show_id"]))
    return notify


def _notify_cancelled(notify):
    if not notify:
        return
    import psycopg
    from app.cancellation import email_cancellation
    from app.config import settings
    with psycopg.connect(settings.database_url, autocommit=True, row_factory=dict_row) as connection:
        for booking_ref, show_id in notify:
            email_cancellation(connection, booking_ref, show_id, show_cancelled=True,
                               reason="The film's release date changed")


def _released(movie, day):
    return movie.get("release_date") is None or movie["release_date"] <= day


def _delete_shows(cursor, ids):
    cursor.execute("DELETE FROM seat_holds WHERE show_id=ANY(%s) AND expires_at<=now()", (ids,))
    cursor.execute("DELETE FROM shows WHERE id=ANY(%s)", (ids,))
    return cursor.rowcount


def schedule_shows(connection, days=8, now=None, app_timezone=None, movie_ids=None, rebuild=False):
    from app.config import settings
    zone = ZoneInfo(app_timezone or settings.app_timezone)
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(zone).date()
    first_week = week_start(today)
    regular_days = days

    def is_protected(row):
        return bool(row["protected"])

    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(641902109)")
        # Capture departed films' old slot patterns before cleanup, so partners inherit them.
        notify = cancel_prerelease_shows(cursor, now, zone.key)
        cursor.execute("SELECT id, language, duration_minutes, release_date FROM movies WHERE is_active ORDER BY id")
        movies = cursor.fetchall()
        # Advance booking: extend the horizon to cover the opening week of films releasing soon.
        advance = {m["id"] for m in movies if m["release_date"] and today < m["release_date"]
                   <= today + timedelta(days=settings.advance_booking_days)}
        days = max([regular_days] + [(m["release_date"] - today).days + 7 for m in movies if m["id"] in advance])
        start = datetime.combine(first_week-timedelta(days=7),time.min,zone)
        end = datetime.combine(today+timedelta(days=days),time.min,zone)
        before = _load_shows(cursor,start,end)
        cleared = clear_hidden_shows(connection,now=now)
        if rebuild:
            cursor.execute("""SELECT s.id, s.start_time,
                              (s.source='ADMIN' OR EXISTS (SELECT 1 FROM bookings b WHERE b.show_id=s.id)
                               OR EXISTS (SELECT 1 FROM seat_holds h WHERE h.show_id=s.id AND h.expires_at>now())) AS protected
                              FROM shows s JOIN screens sc ON sc.id=s.screen_id JOIN cinemas ci ON ci.id=sc.cinema_id
                              WHERE ci.is_active AND s.start_time>%s FOR UPDATE OF s""", (now,))
            cleared += _delete_shows(cursor,[r["id"] for r in cursor.fetchall() if not is_protected(r)])
        current = _load_shows(cursor,start,end)
        for row in current:
            row["protected"] = is_protected(row)
        cursor.execute("""SELECT sc.id, sc.cinema_id, sc.format, sc.layout_name, ci.chain,
                          EXISTS (SELECT 1 FROM seats st WHERE st.screen_id=sc.id AND st.seat_type='RECLINER') AS has_recliners,
                          count(*) OVER (PARTITION BY ci.id) AS screens_count
                          FROM screens sc JOIN cinemas ci ON ci.id=sc.cinema_id WHERE ci.is_active AND sc.is_active ORDER BY sc.id""")
        screens = cursor.fetchall()
        weeks = sorted({week_start(today+timedelta(days=d)) for d in range(days)})
        previous = {} if rebuild else observed_plan(
            [r for r in before if week_start(r["start_time"].astimezone(zone).date()) == first_week-timedelta(days=7)],zone)
        plans = {}
        cinema_of = {s['id']:s['cinema_id'] for s in screens}
        for friday in weeks:
            # Later weeks inherit the just-planned week, including mid-week additions.
            # A previously generated Friday must not resurrect an older line-up.
            observed = {} if rebuild or friday > first_week else observed_plan(
                [r for r in before if week_start(r["start_time"].astimezone(zone).date()) == friday],zone,previous)
            if not rebuild and friday == first_week and today == friday+timedelta(days=6):
                # A first rebuild on Thursday afternoon stores only a partial Thursday.
                # Friday holds the complete copied plan; do not mistake missing morning
                # slots (or the old generator's past shows) for a new weekly timetable.
                complete = observed_plan([r for r in before if week_start(r["start_time"].astimezone(zone).date())
                                          == friday+timedelta(days=7)],zone,previous)
                observed.update(complete)
            commitments = defaultdict(set)
            for row in current:
                if row['protected'] and row['start_time']>now and week_start(row['start_time'].astimezone(zone).date())==friday:
                    commitments[cinema_of[row['screen_id']]].add(row['movie_id'])
            # A film joins the line-up from the week it is released in.
            released = [m for m in movies if _released(m, friday+timedelta(days=6))]
            plan = plan_week(screens,released,friday,previous=previous,current=observed,forced=movie_ids or (),commitments=commitments)
            plans[friday] = plan
            previous = plan
        desired = []
        by_id = {m["id"]: m for m in movies}
        for offset in range(days):
            day = today+timedelta(days=offset)
            for row in expand_plan(plans[week_start(day)],screens,movies,day,zone,now):
                film = by_id[row["movie_id"]]
                # Never before release; beyond the normal horizon only the advance-booking films.
                if _released(film, day) and (offset < regular_days or film["id"] in advance):
                    desired.append(row)
        immutable = defaultdict(list)
        for row in current:
            if row["protected"] or row["start_time"] <= now:
                immutable[row["screen_id"]].append(row)
        allowed = []
        for row in desired:
            finish = row["start_time"] + timedelta(minutes=row["duration_minutes"]+20)
            collisions = [old for old in immutable[row["screen_id"]]
                          if row["start_time"] < old["start_time"]+timedelta(minutes=old["duration_minutes"]+20)
                          and finish > old["start_time"]]
            if any(old["start_time"] != row["start_time"] or old["movie_id"] != row["movie_id"] for old in collisions):
                continue
            allowed.append(row)
        keys = {(r["screen_id"],r["start_time"],r["movie_id"]) for r in allowed}
        obsolete = [r["id"] for r in current if r["start_time"]>now and not r["protected"]
                    and (r["screen_id"],r["start_time"],r["movie_id"]) not in keys]
        cleared += _delete_shows(cursor,obsolete)
        if allowed:
            cursor.executemany("""INSERT INTO shows (screen_id,movie_id,start_time,regular_price,premium_price,recliner_price)
                                  VALUES (%(screen_id)s,%(movie_id)s,%(start_time)s,%(regular_price)s,%(premium_price)s,%(recliner_price)s)
                                  ON CONFLICT (screen_id, start_time) DO NOTHING""",allowed)
            created = cursor.rowcount
        else:
            created = 0
    _notify_cancelled(notify)
    result = {"created":created,"cleared":cleared}
    if notify:
        result["cancelled_bookings"] = len(notify)
    return result


