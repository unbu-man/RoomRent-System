# RoomRent-System architecture and repair guide

This guide describes the source code reviewed on 2026-12-16. Use it to find the right file, trace a problem, and check a fix. For operating instructions, see [README.md](README.md), [TELEGRAM.md](TELEGRAM.md), and the [cloud deployment guide](deploy/README.md).

## 1. Start here: where to fix what

| Problem or change | Start with | Also check |
| --- | --- | --- |
| Page layout, forms, buttons, navigation | `roomrent/static/app.js` | `static/style.css`, `static/index.html` |
| English or Khmer interface text | `roomrent/static/i18n.js` | Text passed to `tr()` / `tx()` in `static/app.js` |
| API errors or incorrect permissions | `roomrent/app.py` | `accounts.py`, `store.py` |
| Room registration, reservation, move-in or move-out | `roomrent/business.py` | Agreement and registration routes in `app.py` |
| Rent, utility fees, billing periods, invoice totals | `roomrent/business.py` | `draft_breakdown()`, `periods()`, effective rate schedules |
| Payment, reversal, deposit or refund | `roomrent/business.py` | `payments`, `settlements`, `move_in_bills` tables |
| Wrong meter history or replacement usage | `roomrent/business.py` | `record_reading()`, `change_meter()`, `update_reading()` |
| Meter photo detection or digit recognition | `roomrent/media.py`, `roomrent/meter_digits.py` | Browser `captureMeter()` and Telegram `telegram_meters.py` |
| Invoice, receipt or report print layout | `roomrent/media.py` | `/print/...` routes, `static/print.js`, Khmer font |
| PDF download fails | `roomrent/media.py` → `pdf_bytes()` | Playwright, Chromium, `ROOMRENT_CHROMIUM`, Dockerfile |
| Excel template, preview or import | `roomrent/workbook.py` | `/api/excel...` routes and frontend import views |
| Expense, cash report or profit and loss | `roomrent/accounting.py` | `business.py` invoice snapshots and payments |
| Login, passwords, account setup or deletion | `roomrent/accounts.py` | Session and account routes in `app.py` |
| Private Telegram account commands or recovery | `roomrent/telegram_recovery.py`, `telegram_accounts.py` | `accounts.py`, `tasks.telegram_call()` |
| Telegram group meter collection | `roomrent/telegram_group.py` | `tasks.py`, `telegram_meters.py`, `business.py` |
| Private Telegram room recording and invoice resend | `roomrent/telegram_records.py` | `telegram_recovery.process_update()` |
| Telegram task reminders or delivery failures | `roomrent/tasks.py` | `task_notices`, app worker, cloud scheduler |
| Cloud webhook, retries or scheduled billing | `roomrent/serverless.py` | Internal routes in `app.py`, `webhook.py`, deployment configuration |
| SQLite schema or startup upgrade | `roomrent/schema.sql`, `roomrent/store.py` | `initialize()` and `migrate_accounts()` |
| Works on SQLite but fails on PostgreSQL | `roomrent/postgres.py` | `schema_postgres.sql`, shared SQL, PostgreSQL tests |
| Backup, restore or SQLite-to-PostgreSQL migration | `roomrent/backup.py`, `roomrent/migrate.py` | `migrate.TABLES`, both schemas |

## 2. Overall design

RoomRent is one Python application serving a browser interface and a JSON API. It manages a single 21-room property. There is no separate frontend server, JavaScript build pipeline, ORM, or external queue service in the checked-in project.

```mermaid
flowchart TD
    Browser[Browser: HTML, CSS, JavaScript] --> API[app.py: FastAPI routes and access checks]
    API --> Business[business.py: rentals, meters, invoices, payments]
    API --> Accounts[accounts.py: account rules]
    API --> Reports[accounting.py and workbook.py]
    API --> Media[media.py and meter_digits.py: OCR and printing]
    Telegram[Telegram updates] --> Dispatch[telegram_recovery.py: dispatch]
    Dispatch --> Flows[telegram_accounts / telegram_group / telegram_records / telegram_meters]
    Flows --> Business
    Business --> Tasks[tasks.py: staff tasks and notices]
    Business --> Store[store.py: validation and database access]
    Accounts --> Store
    Reports --> Store
    Tasks --> Store
    Store --> SQLite[(SQLite: local default)]
    Store --> Adapter[postgres.py: SQL compatibility and locks]
    Adapter --> PG[(PostgreSQL: optional; required for serverless)]
```

