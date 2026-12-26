-- Work in a market that somebody else runs: its events, what we did about each, and what we learned.

-- One row per event. `answer_json` is what the caller was told first, and a repeat is told the same.
CREATE TABLE market_cases (
    session_id   TEXT NOT NULL,
    event_id     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    lead_id      TEXT NOT NULL DEFAULT '',
    person_id    TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done')),
    outcome      TEXT NOT NULL DEFAULT '',
    answer_json  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (session_id, event_id)
) STRICT;

-- One row per thing done in the world. It is written before the request leaves, so a restart knows
-- what may have happened. The key also goes to the world, where a repeat changes nothing.
CREATE TABLE market_actions (
    session_id     TEXT NOT NULL,
    action_key     TEXT NOT NULL,
    event_id       TEXT NOT NULL,
    tool           TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    rule           TEXT NOT NULL,
    state          TEXT NOT NULL CHECK (state IN ('leaving', 'not_sent', 'done', 'refused')),
    answer_json    TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (session_id, action_key)
) STRICT;
CREATE TRIGGER market_actions_keep_results BEFORE UPDATE ON market_actions
WHEN OLD.state IN ('done', 'refused')
BEGIN SELECT RAISE(ABORT, 'a finished action does not change'); END;
CREATE TRIGGER market_actions_no_delete BEFORE DELETE ON market_actions
BEGIN SELECT RAISE(ABORT, 'actions are kept'); END;

-- What the world and its people told us, with the source. A newer entry replaces, never overwrites.
CREATE TABLE market_facts (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    subject     TEXT NOT NULL,
    value_json  TEXT NOT NULL,
    source      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    replaced_by INTEGER
) STRICT;
CREATE INDEX market_facts_current ON market_facts (session_id, kind, subject, replaced_by);
CREATE TRIGGER market_facts_keep_opt_outs BEFORE UPDATE ON market_facts
WHEN OLD.kind = 'opt_out'
BEGIN SELECT RAISE(ABORT, 'an opt-out is permanent'); END;
CREATE TRIGGER market_facts_no_delete BEFORE DELETE ON market_facts
BEGIN SELECT RAISE(ABORT, 'facts are replaced, never deleted'); END;
