"""The email outbox (migration 020): queue in the caller's transaction, deliver in the background.

    enqueue(conn, kind, to, rendered, dedupe_key, ...)  -> id | None   inside the event's own transaction
    dispatch(ids)                                       after commit: send now (thread), or leave to the loop
    deliver_due()                                       the maintenance loop: due PENDING rows, with retries

Guarantees
  * duplicate prevention: dedupe_key is UNIQUE; a repeated event queues nothing (ON CONFLICT DO NOTHING).
  * one sender per row: rows are claimed with FOR UPDATE SKIP LOCKED and a lease (locked_until), so two
    processes never send the same row at the same time. A process that dies mid-send leaves the lease
    to expire and the row is retried: delivery is at-least-once, never silently lost.
  * failures never reach the customer's request: dispatch() and deliver_due() catch everything.
  * retries: temporary failures back off 1, 5, 15, 60 minutes ... up to EMAIL_MAX_ATTEMPTS, then FAILED.
    A permanent failure (recipient refused) is FAILED at once. FAILED rows alert administrators.
  * one-time codes (sensitive) are scrubbed from the table once sent and are never resent.
"""
import base64
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import psycopg
from psycopg.rows import dict_row

from app.config import settings
from app.mail.providers import PermanentFailure, TemporaryFailure, get_provider, mask_address

logger = logging.getLogger(__name__)
BACKOFF_MINUTES = (1, 5, 15, 60, 180, 360)
LEASE_SECONDS = 120
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cinebook-mail")
_send_lock = threading.Lock()          # one SMTP conversation at a time per process (Gmail rate limits)


def enqueue(connection, kind: str, to_address: str, rendered: tuple, dedupe_key: str, *, to_name: str | None = None,
            booking_id: int | None = None, user_id: int | None = None, sensitive: bool = False,
            resend_of: int | None = None) -> int | None:
    """Queue one email in the caller's transaction. Returns its id, or None when it was already queued."""
    if not settings.email_enabled or not to_address:
        return None
    subject, html, text, attachments = rendered
    row = connection.execute(
        """INSERT INTO email_messages (kind, dedupe_key, to_address, to_name, subject, html_body, text_body, attachments,
                                       booking_id, user_id, sensitive, resend_of)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
           ON CONFLICT (dedupe_key) DO NOTHING RETURNING id""",
        (kind, dedupe_key, to_address.strip(), to_name, subject[:300], html, text, json.dumps(attachments),
         booking_id, user_id, sensitive, resend_of)).fetchone()
    return (row["id"] if isinstance(row, dict) else row[0]) if row else None


def dispatch(ids) -> None:
    """After the event's transaction committed: start delivering these emails. Never raises."""
    ids = [i for i in (ids or []) if i]
    if not ids or not settings.email_enabled or settings.email_dispatch == "queue":
        return
    if settings.email_dispatch == "inline":
        _safe_deliver(ids)
    else:
        _pool.submit(_safe_deliver, ids)


def _safe_deliver(ids=None, limit=20):
    try:
        return deliver_due(ids=ids, limit=limit)
    except Exception:
        logger.exception("Email delivery run failed; the maintenance loop will retry")
        return 0


def build_message(row) -> EmailMessage:
    message = EmailMessage()
    sender = settings.sender_address or "cinebook@localhost"
    recipient = row["to_address"]
    subject = row["subject"]
    if settings.email_redirect_to and settings.email_provider != "outbox":
        subject = f"[to {recipient}] {subject}"            # demo mode: everything goes to one inbox
        recipient = settings.email_redirect_to
    message["From"] = formataddr((settings.email_from_name, sender))
    message["To"] = formataddr((row["to_name"], recipient)) if row["to_name"] else recipient
    message["Subject"] = subject
    if settings.email_reply_to:
        message["Reply-To"] = settings.email_reply_to
    # Stable per row: a retried send carries the same Message-ID, so mail servers can drop the duplicate.
    message["Message-ID"] = make_msgid(idstring=f"cinebook-{row['id']}", domain=sender.split("@")[-1] or "localhost")
    message["X-CineBook-Kind"] = row["kind"]
    if row["kind"] not in ("VERIFY_EMAIL", "PASSWORD_RESET", "ADMIN_ALERT", "TEST"):
        message["Auto-Submitted"] = "auto-generated"
    message.set_content(row["text_body"])
    message.add_alternative(row["html_body"], subtype="html")
    attachments = row["attachments"] or []
    if attachments:
        html_part = message.get_payload()[1]
        for item in attachments:
            maintype, subtype = item["mime"].split("/", 1)
            html_part.add_related(base64.b64decode(item["base64"]), maintype=maintype, subtype=subtype,
                                  cid=f"<{item['cid']}>", filename=item.get("filename"), disposition="inline")
    reference = row.get("booking_ref") or "mail"
    message["X-CineBook-File"] = f"{reference}-{row['kind'].lower()}-{row['id']}.eml"
    return message


