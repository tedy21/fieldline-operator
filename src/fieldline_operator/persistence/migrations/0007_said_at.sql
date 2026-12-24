-- When a person said something, and in which session: arrival alone does not give the order.

ALTER TABLE memory_entries ADD COLUMN said_at TEXT;
ALTER TABLE memory_entries ADD COLUMN said_in TEXT;

-- An event id is unique in its session only. Where two sessions used the same one for this person,
-- the origin stays unknown, and the time of arrival is used.
UPDATE memory_entries SET
    said_at = (SELECT occurred_at FROM inbox
               WHERE event_id = source_ref AND contact_id = subject_id),
    said_in = (SELECT session_id FROM inbox
               WHERE event_id = source_ref AND contact_id = subject_id)
WHERE scope = 'contact' AND source_kind = 'prospect'
  AND (SELECT COUNT(*) FROM inbox WHERE event_id = source_ref AND contact_id = subject_id) = 1;
