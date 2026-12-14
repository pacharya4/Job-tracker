-- Job Application Tracker — SQLite Schema
-- Run via: python setup_db.py

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Tracks sync state for resumable ingestion (singleton row)
CREATE TABLE IF NOT EXISTS sync_state (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    last_history_id TEXT,
    last_sync_at    TEXT,
    backfill_done   INTEGER DEFAULT 0
);

-- Insert the singleton row if it doesn't exist
INSERT OR IGNORE INTO sync_state (id) VALUES (1);

-- Core application records
CREATE TABLE IF NOT EXISTS applications (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    company             TEXT NOT NULL,
    role                TEXT,
    location            TEXT,
    job_id              TEXT,
    status              TEXT NOT NULL DEFAULT 'application_received',
    action_required     TEXT,
    deadline            TEXT,
    recruiter           TEXT,
    relevant_links      TEXT DEFAULT '[]',
    summary             TEXT,
    confidence          REAL,
    needs_review        INTEGER DEFAULT 0,
    manual_lock         INTEGER DEFAULT 0,
    gmail_thread_id     TEXT,
    created_at          TEXT DEFAULT (datetime('now')),
    updated_at          TEXT DEFAULT (datetime('now')),
    UNIQUE(gmail_thread_id)
);

CREATE INDEX IF NOT EXISTS idx_app_company_role ON applications(company, role);
CREATE INDEX IF NOT EXISTS idx_app_status ON applications(status);
CREATE INDEX IF NOT EXISTS idx_app_needs_review ON applications(needs_review);
CREATE INDEX IF NOT EXISTS idx_app_job_id ON applications(job_id);

-- Every email event (immutable audit log)
CREATE TABLE IF NOT EXISTS email_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id      INTEGER REFERENCES applications(id),
    gmail_message_id    TEXT UNIQUE NOT NULL,
    gmail_thread_id     TEXT NOT NULL,
    subject             TEXT,
    sender              TEXT,
    received_at         TEXT,
    category            TEXT NOT NULL,
    extracted_data      TEXT,
    email_snippet       TEXT,
    confidence          REAL,
    llm_model           TEXT,
    llm_tokens_used     INTEGER,
    processing_status   TEXT DEFAULT 'pending',
    error_message       TEXT,
    created_at          TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_events_msg_id ON email_events(gmail_message_id);
CREATE INDEX IF NOT EXISTS idx_events_thread_id ON email_events(gmail_thread_id);
CREATE INDEX IF NOT EXISTS idx_events_app_id ON email_events(application_id);

-- Manual edits audit trail
CREATE TABLE IF NOT EXISTS manual_edits (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id  INTEGER NOT NULL REFERENCES applications(id),
    field_name      TEXT NOT NULL,
    old_value       TEXT,
    new_value       TEXT,
    edited_at       TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_edits_app_id ON manual_edits(application_id);
