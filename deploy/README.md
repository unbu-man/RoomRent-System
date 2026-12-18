# RoomRent serverless deployment (staging first)

No cloud resources are created by these files. Local Docker Compose remains supported
with SQLite and Telegram polling; the serverless mode uses PostgreSQL, request-based
Cloud Run and a single Scheduler job. No permanent meter image storage or external
OCR service is needed. Tenant identity images, existing signed agreements and bank QR images
remain in the private PostgreSQL database (BYTEA), protected by the current account
permissions. New signed agreement uploads and replacements are disabled. Existing
files are not deleted and still use database space. Monitor space and arrange
encrypted backups.

## 1. Prepare a private database

Use a dedicated PostgreSQL database/schema, e.g. Supabase in Singapore, with TLS
(`sslmode=require` or preferably certificate verification) and a least-privilege
database login able to create and own RoomRent tables. For Supabase, **disable the
Data API** for this dedicated project, or use a private non-exposed schema and
explicitly revoke access from public/API roles. Do not expose tables to anonymous
or authenticated PostgREST clients. A transaction pooler URL is acceptable with
prepared statements disabled; keep enough connections for up to two containers.
The free plan has limits and may pause after low activity.

For migration, take a full SQLite backup with accounts using the existing CLI:

```sh
docker compose exec app python -m roomrent.backup create /var/lib/roomrent/migration.sqlite3
docker compose cp app:/var/lib/roomrent/migration.sqlite3 ./migration.sqlite3
```

The owner-facing downloadable backup excludes accounts and is NOT suitable for
preserving credentials. Verify the full snapshot and protect it with restrictive
permissions. Work from a test copy first. Update old SQLite schemas locally before
taking the backup.

Set ROOMRENT_DATABASE_URL securely in your shell (never commit it). On a brand-new
empty PostgreSQL schema, run:

```sh
python -m pip install -r requirements.txt
python -m roomrent.backup verify migration.sqlite3
python -m roomrent.migrate migration.sqlite3
```

The migration runs in one transaction, checks row counts, retains record IDs, and
refuses an existing RoomRent schema. It excludes meter-photo bytes and clears meter
photo references, sessions, pending account codes, and unfinished Telegram flows.
The SQLite source is untouched, so historical meter images remain recoverable from
the original private backup. Existing ID images, agreements, payment QR images,
accounts, password hashes and Telegram links are retained. Keep the same bot token
to preserve links. Verify the source backup and test the target before cutover.
Do not run the old and new systems against different writable copies simultaneously.

## 2. Build and configure Cloud Run

