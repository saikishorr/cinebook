"""Email providers behind one small interface, so moving from Gmail SMTP to Amazon SES is a setting.

    provider.send(message)      -> SendResult  (raises TemporaryFailure / PermanentFailure)
    provider.check_connection() -> str         (connect + authenticate, send nothing)

`message` is a fully built email.message.EmailMessage. SendResult only ever means "the provider accepted
it"; whether it reached the inbox is not known to SMTP (see delivery_status in migration 020).
"""
import logging
import smtplib
import socket
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)


class TemporaryFailure(Exception):
    """Worth retrying later: network, timeout, 4xx, throttling, or SMTP auth/config (fixable by an admin)."""


class PermanentFailure(Exception):
    """Retrying cannot help: the recipient address was refused (5xx on RCPT) or the message was rejected."""


@dataclass
class SendResult:
    provider: str
    message_id: str
    response: str


def mask_secret(value: str | None) -> str:
    if not value:
        return "(not set)"
    return value[:2] + "*" * max(4, len(value) - 4) + value[-2:] if len(value) > 6 else "******"


def mask_address(address: str | None) -> str:
    if not address or "@" not in address:
        return mask_secret(address)
    name, domain = address.split("@", 1)
    return f"{name[:2]}***@{domain}"


class OutboxProvider:
    """Demo mode: write the complete .eml to backend/outbox/ (open it in any mail program)."""
    name = "outbox"

    def send(self, message: EmailMessage) -> SendResult:
        from app import email as legacy     # tests point legacy.OUTBOX at a temporary folder
        folder = Path(legacy.OUTBOX)
        folder.mkdir(parents=True, exist_ok=True)
        filename = message["X-CineBook-File"] or "mail.eml"
        del message["X-CineBook-File"]
        path = folder / filename
        path.write_bytes(bytes(message))
        return SendResult(self.name, message["Message-ID"], f"written to {path.name}")

    def check_connection(self) -> str:
        from app import email as legacy
        Path(legacy.OUTBOX).mkdir(parents=True, exist_ok=True)
        return f"Demo mode: emails are saved as .eml files in {Path(legacy.OUTBOX)}"


class SmtpProvider:
    """Live mode over SMTP. Gmail: smtp.gmail.com, port 587, STARTTLS, the account address and an App Password."""
    name = "smtp"

    def _connect(self) -> smtplib.SMTP:
        if not settings.smtp_host or not settings.smtp_username or not settings.smtp_password:
            raise TemporaryFailure("SMTP is not configured: set SMTP_HOST, SMTP_USERNAME and SMTP_PASSWORD")
        context = ssl.create_default_context()           # verifies the server certificate and host name
        try:
            if settings.smtp_use_ssl:
                server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout,
                                          context=context)
            else:
                server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout)
                server.ehlo()
                if settings.smtp_use_tls:
                    server.starttls(context=context)
                    server.ehlo()
        except (smtplib.SMTPException, OSError, socket.timeout, ssl.SSLError) as error:
            raise TemporaryFailure(f"Cannot reach {settings.smtp_host}:{settings.smtp_port}: "
                                   f"{type(error).__name__}: {error}") from None
        try:
            server.login(settings.smtp_username, settings.smtp_password)
            return server
        except smtplib.SMTPAuthenticationError as error:
            # Never include the password; Gmail's reply names the problem (e.g. 535 5.7.8 BadCredentials).
            raise TemporaryFailure(f"SMTP login refused ({error.smtp_code}): check SMTP_USERNAME and the App Password "
                                   f"({_reply(error)})") from None
        except smtplib.SMTPServerDisconnected:
            # Gmail often just hangs up on a wrong App Password instead of answering 535.
            raise TemporaryFailure("SMTP login failed: the server closed the connection during sign-in. Check "
                                   "SMTP_USERNAME and the 16-letter App Password (2-Step Verification must be on).") from None
        except (smtplib.SMTPException, OSError, socket.timeout) as error:
            raise TemporaryFailure(f"SMTP login failed: {type(error).__name__}: {error}") from None

    def send(self, message: EmailMessage) -> SendResult:
        del message["X-CineBook-File"]
        server = self._connect()
        try:
            refused = server.send_message(message)
            if refused:
                raise PermanentFailure(f"Recipient refused: {refused}")
            code, reply = server.noop()
            return SendResult(self.name, message["Message-ID"], f"accepted by {settings.smtp_host} ({code})")
        except smtplib.SMTPRecipientsRefused as error:
            raise PermanentFailure(f"Recipient refused: {list(error.recipients.values())}") from None
        except smtplib.SMTPDataError as error:
            failure = PermanentFailure if 500 <= error.smtp_code < 600 else TemporaryFailure
            raise failure(f"Message refused ({error.smtp_code}): {_reply(error)}") from None
        except smtplib.SMTPSenderRefused as error:
            raise TemporaryFailure(f"Sender refused ({error.smtp_code}): {_reply(error)}") from None
        except (smtplib.SMTPException, OSError, socket.timeout) as error:
            raise TemporaryFailure(f"{type(error).__name__}: {error}") from None
        finally:
            try:
                server.quit()
            except Exception:
                pass

    def check_connection(self) -> str:
        server = self._connect()
        try:
            server.noop()
        finally:
            try:
                server.quit()
            except Exception:
                pass
        mode = "SSL" if settings.smtp_use_ssl else ("STARTTLS" if settings.smtp_use_tls else "plain")
        return (f"Connected to {settings.smtp_host}:{settings.smtp_port} ({mode}) and signed in as "
                f"{mask_address(settings.smtp_username)}")


class SesProvider:
    """Live mode through the Amazon SES API (boto3, credentials from the EC2 instance role or environment).

    Not active unless EMAIL_PROVIDER=ses. SES can also be used through SmtpProvider with SES SMTP credentials.
    """
    name = "ses"

    def _client(self):
        try:
            import boto3
        except ImportError:
            raise TemporaryFailure("EMAIL_PROVIDER=ses needs boto3 (pip install boto3)") from None
        return boto3.client("ses", region_name=settings.ses_region)

    def send(self, message: EmailMessage) -> SendResult:
        del message["X-CineBook-File"]
        client = self._client()
        try:
            reply = client.send_raw_email(RawMessage={"Data": bytes(message)})
        except Exception as error:                       # botocore errors: throttling and network are temporary
            code = getattr(error, "response", {}).get("Error", {}).get("Code", "")
            failure = PermanentFailure if code in ("MessageRejected", "MailFromDomainNotVerified") else TemporaryFailure
            raise failure(f"SES: {code or type(error).__name__}") from None
        return SendResult(self.name, reply["MessageId"], "accepted by Amazon SES")

    def check_connection(self) -> str:
        quota = self._client().get_send_quota()
        return f"Amazon SES ({settings.ses_region}): sent {quota['SentLast24Hours']:.0f} of {quota['Max24HourSend']:.0f} today"


def _reply(error) -> str:
    text = getattr(error, "smtp_error", b"")
    return (text.decode(errors="replace") if isinstance(text, bytes) else str(text))[:200]


def get_provider():
    return {"outbox": OutboxProvider, "smtp": SmtpProvider, "ses": SesProvider}[settings.email_provider]()
