# Multiple theatres & screens, and food & beverages with tickets

This enhancement lets CineBook run many theatres in many cities, each with several screens, and lets customers
pre-order food & beverages with their tickets. This page explains what changed and how to test it.

**In one line:** a city has theatres, a theatre has screens, a screen has seats and shows, and a booking holds
seats for one show plus optional food from that show's theatre. Tickets and food are paid in one grand total.

## Naming: theatre = `cinemas`

CineBook already stored venues in a table called `cinemas` (migration 009), so a **theatre is a row in
`cinemas`** and **`screens.cinema_id` is the theatre_id**. Renaming the table would have touched every query
for no benefit. For readers who expect the exercise's names, migration 016 adds a read-only view:

```sql
SELECT * FROM theatres;      -- id, name, city, address, area, chain, is_active, created_at
```

## ER diagram

New tables and columns are marked **NEW** (016) or with their migration number (018–021).

```mermaid
erDiagram
    CINEMAS ||--o{ SCREENS : "has (screens.cinema_id = theatre_id)"
    CINEMAS ||--o{ MENU_ITEMS : "sells (NEW)"
    SCREENS ||--o{ SEATS : "contains"
    SCREENS ||--o{ SHOWS : "hosts (no overlaps, NEW trigger)"
    MOVIES  ||--o{ SHOWS : "is shown in"
    SHOWS   ||--o{ BOOKINGS : "is booked by"
    CUSTOMERS ||--o{ BOOKINGS : "makes"
    BOOKINGS ||--o{ BOOKING_SEATS : "reserves"
    SEATS   ||--o{ BOOKING_SEATS : "is reserved in"
    SHOWS   ||--o{ BOOKING_SEATS : "UNIQUE (show_id, seat_id)"
    BOOKINGS ||--o{ BOOKING_ITEMS : "orders (NEW)"
    MENU_ITEMS ||--o{ BOOKING_ITEMS : "is ordered as (NEW)"
    BOOKINGS ||--o{ PAYMENTS : "is paid by"
    BOOKINGS ||--o{ EMAIL_MESSAGES : "notifies (020)"
    ADMIN_USERS ||--o{ ADMIN_USER_CINEMAS : "is scoped to (019)"
    CINEMAS ||--o{ ADMIN_USER_CINEMAS : "is managed by (019)"

    CINEMAS {
        bigint id PK
        text name
        text city
        text address
        text area
        text chain
        bool is_active
    }
    SCREENS {
        bigint id PK
        bigint cinema_id FK "theatre"
        text name "UNIQUE per theatre"
        text format
        int total_rows
        int seats_per_row
        jsonb section_names "category names e.g. Classic / Premium"
        bool is_active "021: closed screens take no new shows"
    }
    SEATS {
        bigint id PK
        bigint screen_id FK
        text row_label
        int seat_number "UNIQUE (screen_id, row_label, seat_number)"
        text seat_type "REGULAR / PREMIUM / RECLINER"
        bool is_blocked "021: out of service, cannot be sold"
    }
    SHOWS {
        bigint id PK
        bigint movie_id FK
        bigint screen_id FK
        timestamptz start_time "UNIQUE (screen_id, start_time)"
        numeric regular_price "price per seat category"
        numeric premium_price
        numeric recliner_price
        text status
        text source "NEW: AUTO or ADMIN"
    }
    MOVIES {
        bigint id PK
        text title
        int duration_minutes "018: cannot grow into the next show"
    }
    BOOKINGS {
        bigint id PK
        text booking_ref
        bigint show_id FK
        bigint customer_id FK
        text status
        numeric total_amount "grand total = tickets + food"
        numeric food_amount "NEW; 018: = sum of booking_items (deferred check)"
    }
    BOOKING_SEATS {
        bigint id PK
        bigint booking_id FK "018: (booking_id, show_id) FK to bookings"
        bigint show_id FK
        bigint seat_id FK "018: seat must be on the show's screen"
        numeric price
    }
    MENU_ITEMS {
        bigint id PK "NEW"
        bigint cinema_id FK "theatre_id"
        text name "UNIQUE per theatre"
        text category "POPCORN BEVERAGE SNACK COMBO DESSERT"
        numeric price
        bool is_available "false = out of stock"
        timestamptz deleted_at "021: soft delete; name unique among live items"
    }
    BOOKING_ITEMS {
        bigint id PK "NEW"
        bigint booking_id FK
        bigint menu_item_id FK
        text item_name "copied at booking time"
        int quantity
        numeric unit_price "copied at booking time"
    }
    CUSTOMERS {
        bigint id PK
        text email
    }
    EMAIL_MESSAGES {
        bigint id PK "020"
        text kind
        text dedupe_key "UNIQUE"
        text status "PENDING SENDING SENT FAILED"
        text delivery_status "UNKNOWN ACCEPTED DELIVERED BOUNCED COMPLAINED"
        int attempts
        bigint booking_id FK
        bigint resend_of FK
    }
    ADMIN_USERS {
        bigint id PK
        text username
        text email "019"
        bool all_cinemas "019: false = only listed theatres"
    }
    ADMIN_USER_CINEMAS {
        bigint admin_user_id FK "019"
        bigint cinema_id FK
    }
    PAYMENTS {
        bigint id PK
        bigint booking_id FK
        numeric amount
    }
```

