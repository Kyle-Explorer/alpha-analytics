PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Retention: application code must never DELETE from tokens; use offline=1 to hide.
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alpha_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    name TEXT,
    chain_id TEXT NOT NULL,
    chain_name TEXT,
    contract_address TEXT NOT NULL,
    listing_time INTEGER,
    alpha_listed_at TEXT,
    spot_listed_at TEXT,
    futures_listed_at TEXT,
    offline INTEGER DEFAULT 0,
    source_type TEXT NOT NULL DEFAULT 'alpha',
    is_stock INTEGER DEFAULT 0,
    is_manual INTEGER DEFAULT 0,
    tier INTEGER NOT NULL DEFAULT 1,
    tier_locked INTEGER DEFAULT 0,
    collect_interval_minutes INTEGER,
    last_collected_at TEXT,
    tier_updated_at TEXT,
    spot_pair TEXT,
    spot_source_kind TEXT,
    market_cap_rank INTEGER,
    is_spot_only INTEGER DEFAULT 0,
    graduated_spot INTEGER DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(chain_id, contract_address)
);

CREATE INDEX IF NOT EXISTS idx_tokens_symbol ON tokens(symbol);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    price REAL,
    holders INTEGER,
    top10_pct REAL,
    dev_pct REAL,
    smart_money_pct REAL,
    kol_pct REAL,
    pro_pct REAL,
    kol_holders INTEGER,
    kyc_holder_count INTEGER,
    liquidity REAL,
    volume_24h REAL,
    market_cap REAL,
    fdv REAL,
    circulation_rate REAL,
    percent_change_24h REAL,
    mul_point INTEGER,
    listing_cex INTEGER DEFAULT 0,
    online_tge INTEGER DEFAULT 0,
    online_airdrop INTEGER DEFAULT 0,
    has_futures INTEGER DEFAULT 0,
    funding_rate REAL,
    last_funding_rate REAL,
    funding_interval_hours INTEGER,
    next_funding_time TEXT,
    futures_open_interest REAL,
    futures_ls_account_ratio REAL,
    futures_ls_position_ratio REAL,
    snapshot_source TEXT,
    futures_provenance TEXT,
    UNIQUE(token_id, captured_at)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_token_time ON snapshots(token_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    event_time TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'auto',
    metadata_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_events_token_time ON events(token_id, event_time DESC);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);

CREATE TABLE IF NOT EXISTS watchlist (
    token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS harvest_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    scored_at TEXT NOT NULL,
    harvest_score REAL NOT NULL,
    phase TEXT NOT NULL,
    short_risk INTEGER DEFAULT 0,
    details_json TEXT,
    UNIQUE(token_id, scored_at)
);

CREATE INDEX IF NOT EXISTS idx_harvest_scores_time ON harvest_scores(scored_at DESC, harvest_score DESC);

CREATE TABLE IF NOT EXISTS latest_harvest_scores (
    token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
    scored_at TEXT NOT NULL,
    harvest_score REAL NOT NULL,
    phase TEXT NOT NULL,
    short_risk INTEGER DEFAULT 0,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS futures_probability_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    scored_at TEXT NOT NULL,
    probability_score REAL NOT NULL,
    probability_level TEXT NOT NULL,
    features_json TEXT,
    weights_json TEXT,
    weights_version TEXT,
    details_json TEXT,
    score_explain_json TEXT,
    UNIQUE(token_id, scored_at)
);

CREATE INDEX IF NOT EXISTS idx_futures_prob_time ON futures_probability_scores(scored_at DESC, probability_score DESC);

CREATE TABLE IF NOT EXISTS latest_futures_probability_scores (
    token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
    scored_at TEXT NOT NULL,
    probability_score REAL NOT NULL,
    probability_level TEXT NOT NULL,
    features_json TEXT,
    weights_version TEXT,
    details_json TEXT,
    score_explain_json TEXT
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS token_lifecycle_reasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL UNIQUE REFERENCES tokens(id) ON DELETE CASCADE,
    reason_type TEXT NOT NULL,
    reason_label TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'medium',
    evidence_source TEXT,
    evidence_url TEXT,
    evidence_title TEXT,
    related_token_id INTEGER REFERENCES tokens(id),
    details_json TEXT,
    resolved_at TEXT NOT NULL,
    resolved_by TEXT NOT NULL DEFAULT 'auto'
);