These are responsibility boundaries, not strict isolated layers. Routes also contain SQL; business logic calls task helpers; Telegram handlers perform database work. When tracing a bug, follow actual calls rather than assuming every operation passes through one service class.

## 3. Repository map

```text
RoomRent-System/
├── architecture.md             This maintenance guide
├── README.md                   Setup and property workflows
├── TELEGRAM.md                 Bot setup, commands and troubleshooting
├── requirements.txt            Runtime Python dependencies
├── requirements-dev.txt        Runtime dependencies plus httpx and pytest
├── .env.example                Environment variable template
├── .env                        Local configuration; ignored by Git
├── Dockerfile                  Python 3.12, OCR, Chromium and Khmer fonts
├── compose.yaml                Local app and persistent records volume
├── deploy/
│   ├── README.md               PostgreSQL / Cloud Run setup and cutover
│   └── cloud-run.yaml          Cloud Run deployment template
├── roomrent/
│   ├── app.py                  Entry point, routes, permissions, worker lifecycle
│   ├── business.py             Core property and billing rules
│   ├── accounting.py           Expenses, cash movements, monthly profit/loss
│   ├── accounts.py             Passwords, setup/recovery, account management CLI
│   ├── store.py                Connections, initialization, validation, photos
│   ├── schema.sql              SQLite tables, constraints and defaults
│   ├── schema_postgres.sql     PostgreSQL schema
│   ├── postgres.py             SQLite-style SQL adapter and PostgreSQL locks
│   ├── media.py                QR/OCR, Khmer print HTML and PDF rendering
│   ├── meter_digits.py         Meter register detection and digit recognition
│   ├── workbook.py             Excel exports, validation and import previews
│   ├── tasks.py                Staff tasks, notices, Telegram HTTP calls and CLI
│   ├── telegram_recovery.py    Update dispatch, polling, linking and recovery
│   ├── telegram_accounts.py    Private Developer account-management flows
│   ├── telegram_group.py       Khmer group meter collection and confirmation
│   ├── telegram_records.py     Private room-record collection and invoice delivery
│   ├── telegram_meters.py      Telegram photo downloads and meter scans
│   ├── serverless.py           Mode checks, durable update inbox and retry drain
│   ├── webhook.py              CLI to register the Telegram webhook
│   ├── backup.py               Portable SQLite backups, verification and restore
│   ├── migrate.py              Offline SQLite-to-PostgreSQL migration
│   └── static/
│       ├── index.html         Browser entry page and asset URLs
│       ├── app.js             State, views, dialogs, forms and API requests
│       ├── i18n.js            English/Khmer translation helpers and messages
│       ├── style.css          Application layout and responsive styling
│       └── print.js           Print-page behavior
└── tests/
    ├── test_workflows.py       Property, billing, OCR, Excel, reports and bot flows
    ├── test_accounts.py        Account permissions, recovery and private bot commands
    ├── test_serverless.py      Inbox, cloud validation and optional PostgreSQL tests
    └── conftest.py             Optional PostgreSQL isolation for pytest regressions
```

Local Python creates `data/roomrent.sqlite3` by default. Docker uses `/var/lib/roomrent/...` inside the named `records` volume. Root-level `hs_err_pid*.log` files are crash reports, not application source.

## 4. Startup and execution modes

The entry point is `roomrent.app:app`. FastAPI's `lifespan()` performs the following:

1. Validate serverless configuration when enabled.
2. Initialize the selected database and seed rooms `001`–`021` and their electricity/water meters.
3. Bootstrap initial accounts if the accounts table is empty.
4. Initialize login-attempt tracking.
5. In local mode, start background billing and configured Telegram workers; cancel them on shutdown.

| Behavior | Local mode | Serverless mode |
| --- | --- | --- |
| Selection | `ROOMRENT_SERVERLESS` is not `1` | `ROOMRENT_SERVERLESS=1` |
| Storage | SQLite by default; PostgreSQL if URL is set | PostgreSQL required |
| Automatic draft generation | In-process loop, every 60 seconds | `POST /api/internal/tick` |
| Task notice delivery | Configured in-process loop, every 15 seconds | Internal tick |
| Telegram reception | `getUpdates` polling when token is configured | `POST /api/telegram/webhook` |
| Retry pending Telegram work | Polling retry logic | Durable inbox plus scheduled drain |
| External schedule | Not needed for normal local operation | Deployment guide specifies one tick every five minutes |

