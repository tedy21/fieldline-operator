-- A stopped run stays stopped, whoever stopped it and however far that stop got.

-- `resume` has to finish the stop first: while a run is open, the flag cannot be taken back.
CREATE TRIGGER resume_needs_a_closed_run BEFORE UPDATE OF stopped ON system_state
WHEN OLD.stopped = 1 AND NEW.stopped = 0 AND EXISTS (SELECT 1 FROM runs WHERE state = 'open')
BEGIN SELECT RAISE(ABORT, 'the stopped run is still open'); END;

-- A run that is gone would look like a session that never was a run, and so could go on.
CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs
BEGIN SELECT RAISE(ABORT, 'runs are kept'); END;