## Database: migration `016_theatres_food`

Files: [db/migrations/016_theatres_food.sql](../db/migrations/016_theatres_food.sql), with its undo script
[016_theatres_food_down.sql](../db/migrations/016_theatres_food_down.sql). [db/schema.sql](../db/schema.sql)
contains the same statements for fresh installs.

**Existing data is kept.** Migration 009 had already created the theatres table, moved every existing screen
into the default theatre **"CineBook Demo Cinema"** and made `screens.cinema_id` required. Migration 016 only
adds things; it does not move or delete rows.

| Requirement | How the database enforces it |
|---|---|
| A1: theatres table (name, city, address) | `cinemas`, plus the `theatres` view. |
| A1: screen → theatre, seat → screen | `screens.cinema_id NOT NULL REFERENCES cinemas`; `seats.screen_id NOT NULL REFERENCES screens`. |
| A2: a seat once per show | `UNIQUE (show_id, seat_id)` on `booking_seats` (unchanged). Seat numbers repeat across screens because the seat key is `(screen_id, row_label, seat_number)`. |
| A2: no overlapping shows on a screen | Trigger `shows_no_overlap`: a show blocks its screen for the film's running time + a **20-minute cleaning gap**. An overlapping insert or move fails with `exclusion_violation`. A per-screen advisory lock stops two inserts at the same moment from both passing the check. |
| A4: seat categories with their own price | `seats.seat_type` (REGULAR / PREMIUM / RECLINER); names per screen in `screens.section_names` (e.g. Classic / Premium); prices per category on each show. |
| B1: menu_items, booking_items | New tables. `booking_items.unit_price` and `item_name` are copied when the booking is made, so later menu changes never alter old bookings. |
| B3: only the theatre's own, in-stock items | Checked by the API, and again by trigger `booking_items_menu_check`, whichever code inserts the row. |
| B3: tickets and food in one transaction | The booking, its seats and its food are inserted in one transaction. If any part fails, none of it is saved. |

Shows created in the admin console are stored with `source = 'ADMIN'`. The automatic weekly programme
generator never deletes or moves them, and plans its own shows around them.

To apply the migration to an existing database: `.\scripts\setup-local.ps1` (it applies any new migrations and
keeps existing data), or `psql -f db/migrations/016_theatres_food.sql`.

## Seed data

[db/seed.sql](../db/seed.sql) (run by the setup script) adds:

| Theatre | City | Screens | Menu |
|---|---|---|---|
| CineBook Pune Central | Pune | Screen 1 (Dolby Atmos, 10×14), Screen 2 (8×12), Screen 3 (3D, 6×10) | 8 items; *Chocolate Brownie* starts **out of stock** |
| CineBook Andheri West | Mumbai | Screen 1 (IMAX, 12×16), Screen 2 (8×12) | 8 items (Mumbai prices are ₹20 higher) |

Rear rows are Premium, and the back row of the large screens is Recliner. Every other theatre that has no menu
yet gets a 6-item starter menu. The weekly programme generator then schedules shows on the new screens.

## API changes

| Method & path | Who | What |
|---|---|---|
| `GET /cinemas/cities` | customer | Cities with theatres and how many (step 1 of the flow) |
| `GET /cinemas?city=Mumbai` | customer | Theatres in a city (`city` is also returned on every theatre) |
| `GET /shows/{id}/menu`, `GET /cinemas/{id}/menu` | customer | The theatre's menu; out-of-stock items have `is_available: false` |
| `POST /bookings` | customer | New optional `food_items: [{menu_item_id, quantity}]`. Returns 409 for an out-of-stock item or another theatre's item |
| `GET /bookings/{ref}` | customer | New `food_items`, `ticket_amount`, `food_amount`; `total_amount` is the grand total |
| `POST /admin/cinemas` | manager | Add a theatre (starts switched off) |
| `PATCH /admin/cinemas/{id}` | manager | Edit name, city, area, address, chain, and/or switch on/off |
| `GET/POST /admin/cinemas/{id}/screens` | manager | List screens; add one as rows × seats per row, with premium/recliner rear rows and category names |
| `GET /admin/schedule/films`, `POST /admin/shows` | manager | Schedule a show on a screen; 409 if it overlaps |
| `GET/POST /admin/cinemas/{id}/menu` | manager | List or add menu items |
| `PATCH /admin/menu-items/{id}` | manager | Edit an item or mark it out of stock / back in stock |
| `PATCH /admin/screens/{id}` | manager | Rename, change format or category names, close or reopen (021). Closing is refused while upcoming shows have bookings; unbooked upcoming shows are cancelled |
| `PATCH /admin/screens/{id}/seats` | manager | `seat_ids` or `labels` (`"A1"`, or a whole row `"C"`) plus `seat_type` or `is_blocked`. A sold or held seat cannot be blocked |
| `POST /admin/screens/{id}/rows` | manager | Add one row at the back (grid layouts only) |
| `DELETE /admin/menu-items/{id}`, `POST …/restore` | manager | Soft-delete or restore a menu item; past bookings keep their lines |
| `GET /admin/emails`, `GET /admin/emails/config`, `POST /admin/emails/test-connection`, `POST /admin/emails/test`, `POST /admin/emails/{id}/retry`, `POST /admin/emails/{id}/resend` | super admin | Email delivery dashboard (see [EMAIL.md](EMAIL.md)) |
| `POST /auth/verify-email/send`, `POST /auth/verify-email`, `POST /auth/password/forgot`, `POST /auth/password/reset` | customer | Email verification and password reset codes |

