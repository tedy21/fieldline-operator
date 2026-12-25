# 0005: How the Operator contract is met

**Status:** accepted. **Date:** 24 Dec 2026. Replaces the provisional contract of P1.

## Context

Contract v1 fixes five tools, their fields and limits. It leaves out the world's tools, payload layouts and
the relay's messages.

## Decision

- **Answers are stored, not recomputed.** Each id keeps its first answer, so a retry can never act or differ.
- **`webhook-id` is separate from the contract's ids.** It protects the transport. A retry with the same id and
  content passes, because the contract's id already makes it harmless; the same id on another call does not.
- **What is not documented is data.** Tool names and field paths live in a map file, never in code.
- **The contract's stop closes the run; the owner's stop pauses.** The caller must be sure that nothing follows,
  and the owner needs a way to look and go on.
- **The token is a file outside the database**, so backups, exports and traces cannot carry it.
- **Simulated time comes from the run.** It is stored and only moves forward. Real time is kept for signatures.
- **No relay client**, until its messages are described. *Superseded on 25 Dec 2026: `relay.py` is built, and was
  tested against our own mock only.*

## Consequences

- A stop waits up to 12 seconds for a write under way. One that hangs longer is logged; its outcome is looked up.
- After a stop the token is gone, so a message with an unknown outcome has to be settled by the owner.
- A caller that corrects an event must use a new id.
