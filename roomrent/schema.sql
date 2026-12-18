PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    floor TEXT CHECK (floor IN ('ground', 'upper')),
    CHECK (length(id) BETWEEN 1 AND 16)
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('identity', 'meter', 'payment_qr')),
    jpg BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    telegram TEXT NOT NULL DEFAULT '',
    identity_number TEXT NOT NULL DEFAULT '',
    identity_photo INTEGER REFERENCES photos,
    bank TEXT NOT NULL DEFAULT '',
    bank_holder TEXT NOT NULL DEFAULT '',
    bank_account TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT '',
    CHECK (length(name) > 0)
);
CREATE TABLE IF NOT EXISTS leases (
    id INTEGER PRIMARY KEY,
    room TEXT NOT NULL REFERENCES rooms,
    tenant INTEGER NOT NULL REFERENCES tenants,
    state TEXT NOT NULL CHECK (state IN ('reserved', 'active', 'closed', 'cancelled')),
    booked_on TEXT NOT NULL,
    start_on TEXT,
    billing_start_on TEXT,
    end_on TEXT,
    billing_day INTEGER CHECK (billing_day BETWEEN 1 AND 31),
    rent INTEGER CHECK (rent >= 0),
    rent_currency TEXT CHECK (rent_currency IN ('USD', 'KHR')),
    deposit INTEGER NOT NULL DEFAULT 0 CHECK (deposit >= 0),
    deposit_currency TEXT NOT NULL DEFAULT 'USD' CHECK (deposit_currency IN ('USD', 'KHR')),
    deposit_on TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS room_current_lease ON leases(room)
    WHERE state IN ('reserved', 'active');
CREATE TABLE IF NOT EXISTS agreement_documents (
    lease INTEGER PRIMARY KEY REFERENCES leases,
    mime TEXT NOT NULL CHECK (mime IN ('image/jpeg', 'application/pdf')),
    content BLOB NOT NULL,
    uploaded_on TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS room_registrations (
    room TEXT PRIMARY KEY REFERENCES rooms,
    tenant INTEGER NOT NULL REFERENCES tenants,
    reported_move_in TEXT,
    reported_deposit INTEGER,
    reported_currency TEXT,
    reported_deposit_on TEXT
);

CREATE TABLE IF NOT EXISTS meters (
    id INTEGER PRIMARY KEY,
    room TEXT NOT NULL REFERENCES rooms,
    kind TEXT NOT NULL CHECK (kind IN ('electricity', 'water')),
    location TEXT NOT NULL,
    offset TEXT NOT NULL DEFAULT '0',
    installed_on TEXT,
    retired_on TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_room_meter ON meters(room, kind)
    WHERE retired_on IS NULL;
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY,
    meter INTEGER NOT NULL REFERENCES meters,
    on_date TEXT NOT NULL,
    value TEXT NOT NULL,
    cumulative TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('daily', 'move_in', 'move_out', 'installed', 'removed')),
    lease INTEGER REFERENCES leases,
    photo INTEGER REFERENCES photos,
    recorded_by TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS daily_meter_reading ON readings(meter, on_date)
    WHERE purpose = 'daily';
CREATE UNIQUE INDEX IF NOT EXISTS lease_boundary_reading ON readings(lease, meter, purpose)
    WHERE purpose IN ('move_in', 'move_out');
CREATE INDEX IF NOT EXISTS meter_history ON readings(meter, on_date, id);
CREATE TABLE IF NOT EXISTS rate_sheets (
    effective_on TEXT PRIMARY KEY,
    rates TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS floor_rent_sheets (
    effective_on TEXT PRIMARY KEY,
    rents TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agreement_fixed_fees (
    lease INTEGER NOT NULL REFERENCES leases,
    effective_on TEXT NOT NULL,
    fees TEXT NOT NULL,
    PRIMARY KEY (lease, effective_on)
);
CREATE TABLE IF NOT EXISTS configuration (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    business_name TEXT NOT NULL DEFAULT 'ផ្ទះជួល',
    address TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    due_days INTEGER CHECK (due_days BETWEEN 0 AND 60),
    billing_day INTEGER CHECK (billing_day BETWEEN 1 AND 31),
    proration TEXT CHECK (proration IN ('daily', 'full')),
    payment_qr INTEGER REFERENCES photos,
    payment_qr_label TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO configuration (id) VALUES (1);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    number INTEGER CHECK (number > 0),
    lease INTEGER NOT NULL REFERENCES leases,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'issued', 'void')),
    issued_on TEXT,
    due_on TEXT,
    snapshot TEXT,
    void_reason TEXT,
    CHECK (period_end >= period_start)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_period_invoice ON invoices(lease, period_start, period_end)
    WHERE status <> 'void';
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice INTEGER NOT NULL REFERENCES invoices,
    amount INTEGER NOT NULL CHECK (amount > 0),
    currency TEXT NOT NULL CHECK (currency IN ('USD', 'KHR')),
    on_date TEXT NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('cash', 'bank', 'deposit')),
    reference TEXT NOT NULL DEFAULT '',
    reversed_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS payment_bank_reference ON payments(reference)
    WHERE reference <> '' AND method = 'bank' AND reversed_reason IS NULL;
CREATE TABLE IF NOT EXISTS settlements (
    id INTEGER PRIMARY KEY,
    lease INTEGER NOT NULL REFERENCES leases,
    kind TEXT NOT NULL CHECK (kind IN ('refund', 'deduction')),
    amount INTEGER NOT NULL CHECK (amount > 0),
    on_date TEXT NOT NULL,
    method TEXT CHECK (method IN ('cash', 'bank')),
    reference TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    invoice INTEGER REFERENCES invoices,
    applied INTEGER REFERENCES payments
);
CREATE UNIQUE INDEX IF NOT EXISTS refund_bank_reference ON settlements(reference)
    WHERE reference <> '' AND kind = 'refund' AND method = 'bank';
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'staff', 'developer')),
    password_salt BLOB,
    password_hash BLOB,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    recovery_hash TEXT,
    recovery_expires INTEGER
);
CREATE TABLE IF NOT EXISTS telegram_account_pairings (
    account_id INTEGER PRIMARY KEY REFERENCES accounts,
    bot_key TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_account_links (
    account_id INTEGER PRIMARY KEY REFERENCES accounts,
    bot_key TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    code_hash TEXT,
    expires_at INTEGER,
    last_requested INTEGER NOT NULL DEFAULT 0,
    UNIQUE(bot_key, chat_id)
);
CREATE TABLE IF NOT EXISTS telegram_staff_groups (
    bot_key TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    PRIMARY KEY(bot_key, chat_id)
);
CREATE TABLE IF NOT EXISTS telegram_bot_settings (
    bot_key TEXT PRIMARY KEY,
    app_origin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_room_records (
    account_id INTEGER PRIMARY KEY REFERENCES telegram_account_links(account_id) ON DELETE CASCADE,
    progress TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_account_creation (
    account_id INTEGER PRIMARY KEY REFERENCES telegram_account_links ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'staff')),
    expires_at INTEGER NOT NULL,
    username TEXT,
    name TEXT
);
CREATE TABLE IF NOT EXISTS telegram_account_deletion (
    account_id INTEGER PRIMARY KEY REFERENCES telegram_account_links(account_id) ON DELETE CASCADE,
    target_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    nonce TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    csrf TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    account_id INTEGER NOT NULL REFERENCES accounts
);
CREATE TABLE IF NOT EXISTS reading_corrections (
    id INTEGER PRIMARY KEY,
    reading INTEGER NOT NULL REFERENCES readings,
    old_value TEXT NOT NULL,
    old_photo INTEGER REFERENCES photos,
    reason TEXT NOT NULL,
    corrected_by TEXT NOT NULL,
    corrected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS move_in_bills (
    lease INTEGER PRIMARY KEY REFERENCES leases,
    issued_on TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    advance INTEGER NOT NULL DEFAULT 0 CHECK (advance >= 0),
    received_on TEXT,
    method TEXT CHECK (method IN ('cash', 'bank')),
    reference TEXT NOT NULL DEFAULT '',
    refund INTEGER NOT NULL DEFAULT 0 CHECK (refund BETWEEN 0 AND advance),
    refunded_on TEXT,
    refund_method TEXT CHECK (refund_method IN ('cash', 'bank')),
    refund_reference TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS move_in_bank_reference ON move_in_bills(reference)
    WHERE method='bank' AND reference<>'';
CREATE UNIQUE INDEX IF NOT EXISTS advance_refund_bank_reference ON move_in_bills(refund_reference)
    WHERE refund_method='bank' AND refund_reference<>'';

CREATE TABLE IF NOT EXISTS staff_tasks (
    id INTEGER PRIMARY KEY,
    room TEXT REFERENCES rooms,
    kind TEXT NOT NULL CHECK (kind IN ('handover', 'clean', 'inspect', 'repair', 'meter', 'other')),
    assignee TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    due_on TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'cancelled')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    completed_by TEXT
);
CREATE INDEX IF NOT EXISTS staff_tasks_state_due ON staff_tasks(state, due_on);
CREATE TABLE IF NOT EXISTS task_notices (
    id INTEGER PRIMARY KEY,
    task INTEGER NOT NULL REFERENCES staff_tasks,
    kind TEXT NOT NULL CHECK (kind IN ('assigned', 'due')),
    next_attempt INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sent', 'failed', 'skipped')),
    UNIQUE(task, kind)
);
CREATE INDEX IF NOT EXISTS task_notices_state_next ON task_notices(state, next_attempt);
CREATE TABLE IF NOT EXISTS meter_requests (
    task INTEGER PRIMARY KEY REFERENCES staff_tasks,
    lease INTEGER NOT NULL REFERENCES leases,
    invoice INTEGER REFERENCES invoices
);
CREATE TABLE IF NOT EXISTS telegram_meter_drafts (
    task INTEGER PRIMARY KEY REFERENCES meter_requests(task) ON DELETE CASCADE,
    collector INTEGER NOT NULL REFERENCES telegram_account_links(account_id) ON DELETE CASCADE,
    bot_key TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    prompt BIGINT,
    progress TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_meter_batches (
    bot_key TEXT NOT NULL,
    chat_id BIGINT NOT NULL,
    collector BIGINT REFERENCES telegram_account_links(account_id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    progress TEXT NOT NULL,
    PRIMARY KEY (bot_key, chat_id)
);
CREATE TABLE IF NOT EXISTS telegram_meter_tests (
    task TEXT PRIMARY KEY,
    collector BIGINT REFERENCES telegram_account_links(account_id) ON DELETE CASCADE,
    bot_key TEXT NOT NULL,
    chat_id BIGINT NOT NULL,
    test_day TEXT NOT NULL,
    prompt BIGINT,
    progress TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice_template (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    monthly_title TEXT NOT NULL DEFAULT 'វិក្កយបត្រលេខ',
    move_in_title TEXT NOT NULL DEFAULT 'វិក្កយបត្រចូលស្នាក់នៅ',
    payment_note TEXT NOT NULL DEFAULT 'បើហួសគិត២០០០៛/ថ្ងៃ'
);
INSERT OR IGNORE INTO invoice_template (id) VALUES (1);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    description TEXT NOT NULL CHECK (length(description) > 0),
    amount INTEGER NOT NULL CHECK (amount > 0),
    currency TEXT NOT NULL CHECK (currency IN ('USD', 'KHR')),
    first_month INTEGER NOT NULL,
    months INTEGER NOT NULL CHECK (months > 0),
    paid_on TEXT,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS telegram_updates (
    bot_key TEXT NOT NULL,
    update_id INTEGER NOT NULL,
    payload TEXT,
    received_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(bot_key, update_id)
);
CREATE TABLE IF NOT EXISTS account_attempts (
    operation TEXT NOT NULL,
    site TEXT NOT NULL,
    window_start INTEGER NOT NULL,
    attempts INTEGER NOT NULL,
    PRIMARY KEY(operation, site)
);
