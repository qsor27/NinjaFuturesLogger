-- migrations/013_virtual_targets.sql
-- Virtual profit targets: per-instrument settings, per-position-per-target outcomes,
-- and sparse manual overrides for ambiguous outcomes.

CREATE TABLE IF NOT EXISTS virtual_target_settings (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    account                     TEXT    NOT NULL,
    instrument                  TEXT    NOT NULL,
    enabled                     INTEGER NOT NULL DEFAULT 0,
    target_distances_pts        TEXT    NOT NULL DEFAULT '[]',
    be_offset_pts               REAL    NOT NULL DEFAULT 0.0,
    watch_window_mode           TEXT    NOT NULL DEFAULT 'session_end',
    trailing_mode               TEXT    NOT NULL DEFAULT 'none',
    ambiguous_policy            TEXT    NOT NULL DEFAULT 'conservative',
    runner_contracts            REAL    NOT NULL DEFAULT 1.0,
    runner_commission_per_side  REAL    NOT NULL DEFAULT 0.0,
    settings_revision           INTEGER NOT NULL DEFAULT 1,
    updated_at                  TEXT    NOT NULL,
    UNIQUE(account, instrument)
);

CREATE TABLE IF NOT EXISTS target_outcomes (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    account              TEXT    NOT NULL,
    instrument           TEXT    NOT NULL,
    entry_execution_id   TEXT    NOT NULL,
    target_n             INTEGER NOT NULL,
    target_price         REAL    NOT NULL,
    status               TEXT    NOT NULL,
    hit_phase            INTEGER,
    hit_time             TEXT,
    bar_resolution_secs  INTEGER NOT NULL DEFAULT 60,
    runner_pnl_if_hit    REAL    NOT NULL DEFAULT 0.0,
    runner_pnl_if_miss   REAL    NOT NULL DEFAULT 0.0,
    settings_revision    INTEGER NOT NULL,
    computed_at          TEXT    NOT NULL,
    UNIQUE(account, instrument, entry_execution_id, target_n)
);

CREATE INDEX IF NOT EXISTS idx_target_outcomes_status
    ON target_outcomes(status);
CREATE INDEX IF NOT EXISTS idx_target_outcomes_acct_inst
    ON target_outcomes(account, instrument);

CREATE TABLE IF NOT EXISTS virtual_target_overrides (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account             TEXT    NOT NULL,
    instrument          TEXT    NOT NULL,
    entry_execution_id  TEXT    NOT NULL,
    target_n            INTEGER NOT NULL,
    resolved_as         TEXT    NOT NULL,
    resolved_at         TEXT    NOT NULL,
    resolved_by         TEXT    NOT NULL DEFAULT 'user',
    UNIQUE(account, instrument, entry_execution_id, target_n)
);
