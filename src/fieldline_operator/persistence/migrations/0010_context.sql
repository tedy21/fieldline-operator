-- Summaries of older conversation. They only help reading: the messages stay in memory_entries, and
-- a summary of other messages has another hash. Erasing a person erases the content.

CREATE TABLE conversation_summaries (
    seq            INTEGER PRIMARY KEY AUTOINCREMENT,
    summary_id     TEXT NOT NULL UNIQUE,
    contact_id     TEXT NOT NULL REFERENCES contacts (contact_id),
    version        INTEGER NOT NULL,
    first_entry    TEXT NOT NULL,
    last_entry     TEXT NOT NULL,
    messages       INTEGER NOT NULL,
    sources_sha256 TEXT NOT NULL,
    content        TEXT,
    created_at     TEXT NOT NULL,
    UNIQUE (contact_id, sources_sha256)
) STRICT;
CREATE TRIGGER conversation_summaries_only_erase BEFORE UPDATE ON conversation_summaries
WHEN NEW.content IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a summary is written once'); END;

-- What was planned for a model call, beside what the provider reported.
ALTER TABLE model_calls ADD COLUMN context_id TEXT;
ALTER TABLE model_calls ADD COLUMN estimated_input_tokens INTEGER;
ALTER TABLE model_calls ADD COLUMN reserved_output_tokens INTEGER;
