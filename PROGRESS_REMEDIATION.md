# Audit remediation & Gmail SMTP — progress

Next step: Stage 6 — browser walkthrough (customer + admin), then docs (ER, API, README, .env.example, EMAIL.md, EC2), final report.

Resume with: `continue — read PROGRESS_REMEDIATION.md and resume from "Next step".`
Tests run against an isolated DB only (`cinebook_test`, built from db/schema.sql + db/seed.sql). Never against `moviebooking`.

## Pre-checks (done)
- [x] Real `moviebooking` DB checked read-only: 0 seat/screen mismatches, 0 show mismatches, 0 food_amount mismatches, 0 cross-theatre items, 0 overlaps. Demo theatre: inactive, 0 future shows.

## Stage 1 — Database integrity (P0/P1)
- [x] Film duration change re-checks overlaps (trigger on movies); TMDB re-import returns 409 instead of 500
- [x] booking_seats: seat must be on the show's screen; show must equal booking's show (composite FK + trigger)
- [x] booking_items trigger on INSERT and UPDATE; unit_price = menu price at insert; price/name immutable after
- [x] bookings.food_amount = sum(booking_items) (deferred constraint trigger)
- [x] Default theatre visibility rule
- [x] Tests for all of the above
  - Done: db/migrations/018_integrity(.sql,_down.sql), schema.sql mirror, admin.py (409), scripts/import_tmdb.py (keeps old runtime), bookings.py, tests/test_integrity.py (6 new). test_cinemas_api legacy test updated to the new visibility rule + new hidden case. 207 backend + 19 worker pass.

## Stage 2 — Seed, SMS, test fixtures
- [x] seed.sql: shows for both seeded theatres (4/day x 7 days, overlap-safe, rerunnable)
- [x] SMS always includes grand total (worker/demo_sms.py + test)
- [x] test_seat_layouts creates its own layout fixture

## Stage 3 — Theatre-scoped admin permissions
- [x] admin_user_cinemas + admin_users.all_cinemas/email (019); scope enforced on cinemas, screens, menus, shows, show cancel, bookings, dashboard; staff API + UI (Staff.jsx). Customers list stays global (customers are not theatre-owned). tests/test_admin_scope.py (3). 210 pass.

## Stage 4 — Email platform
- [x] email_messages outbox table (dedupe key, status, attempts, next_attempt_at, provider message id)
- [x] Provider abstraction: outbox(file/demo), smtp (Gmail STARTTLS), ses stub
- [x] HTML + text templates (10 kinds), QR code on booking confirmation
- [x] Wire events: confirmation, payment receipt, cancellation, refund, show cancellation, reminders, welcome, OTP verify, password reset, admin alerts
- [x] Worker: async delivery in maintenance loop, retries/backoff, timeout, failure logging
  - Backend done: migration 020_email, app/mail (outbox/smtp/ses), app/notifications.py, admin_emails router, auth codes; tests/test_email.py (11). 6 older tests updated to read the multipart .eml / count per kind. 221+20 pass.
- [x] Admin: dashboard, retry/resend, SMTP connection test, test email, masking (Emails.jsx), forgot-password page, verify banner
- [x] Real Gmail delivery verified (cinebook_test DB): valid login OK; wrong password refused (Gmail hangs up, reported as sign-in failure, password not echoed); 5 emails SENT/ACCEPTED by smtp.gmail.com 250; IMAP: all 5 in INBOX, 0 in Spam

## Stage 5 — Admin usability (P2)
- [x] Screen edit/close/reopen, seat category + out-of-service (by id or label), add rows, menu soft delete/restore (migration 021, VenueTools.jsx, tests/test_venue_admin.py 4). Seed ON CONFLICT updated for the partial unique index.

## Stage 6 — Verification & docs
- [ ] Full test suite + probes + browser walkthrough
- [ ] Docs: ER diagram, API, README, .env.example, EC2/Gmail notes
- [ ] Final report