`ROOMRENT_DATABASE_URL` chooses PostgreSQL independently of `ROOMRENT_SERVERLESS`. Setting only the URL does not enable webhooks or disable workers. Local polling should have one receiver for the bot token; duplicate receivers or an existing webhook can produce Telegram HTTP 409 errors.

`GET /health` returns `{"ok": true}`. It is a basic HTTP liveness check; it does not query the database or verify Telegram/OCR/PDF availability. FastAPI's `/docs`, `/redoc`, and OpenAPI endpoint are disabled.

## 5. Browser and API request flow

`index.html` loads `i18n.js` before `app.js`. The frontend uses a shared `state` object and URL hashes such as `#rooms` and `#billing`. `render()` fetches the overview and page-specific data, then passes it to view functions such as `roomsView()` and `billingView()`.

Dialogs such as `openReading()`, `openHandover()` and `openInvoice()` collect user input. The `api()` helper sends JSON and adds the session's `X-CSRF-Token` for mutations. After successful changes, `done()` closes the dialog and refreshes the view. Event handlers near the end of `app.js` dispatch button actions and form submissions.

Typical write:

```text
Browser form → api()/put() → app.py route
  → session and role checks → database(write=True)
  → business/account helper → SQL → commit → JSON → render()
```

Uploads commonly travel as base64 data URLs inside JSON, rather than multipart forms. Mutation middleware checks the declared body size against `MAX_BODY` (12,000,000 bytes). Images have additional validation in `store.photo_bytes()`.

Useful API groups, all defined in `app.py`:

| Area | Route examples |
| --- | --- |
| Session and accounts | `/api/login`, `/api/session`, `/api/account/...`, `/api/accounts` |
| Property and agreements | `/api/overview`, `/api/tenants`, `/api/rooms/{room}/register`, `/api/agreements` |
| Meters and tasks | `/api/meters/...`, `/api/readings`, `/api/monthly-readings`, `/api/tasks` |
| Bills and payments | `/api/invoices`, `/api/invoices/generate`, `/api/invoices/{invoice_id}/{action}`, `/api/payments/{payment_id}/reverse` |
| Settings and records | `/api/settings`, `/api/rates`, `/api/floor-rents`, `/api/excel...` |
| Accounting and backup | `/api/accounting`, `/api/accounting/expenses`, `/api/backup` |
| Print and PDF | `/print/invoice/...`, `/print/move-in/...`, `/print/payment/...`, `/print/refund/...`, report routes |
| Cloud integration | `/api/telegram/webhook`, `/api/internal/tick` |

The final `app.mount("/", StaticFiles(...))` serves the frontend. Add new API routes before that catch-all mount.

## 6. Authentication and permissions

Accounts have three roles:

- **Owner:** property administration, tenant details, billing, settings, accounting, backups.
- **Staff:** limited property overview, meters, readings and staff tasks. Sensitive owner data is filtered or denied by backend routes.
- **Developer:** account administration and personal account settings. This role does not automatically receive Owner property access.

`accounts.py` handles password hashing, activation, setup/recovery codes, password changes and deletion. `app.py` handles login, the `roomrent_session` cookie, database sessions, CSRF and dependencies named `owner()`, `property_user()` and `developer()`.

Sessions last 12 hours. Password changes, recovery and disabling accounts revoke access. The initial owner password is required only when bootstrapping an empty accounts table; changing `.env` does not overwrite an existing account's password. Developer setup is provided by `python -m roomrent.accounts setup-developer`.

Expected error responses help narrow down failures:

| HTTP status | Meaning in this application |
| --- | --- |
| 401 | Missing or expired session, or failed sign-in |
| 403 | Role, CSRF or internal endpoint secret check failed |
| 409 | Database integrity conflict, such as a duplicate record |
| 413 | Mutation body is too large or lacks an acceptable declared size |
| 422 | Form/business validation failure; usually `{"error": "..."}` |
| 429 | Too many account attempts |

Hiding a button is not an access check. Enforce permissions in routes and, for Telegram, in the relevant linked-account/group checks.

## 7. Database model and transaction rules

