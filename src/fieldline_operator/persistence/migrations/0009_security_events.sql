-- What looked like an attack, and what was refused. Categories and ids only, never anybody's words.

CREATE TABLE security_events (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    security_id TEXT NOT NULL UNIQUE,
    dedup_key   TEXT NOT NULL UNIQUE,
    at          TEXT NOT NULL,
    level       TEXT NOT NULL CHECK (level IN ('SAFE', 'SUSPICIOUS', 'ESCALATED', 'BLOCKED')),
    source      TEXT NOT NULL,
    category    TEXT NOT NULL,
    specialist  TEXT NOT NULL,
    enforcement TEXT NOT NULL,
    owner       TEXT NOT NULL CHECK (owner IN (
                    'not_needed', 'sent', 'already_told', 'told_otherwise')),
    subject     TEXT NOT NULL,
    trace_id    TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    event_id    TEXT
) STRICT;
CREATE INDEX security_events_subject ON security_events (subject);
CREATE TRIGGER security_events_no_update BEFORE UPDATE ON security_events
BEGIN SELECT RAISE(ABORT, 'security events are kept as they were'); END;
CREATE TRIGGER security_events_no_delete BEFORE DELETE ON security_events
BEGIN SELECT RAISE(ABORT, 'security events are kept'); END;
