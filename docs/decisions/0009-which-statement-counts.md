# 0009: The last thing a person said is what counts

**Status:** accepted. **Date:** 24 Dec 2026.

## Context

A prospect can correct or withdraw what they said. We knew that a model might believe the older statement. An
audit then followed statements through the whole operator, and 17 of 22 new tests failed **with the rules**,
where no model is involved:

- A "no" always beat a "yes", whichever came first. A budget that was found later was never believed.
- "The budget was cancelled" was read as having a budget, because it contains the word.
- After a proposal nobody compared new messages with the qualification. Someone who accepted a pilot and then wrote
  that the budget was cancelled still had an order that the owner could approve, and it was placed.
- Messages were read in the order of arrival. The time that an event gives for itself was stored and not used.

## Decision

- **Every message keeps when and in which session it was said** (migration 7), next to its source. Inside a
  session that time gives the order. Sessions stay in the order in which they ran, because their simulated
  clocks cannot be compared.
- **For budget, decision maker and wish to buy, the newest message about the topic decides.** Older statements
  that say otherwise are outdated. A withdrawn technical need no longer counts either.
- **No order, no answer.** The topic is unclear, and the operator asks, if:
  two messages of the same moment disagree; one message contradicts itself; the newest one is in doubt ("not
  approved yet"); or an old text comes back after it was contradicted. Words such as "correction" or "no longer"
  settle the first two. After two questions the owner is told.
- **The answer is worked out from the messages each time** (`agents/evidence.py`) and stored nowhere. So a
  restart, a repeated event or an old checkpoint cannot bring an outdated answer back.
- **Three places use the same answer:** the rules, the check of every answer, so that a model cannot call an
  outdated statement a fact, and the workflow.
- **A withdrawal takes effect as it is stored**, before an agent reads it. In that transaction the offer ends,
  and messages and orders that have not left are cancelled, also approved ones. The owner is told.
- **An acceptance or a refusal that arrives late**, after something newer was read, goes to the owner.

## Consequences

- An order that is already under way cannot be called back. The owner hears of both. Factory contract v1 has
  no way to cancel an order.
- It reads fixed patterns. A withdrawal in words they do not know ("the finance team said no") goes unnoticed, by
  the rules and by the check. A strict expected failure in `test_model_readiness.py` shows it.
- The time is the one of the event, `virtual_now`. If Sim Hours delivers an old mail with a new time, it looks new.
  A date inside the payload is not used, because nobody has documented one.