The application uses parameterized SQL directly. `store.database()` chooses the backend. SQLite enables foreign keys and uses `BEGIN IMMEDIATE` for writes. PostgreSQL writes take a transaction-scoped advisory lock; reads use a repeatable-read, read-only transaction. Both connection helpers commit on success and roll back on exceptions.

`postgres.py` translates the SQL patterns currently used by this code: placeholders, selected JSON expressions, case-insensitive ordering, aggregation, `INSERT OR IGNORE`, and generated IDs. It is a limited compatibility adapter. New SQLite-specific SQL may require an explicit translation and PostgreSQL coverage.

Main table groups:

| Tables | Purpose |
| --- | --- |
| `rooms`, `tenants`, `leases` | Room identity, tenant profiles and rental history |
| `room_registrations` | Imported/staged room profiles awaiting activation |
| `photos`, `agreement_documents` | Private image bytes and existing agreement documents |
| `meters`, `readings`, `reading_corrections` | Physical meter history, cumulative readings and correction audit |
| `rate_sheets`, `floor_rent_sheets`, `agreement_fixed_fees`, `configuration` | Effective prices, lease service overrides and property settings |
| `invoices`, `payments`, `settlements`, `move_in_bills`, `invoice_template` | Billing snapshots, receipts, deposits, advances and print settings |
| `expenses` | Property costs, covered months and payment dates |
| `staff_tasks`, `meter_requests`, `task_notices` | Work assignments, required readings and notice delivery state |
| `accounts`, `sessions`, `account_attempts` | Credentials, sessions and shared attempt counters |
| `telegram_account_*`, `telegram_staff_groups`, `telegram_bot_settings` | Linking, private account flows and group/bot configuration |
| `telegram_room_records`, `telegram_meter_drafts`, `telegram_meter_tests` | In-progress collection and rehearsal state |
| `telegram_updates` | Durable cloud update inbox and deduplication IDs |

Core relationships:

```mermaid
erDiagram
    rooms ||--o{ leases : has
    tenants ||--o{ leases : rents
    rooms ||--o{ meters : has
    meters ||--o{ readings : records
    leases ||--o{ invoices : billed
    invoices ||--o{ payments : receives
    leases ||--o{ settlements : settles_deposit
    leases ||--o| move_in_bills : records_advance
    accounts ||--o{ sessions : signs_in
```

Important conventions:

- Room identifiers are strings such as `"001"`; preserve leading zeros, especially in Excel.
- Monetary amounts use integer minor units: USD cents and whole KHR. USD `1250` means `$12.50`. Balances remain separate by currency.
- Meter values and rates use decimal text with Python `Decimal` calculations. Avoid floating-point arithmetic for these values.
- `store.today()` uses `Asia/Phnom_Penh`; audit timestamps use UTC.
- New meter photos are deliberately not saved: `save_photo(..., "meter")` returns `None`. OCR uses image data during processing. Existing historical photo data can still exist.
- Identity and payment QR images are stored in the database. Existing signed agreements are read-only through the current app; new uploads/replacements are disabled.

## 8. Workflows to understand before changing rules

### Rental lifecycle

`create_booking()` creates a reservation; `move_in()` activates it with opening readings. `register_move_in()` supports direct walk-ins. Imported registrations can await activation without immediately creating a fully active rental. `move_out()` closes the lease using handover readings. Lease states include `reserved`, `active`, `closed` and `cancelled`.

Deposit money, rent paid in advance, and monthly invoice payments have different records and calculations. Check `record_move_in_bill()`, `advance_remaining()`, `refund_rent_advance()`, `deposit_balance()` and `settle_deposit()` before changing balances.

### Monthly billing

```text
create_drafts() → invoice draft + reading requests
  → required opening/closing readings and effective prices
  → draft_breakdown() → issues resolved → issue_invoice()
  → saved snapshot + sequential invoice number
  → post_payment() → remaining balance / receipt
```

`periods()` and `cutoff_after()` calculate billing boundaries, including short months. `draft_breakdown()` selects prices effective at the period start, applies service overrides and partial-month rules, calculates meter usage and rent-advance credit, and reports missing prerequisites.

Drafts recalculate from current data. Issued invoices use saved JSON snapshots. Editing a price or print template does not recalculate every old issued invoice. `invoice_detail()` combines the appropriate bill detail with payment balances. Invoice numbers are assigned at issue time; a database ID is not necessarily the printed invoice number.

