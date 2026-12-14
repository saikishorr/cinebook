from functools import lru_cache
from pathlib import Path
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.phone import parse_number_list

class Settings(BaseSettings):
    # Read configuration from the environment or a .env file.
    database_url: str
    app_timezone: str = "Asia/Kolkata"
    cors_origins: str = "*"
    hold_seconds: int = 300
    # "From" address on the emails saved in backend/outbox/.
    sender_email: str = "cinebook@localhost"
    cancel_cutoff_minutes: int = 120
    # Online payment (Razorpay). Keys come from Razorpay Dashboard > Account & Settings > API Keys.
    # rzp_test_ keys take test payments, rzp_live_ keys real money. Keep the secrets out of git.
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""      # optional: only needed for the webhook
    # CineBook's built-in test payment page (no money moves). Super admins switch between it and
    # Razorpay in the admin console; set false on a live site so it can never be switched on.
    allow_test_payments: bool = True
    # Address of this API as the customer's browser reaches it; Razorpay returns the customer here.
    public_api_url: str = "http://localhost:8000"
    # How long a booking keeps its seats while the customer pays.
    payment_window_minutes: int = 15
    # Upcoming films open for advance booking this many days before release.
    advance_booking_days: int = 30
    # Background clean-up: expire unpaid bookings, check payments, retry refunds. 0 = off (tests).
    maintenance_interval_seconds: int = 60
    # Customer accounts: holding seats and paying need a signed-in customer (BookMyShow-style).
    require_login_for_booking: bool = True
    user_session_days: int = 30
    log_level: str = "INFO"
    api_workers: int = 2
    api_prefix: str = ""
    # Phase 2: demo SMS. Numbers allowed to receive demo SMS, comma-separated (+919812345678, ...).
    sms_demo_numbers: str = ""
    public_site_url: str = "http://localhost:5173"
    # Shared code that opens the Demo Phone inbox. Empty = Demo Phone switched off.
    demo_phone_access_code: str = ""
    # Phase 3: chat assistant. Check the key and model with scripts/check-gemini.py.
    chat_provider: str = "gemini"          # gemini | fake (tests)
    chat_model_id: str = ""                # empty = chat switched off
    gemini_api_key: str = ""               # secret: keep it in backend/.env only
    tmdb_api_key: str = ""
    chat_max_message_chars: int = 500
    chat_max_output_tokens: int = 300
    chat_messages_per_hour: int = 30       # per chat link
    chat_history_turns: int = 8            # earlier messages sent to the model for context
    # ---------------------------------------------------------------- email (see docs/EMAIL.md)
    # Master switch. false = nothing is queued or sent.
    email_enabled: bool = True
    # outbox = demo: write .eml files to backend/outbox/ (no email leaves the machine)
    # smtp   = live: send through an SMTP server (Gmail: smtp.gmail.com:587 STARTTLS + App Password)
    # ses    = live: Amazon SES API (needs boto3 and AWS credentials; SES SMTP works through "smtp" too)
    email_provider: str = "outbox"
    email_from_name: str = "CineBook"
    email_from_address: str = ""           # empty = SMTP_USERNAME, then SENDER_EMAIL
    email_reply_to: str = ""
    # Demo safety net for a live provider: when set, every email goes to this address instead
    # (the real recipient is named in the subject). Empty = deliver to the real recipients.
    email_redirect_to: str = ""
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""                # secret: backend/.env or the server's environment only
    smtp_use_tls: bool = True              # STARTTLS on port 587
    smtp_use_ssl: bool = False             # implicit TLS on port 465 (instead of STARTTLS)
    smtp_timeout: int = 30                 # seconds for connect, login and send
    ses_region: str = "ap-south-1"
    email_max_attempts: int = 5            # then FAILED (an administrator can retry it)
    # thread = send right after commit in a background thread (the maintenance loop retries the rest);
    # inline = send in the request (tests); queue = only the maintenance loop sends.
    email_dispatch: str = "thread"
    admin_alert_emails: str = ""           # comma-separated; super admins with an email are added
    reminder_hours_before: int = 3         # upcoming-show reminder; 0 = off
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parents[1] / ".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def validate_limits(self):
        if self.cancel_cutoff_minutes < 0 or self.api_workers < 1:
            raise ValueError("CANCEL_CUTOFF_MINUTES must be nonnegative and API_WORKERS positive")
        if not 2 <= self.payment_window_minutes <= 60:
            raise ValueError("PAYMENT_WINDOW_MINUTES must be between 2 and 60")
        if not 0 <= self.advance_booking_days <= 90:
            raise ValueError("ADVANCE_BOOKING_DAYS must be between 0 and 90")
        return self

    @field_validator("email_provider", "email_dispatch")
    @classmethod
    def lower_choice(cls, value: str) -> str:
        return value.strip().lower()

    @model_validator(mode="after")
    def validate_email(self):
        if self.email_provider not in ("outbox", "smtp", "ses"):
            raise ValueError("EMAIL_PROVIDER must be outbox, smtp or ses")
        if self.email_dispatch not in ("thread", "inline", "queue"):
            raise ValueError("EMAIL_DISPATCH must be thread, inline or queue")
        if self.smtp_use_tls and self.smtp_use_ssl:
            raise ValueError("Choose SMTP_USE_TLS (STARTTLS, port 587) or SMTP_USE_SSL (port 465), not both")
        if not 1 <= self.email_max_attempts <= 20 or not 5 <= self.smtp_timeout <= 120:
            raise ValueError("EMAIL_MAX_ATTEMPTS must be 1-20 and SMTP_TIMEOUT 5-120 seconds")
        return self

    @property
    def sender_address(self) -> str:
        return (self.email_from_address or self.smtp_username or self.sender_email).strip()

    @property
    def admin_alert_list(self) -> list[str]:
        return [a.strip() for a in self.admin_alert_emails.split(",") if a.strip()]

    @property
    def payments_configured(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret)

    @property
    def razorpay_environment(self) -> str:
        return "live" if self.razorpay_key_id.startswith("rzp_live_") else "test"

    @field_validator("api_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        if value and (not value.startswith("/") or value.endswith("/")):
            raise ValueError('API_PREFIX must be empty or start with "/" and not end with "/"')
        return value

    @property
    def sms_demo_number_set(self) -> frozenset[str]:
        return parse_number_list(self.sms_demo_numbers)

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
