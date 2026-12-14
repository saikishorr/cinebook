"""Admin console: email delivery dashboard, SMTP connection test, test email, retry and resend.

Super admins only (permission emails.manage). Recipient addresses are masked, one-time codes are never
shown, and the SMTP password is never returned: only whether it is set.
"""
import re
import secrets
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg import Connection
from pydantic import BaseModel, Field

from app import audit, mail
from app.admin_auth import require_permission
from app.config import settings
from app.db import get_connection
from app.mail import templates
from app.mail.providers import TemporaryFailure, get_provider, mask_address

router = APIRouter(prefix="/admin/emails", tags=["admin console"])
Status = Literal["PENDING", "SENDING", "SENT", "FAILED"]
GMAIL_NOTE = ("Gmail accounts can send about 500 emails a day (Google Workspace: 2,000) and refuse more for "
              "24 hours. Use Amazon SES for higher volume.")


class EmailRow(BaseModel):
    id: int
    kind: str
    to: str
    subject: str
    status: Status
    delivery_status: str
    attempts: int
    provider: str | None
    last_error: str | None
    booking_ref: str | None
    resend_of: int | None
    created_at: datetime
    sent_at: datetime | None
    next_attempt_at: datetime | None
    can_resend: bool


class EmailPage(BaseModel):
    counts: dict[str, int]
    total: int
    items: list[EmailRow]


class EmailConfig(BaseModel):
    enabled: bool
    provider: str
    mode: Literal["demo", "live"]
    host: str | None
    port: int | None
    security: str | None
    username: str | None
    password_set: bool
    sender: str
    redirect_to: str | None
    dispatch: str
    max_attempts: int
    reminder_hours_before: int
    note: str


class TestEmail(BaseModel):
    to: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _zone():
    return ZoneInfo(settings.app_timezone)


def _row(row) -> dict:
    zone = _zone()
    subject = re.sub(r"\b\d{6}\b", "******", row["subject"]) if row["sensitive"] else row["subject"]
    return {**row, "to": mask_address(row["to_address"]), "subject": subject,
            "created_at": row["created_at"].astimezone(zone),
            "sent_at": row["sent_at"].astimezone(zone) if row["sent_at"] else None,
            "next_attempt_at": row["next_attempt_at"].astimezone(zone) if row["status"] == "PENDING" else None,
            "can_resend": not row["sensitive"] and row["status"] in ("SENT", "FAILED")}


_SELECT = """SELECT e.id, e.kind, e.to_address, e.subject, e.status, e.delivery_status, e.attempts, e.provider,
                    e.last_error, e.sensitive, e.resend_of, e.created_at, e.sent_at, e.next_attempt_at,
                    b.booking_ref
             FROM email_messages e LEFT JOIN bookings b ON b.id = e.booking_id"""


@router.get("", response_model=EmailPage)
def list_emails(status: Status | None = None, kind: str | None = Query(None, max_length=30),
                q: str | None = Query(None, max_length=100), limit: int = Query(25, ge=1, le=100),
                offset: int = Query(0, ge=0), admin=Depends(require_permission("emails.manage")),
                connection: Connection = Depends(get_connection)):
    where, params = ["TRUE"], []
    if status:
        where.append("e.status = %s")
        params.append(status)
    if kind:
        where.append("e.kind = %s")
        params.append(kind.upper())
    if q and q.strip():
        where.append("(b.booking_ref ILIKE %s OR e.to_address ILIKE %s)")
        params += [f"%{q.strip()}%"] * 2
    clause = " AND ".join(where)
    counts = {row["status"]: row["n"] for row in connection.execute(
        "SELECT status, count(*) AS n FROM email_messages GROUP BY status")}
    total = connection.execute(f"SELECT count(*) AS n FROM email_messages e LEFT JOIN bookings b ON b.id = e.booking_id "
                               f"WHERE {clause}", params).fetchone()["n"]
    rows = connection.execute(f"{_SELECT} WHERE {clause} ORDER BY e.id DESC LIMIT %s OFFSET %s",
                              params + [limit, offset]).fetchall()
    return {"counts": {s: counts.get(s, 0) for s in ("PENDING", "SENDING", "SENT", "FAILED")}, "total": total,
            "items": [_row(r) for r in rows]}


