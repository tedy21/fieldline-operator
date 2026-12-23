-- P1 foundation schema. Never edit this file once applied: add a new migration.

CREATE TABLE system_state (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    stopped     INTEGER NOT NULL DEFAULT 0 CHECK (stopped IN (0, 1)),
    changed_at  TEXT,
    changed_by  TEXT,
    reason      TEXT
);
INSERT INTO system_state (id, stopped) VALUES (1, 0);

CREATE TABLE sessions (
    session_id  TEXT PRIMARY KEY,
    started_at  TEXT NOT NULL
);

CREATE TABLE contacts (
    contact_id    TEXT PRIMARY KEY,
    address       TEXT NOT NULL,
    address_hash  TEXT NOT NULL UNIQUE,
    name          TEXT,
    created_at    TEXT NOT NULL
);

-- Keyed by address hash, so it outlives the contact record.
CREATE TABLE opt_outs (
    address_hash    TEXT PRIMARY KEY,
    source_event_id TEXT,
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE TRIGGER opt_outs_no_delete BEFORE DELETE ON opt_outs
BEGIN SELECT RAISE(ABORT, 'opt-outs are permanent'); END;
CREATE TRIGGER opt_outs_no_update BEFORE UPDATE ON opt_outs
BEGIN SELECT RAISE(ABORT, 'opt-outs are permanent'); END;

-- An unclear wish: nothing is sent to this address until the owner has read the message.
CREATE TABLE contact_holds (
    hold_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    address_hash    TEXT NOT NULL,
    contact_id      TEXT NOT NULL REFERENCES contacts (contact_id),
    session_id      TEXT NOT NULL,
    source_event_id TEXT,
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'cleared', 'opted_out')),
    decided_by      TEXT,
    decided_at      TEXT
);
CREATE UNIQUE INDEX one_open_hold ON contact_holds (address_hash) WHERE state = 'open';

