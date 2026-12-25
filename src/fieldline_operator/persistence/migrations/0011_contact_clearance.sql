-- Nothing leaves to a person whose newest message the owner has not read together with the exact
-- mail. Every message counts from the moment it is stored, before anything has interpreted it.

CREATE TABLE contact_messages (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    address_hash TEXT NOT NULL,
    session_id   TEXT NOT NULL,
    event_id     TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    received_at  TEXT NOT NULL,
    UNIQUE (session_id, event_id)
) STRICT;
CREATE INDEX contact_messages_by_address ON contact_messages (address_hash, seq);
CREATE TRIGGER contact_messages_no_update BEFORE UPDATE ON contact_messages
BEGIN SELECT RAISE(ABORT, 'messages are append-only'); END;
CREATE TRIGGER contact_messages_no_delete BEFORE DELETE ON contact_messages
BEGIN SELECT RAISE(ABORT, 'messages are append-only'); END;

INSERT INTO contact_messages (address_hash, session_id, event_id, sha256, received_at)
SELECT c.address_hash, i.session_id, i.event_id, i.payload_sha256, i.received_at
FROM inbox i JOIN contacts c USING (contact_id)
WHERE i.type <> 'prospect.arrived' OR i.payload_json IS NULL
    OR json_type(i.payload_json, '$.text') = 'text'
    OR json_type(i.payload_json, '$.subject') = 'text'
ORDER BY i.rowid;

-- An approval covers the messages up to this one, and no newer one.
ALTER TABLE approvals ADD COLUMN through_seq INTEGER NOT NULL DEFAULT 0;
-- Set in the last transaction before a request goes out.
ALTER TABLE outbox ADD COLUMN handover_at TEXT;
ALTER TABLE system_state ADD COLUMN reply_review TEXT NOT NULL DEFAULT 'every_reply'
    CHECK (reply_review IN ('every_reply', 'unclear_only'));

-- What the restriction log knows and this database does not: a restored copy, or a lost message.
-- Keyed by address, because the contact may not exist here any more.
CREATE TABLE address_blocks (
    address_hash TEXT NOT NULL,
    ref          TEXT NOT NULL,
    reason       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    lifted_by    TEXT,
    PRIMARY KEY (address_hash, ref)
) STRICT;
CREATE TRIGGER address_blocks_no_delete BEFORE DELETE ON address_blocks
BEGIN SELECT RAISE(ABORT, 'a block is lifted, never deleted'); END;

-- A message whose sender nobody can name. While one is open, nothing is sent to anybody.
CREATE TABLE send_pauses (
    ref        TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    event_id   TEXT NOT NULL,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    lifted_by  TEXT,
    lifted_at  TEXT
) STRICT;
CREATE TRIGGER send_pauses_no_delete BEFORE DELETE ON send_pauses
BEGIN SELECT RAISE(ABORT, 'a pause is lifted, never deleted'); END;
CREATE TRIGGER send_pauses_only_lift BEFORE UPDATE ON send_pauses
WHEN OLD.lifted_by IS NOT NULL OR NEW.lifted_by IS NULL OR NEW.ref <> OLD.ref
BEGIN SELECT RAISE(ABORT, 'a pause can only be lifted, once'); END;

-- What came and has no place in the inbox: other content under a used id, or no valid event.
CREATE TABLE odd_events (
    ref          TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    why          TEXT NOT NULL CHECK (why IN ('conflict', 'refused')),
    type         TEXT NOT NULL,
    payload_text TEXT,
    sha256       TEXT NOT NULL,
    contact_id   TEXT REFERENCES contacts (contact_id),
    received_at  TEXT NOT NULL
) STRICT;
CREATE TRIGGER odd_events_no_delete BEFORE DELETE ON odd_events
BEGIN SELECT RAISE(ABORT, 'what came is kept'); END;

-- How far this database has followed the restriction log. A problem stops every send.
CREATE TABLE restriction_log (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    log_id   TEXT,
    seq      INTEGER NOT NULL DEFAULT 0,
    sha256   TEXT NOT NULL DEFAULT '',
    has_copy INTEGER NOT NULL DEFAULT 0 CHECK (has_copy IN (0, 1)),
    problem  TEXT
) STRICT;
INSERT INTO restriction_log (id, problem) VALUES (1, 'the restriction log was not opened yet');

