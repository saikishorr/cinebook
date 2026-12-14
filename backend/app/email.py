"""Where demo-mode emails are written.

Emails are now queued in the email outbox and sent by app/mail (provider: outbox, smtp or ses).
In demo mode (EMAIL_PROVIDER=outbox) every email is saved here as a complete .eml file.
"""
from pathlib import Path

OUTBOX = Path(__file__).resolve().parents[1] / "outbox"
