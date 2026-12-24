-- P2 runtime: the heartbeat, pilots at a delivery channel, forecasts, and two more memory scopes.

-- One row: the last look at the whole pipeline. Other processes read it to see if we are alive.
CREATE TABLE heartbeat (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    beats       INTEGER NOT NULL,
    at          TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('ok', 'needs_owner', 'unhealthy', 'stopped')),
    report_json TEXT NOT NULL
) STRICT;

-- What the delivery channel says about each placed order. `placed` is all we know until it answers.
CREATE TABLE pilots (
    outbox_id   TEXT PRIMARY KEY REFERENCES outbox (outbox_id),
    reference   TEXT NOT NULL,
    product_id  TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN (
                    'placed', 'queued', 'discovering', 'building', 'testing', 'deploying',
                    'live', 'failed', 'missing')),
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    changed_at  TEXT NOT NULL
) STRICT;

-- Written before the outcome is known, scored once after it. Neither half can change later.
CREATE TABLE forecasts (
    prospect_id TEXT PRIMARY KEY REFERENCES prospects (prospect_id),
    product_id  TEXT NOT NULL,
    probability REAL NOT NULL CHECK (probability BETWEEN 0 AND 1),
    basis       TEXT NOT NULL,
    made_at     TEXT NOT NULL,
    won         INTEGER CHECK (won IN (0, 1)),
    score       REAL,
    scored_at   TEXT
) STRICT;
CREATE TRIGGER forecasts_are_fixed BEFORE UPDATE ON forecasts
WHEN OLD.won IS NOT NULL OR NEW.probability <> OLD.probability OR NEW.made_at <> OLD.made_at
BEGIN SELECT RAISE(ABORT, 'a forecast cannot be rewritten'); END;

-- SQLite cannot change a CHECK in place, so the table is copied.
CREATE TABLE memory_entries_new (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id      TEXT NOT NULL UNIQUE,
    scope         TEXT NOT NULL CHECK (scope IN ('session', 'contact', 'work', 'business')),
    subject_id    TEXT NOT NULL,
    source_kind   TEXT NOT NULL,
    source_ref    TEXT NOT NULL,
    trusted       INTEGER NOT NULL CHECK (trusted IN (0, 1)),
    content       TEXT,
    created_at    TEXT NOT NULL,
    expires_at    TEXT,
    superseded_by TEXT,
    forgotten_at  TEXT
);
INSERT INTO memory_entries_new
SELECT seq, entry_id, scope, subject_id, source_kind, source_ref, trusted, content, created_at,
       expires_at, superseded_by, forgotten_at
FROM memory_entries;
DROP TABLE memory_entries;
ALTER TABLE memory_entries_new RENAME TO memory_entries;
CREATE INDEX memory_by_subject ON memory_entries (scope, subject_id, seq);
