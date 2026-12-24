-- A decision, and what it was about, cannot be rewritten. Until now only the code took care of it.

-- The rules in force when the owner decided. NULL: decided before this column existed, or open.
ALTER TABLE approvals ADD COLUMN decided_policy_version TEXT;

CREATE TRIGGER approvals_stay_decided BEFORE UPDATE ON approvals
WHEN OLD.state <> 'pending'
BEGIN SELECT RAISE(ABORT, 'a decided approval cannot change'); END;

CREATE TRIGGER approvals_keep_their_subject BEFORE UPDATE ON approvals
WHEN NEW.approval_id <> OLD.approval_id OR NEW.subject_kind <> OLD.subject_kind
    OR NEW.subject_id <> OLD.subject_id OR NEW.content_sha256 <> OLD.content_sha256
BEGIN SELECT RAISE(ABORT, 'an approval cannot move to another action'); END;

CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals are kept'); END;

CREATE TRIGGER approvals_start_open BEFORE INSERT ON approvals
WHEN NEW.state <> 'pending'
BEGIN SELECT RAISE(ABORT, 'an approval starts undecided'); END;

CREATE TRIGGER outbox_finished_stays_finished BEFORE UPDATE OF state ON outbox
WHEN OLD.state IN ('sent', 'failed', 'cancelled') AND NEW.state <> OLD.state
BEGIN SELECT RAISE(ABORT, 'a finished action cannot start again'); END;

CREATE TRIGGER outbox_keeps_its_action BEFORE UPDATE ON outbox
WHEN NEW.outbox_id <> OLD.outbox_id OR NEW.idem_key <> OLD.idem_key OR NEW.kind <> OLD.kind
    OR NEW.session_id <> OLD.session_id OR NEW.contact_id <> OLD.contact_id
    OR NEW.recipient_hash <> OLD.recipient_hash OR NEW.request_json <> OLD.request_json
    OR NEW.content_sha256 <> OLD.content_sha256
    OR NEW.requires_approval <> OLD.requires_approval
BEGIN SELECT RAISE(ABORT, 'a stored action cannot become another one'); END;
