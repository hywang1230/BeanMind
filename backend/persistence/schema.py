"""SQLite v5 schema. The app_* tables survive all projection rebuilds."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS proj_meta (
    key            TEXT PRIMARY KEY,
    value          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proj_files (
    rel_path       TEXT PRIMARY KEY,
    mtime_ns       INTEGER NOT NULL,
    size_bytes     INTEGER NOT NULL,
    sha256         TEXT NOT NULL,
    indexed_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proj_commodities (
    code           TEXT PRIMARY KEY,
    precision      INTEGER NOT NULL DEFAULT 2,
    source_file    TEXT NOT NULL,
    source_lineno  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS proj_accounts (
    name                  TEXT PRIMARY KEY,
    root_type             TEXT NOT NULL,
    parent_name           TEXT,
    depth                 INTEGER NOT NULL,
    alias                 TEXT,
    kind                  TEXT,
    currencies_json       TEXT NOT NULL DEFAULT '[]',
    open_date             TEXT NOT NULL,
    close_date            TEXT,
    credit_limit_dec      TEXT,
    credit_limit_currency TEXT,
    statement_day         INTEGER,
    due_day               INTEGER,
    sort_order            INTEGER NOT NULL DEFAULT 100,
    meta_json             TEXT NOT NULL DEFAULT '{}',
    source_file           TEXT NOT NULL,
    source_lineno         INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_proj_accounts_root_dates ON proj_accounts(root_type, open_date, close_date, sort_order);

CREATE TABLE IF NOT EXISTS proj_transactions (
    id                 TEXT PRIMARY KEY,
    tx_date            TEXT NOT NULL,
    flag               TEXT NOT NULL,
    tx_kind            TEXT NOT NULL,
    is_complex         INTEGER NOT NULL DEFAULT 0,
    payee              TEXT,
    narration          TEXT NOT NULL DEFAULT '',
    recurring_rule_id  TEXT,
    scheduled_date     TEXT,
    search_text        TEXT NOT NULL DEFAULT '',
    meta_json          TEXT NOT NULL DEFAULT '{}',
    source_file        TEXT NOT NULL,
    source_lineno      INTEGER NOT NULL,
    source_endline     INTEGER NOT NULL,
    content_hash       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_proj_tx_cursor ON proj_transactions(tx_date DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_proj_tx_kind_date ON proj_transactions(tx_kind, tx_date DESC);
CREATE INDEX IF NOT EXISTS idx_proj_tx_flag_date ON proj_transactions(flag, tx_date DESC);
CREATE INDEX IF NOT EXISTS idx_proj_tx_payee ON proj_transactions(payee) WHERE payee IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_proj_tx_recurring_key ON proj_transactions(recurring_rule_id, scheduled_date) WHERE recurring_rule_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_proj_tx_source ON proj_transactions(source_file, source_lineno);

CREATE TABLE IF NOT EXISTS proj_postings (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id     TEXT NOT NULL REFERENCES proj_transactions(id) ON DELETE CASCADE,
    seq                INTEGER NOT NULL,
    account            TEXT NOT NULL,
    root_type          TEXT NOT NULL,
    amount_dec         TEXT NOT NULL,
    amount_scaled_int  INTEGER,
    currency           TEXT NOT NULL,
    cost_dec           TEXT,
    cost_currency      TEXT,
    price_dec          TEXT,
    total_price_dec    TEXT,
    price_currency     TEXT,
    flag               TEXT,
    UNIQUE(transaction_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_proj_postings_account_tx ON proj_postings(account, transaction_id);
CREATE INDEX IF NOT EXISTS idx_proj_postings_root_curr ON proj_postings(root_type, currency);
CREATE INDEX IF NOT EXISTS idx_proj_postings_amount ON proj_postings(currency, amount_scaled_int);

CREATE TABLE IF NOT EXISTS proj_tags (
    transaction_id TEXT NOT NULL REFERENCES proj_transactions(id) ON DELETE CASCADE,
    tag            TEXT NOT NULL,
    PRIMARY KEY (tag, transaction_id)
);
CREATE INDEX IF NOT EXISTS idx_proj_tags_tx ON proj_tags(transaction_id);

CREATE TABLE IF NOT EXISTS proj_links (
    transaction_id TEXT NOT NULL REFERENCES proj_transactions(id) ON DELETE CASCADE,
    link           TEXT NOT NULL,
    PRIMARY KEY (link, transaction_id)
);
CREATE INDEX IF NOT EXISTS idx_proj_links_tx ON proj_links(transaction_id);

CREATE TABLE IF NOT EXISTS proj_prices (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    price_date     TEXT NOT NULL,
    base_currency  TEXT NOT NULL,
    quote_currency TEXT NOT NULL,
    rate_dec       TEXT NOT NULL,
    source_file    TEXT NOT NULL,
    source_lineno  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_proj_prices_pair_date ON proj_prices(base_currency, quote_currency, price_date DESC);

CREATE TABLE IF NOT EXISTS proj_assertions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    assert_date    TEXT NOT NULL,
    account        TEXT NOT NULL,
    amount_dec     TEXT NOT NULL,
    currency       TEXT NOT NULL,
    has_pad        INTEGER NOT NULL DEFAULT 0,
    source_file    TEXT NOT NULL,
    source_lineno  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_proj_assertions_acc_date ON proj_assertions(account, assert_date DESC);


CREATE TABLE IF NOT EXISTS app_currencies (
    code           TEXT PRIMARY KEY,
    display_name   TEXT NOT NULL,
    symbol         TEXT NOT NULL,
    is_enabled     INTEGER NOT NULL DEFAULT 1,
    sort_order     INTEGER NOT NULL DEFAULT 100,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS app_tag_labels (
    kind           TEXT NOT NULL,
    slug           TEXT NOT NULL,
    display_name   TEXT NOT NULL,
    color          TEXT,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (kind, slug)
);


CREATE TABLE IF NOT EXISTS app_write_operations (
    operation_id   TEXT PRIMARY KEY,
    op_type        TEXT NOT NULL,
    state          TEXT NOT NULL,
    result_id      TEXT,
    error_code     TEXT,
    error_message  TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS app_monthly_budgets (
    year_month       TEXT PRIMARY KEY,
    total_amount_dec TEXT,
    currency         TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_monthly_budget_items (
    id                    TEXT PRIMARY KEY,
    year_month            TEXT NOT NULL REFERENCES app_monthly_budgets(year_month) ON DELETE CASCADE,
    name                  TEXT NOT NULL,
    account_patterns_json TEXT NOT NULL,
    amount_dec            TEXT NOT NULL,
    display_order         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_app_budget_items_month ON app_monthly_budget_items(year_month, display_order);


CREATE TABLE IF NOT EXISTS app_recurring_rules (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    mode           TEXT NOT NULL,
    tx_kind        TEXT NOT NULL,
    payload_json   TEXT NOT NULL,
    frequency      TEXT NOT NULL,
    interval_val   INTEGER NOT NULL DEFAULT 1,
    day_of_month   INTEGER,
    day_of_week    INTEGER,
    days_of_month_json TEXT,
    days_of_week_json  TEXT,
    start_date     TEXT NOT NULL,
    end_date       TEXT,
    next_run_date  TEXT,
    is_active      INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_recurring_runs (
    id             TEXT PRIMARY KEY,
    rule_id        TEXT REFERENCES app_recurring_rules(id) ON DELETE SET NULL,
    rule_name_snap TEXT NOT NULL,
    scheduled_date TEXT NOT NULL,
    status         TEXT NOT NULL,
    transaction_id TEXT,
    error_message  TEXT,
    executed_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_app_rec_runs_active ON app_recurring_runs(rule_id, scheduled_date) WHERE rule_id IS NOT NULL;


CREATE TABLE IF NOT EXISTS app_templates (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    icon           TEXT,
    tx_kind        TEXT NOT NULL,
    payload_json   TEXT NOT NULL,
    is_pinned      INTEGER NOT NULL DEFAULT 0,
    use_count      INTEGER NOT NULL DEFAULT 0,
    sort_order     INTEGER NOT NULL DEFAULT 100,
    created_at     TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS app_preferences (
    key            TEXT PRIMARY KEY,
    value          TEXT NOT NULL
);
"""
