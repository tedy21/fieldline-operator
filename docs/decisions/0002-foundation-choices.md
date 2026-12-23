# 0002: Foundation choices

- Status: accepted
- Date: 2026-12-23

## Context

P1 needs storage, policy and messaging that stay safe through crashes, repeated events and
mistaken callers. Some points were left open by the plan.

## Decision

1. **Only approved words are sent without the owner.** A message is a list of parts. Claims,
   templates and prices are cited by id. Any free text waits for approval, because code cannot
   prove that a sentence makes no claim. Obvious claims and amounts in free text are refused.
2. **An approval covers exact content.** It stores a hash. If a price or wording changes before
   sending, the message is cancelled.
3. **Policy runs twice**, when an action is recorded and when it is sent. SQLite triggers repeat
   the stop, opt-out and approval checks.
4. **Unknown outcomes are looked up, never re-sent.** A mail service that cannot look up a
   message by key leaves it `uncertain` for the owner to
   settle.
5. **`stop` is global and survives a restart.** Only the owner resumes.
6. **A model call reserves its highest cost first.** Timeouts and crashes keep the reservation.
7. **Silence about consent is not consent.** A message that is uneasy, or that the code cannot
   read as English, puts the contact on hold. Later messages do not lift the hold; the owner
   does. This will hold some harmless replies, which costs time but breaks no promise.
8. **Approvals do not expire.** They are bound to exact content and re-checked against the
   rules when the message is sent.
9. **A restored backup starts stopped.** It cannot know about sends and opt-outs made after it.
   Ready actions are looked up before sending, and waiting approvals are cancelled.
10. **The MCP SDK stays below version 2**, the line the Week 2 harness used.

## Consequences

Replies need more approvals until the owner approves claims and templates, or P2 adds a checked
way to send free text. Effects are "at most once, then reconciled", not exactly once: that also
depends on the mail service.
