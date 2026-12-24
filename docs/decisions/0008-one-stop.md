# 0008: One stop, whoever asks for it

**Status:** accepted. **Date:** 24 Dec 2026. Replaces the stop and pause part of 0005.

## Context

Decision 0005 made the contract's `stop` final and the owner's `stop` a pause. A review tried every way to
stop, then `resume`. Only the contract's `stop`, and only if it finished, kept the run closed. A `stop` that
was killed half way, could not be read, met a locked database, or came from `fieldline stop` or the `KILL`
file let the old run go on. The guide calls `stop` "the owner's kill switch", so two meanings were a mistake.

## Decision

- **Every stop closes the open run for good**, in the transaction that records the stop. `resume` allows new
  work; only a new `start_session` with a new `run_id` opens a run.
- **The `KILL` file is a stop that has begun.** Whoever looks next completes it: a start, any command, the
  runner's next tick, an event, and always `resume` itself, before it takes the stop back.
- **The database holds the rule too** (migration 6): the stop cannot be taken back while a run is open, and a
  run cannot be deleted. Migration 4 already kept a closed run closed and its actions from starting.
- **Whoever hands an action over holds a file lock** (`write.lock`). A stop waits for it, up to 12 seconds, also
  from another process. If the sender dies, the system frees the lock. Inside it, the sender looks once more
  for a stop and for a closed run.
- **A stop says what is open.** `open_actions` includes actions of any run whose outcome is unknown.
- **Nothing of a closed run becomes ready again**: if a lookup or the owner finds that it never left, it is
  `cancelled`.

## Consequences

- There is no pause any more. To look at something during a run without ending it, do not use `stop`.
- Plain local sessions, which only the simulator and tests open, are not runs. They still wait for `resume`.
- On upgrade, a run that was paused with the old `fieldline stop` is closed.
- `fieldline stop` can take 12 seconds, and ends with code 1 if a request is still out.
