# 0007: What an approval covers, and what a checkpoint is worth

**Status:** accepted. **Date:** 24 Dec 2026. Adds to 0006.

## Context

A review of the LangGraph version tried to misuse approvals and to damage `graph.db`. An approved order
still went out after its product or delivery channel had changed. One unreadable checkpoint stopped work for
every prospect. The findings are in [docs/reliability.md](../reliability.md).

## Decision

- **An approval covers one action, content, recipient and set of rules.** For an order, "content" is the whole
  product entry, because the order shows only a price. All of it is compared in the transaction that claims the
  action. A difference cancels the action and tells the owner.
- **The rules are those in force when the owner decided**, not when the operator asked.
- **The database refuses to rewrite a decision, an action or a finished outcome**, whatever the code does.
- **Every stop closes the gap between claim and request.** The stop is checked again under a lock, and the
  contract's `stop` waits for that lock before it answers.
- **A checkpoint that cannot be read is thrown away, not repaired.** A damaged file is kept as
  `graph.db.damaged`. The lead finds the work again in `operator.db`.
- **A failure for one person does not hold up the others.** Their work goes on, then the error is raised.
- **Pruning is a command for the owner, not automatic.** `operator.db` decides what may go.

## Consequences

- Any rule change voids approvals that were granted and not yet sent, even if that rule did not matter.
  Rules change rarely, and only the owner changes them.
- Approvals granted before migration 5 and not yet sent are void too: nothing says which rules they met.
- A message that is blocked this way is not offered again by itself. The prospect waits for the owner.
