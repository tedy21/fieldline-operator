# 0004: How the runtime starts work

**Status:** accepted. **Date:** 24 Dec 2026.

## Context

`fieldline serve` stored events, but only the simulator and tests ran the agents. Follow-ups never came
due, and an approved order had nowhere to go.

## Decision

- **One background thread beside the endpoint**, in the same process. `deliver` stores and wakes it. A
  queue or a second service would add a failure mode and no benefit for one operator.
- **A tick as well as a wake-up.** The owner's commands are other processes, and time passes silently.
  Each tick starts with a cheap read, so an idle operator writes nothing.
- **A separate, slower heartbeat** for what needs repair. It takes the same lock as the work loop, so a
  `running` task it sees is certainly abandoned.
- **An action that could not leave waits for the next heartbeat**, instead of using up its attempts at
  once. After an error in the loop itself, the runner waits longer each time.
- **An owner's correction only takes a claim away.** It can never allow something new, so a mistake in
  it is safe.
- **Simulated time comes from a file** (`FIELDLINE_CLOCK_FILE`), so tests can let days pass in a real
  process.

## Consequences

- A hanging agent also holds up the heartbeat. `status` is computed on each call, so it still shows the
  running task; the gateway limits how long a model call may take.
- Work for all prospects runs one step after the other. That is enough for tens of prospects.