@router.get("/config", response_model=EmailConfig)
def email_config(admin=Depends(require_permission("emails.manage"))):
    smtp = settings.email_provider == "smtp"
    return {"enabled": settings.email_enabled, "provider": settings.email_provider,
            "mode": "demo" if settings.email_provider == "outbox" or settings.email_redirect_to else "live",
            "host": settings.smtp_host if smtp else None, "port": settings.smtp_port if smtp else None,
            "security": ("SSL" if settings.smtp_use_ssl else "STARTTLS" if settings.smtp_use_tls else "none") if smtp else None,
            "username": mask_address(settings.smtp_username) if smtp else None,
            "password_set": bool(settings.smtp_password), "sender": f"{settings.email_from_name} <{mask_address(settings.sender_address)}>",
            "redirect_to": mask_address(settings.email_redirect_to) if settings.email_redirect_to else None,
            "dispatch": settings.email_dispatch, "max_attempts": settings.email_max_attempts,
            "reminder_hours_before": settings.reminder_hours_before,
            "note": GMAIL_NOTE if smtp and "gmail" in settings.smtp_host else "Demo mode saves emails as .eml files; nothing is sent."
            if settings.email_provider == "outbox" else "Check your provider's sending quota before going live."}


@router.post("/test-connection")
def test_connection(admin=Depends(require_permission("emails.manage")), connection: Connection = Depends(get_connection)):
    """Connect and sign in to the provider without sending anything."""
    try:
        message, ok = get_provider().check_connection(), True
    except TemporaryFailure as error:
        message, ok = str(error), False
    except Exception as error:
        message, ok = f"{type(error).__name__}: {error}", False
    audit.record(connection, admin, "email.test_connection", "email", None, ok=ok, provider=settings.email_provider)
    connection.commit()
    return {"ok": ok, "provider": settings.email_provider, "message": message}


@router.post("/test", response_model=EmailRow)
def send_test(body: TestEmail, admin=Depends(require_permission("emails.manage")),
              connection: Connection = Depends(get_connection)):
    """Queue a test email and try to send it now; the result (SENT, or the error) comes back at once."""
    if not settings.email_enabled:
        raise HTTPException(status_code=409, detail="Email is switched off (EMAIL_ENABLED=false)")
    with connection.transaction():
        email_id = mail.enqueue(connection, "TEST", body.to, templates.test_email(settings.email_provider),
                                f"test:{secrets.token_hex(8)}")
        audit.record(connection, admin, "email.test", "email", email_id, to=mask_address(body.to))
    connection.commit()
    mail.deliver_due(ids=[email_id])
    return _row(connection.execute(f"{_SELECT} WHERE e.id = %s", (email_id,)).fetchone())


@router.post("/{email_id}/retry", response_model=EmailRow)
def retry(email_id: int, admin=Depends(require_permission("emails.manage")),
          connection: Connection = Depends(get_connection)):
    """Try a FAILED (or waiting) email again now."""
    with connection.transaction():
        row = connection.execute("""UPDATE email_messages SET status = 'PENDING', next_attempt_at = now(), locked_until = NULL,
                                           attempts = LEAST(attempts, %s - 1), updated_at = now()
                                    WHERE id = %s AND status IN ('FAILED', 'PENDING') RETURNING id""",
                                 (settings.email_max_attempts, email_id)).fetchone()
        if row is None:
            raise HTTPException(status_code=409, detail="Only failed or waiting emails can be retried")
        audit.record(connection, admin, "email.retry", "email", email_id)
    connection.commit()
    mail.deliver_due(ids=[email_id])
    return _row(connection.execute(f"{_SELECT} WHERE e.id = %s", (email_id,)).fetchone())


@router.post("/{email_id}/resend", response_model=EmailRow)
def resend(email_id: int, admin=Depends(require_permission("emails.manage")),
           connection: Connection = Depends(get_connection)):
    """Send a copy of a sent or failed email (e.g. the customer deleted it). One-time codes are never resent."""
    with connection.transaction():
        original = connection.execute("SELECT * FROM email_messages WHERE id = %s", (email_id,)).fetchone()
        if original is None:
            raise HTTPException(status_code=404, detail="Email not found")
        if original["sensitive"]:
            raise HTTPException(status_code=409, detail="One-time codes are never resent; the customer can ask for a new code")
        if original["status"] not in ("SENT", "FAILED"):
            raise HTTPException(status_code=409, detail="This email is still being sent")
        copy_id = mail.enqueue(connection, original["kind"], original["to_address"],
                               (original["subject"], original["html_body"], original["text_body"], original["attachments"]),
                               f"resend:{email_id}:{secrets.token_hex(6)}", to_name=original["to_name"],
                               booking_id=original["booking_id"], user_id=original["user_id"], resend_of=email_id)
        audit.record(connection, admin, "email.resend", "email", copy_id, original=email_id)
    connection.commit()
    mail.deliver_due(ids=[copy_id])
    return _row(connection.execute(f"{_SELECT} WHERE e.id = %s", (copy_id,)).fetchone())