CREATE INDEX IF NOT EXISTS idx_lifecycle_reason_type ON token_lifecycle_reasons(reason_type);

CREATE TABLE IF NOT EXISTS binance_announcement_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    release_time TEXT,
    url TEXT,
    catalog_name TEXT,
    raw_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_announcement_release ON binance_announcement_cache(release_time DESC);

CREATE TABLE IF NOT EXISTS spot_universe_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT,
    source_kind TEXT NOT NULL,
    market_cap REAL,
    market_cap_rank INTEGER,
    spot_pair TEXT NOT NULL DEFAULT '',
    chain_id TEXT,
    contract_address TEXT,
    token_id INTEGER REFERENCES tokens(id),
    announcement_code TEXT,
    announcement_title TEXT,
    announcement_url TEXT,
    listing_time TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    skip_reason TEXT,
    last_checked_at TEXT,
    next_check_at TEXT,
    details_json TEXT,
    UNIQUE(symbol, source_kind, spot_pair)
);

CREATE INDEX IF NOT EXISTS idx_spot_universe_status ON spot_universe_candidates(status, source_kind);

CREATE TABLE IF NOT EXISTS spot_klines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    interval TEXT NOT NULL DEFAULT '1h',
    open_time TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume REAL,
    UNIQUE(token_id, interval, open_time)
);

CREATE INDEX IF NOT EXISTS idx_spot_klines_token_time ON spot_klines(token_id, open_time ASC);

CREATE TABLE IF NOT EXISTS token_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_token_notes_token ON token_notes(token_id, created_at DESC);

CREATE TABLE IF NOT EXISTS note_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id INTEGER REFERENCES token_notes(id) ON DELETE SET NULL,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    condition_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    trigger_mode TEXT NOT NULL DEFAULT 'recurring',
    cooldown_hours REAL NOT NULL DEFAULT 12,
    last_triggered_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_note_reminders_active ON note_reminders(status, token_id);

CREATE TABLE IF NOT EXISTS note_reminder_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reminder_id INTEGER NOT NULL REFERENCES note_reminders(id) ON DELETE CASCADE,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    triggered_at TEXT NOT NULL,
    current_value REAL,
    baseline_value REAL,
    delta_value REAL,
    email_sent INTEGER DEFAULT 0,
    details_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_note_reminder_events_reminder ON note_reminder_events(reminder_id, triggered_at DESC);

CREATE TABLE IF NOT EXISTS ahr999_daily (
    date TEXT PRIMARY KEY,
    btc_close REAL NOT NULL,
    btc_ma200 REAL,
    btc_gma200 REAL,
    growth_value REAL,
    ahr999 REAL,
    formula_version TEXT NOT NULL DEFAULT 'v1',
    source TEXT NOT NULL DEFAULT 'binance',
    coinglass_ahr999 REAL,
    calibration_delta REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_ahr999_daily_date ON ahr999_daily(date DESC);

CREATE TABLE IF NOT EXISTS ahr999_turning_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL UNIQUE,
    date_precision TEXT NOT NULL DEFAULT 'day',
    point_type TEXT NOT NULL,
    is_extreme INTEGER NOT NULL DEFAULT 0,
    ahr999 REAL,
    btc_price REAL,
    btc_price_date TEXT,
    related_btc_price REAL,
    related_btc_date TEXT,
    ahr999_btc_ratio REAL,
    note TEXT,
    source TEXT NOT NULL DEFAULT 'manual_import',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_ahr999_turning_points_date ON ahr999_turning_points(date DESC);

CREATE TABLE IF NOT EXISTS ahr999_turning_point_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    point_type TEXT NOT NULL,
    ahr999 REAL,
    btc_price REAL,
    score REAL,
    reason_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(date, point_type)
);

CREATE INDEX IF NOT EXISTS idx_ahr999_candidates_status ON ahr999_turning_point_candidates(status, date DESC);