Use the Dockerfile, build an amd64 container, push to your private Artifact Registry,
and substitute the image and PROJECT_ID in cloud-run.yaml. Define the four secrets plus the owner
bootstrap password in Google Secret Manager. Generate independent webhook and
scheduler secrets (e.g. Python secrets.token_urlsafe(32)); never put values in YAML,
chat or Git. Grant the Cloud Run runtime identity only the needed secret access.
Set ROOMRENT_TELEGRAM_CHAT_ID for staff and ROOMRENT_TELEGRAM_INVOICE_CHAT_ID for a separate private invoice group. A blank invoice ID keeps the original single-group routing. Set ROOMRENT_TELEGRAM_STAFF_USERNAME as required. [Rehearse group workflows](../TELEGRAM.md#record-multiple-rooms) before live billing.
Use the Cloud Run HTTPS URL for ROOMRENT_APP_URL (set after the first deployment).
Start with 1 vCPU, 2 GiB, concurrency 2, min instances 0 and max 2; benchmark OCR and
PDF memory/time and adjust. The application MUST be public at the HTTP layer for
Telegram; web routes retain session/CSRF checks, internal endpoints require secrets.
Do not enable public database access.

After reviewing and substituting values, an operator can run:

```sh
gcloud run services replace deploy/cloud-run.yaml --region asia-southeast1
gcloud run services add-iam-policy-binding roomrent --region asia-southeast1 \
  --member=allUsers --role=roles/run.invoker
```

No command here runs automatically. Use a staging service and separate test bot
token first; do not connect production Telegram until you are ready to cut over.

## 3. Configure Telegram and scheduler

Stop old polling before switching the production bot. With the environment variables
ROOMRENT_TELEGRAM_TOKEN, ROOMRENT_WEBHOOK_SECRET and ROOMRENT_APP_URL securely set:

```sh
python -m roomrent.webhook
```

This registers HTTPS /api/telegram/webhook with max_connections=1 so Telegram
updates usually arrive serially, without discarding pending updates. The handler
persists update metadata before processing, serializes handlers using a DB lock,
erases handled payloads, and retains update IDs for seven days. Retry on failure
is bounded (five attempts or 24 hours); private messages retain the existing
10-minute freshness rule. Outbound Telegram messages are at-least-once,
not exactly-once. If a delivery fails permanently, inspect logs (no payloads) and
ask staff to repeat or use /retryinvoice. Meter image bytes are processed in RAM.

Create **one** Cloud Scheduler HTTP job per environment via Cloud Console.
If a job already exists, edit it instead of adding another.
* Cron: `*/5 * * * *` (every five minutes); timezone `Asia/Phnom_Penh`.
* URL: the service's HTTPS URL followed by /api/internal/tick.
* Method POST, body `{}`, headers Content-Type application/json and
  X-RoomRent-Job-Secret containing the scheduler secret.
* Set a 300-second attempt deadline and retry policy. Restrict scheduler job
  configuration visibility to administrators (it contains a secret).

For an existing job, verify the project, region, job name and target URL before
running this schedule-only update. Do not run it against a production job during staging.

```sh
gcloud scheduler jobs update http "$JOB_NAME" \
  --project="$PROJECT_ID" --location="$REGION" \
  --schedule='*/5 * * * *' --time-zone='Asia/Phnom_Penh' \
  --format='value(schedule,timeZone)'
```

Pulling code or redeploying Cloud Run does not change an existing Scheduler job.
This schedule makes 8,640 scheduled calls in 30 days instead of 43,200, excluding
retries. It does not guarantee lower charges. Telegram still calls the webhook
directly on each update. Background work can wait until the next five-minute
tick; failed or queued messages may take longer. Monitor delivery failures,
particularly for time-sensitive private messages.

Tick creates due invoice drafts, dispatches pending notifications, and retries
queued Telegram updates. The existing notification claim and invoice constraints
guard duplicate database records. No Cloud Tasks resource is required in this
small deployment; the PostgreSQL inbox doubles as a durable queue.

## 4. Test and cutover

Confirm HTTPS login and role isolation, 21 rooms, sample OCR and manual corrections,
Khmer PDF rendering, sequential invoice numbers, reports, backup/restore, and
schedule/webhook behavior with a test bot. Verify restart persistence. Compare
source/target record counts and report totals, and protect historical backup.
Set billing alerts and monitor actual usage. The free tier is not a production SLA.

To roll back, stop Scheduler and cloud writes, remove the webhook using Telegram's
deleteWebhook (do not drop queued updates), reconcile any newly confirmed records
from PostgreSQL using a full portable backup, and switch to the local system.
Never blindly restore an old snapshot over new payments.

## Regression tests

Run local tests with `python -m pytest -q`. For PostgreSQL coverage, set
`ROOMRENT_TEST_POSTGRES_URL` and/or `ROOMRENT_REGRESSION_POSTGRES_URL` to a dedicated
**test** database, never production. Run `python -m pytest -q` again; the tests
create and drop unique temporary schemas. The three SQLite-specific migration
tests are skipped in PostgreSQL regression mode. Install requirements-dev.txt
and the Dockerfile's native OCR/Chromium/fonts for the full suite.