def _claim(connection, ids, limit):
    """Lease due rows to this process (SKIP LOCKED: other processes take other rows)."""
    where = "id = ANY(%s)" if ids else "TRUE"
    params = [ids] if ids else []
    with connection.transaction():
        return connection.execute(f"""
            UPDATE email_messages SET status = 'SENDING', locked_until = now() + make_interval(secs => %s),
                   attempts = attempts + 1, updated_at = now()
             WHERE id IN (SELECT id FROM email_messages
                           WHERE {where} AND next_attempt_at <= now()
                             AND (status = 'PENDING' OR (status = 'SENDING' AND locked_until < now()))
                           ORDER BY next_attempt_at, id LIMIT %s FOR UPDATE SKIP LOCKED)
            RETURNING id, kind, to_address, to_name, subject, html_body, text_body, attachments, attempts, sensitive,
                      (SELECT booking_ref FROM bookings b WHERE b.id = email_messages.booking_id) AS booking_ref""",
            [LEASE_SECONDS, *params, limit]).fetchall()


def deliver_due(ids=None, limit=20) -> int:
    """Send due emails (all due ones, or just `ids`). Returns how many were accepted by the provider."""
    if not settings.email_enabled:
        return 0
    sent = 0
    with psycopg.connect(settings.database_url, autocommit=True, row_factory=dict_row) as connection:
        rows = _claim(connection, ids, limit)
        provider = get_provider()
        for row in rows:
            try:
                with _send_lock:
                    result = provider.send(build_message(row))
            except PermanentFailure as error:
                _failed(connection, row, str(error), retry=False)
            except TemporaryFailure as error:
                _failed(connection, row, str(error), retry=True)
            except Exception as error:                       # a template or code bug: retry, but log loudly
                logger.exception("Email %s could not be built or sent", row["id"])
                _failed(connection, row, f"{type(error).__name__}: {error}", retry=True)
            else:
                sent += 1
                scrub = ", html_body = '[removed after sending]', text_body = '[removed after sending]'" \
                    if row["sensitive"] else ""
                connection.execute(f"""UPDATE email_messages SET status = 'SENT', sent_at = now(), locked_until = NULL,
                                           provider = %s, provider_message_id = %s, provider_response = %s,
                                           delivery_status = 'ACCEPTED', last_error = NULL, updated_at = now(){scrub}
                                       WHERE id = %s""",
                                   (result.provider, result.message_id, result.response[:300], row["id"]))
                logger.info("Email %s %s to %s accepted by %s", row["id"], row["kind"], mask_address(row["to_address"]),
                            result.provider)
    return sent


def _failed(connection, row, error: str, retry: bool) -> None:
    final = not retry or row["attempts"] >= settings.email_max_attempts
    delay = BACKOFF_MINUTES[min(row["attempts"] - 1, len(BACKOFF_MINUTES) - 1)]
    connection.execute("""UPDATE email_messages SET status = %s, locked_until = NULL, last_error = %s, provider = %s,
                                 next_attempt_at = now() + make_interval(mins => %s), updated_at = now()
                          WHERE id = %s""",
                       ("FAILED" if final else "PENDING", error[:500], settings.email_provider, delay, row["id"]))
    logger.warning("Email %s %s to %s attempt %s %s: %s", row["id"], row["kind"], mask_address(row["to_address"]),
                   row["attempts"], "FAILED" if final else f"will retry in {delay} min", error[:200])
    if final and row["kind"] != "ADMIN_ALERT":
        from app import notifications
        try:
            notifications.admin_alert(connection, f"Email {row['id']} could not be delivered",
                                      "A customer email failed and needs attention in Admin > Emails.",
                                      {"Email": row["id"], "Type": row["kind"], "To": mask_address(row["to_address"]),
                                       "Error": error[:200]}, dedupe=f"email-failed:{row['id']}", dispatch_now=False)
        except Exception:
            logger.exception("Could not queue the admin alert for email %s", row["id"])