-- The primary key is what makes intake idempotent. Ids are scoped to a session because
-- two simulated runs may reuse the same event ids.
CREATE TABLE inbox (
    session_id      TEXT NOT NULL REFERENCES sessions (session_id),
    event_id        TEXT NOT NULL,
    type            TEXT NOT NULL,
    payload_json    TEXT,
    payload_sha256  TEXT NOT NULL,
    occurred_at     TEXT,
    received_at     TEXT NOT NULL,
    trace_id        TEXT NOT NULL,
    status          TEXT NOT NULL
        CHECK (status IN ('received', 'processed', 'ignored', 'rejected', 'failed')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    contact_id      TEXT REFERENCES contacts (contact_id),
    finished_at     TEXT,
    last_error      TEXT,
    PRIMARY KEY (session_id, event_id)
);
CREATE INDEX inbox_by_status ON inbox (status, received_at);
CREATE INDEX inbox_by_contact ON inbox (contact_id);

CREATE TABLE registry_entries (
    kind         TEXT NOT NULL,
    entry_id     TEXT NOT NULL,
    version      INTEGER NOT NULL CHECK (version >= 1),
    content_json TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    source       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (kind, entry_id, version)
);

CREATE TABLE registry_changes (
    change_id    TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    entry_id     TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    content_json TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    state        TEXT NOT NULL CHECK (state IN ('pending', 'applied', 'denied')),
    created_at   TEXT NOT NULL,
    UNIQUE (kind, entry_id, base_version, sha256)
);

CREATE TABLE approvals (
    approval_id    TEXT PRIMARY KEY,
    subject_kind   TEXT NOT NULL CHECK (subject_kind IN ('outbox', 'registry_change')),
    subject_id     TEXT NOT NULL,
    rule_id        TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    requested_by   TEXT NOT NULL,
    reason         TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    state          TEXT NOT NULL CHECK (state IN ('pending', 'granted', 'denied', 'cancelled')),
    trace_id       TEXT NOT NULL,
    session_id     TEXT NOT NULL,
    requested_at   TEXT NOT NULL,
    decided_by     TEXT,
    decided_at     TEXT,
    UNIQUE (subject_kind, subject_id)
);
CREATE INDEX approvals_by_state ON approvals (state, requested_at);

CREATE TABLE outbox (
    seq               INTEGER PRIMARY KEY AUTOINCREMENT,
    outbox_id         TEXT NOT NULL UNIQUE,
    idem_key          TEXT NOT NULL UNIQUE,
    session_id        TEXT NOT NULL REFERENCES sessions (session_id),
    kind              TEXT NOT NULL,
    contact_id        TEXT NOT NULL REFERENCES contacts (contact_id),
    recipient_hash    TEXT NOT NULL,
    request_json      TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    requires_approval INTEGER NOT NULL CHECK (requires_approval IN (0, 1)),
    state             TEXT NOT NULL CHECK (state IN
        ('pending', 'approved', 'executing', 'uncertain', 'sent', 'failed', 'cancelled')),
    attempts          INTEGER NOT NULL DEFAULT 0,
    external_ref      TEXT,
    last_reason       TEXT,
    trace_id          TEXT NOT NULL,
    event_id          TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX outbox_by_state ON outbox (state, seq);
CREATE INDEX outbox_by_recipient ON outbox (recipient_hash, state);

-- Second line of defence behind the policy engine: whatever the code above does, a row
-- cannot start sending while stopped, to an opted-out address, or without its approval.
CREATE TRIGGER outbox_guard_stop BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing' AND (SELECT stopped FROM system_state WHERE id = 1) = 1
BEGIN SELECT RAISE(ABORT, 'guard: operator is stopped'); END;
CREATE TRIGGER outbox_guard_opt_out BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing'
    AND EXISTS (SELECT 1 FROM opt_outs WHERE address_hash = NEW.recipient_hash)
BEGIN SELECT RAISE(ABORT, 'guard: recipient opted out'); END;
CREATE TRIGGER outbox_guard_hold BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing' AND EXISTS (
    SELECT 1 FROM contact_holds WHERE address_hash = NEW.recipient_hash AND state = 'open')
BEGIN SELECT RAISE(ABORT, 'guard: contact is on hold'); END;
CREATE TRIGGER outbox_guard_approval BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing' AND NEW.requires_approval = 1
    AND NOT EXISTS (
        SELECT 1 FROM approvals
        WHERE subject_kind = 'outbox' AND subject_id = NEW.outbox_id
            AND state = 'granted' AND content_sha256 = NEW.content_sha256)
BEGIN SELECT RAISE(ABORT, 'guard: approval missing'); END;
CREATE TRIGGER outbox_guard_claimed BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing' AND OLD.state <> 'approved'
BEGIN SELECT RAISE(ABORT, 'guard: only an approved action can be sent'); END;
CREATE TRIGGER outbox_guard_insert BEFORE INSERT ON outbox
WHEN NEW.state NOT IN ('pending', 'approved', 'cancelled')
BEGIN SELECT RAISE(ABORT, 'guard: invalid initial state'); END;

CREATE TABLE owner_notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL,
    subject_id      TEXT NOT NULL,
    message         TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

-- Product facts and approved claims are deliberately not a scope here: they live only in
-- the registry, so nothing a prospect or a model says can become one.
CREATE TABLE memory_entries (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id      TEXT NOT NULL UNIQUE,
    scope         TEXT NOT NULL CHECK (scope IN ('session', 'contact')),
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
CREATE INDEX memory_by_subject ON memory_entries (scope, subject_id, seq);

CREATE TABLE traces (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id     TEXT NOT NULL,
    event_id     TEXT,
    session_id   TEXT NOT NULL,
    at           TEXT NOT NULL,
    component    TEXT NOT NULL,
    action       TEXT NOT NULL,
    result       TEXT NOT NULL,
    reason       TEXT NOT NULL,
    rule_id      TEXT,
    details_json TEXT NOT NULL
);
CREATE INDEX traces_by_trace ON traces (trace_id, seq);
CREATE INDEX traces_by_session ON traces (session_id, seq);
CREATE TRIGGER traces_no_update BEFORE UPDATE ON traces
BEGIN SELECT RAISE(ABORT, 'traces are append-only'); END;
CREATE TRIGGER traces_no_delete BEFORE DELETE ON traces
BEGIN SELECT RAISE(ABORT, 'traces are append-only'); END;

-- Money is stored as whole micro-dollars. A 'reserved' or 'unknown' call counts at its
-- full reservation, so a crash or a timeout can never free budget that was spent.
CREATE TABLE model_calls (
    call_id           TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL,
    agent             TEXT NOT NULL,
    model             TEXT NOT NULL,
    state             TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'rejected', 'unknown')),
    reserved_microusd INTEGER NOT NULL CHECK (reserved_microusd >= 0),
    cost_microusd     INTEGER NOT NULL DEFAULT 0 CHECK (cost_microusd >= 0),
    input_tokens      INTEGER,
    output_tokens     INTEGER,
    trace_id          TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    finished_at       TEXT
);
