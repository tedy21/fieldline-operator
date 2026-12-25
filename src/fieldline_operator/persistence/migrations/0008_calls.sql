-- A call that a person asked for on a day is a commitment with a date. SQLite cannot widen a CHECK,
-- so the table is built again. Nothing refers to it, and every row keeps its place.

CREATE TABLE schedule_new (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id TEXT NOT NULL UNIQUE,
    dedup_key   TEXT NOT NULL UNIQUE,
    prospect_id TEXT NOT NULL REFERENCES prospects (prospect_id),
    kind        TEXT NOT NULL CHECK (kind IN ('silence', 'requested', 'call')),
    due_at      TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN (
                    'scheduled', 'done', 'cancelled', 'missed', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
INSERT INTO schedule_new SELECT seq, schedule_id, dedup_key, prospect_id, kind, due_at, state,
    attempts, reason, created_at, updated_at FROM schedule;
DROP TABLE schedule;
ALTER TABLE schedule_new RENAME TO schedule;
CREATE INDEX schedule_due ON schedule (state, due_at);