**Theatre scope (019):** a staff account with `all_cinemas = false` only sees and changes its listed theatres.
Any other theatre, screen, show, menu item or booking answers **404**. Adding a theatre needs all-theatre
access (**403** otherwise). Super admins always have every theatre.

Every admin change is written to the audit log. Support staff can view these but cannot change them.

## Frontend changes

- **Cinemas page** (`/cinemas`): a **City** picker first, then that city's theatres.
- **Theatre page:** each showtime pill shows its **screen name**.
- **Checkout:** after choosing seats, an optional **"Add Food & Beverages"** step with the theatre's menu and
  quantity buttons. Out-of-stock items are greyed out. *Skip, tickets only* books without food. The order
  summary shows the **ticket total, food total and grand total**, and payment is for the grand total.
- **Ticket page:** lists the food items and the ticket, food and grand totals.
- **Admin › Theatres, screens & shows:** *+ Add theatre*, and per theatre the tabs **Shows** (with
  *Schedule a show*), **Screens** (with *Add a screen*), **Food menu** (add, edit price, mark out of stock) and
  **Details** (edit the theatre).
- **Confirmation email:** theatre, screen, show time, seats, each food item with its price, the ticket and food
  totals, and the grand total.
- **Confirmation SMS:** adds the food items and the grand total. A booking with food may use a two-part SMS
  (306 characters).

## How to test

### Automated

```powershell
.\.venv\Scripts\python -m pytest backend\tests\test_theatres_food.py -v
```

[backend/tests/test_theatres_food.py](../backend/tests/test_theatres_food.py) builds two theatres in two cities
through the admin API, then checks the four acceptance tests:

| Acceptance test | Test function |
|---|---|
| Seat A1 can be booked for two different shows/screens; the same seat for the same show a second time fails | `test_seat_a1_books_in_two_shows_but_only_once_per_show` |
| The admin cannot schedule two overlapping shows on the same screen | `test_admin_cannot_schedule_overlapping_shows_on_one_screen` |
| 2 tickets + 2 popcorn + 1 drink give the correct grand total, and the confirmation lists every item | `test_two_tickets_two_popcorn_one_drink_grand_total_and_confirmation` (₹400 + ₹500 + ₹120 = **₹1,020**; checks the email and the SMS) |
| An out-of-stock item, or another theatre's item, cannot be ordered | `test_out_of_stock_or_other_theatre_items_cannot_be_ordered` (also checks that no booking or food row is left behind) |

`test_city_theatre_menu_flow_and_admin_edits` covers the city → theatre → screen flow and the admin edits.

> On Windows, if pytest cannot write to its temp folder (`PermissionError ... pytest-of-...`), add
> `--basetemp=.pytest-tmp`.

### By hand

1. Run `.\scripts\setup-local.ps1`, then `.\scripts\run-local.ps1`.
2. Open **Cinemas**, pick **Mumbai**, open **CineBook Andheri West**, and choose a showtime. Each pill shows
   its screen.
3. Pick 2 Classic seats and continue. On **Add Food & Beverages**, add 2 × *Salted Popcorn (Regular)* and
   1 × *Coca-Cola*. The summary shows Tickets, Food and the Grand total.
4. Pay on the test payment page. The ticket and the email in `backend/outbox/` list the theatre, screen, time,
   seats, food and grand total.
5. In **CineBook Pune Central**, *Chocolate Brownie* shows as *Out of stock* and cannot be added.
6. In **/admin › Theatres, screens & shows**: add a theatre, add a screen (for example 8 rows × 12 seats with
   2 premium rows), add menu items, and schedule a show. Then try scheduling a second show on the same screen
   30 minutes later. It is refused with *"This screen is busy: it overlaps …"*.