-- Everything that forbids a send, in one place. Both steps of a send ask it.
CREATE VIEW send_refusals AS
SELECT o.outbox_id, 'the restriction log cannot be trusted' AS reason
FROM outbox o WHERE (SELECT problem FROM restriction_log WHERE id = 1) IS NOT NULL
UNION ALL SELECT o.outbox_id, 'all automated mail is paused'
FROM outbox o WHERE EXISTS (SELECT 1 FROM send_pauses WHERE lifted_by IS NULL)
UNION ALL SELECT o.outbox_id, 'recipient opted out'
FROM outbox o JOIN opt_outs x ON x.address_hash = o.recipient_hash
UNION ALL SELECT o.outbox_id, 'contact is on hold'
FROM outbox o JOIN contact_holds h ON h.address_hash = o.recipient_hash AND h.state = 'open'
UNION ALL SELECT o.outbox_id, 'the address is blocked'
FROM outbox o JOIN address_blocks b
    ON b.address_hash = o.recipient_hash AND b.lifted_by IS NULL
UNION ALL SELECT o.outbox_id, 'approval missing'
FROM outbox o WHERE o.requires_approval = 1 AND NOT EXISTS (
    SELECT 1 FROM approvals a WHERE a.subject_kind = 'outbox' AND a.subject_id = o.outbox_id
        AND a.state = 'granted' AND a.content_sha256 = o.content_sha256)
UNION ALL SELECT o.outbox_id, 'a newer message is not covered by the approval'
FROM outbox o JOIN approvals a ON a.subject_kind = 'outbox' AND a.subject_id = o.outbox_id
WHERE EXISTS (SELECT 1 FROM contact_messages m
    WHERE m.address_hash = o.recipient_hash AND m.seq > a.through_seq)
UNION ALL SELECT o.outbox_id, 'the owner has not read what they wrote'
FROM outbox o
WHERE o.requires_approval = 0
    AND (SELECT reply_review FROM system_state WHERE id = 1) = 'every_reply'
    AND EXISTS (SELECT 1 FROM contact_messages m WHERE m.address_hash = o.recipient_hash)
UNION ALL SELECT o.outbox_id, 'a message of theirs was not processed yet'
FROM outbox o
WHERE o.requires_approval = 0 AND EXISTS (
    SELECT 1 FROM contact_messages m JOIN inbox i USING (session_id, event_id)
    WHERE m.address_hash = o.recipient_hash AND i.status = 'received');
-- A message that was given up has a hold instead, which only the owner ends.

-- The other three reasons have had a guard of their own since the first version.
CREATE TRIGGER outbox_guard_refusals BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'executing' AND EXISTS (
    SELECT 1 FROM send_refusals WHERE outbox_id = NEW.outbox_id
        AND reason NOT IN ('recipient opted out', 'contact is on hold', 'approval missing'))
BEGIN SELECT RAISE(ABORT, 'guard: this may not be sent now'); END;
CREATE TRIGGER outbox_guard_handover BEFORE UPDATE OF handover_at ON outbox
WHEN NEW.handover_at IS NOT NULL AND (
    NEW.state <> 'executing'
    OR OLD.handover_at IS NOT NULL
    OR (SELECT stopped FROM system_state WHERE id = 1) = 1
    OR EXISTS (SELECT 1 FROM runs WHERE session_id = NEW.session_id AND state <> 'open')
    OR EXISTS (SELECT 1 FROM send_refusals WHERE outbox_id = NEW.outbox_id))
BEGIN SELECT RAISE(ABORT, 'guard: this may not leave now'); END;
-- Without this, a sender that skipped the last check would leave no sign of it.
CREATE TRIGGER outbox_guard_sent BEFORE UPDATE OF state ON outbox
WHEN NEW.state = 'sent' AND OLD.state = 'executing' AND NEW.handover_at IS NULL
BEGIN SELECT RAISE(ABORT, 'guard: it was sent without the last check'); END;
