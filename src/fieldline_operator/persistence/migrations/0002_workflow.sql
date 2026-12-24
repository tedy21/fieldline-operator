-- P2: prospects, agent tasks, handoffs, the scheduler, and what each outbound action was for.

ALTER TABLE model_calls ADD COLUMN task_id TEXT;

CREATE TABLE prospects (
    prospect_id         TEXT PRIMARY KEY,
    session_id          TEXT NOT NULL REFERENCES sessions (session_id),
    contact_id          TEXT NOT NULL REFERENCES contacts (contact_id),
    state               TEXT NOT NULL CHECK (state IN (
                            'NEW', 'CONTACTED', 'ENGAGED', 'QUALIFICATION_PENDING', 'QUALIFIED',
                            'SOLUTION_PROPOSED', 'AWAITING_APPROVAL', 'FOLLOW_UP_PENDING',
                            'PILOT_PROPOSED', 'WON', 'LOST', 'NURTURE', 'OPTED_OUT')),
    -- The furthest offer that was really delivered, which is not the same as the state.
    offer               TEXT NOT NULL DEFAULT 'none' CHECK (offer IN ('none', 'solution', 'pilot')),
    product_id          TEXT,
    profile_json        TEXT,
    profile_event_id    TEXT,
    profile_at          TEXT,
    qualification_json  TEXT,
    solution_json       TEXT,
    open_questions_json TEXT NOT NULL DEFAULT '[]',
    asked_json          TEXT NOT NULL DEFAULT '[]',
    follow_ups          INTEGER NOT NULL DEFAULT 0,
    wants_call          INTEGER NOT NULL DEFAULT 0 CHECK (wants_call IN (0, 1)),
    outcome_reason      TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    UNIQUE (session_id, contact_id)
) STRICT;

CREATE TABLE workflow_transitions (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    prospect_id TEXT NOT NULL REFERENCES prospects (prospect_id),
    from_state  TEXT NOT NULL,
    to_state    TEXT NOT NULL,
    reason      TEXT NOT NULL,
    trace_id    TEXT NOT NULL,
    at          TEXT NOT NULL
) STRICT;
CREATE INDEX workflow_transitions_prospect ON workflow_transitions (prospect_id, seq);

CREATE TABLE tasks (
    seq            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        TEXT NOT NULL UNIQUE,
    dedup_key      TEXT NOT NULL UNIQUE,
    session_id     TEXT NOT NULL REFERENCES sessions (session_id),
    prospect_id    TEXT NOT NULL REFERENCES prospects (prospect_id),
    parent_task_id TEXT REFERENCES tasks (task_id),
    depth          INTEGER NOT NULL DEFAULT 0 CHECK (depth BETWEEN 0 AND 3),
    agent          TEXT NOT NULL,
    kind           TEXT NOT NULL,
    input_json     TEXT,
    output_json    TEXT,
    help_json      TEXT NOT NULL DEFAULT '[]',
    help_rounds    INTEGER NOT NULL DEFAULT 0,
    -- answered: the agent's valid answer is stored, its effects are not applied yet.
    state          TEXT NOT NULL CHECK (state IN (
                       'pending', 'running', 'answered', 'waiting', 'done', 'failed', 'cancelled')),
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT,
    trace_id       TEXT NOT NULL,
    event_id       TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
) STRICT;
CREATE INDEX tasks_open ON tasks (state, seq);
CREATE INDEX tasks_prospect ON tasks (prospect_id, seq);
CREATE INDEX tasks_parent ON tasks (parent_task_id);

CREATE TRIGGER tasks_finished_stay_finished BEFORE UPDATE OF state ON tasks
WHEN OLD.state IN ('done', 'failed', 'cancelled') AND NEW.state <> OLD.state
BEGIN SELECT RAISE(ABORT, 'a finished task cannot run again'); END;

-- Every assignment, delegation, answer, failure and refusal between the orchestrator and agents.
CREATE TABLE handoffs (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    prospect_id TEXT NOT NULL REFERENCES prospects (prospect_id),
    task_id     TEXT NOT NULL REFERENCES tasks (task_id),
    child_id    TEXT REFERENCES tasks (task_id),
    from_agent  TEXT NOT NULL,
    to_agent    TEXT NOT NULL,
    type        TEXT NOT NULL CHECK (type IN (
                    'assigned', 'result', 'failure', 'delegated', 'refused')),
    detail      TEXT NOT NULL,
    trace_id    TEXT NOT NULL,
    at          TEXT NOT NULL
) STRICT;
CREATE INDEX handoffs_task ON handoffs (task_id, seq);

-- Which context each attempt was given: ids, sources and hashes, never the text.
CREATE TABLE task_contexts (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    context_id      TEXT NOT NULL UNIQUE,
    task_id         TEXT NOT NULL REFERENCES tasks (task_id),
    prospect_id     TEXT NOT NULL REFERENCES prospects (prospect_id),
    attempt         INTEGER NOT NULL,
    help_round      INTEGER NOT NULL,
    manifest_json   TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    at              TEXT NOT NULL
) STRICT;
CREATE INDEX task_contexts_task ON task_contexts (task_id, seq);
CREATE TRIGGER task_contexts_no_delete BEFORE DELETE ON task_contexts
BEGIN SELECT RAISE(ABORT, 'context records are append-only'); END;
-- The one allowed change is erasure: a hash of a short message can be guessed.
CREATE TRIGGER task_contexts_only_erase BEFORE UPDATE ON task_contexts
WHEN NEW.manifest_json <> '{"erased":true}' OR NEW.task_id <> OLD.task_id
BEGIN SELECT RAISE(ABORT, 'context records are append-only'); END;

CREATE TABLE schedule (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id TEXT NOT NULL UNIQUE,
    dedup_key   TEXT NOT NULL UNIQUE,
    prospect_id TEXT NOT NULL REFERENCES prospects (prospect_id),
    kind        TEXT NOT NULL CHECK (kind IN ('silence', 'requested')),
    due_at      TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN (
                    'scheduled', 'done', 'cancelled', 'missed', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE INDEX schedule_due ON schedule (state, due_at);

CREATE TABLE prospect_actions (
    outbox_id   TEXT PRIMARY KEY REFERENCES outbox (outbox_id),
    prospect_id TEXT NOT NULL REFERENCES prospects (prospect_id),
    purpose     TEXT NOT NULL,
    details_json TEXT NOT NULL,
    settled     INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1))
) STRICT;
CREATE INDEX prospect_actions_open ON prospect_actions (settled);

CREATE TRIGGER workflow_transitions_no_update BEFORE UPDATE ON workflow_transitions
BEGIN SELECT RAISE(ABORT, 'transitions are append-only'); END;
CREATE TRIGGER workflow_transitions_no_delete BEFORE DELETE ON workflow_transitions
BEGIN SELECT RAISE(ABORT, 'transitions are append-only'); END;
CREATE TRIGGER handoffs_no_update BEFORE UPDATE ON handoffs
BEGIN SELECT RAISE(ABORT, 'handoffs are append-only'); END;
CREATE TRIGGER handoffs_no_delete BEFORE DELETE ON handoffs
BEGIN SELECT RAISE(ABORT, 'handoffs are append-only'); END;
