-- Email platform: a transactional outbox of every email, one-time codes for email verification and
-- password reset, and the verified flag on customer accounts.
--
-- email_messages: a row is written in the same transaction as the event it reports (a confirmed booking
-- cannot lose its email). dedupe_key is UNIQUE, so a repeated event never queues a second email.
-- status: PENDING -> SENDING -> SENT | FAILED (PENDING again after a temporary failure, with backoff).
-- SENT means the provider ACCEPTED the message; delivery_status records what is known about the inbox
-- (SMTP cannot confirm delivery: it stays ACCEPTED unless a bounce or provider event says otherwise).
BEGIN;
CREATE TABLE IF NOT EXISTS email_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('VERIFY_EMAIL', 'WELCOME', 'PASSWORD_RESET', 'BOOKING_CONFIRMED',
        'PAYMENT_RECEIPT', 'BOOKING_CANCELLED', 'REFUND_STATUS', 'SHOW_REMINDER', 'SHOW_CHANGED',
        'ADMIN_ALERT', 'TEST')),
    dedupe_key TEXT NOT NULL UNIQUE CHECK (char_length(dedupe_key) BETWEEN 1 AND 200),
    to_address TEXT NOT NULL CHECK (to_address ~ '^[^@\s]+@[^@\s]+$'),
    to_name TEXT,
    subject TEXT NOT NULL CHECK (char_length(subject) BETWEEN 1 AND 300),
    html_body TEXT NOT NULL,
    text_body TEXT NOT NULL,
    attachments JSONB NOT NULL DEFAULT '[]',            -- inline images: [{cid, mime, filename, base64}]
    booking_id BIGINT REFERENCES bookings(id) ON DELETE SET NULL,
    user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,           -- one-time codes: body scrubbed after sending, never resent
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENDING', 'SENT', 'FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_until TIMESTAMPTZ,
    provider TEXT,
    provider_message_id TEXT,
    provider_response TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK (delivery_status IN ('UNKNOWN', 'ACCEPTED', 'DELIVERED', 'BOUNCED', 'COMPLAINED')),
    last_error TEXT,
    resend_of BIGINT REFERENCES email_messages(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ,
    CHECK (status <> 'SENT' OR sent_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_email_messages_due ON email_messages (next_attempt_at) WHERE status IN ('PENDING', 'SENDING');
CREATE INDEX IF NOT EXISTS idx_email_messages_status ON email_messages (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_messages_booking ON email_messages (booking_id);

ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;

-- One-time codes (6 digits, stored only as a hash) for email verification and password reset.
CREATE TABLE IF NOT EXISTS user_email_codes (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK (purpose IN ('VERIFY_EMAIL', 'RESET_PASSWORD')),
    code_hash TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_user_email_codes_user ON user_email_codes (user_id, purpose, created_at DESC);
COMMIT;
