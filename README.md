# 🎬 CineBook

[![CineBook checks](https://github.com/saikishorr/cinebook/actions/workflows/ci.yml/badge.svg)](https://github.com/saikishorr/cinebook/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%2B-4169E1?logo=postgresql&logoColor=white)
![Vite](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)

CineBook is a full-stack movie ticket booking website for Pune. A customer browses films and cinemas,
picks seats on a live seat map, holds them, pays through the **Razorpay** payment gateway and gets a
confirmation email plus an SMS. The SMS links to a chat assistant that answers questions about that
booking. Upcoming films open for **advance booking** from their release date.

> With Razorpay **test keys** (`rzp_test_...`) no real
> money moves until you switch to live keys.

---

## Features

**For customers**
- Browse now-showing films (TMDB metadata) and 20 curated real Pune cinemas.
- **Multiple theatres in multiple cities**, each with several screens: City → Theatre → Movie → Show (screen shown) → Seats.
- **Food & beverages with tickets**: an optional checkout step with the theatre's menu; one grand total for tickets and food.
- Weekly programmes (Friday to Thursday) with day tabs and showtimes per cinema.
- Interactive seat maps with Regular, Prime, Recliner and accessible seats, and aisles.
- 5-minute seat holds with a countdown, so two people can never book the same seat.
- **Online payment with Razorpay** (UPI, cards, net banking, wallets); seats stay reserved for 15 minutes while paying.
- **Coming soon and advance booking**: films are only scheduled from their release date.
- Dynamic pricing: weekend and evening surcharges, and premium formats.
- Accounts (`/register`, `/my-bookings`), find a booking, and cancellation with a cut-off time and an automatic refund.
- HTML emails (confirmation with QR code, receipt, cancellation, refund, reminder, email verification, password reset) and an **SMS** with a link to a booking-aware **chat assistant** (Gemini).
- A Help page, plus an SMS inbox page that shows the booking messages.

**For staff (admin console at `/admin`)**
- Dashboard, bookings, customers, films, cinemas and shows.
- Add and edit theatres, add screens with their seat layout (rows × seats, Classic/Premium/Recliner rows), schedule shows (overlaps refused), and manage each theatre's menu (out of stock).
- Roles (Super admin, Manager, Support) enforced by the API, **theatre-scoped staff accounts**, and an audit log of every staff change.
- Edit and close screens, take seats out of service, add rows, soft-delete menu items; an **Emails** page with delivery status, test connection, retry and resend.
- Add films from TMDB or by hand; activating a film schedules it straight away.

**Engineering**
- Seat holds in PostgreSQL with a unique (show, seat) key and an expiry time, so a seat can never be double-booked.
  Holds belong to the account that made them, and an account has one open checkout at a time.
- Payments are trusted only when Razorpay's HMAC-SHA256 signature verifies, and the paid amount is then read back
  from Razorpay's API; the amount is fixed by the server.
- At most one payment pays for a booking. A duplicate payment, a payment for a cancelled show, or a payment that
  arrives after the seats were resold is refunded automatically; refunds are retried until Razorpay accepts them.
- A background job checks unfinished payments with Razorpay, expires unpaid bookings (freeing their seats) and retries refunds.
- A postponed release cancels and refunds bookings for shows before the new date.
- Versioned SQL migrations (with down scripts), rate limiting, structured logging with request IDs.
- Database-enforced integrity (migration 018): booked seats must belong to the show's screen, food totals must match their lines, and runtime changes cannot create overlapping shows.
- A transactional email outbox with retries, dedupe and admin alerts. Gmail SMTP, Amazon SES or demo `.eml` files; email never blocks a booking ([docs/EMAIL.md](docs/EMAIL.md)).
- CI on every push: ruff, pytest against a real PostgreSQL (Python 3.12 and 3.13), oxlint and a frontend build.

## Architecture

```mermaid
flowchart LR
    U[Customer / Staff browser] --> FE[React SPA<br/>Vite dev server :5173]
    FE -->|REST / JSON| API[FastAPI :8000]
    API --> DB[(PostgreSQL<br/>bookings, seat holds,<br/>chat links, SMS)]
    FE -->|pay| PG[Razorpay<br/>payment page]
    PG -->|signed result| API
    API -->|after payment| W[Confirmation worker<br/>in-process]
    W --> DB
    W --> OUT[backend/outbox/<br/>emails]
    API --> LLM[Gemini API<br/>chat assistant]
    API -.->|import scripts| TMDB[TMDB / OpenStreetMap]
```

**Booking flow:** hold seats (5 min) → create booking (`PENDING`, seats reserved for 15 min) → pay on Razorpay →
Razorpay returns a signed result → the API verifies it, reads the payment back from Razorpay, marks the booking `CONFIRMED`, writes the chat link and SMS,
releases the hold and writes the email → the customer opens the SMS link and chats with the assistant.
An unpaid booking becomes `FAILED` when its time runs out; a cancelled one is refunded through Razorpay.

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | React 19, React Router 7, Vite 8, Tailwind CSS 4, oxlint |
| Backend API | Python 3.12+, FastAPI, Uvicorn, Pydantic Settings, psycopg 3 |
| Database | PostgreSQL 16+ |
| AI | Google Gemini (free tier); a fake provider for tests |
| Data sources | TMDB (films), OpenStreetMap (cinema locations) |
| Tooling | PowerShell and Python scripts, ruff, pytest, GitHub Actions |

## Repository layout

| Folder | Contents |
|---|---|
| [`backend/`](backend) | FastAPI app (`app/`), routers, chat engine, tests, chat evaluation |
| [`frontend/`](frontend) | React website: customer pages, seat map, chat panel, admin console |
| [`worker/`](worker) | Booking confirmation and SMS, run by the API after each successful payment |
| [`db/`](db) | `schema.sql`, seed data, migrations `002` to `013`, cinema and seat-layout data, SQL tests |
| [`scripts/`](scripts) | Local setup and run, cinema/movie importers, show scheduler, admin creation, Gemini check |
| [`docs/`](docs) | Project journal, operations guide, design notes |

## Quick start

You need **Windows PowerShell 5.1**, **Python 3.12 or 3.13**, **Node 24** and **PostgreSQL 16+**.
(`check-tools.ps1` checks the installed tools.)

```powershell
# 1. Python environment
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements-dev.txt

# 2. Configuration: set DATABASE_URL and the Razorpay keys (and optionally the SMS, Gemini and TMDB values)
Copy-Item backend\.env.example backend\.env
Copy-Item frontend\.env.example frontend\.env
notepad backend\.env

# 3. Database, cinemas and shows (applies migrations; keeps existing data)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-local.ps1

# 4. Frontend dependencies
Push-Location frontend; npm ci; Pop-Location

# 5. Optional: create a staff account for /admin
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\create-admin.ps1

# 6. Run the API and the website
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run-local.ps1
```

| URL | What |
|---|---|
| http://localhost:5173 | Website |
| http://localhost:8000/docs | Interactive API docs (Swagger) |
| http://localhost:5173/admin | Admin console |

A Gemini key (`GEMINI_API_KEY`) is optional. Without it, bookings, SMS links and booking summaries
still work, but conversational chat replies need a model. `python scripts\check-gemini.py` checks a
key and saves a working model. `TMDB_API_KEY` is only needed to import films.
See [START-HERE.md](START-HERE.md) for the full walkthrough.

## Payments (Razorpay)

Super admins choose the payment gateway at **/admin/payments**:

- **Razorpay**: customers pay on Razorpay's hosted page (UPI, cards, net banking, wallets). Needs the key id
  and key secret. `rzp_test_...` keys take test payments; `rzp_live_...` keys take real money.
- **Test payments**: CineBook's own test payment page, where the customer chooses whether the payment succeeds
  or fails. No money moves and no keys are needed. Set `ALLOW_TEST_PAYMENTS=false` on a live site to remove it.

Until a super admin chooses, CineBook uses Razorpay when its keys are set, otherwise test payments.
Payments already started always finish (and are refunded) on the gateway they began with.

To set up Razorpay:

1. In the Razorpay Dashboard, open **Account & Settings › API Keys** (in Test Mode) and generate a key.
2. Put them in `backend/.env` as `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`, and set `PUBLIC_API_URL` to the
   address of this API as your browser reaches it (`http://localhost:8000` locally).
3. Restart the API and switch to Razorpay at `/admin/payments` if test payments were chosen earlier.
   At checkout the customer is sent to a Razorpay payment link for the exact amount; pay with Razorpay's test
   UPI id or test cards. Razorpay sends the browser back to `PUBLIC_API_URL/payments/razorpay/callback`.
4. Optional, for a public server: in **Account & Settings › Webhooks** add
   `PUBLIC_API_URL/payments/razorpay/webhook` with the event `payment_link.paid`, choose a secret and save it
   as `RAZORPAY_WEBHOOK_SECRET`. Without it, the background job still checks unfinished payments every few minutes.
5. To go live, complete Razorpay's activation and replace the keys with the `rzp_live_...` pair.

## Configuration

Copy each `.env.example` to `.env`. These are the main backend settings:

| Variable | Purpose | Example |
|---|---|---|
| `DATABASE_URL` | PostgreSQL connection string | `postgresql://user:pass@localhost:5432/moviebooking` |
| `HOLD_SECONDS` | Seat hold duration | `300` |
| `CORS_ORIGINS` | Allowed website origins | `http://localhost:5173` |
| `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` | Razorpay API key id and secret (keep the secret out of git) | `rzp_test_...` |
| `RAZORPAY_WEBHOOK_SECRET` | Optional secret for the `payment_link.paid` webhook | *(empty)* |
| `PUBLIC_API_URL` | This API's address as the browser reaches it (Razorpay returns here) | `http://localhost:8000` |
| `ALLOW_TEST_PAYMENTS` | Allow the built-in test payment page (switch at `/admin/payments`) | `true` |
| `PAYMENT_WINDOW_MINUTES` | How long seats stay reserved while paying | `15` |
| `ADVANCE_BOOKING_DAYS` | How early an upcoming film opens for booking | `30` |
| `API_PREFIX` | Path prefix for the API (empty = `/`) | *(empty)* |
| `SMS_DEMO_NUMBERS` | Numbers that receive booking SMS | `+919800000000` |
| `DEMO_PHONE_ACCESS_CODE` | Code that opens the SMS inbox page | your choice |
| `CHAT_PROVIDER` / `CHAT_MODEL_ID` / `GEMINI_API_KEY` | Chat assistant model | `gemini` / model id / your key |
| `TMDB_API_KEY` | Film import and admin film search | your key |
| `CANCEL_CUTOFF_MINUTES` | Latest cancellation before the show | `120` |
| `REQUIRE_LOGIN_FOR_BOOKING` | Set `false` to allow guest booking | `true` |
| `EMAIL_PROVIDER` | `outbox` (demo, sends nothing), `smtp` or `ses` | `outbox` |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | Gmail address and **App Password** (secret; `.env` only), see [docs/EMAIL.md](docs/EMAIL.md) | |
| `EMAIL_FROM_NAME` / `ADMIN_ALERT_EMAILS` / `REMINDER_HOURS_BEFORE` | Sender name, failure-alert inboxes, reminder lead time | `CineBook` / *(empty)* / `3` |

> 🔒 Never commit `.env` files. The `.gitignore` already excludes them.

## Testing

```powershell
.\.venv\Scripts\python -m ruff check --config backend\pyproject.toml backend worker
.\.venv\Scripts\python -m pytest backend
.\.venv\Scripts\python -m pytest worker
.\.venv\Scripts\python backend\eval\chat_eval.py --provider fake --delay 0
Push-Location frontend; npm run lint; npm run build; Pop-Location
```

The tests use fakes for Razorpay, TMDB and model calls and never touch the network. Database tests use a local
PostgreSQL and are skipped when it is unreachable. With the real model, the chat assistant passed
**39 of 39** evaluation questions in 8 groups ([report](backend/eval/chat_eval_report.md)).

## Documentation

- [START-HERE.md](START-HERE.md): setup, what is (and is not) included, safety, accounts and roles
- [docs/THEATRES-AND-FOOD.md](docs/THEATRES-AND-FOOD.md): multiple theatres & screens, food & beverages: ER diagram, migration, API, how to test
- [docs/EMAIL.md](docs/EMAIL.md): transactional email, Gmail SMTP setup, limits, delivery dashboard
- [docs/OPERATIONS.md](docs/OPERATIONS.md): cinema/film imports, editable seat layouts, film admin, weekly programmes
- [docs/PROJECT-JOURNAL.md](docs/PROJECT-JOURNAL.md): how the project was built, decisions and problems solved
- [docs/phase3-chatbot-design.md](docs/phase3-chatbot-design.md): chat assistant design

## Project phases

| Phase | Scope |
|---|---|
| 1 | Booking system: database, API, seat holds, website, booking confirmation and email |
| 2 | Booking SMS with a chat link (SMS inbox, consent, rate limits) |
| 3 | Chat assistant (Gemini): booking-aware, read-only, refuses off-topic questions |
| 4 | Real Pune cinemas, editable seat layouts, weekly programmes, TMDB films, customer accounts, role-based admin console and audit log |
| 5 | Online payments and refunds, release dates and advance booking, hold ownership and anti-hoarding limits |

## Acknowledgements

- Cinema locations: © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.
- Movie metadata from [TMDB](https://www.themoviedb.org/). This product uses the TMDB API but is not endorsed or certified by TMDB.

## Author

**Saikishor**: [@saikishorr](https://github.com/saikishorr)



5aa6a-fa687 
2618f-d1435 
14d66-ffa10 
a1474-c8c38 
fa0a4-b5c68 
b1861-887ba 
b1860-0fbab 
b157d-33d67 
13c07-517e8 
20342-a36fa 
84ff2-c7feb 
3009a-fcf80 
a3547-2a612 
59484-a7491 
70bce-a3342 
6b0e4-f308d
