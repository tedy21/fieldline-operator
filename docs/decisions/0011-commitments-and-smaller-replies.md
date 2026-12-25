# 0011: Commitments with a date, and smaller contexts for replies

**Status:** proposed. **Date:** 25 Dec 2026.

## Context

- A wish for "a call on Tuesday" reached the owner without its day.
- The agent that writes replies did not see what we had already sent to that person.
- Every reply was given all products, claims and prices, also when it only asked a question.

## Decision

1. A call on one clear day is an entry of kind `call` in the schedule. Code reads the day, not an agent. When it
   comes, the owner is told; nothing goes to the prospect. Migration 0008 adds the kind.
2. `compose` gets a recipe `commitments`, built from the outbox and the schedule. It is marked untrusted.
3. `compose` gets only the product it is about, and no material that the answer check would refuse.

## Consequences

Two runs of the simulated weeks, before and after, with the same script (tokens are characters / 4, mocked model):

| | Before | After |
|---|---|---|
| Input tokens, all tasks | 506 304 | 411 055 (-19%) |
| Input tokens, `compose` | 291 517 | 194 084 (-33%) |
| Of these, commitments (text only) | 0 | 2 571 |
| Messages sent | 67 | 67, word for word the same |

- The rules do not act on commitments; only a model could. No real model has been tried with these contexts.
- "Next Tuesday", two days in one sentence and "not on Tuesday" give no date on purpose. Days are in UTC.
- The stored results, `RESULTS.md`, `traces/` and `memory/` are from before this change.
