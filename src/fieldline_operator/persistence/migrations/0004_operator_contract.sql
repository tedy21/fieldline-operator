-- P3: runs opened over the Operator contract, their first answers, and webhook ids already seen.

CREATE TABLE runs (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id       TEXT NOT NULL UNIQUE REFERENCES sessions (session_id),
    -- `stopped`: the stop tool. `ended`: it was over, or the owner ended it. Neither opens again.
    state            TEXT NOT NULL CHECK (state IN ('open', 'stopped', 'ended')),
    client_name      TEXT NOT NULL,
    goal_json        TEXT NOT NULL,
    details_json     TEXT NOT NULL,
    virtual_now      TEXT NOT NULL,
    deadline_at      TEXT,
    world_expires_at TEXT NOT NULL,
    closed_reason    TEXT
) STRICT;
CREATE UNIQUE INDEX one_open_run ON runs (state) WHERE state = 'open';
CREATE TRIGGER runs_stay_closed BEFORE UPDATE OF state ON runs
WHEN OLD.state <> 'open' AND NEW.state <> OLD.state
BEGIN SELECT RAISE(ABORT, 'a closed run cannot open again'); END;

-- The first answer to each start_session (run_id), deliver (event_id) and stop (stop_id).
CREATE TABLE first_answers (
    tool           TEXT NOT NULL,
    session_id     TEXT NOT NULL,
    call_id        TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    answer_json    TEXT NOT NULL,
    at             TEXT NOT NULL,
    PRIMARY KEY (tool, session_id, call_id)
) STRICT;
CREATE TRIGGER first_answers_are_fixed BEFORE UPDATE ON first_answers
BEGIN SELECT RAISE(ABORT, 'the first answer never changes'); END;

-- Real time, in seconds: webhook ids are about the transport, not about the simulated world.
CREATE TABLE webhook_ids (
    webhook_id  TEXT PRIMARY KEY,
    call_sha256 TEXT NOT NULL,
    received_at INTEGER NOT NULL
) STRICT;

-- Second line of defence, like the other guards: no action of a closed run can start.
CREATE TRIGGER outbox_guard_run BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing' AND EXISTS (
    SELECT 1 FROM runs WHERE session_id = NEW.session_id AND state <> 'open')
BEGIN SELECT RAISE(ABORT, 'guard: the run is over'); END;