For an issued bill correction, inspect `void_invoice()` and `reverse_payment()`. The application preserves reasons and checks later periods and existing payments. Avoid directly rewriting historical totals.

### Meter readings and replacements

`record_reading()` validates meter service dates and reading order. It saves both the displayed value and a cumulative value using the meter offset. `change_meter()` carries usage continuity across replacements. `update_reading()` keeps a correction audit and guards issued invoice references. Diagnose replacement usage using cumulative readings, not just the two displayed numbers.

The browser scans through `/api/scan/{kind}`. `media.py` handles QR, cropping, perspective correction, Tesseract scanning and suggestions; `meter_digits.py` handles specialized mechanical digit recognition using local image processing and RapidOCR. An OCR suggestion is separate from a confirmed saved reading.

### Telegram collection and notifications

`tasks.telegram_call()` is the common outbound Telegram API boundary. `telegram_recovery.process_update()` dispatches account commands, callbacks, group collection and private photo/room-record flows. Despite its name, it handles more than password recovery.

`telegram_group.py` manages group draft transitions, review/edit permissions, albums and invoice delivery. `telegram_records.py` manages private collection progress and invoice delivery/retry. `telegram_meters.py` downloads photos and scans them; standalone meter scans can return a result without saving a reading.

Cloud mode persists updates before processing. `serverless.enqueue()` deduplicates by bot/update ID; `drain()` serializes processing and clears completed payloads. Retries are bounded, and outbound Telegram effects are at-least-once: a successful database operation and a successfully delivered message are separate outcomes. Check saved invoice/task state before repeating an action after delivery fails.

### Excel, reports and backups

`workbook.py` validates workbook cells and supports preview/apply workflows. Keep preview rollback and apply behavior intact when changing imports. Tenant-contact imports, registration imports and historical meter imports have different effects.

`accounting.py` distinguishes cash by payment date from profit/loss by service month. Revenue allocation uses issued snapshots; draft periods are reported separately. Do not diagnose a report difference until you know which date basis it uses.

`backup.py` produces portable SQLite snapshots from either database backend. The Owner's `/api/backup` download excludes accounts; CLI backups include accounts by default. Sessions and transient flows are cleared. `restore()` installs a SQLite destination; it is not a PostgreSQL in-place restore tool. `migrate.py` imports a verified snapshot into a new, empty PostgreSQL schema and deliberately excludes meter-photo bytes and transient login/flow state.

## 9. Configuration and local development

The Python source reads environment variables; it does not automatically load `.env`. Docker Compose reads `.env` and forwards only variables declared in `compose.yaml`. For direct Python execution, export the needed values in your shell.

| Variable | Purpose |
| --- | --- |
| `ROOMRENT_DB` | SQLite filename; defaults to `data/roomrent.sqlite3` |
| `ROOMRENT_DATABASE_URL` | Enables PostgreSQL when nonempty |
| `ROOMRENT_OWNER_PASSWORD`, `ROOMRENT_STAFF_PASSWORD` | Initial account bootstrap; Staff is optional |
| `ROOMRENT_APP_URL` | Address used for app links, including Telegram |
| `ROOMRENT_TELEGRAM_TOKEN` | Enables configured bot integration |
| `ROOMRENT_TELEGRAM_TASK_ALERTS` | Enables task alerts when set to `1` |
| `ROOMRENT_TELEGRAM_CHAT_ID`, `ROOMRENT_TELEGRAM_STAFF_USERNAME` | Alert destination and default mention |
| `ROOMRENT_SERVERLESS` | Request-based cloud mode when set to `1` |
| `ROOMRENT_SECURE_COOKIE` | HTTPS-only cookie when set to `1`; required in serverless mode |
| `ROOMRENT_WEBHOOK_SECRET`, `ROOMRENT_JOB_SECRET` | Independent secrets for webhook and internal tick |
| `ROOMRENT_CHROMIUM`, `ROOMRENT_SIEMREAP_FONT` | Optional browser executable and Khmer font paths |
| `ROOMRENT_BIND_IP`, `ROOMRENT_DB_FILENAME` | Compose host binding and database filename |

The current Compose file targets local SQLite/polling. Adding cloud variables to `.env` alone does not forward them into that container. See `deploy/cloud-run.yaml` for the cloud environment template. Keep actual passwords, tokens and connection URLs out of documentation and Git.

Run locally using the setup in README, or rebuild Docker after changing Python or static files:

