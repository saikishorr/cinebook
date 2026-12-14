# Transactional email

CineBook sends its emails through an **outbox table** (`email_messages`, migration 020). A booking or
payment never waits on email delivery and is never undone by it.

## Flow

1. A business event (booking confirmed, cancellation, refund, sign-up, …) calls `app/notifications.py`.
   That module renders the templates and **inserts** a row into `email_messages` inside the same
   transaction as the event. The insert sits in a savepoint, so a rendering error cannot roll back a
   payment.
2. After the commit, `app/mail.dispatch()` sends the message:
   - `EMAIL_DISPATCH=thread` (the default) sends it in a background thread pool;
   - `inline` sends it in the request;
   - `queue` leaves it for the worker.
3. The maintenance loop (`app/maintenance.py`) calls `deliver_due()` every minute. It sends anything due:
   new messages, retries, and messages stranded by a restart. Rows are claimed with
   `FOR UPDATE SKIP LOCKED` and a lease, so several API processes can share the work.
4. A failure is retried after 1, 5, 15, 60, 180 and then 360 minutes, up to `EMAIL_MAX_ATTEMPTS` tries.
   - A permanent error (address refused, login refused) stops retrying.
   - A message that runs out of tries becomes `FAILED`, and an `ADMIN_ALERT` email goes to
     `ADMIN_ALERT_EMAILS` and to every super admin who has an email address.

**Dedupe:** every message has a unique `dedupe_key` (for example `booking-confirmed:BKXXXX`). A payment
webhook that arrives twice therefore queues one email.

**Delivery is at-least-once:** if a lease expires during a very slow send, the message can be sent
twice. Both copies carry the same `Message-ID`, so most mail clients show only one.

## Email kinds

| Kind | When |
|---|---|
| `BOOKING_CONFIRMED` | Payment captured. Includes seats, food, a grand-total breakdown and an inline QR code. |
| `PAYMENT_RECEIPT` | With the confirmation. |
| `BOOKING_CANCELLED` | The customer or an admin cancels a booking. |
| `SHOW_CHANGED` | An admin cancels a show, or a film's release date moves (cancellation notice). |
| `REFUND_STATUS` | Refund initiated, processed or failed. A failed refund also alerts the admins. |
| `SHOW_REMINDER` | `REMINDER_HOURS_BEFORE` hours before the show. `0` turns it off. |
| `WELCOME`, `VERIFY_EMAIL` | Registration. The code is valid for 15 minutes and allows 5 tries. |
| `PASSWORD_RESET` | `/forgot-password`. The code is valid for 15 minutes; the reset signs out every session. |
| `ADMIN_ALERT`, `TEST` | Operations. |

One-time codes are scrubbed from the stored body after sending and are never resent.

## Status meaning (important)

| Column | Values | Meaning |
|---|---|---|
| `status` | PENDING / SENDING / SENT / FAILED | CineBook's own work |
| `delivery_status` | UNKNOWN / **ACCEPTED** / DELIVERED / BOUNCED / COMPLAINED | What the provider told us |

With SMTP, **SENT/ACCEPTED means Gmail accepted the message (250)**. It does **not** prove the message
reached the inbox, because SMTP offers no delivery receipt. `DELIVERED`, `BOUNCED` and `COMPLAINED` are
reserved for an SES/SNS feedback hook, which is not built yet.

## Providers

| `EMAIL_PROVIDER` | Behaviour |
|---|---|
| `outbox` (default) | Demo mode. Writes `backend/outbox/<ref>-<kind>-<id>.eml` and sends nothing. |
| `smtp` | Gmail or any SMTP server: STARTTLS on 587, or SSL on 465 with `SMTP_USE_SSL=true`. |
| `ses` | Amazon SES through boto3. Chargeable; not enabled. |

`EMAIL_REDIRECT_TO` sends every email to one inbox. Use it for live demos with fake customer addresses.

## Setting up Gmail SMTP

You need three things. Put them in **`backend/.env`**, which git ignores, or in the server's
environment or a secrets manager. Never put them in the chat, the code or `.env.example`.

1. **A Gmail account with 2-Step Verification turned on.**
2. **An App Password:** go to <https://myaccount.google.com/apppasswords>, create one named "CineBook",
   and copy the 16 characters (spaces don't matter).
3. These settings in `backend/.env`:

```
EMAIL_PROVIDER=smtp
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USE_TLS=true
SMTP_USERNAME=<the Gmail address>
SMTP_PASSWORD=<the App Password>
EMAIL_FROM_NAME=CineBook
# optional: EMAIL_FROM_ADDRESS (defaults to SMTP_USERNAME), EMAIL_REPLY_TO, ADMIN_ALERT_EMAILS
```

Restart the API. Then open **Admin → Emails**:

- **Test connection** signs in without sending anything.
- **Send test email** sends a real message.

The page never shows the password; addresses are masked.

### Gmail limits

- About **500 recipients a day** (Google Workspace: about 2,000). Going over this blocks sending for up
  to 24 hours.
- Gmail rewrites the From address to the account you signed in with, unless that address is a
  verified "Send mail as" alias.
- For production volumes, use SES or another ESP with a verified domain (SPF, DKIM and DMARC).

## Admin dashboard (`/admin/emails`, permission `emails.manage`)

- Counts by status, with filters by kind and status, and a masked recipient list.
- **Retry** a FAILED message: it goes back in the queue with the same message.
- **Resend** a SENT message: this creates a new linked row. One-time codes are refused.