```sh
docker compose up -d --build app
docker compose logs --tail=100 app
```

Compose copies source into the image; it does not bind-mount your working tree. A container restart alone will not pick up source edits. For direct Python development with dependencies and environment configured:

```sh
python -m uvicorn roomrent.app:app --host 127.0.0.1 --port 8000 --reload
```

## 10. A practical debugging routine

1. Reproduce using the same role, room, dates, currency and execution mode. Use a test copy of records for changes that affect billing.
2. For browser problems, inspect Console and Network: URL, method, JSON payload, HTTP status and returned `error`. Trace the button's `data-action`, form ID or API URL in `static/app.js`.
3. Find the route in `app.py`, then follow its helper into `business.py` or the relevant module. Check the transaction and database constraints.
4. For Telegram problems, identify private versus group flow and polling versus webhook reception. Distinguish saved business state from failed message delivery.
5. Make the smallest change in the responsible module and run the relevant regression coverage. Verify the user-facing workflow, including role restrictions.

Useful source searches from the repository root:

```sh
rg -n '/api/readings|def save_reading' roomrent
rg -n 'draft_breakdown|issue_invoice|post_payment' roomrent tests
rg -n 'data-action|root.addEventListener' roomrent/static/app.js
rg -n 'CREATE TABLE|CREATE UNIQUE INDEX' roomrent/schema*.sql
rg -n 'def test_' tests
```

Common symptoms:

| Symptom | Check first |
| --- | --- |
| Login password unchanged after editing `.env` | Existing account hash; bootstrap only runs for an empty accounts table |
| Bill cannot be issued | `draft_breakdown()["issues"]`, opening/cutoff readings, prices, due days and previous period |
| Old bill unchanged after price/template edit | Issued snapshot behavior |
| Reading rejected as lower than previous value | Date, meter identity, later readings and replacement workflow |
| UI edit absent in Docker | Image rebuilt, correct container/port, asset URL in `index.html` |
| Bot buttons spin or Telegram returns 409 | Poller logs, duplicate receiver, existing webhook, selected mode |
| Group notification missing | Alerts enabled, destination, `task_notices` state, local worker or cloud tick |
| Khmer text/PDF missing or malformed | Khmer font, Tesseract language data, Chromium/Playwright dependencies |
| Cloud startup fails | PostgreSQL URL, secure cookie and required secret validation |
| Invoice appears correct but report differs | Cash-date versus service-month accounting and currency grouping |

## 11. Verification and extension checklist

Install development dependencies and run regressions:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

For a focused run:

```sh
python -m pytest -q tests/test_workflows.py -k 'invoice or payment'
python -m pytest -q tests/test_accounts.py
python -m pytest -q tests/test_serverless.py
```

The main tests use `unittest.TestCase` and can also run with `python -m unittest discover -s tests -v`. Pytest is needed for the optional `conftest.py` PostgreSQL regression fixture. Real PostgreSQL tests require `ROOMRENT_TEST_POSTGRES_URL`; running the original workflows against PostgreSQL uses `ROOMRENT_REGRESSION_POSTGRES_URL`. Use dedicated test databases: those tests create and drop temporary schemas. Without these variables, PostgreSQL coverage is skipped or stays on SQLite. Native OCR, fonts and browser dependencies are needed for the full suite.

When adding a feature:

- **New property rule:** put shared validation/calculation in `business.py`, so browser and Telegram paths can use it.
- **New endpoint:** add the route before the static mount, select the correct dependency, and wrap writes in `database(write=True)`.
- **New UI control:** update view/dialog and event dispatch in `static/app.js`; add interface translations in `static/i18n.js`.
- **Schema change:** update both schema files and add an upgrade path for existing databases. `CREATE TABLE IF NOT EXISTS` does not add columns to an existing table. SQLite upgrades currently live in `store.initialize()`; PostgreSQL needs its own explicit upgrade handling where necessary.
- **New table or generated ID:** review `migrate.TABLES`, `postgres.GENERATED`, backup inclusion/exclusion, foreign-key order and migration tests.
- **Billing change:** check draft versus issued behavior, both currencies, boundary dates, replacements, advance credits and payment/deposit history.
- **Bot change:** verify permissions, confirmation/retry behavior and both reception modes as applicable.

This document records the current architecture. It does not imply that every optional integration has been executed or that the full regression suite passed during this documentation review.
