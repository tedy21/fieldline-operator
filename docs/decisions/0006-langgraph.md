# 0006: LangGraph runs the sales flow

**Status:** accepted. **Date:** 24 Dec 2026. Replaces "one loop" in 0003 and "no agent framework" in 0002.

## Context

Our own loop picked a task, ran it and looked again. It worked, but its routing was spread over several
functions, and nothing showed where one piece of work stood. The assignment recommends LangGraph.

## Decision

LangGraph's `StateGraph` decides what runs next. The code that does the work is the same as before.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	lead(lead)
	qualification(qualification)
	product(product)
	conversation(conversation)
	handoff(handoff)
	policy(policy)
	approval(approval)
	outbox(outbox)
	record(record)
	follow_up(follow_up)
	__end__([<p>__end__</p>]):::last
	__start__ --> lead;
	approval --> lead;
	conversation --> lead;
	follow_up --> lead;
	handoff --> lead;
	lead -.-> __end__;
	lead -.-> approval;
	lead -.-> conversation;
	lead -.-> follow_up;
	lead -.-> handoff;
	lead -.-> outbox;
	lead -.-> policy;
	lead -.-> product;
	lead -.-> qualification;
	lead -.-> record;
	outbox --> lead;
	policy --> lead;
	product --> lead;
	qualification --> lead;
	record --> lead;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

`fieldline graph` prints this drawing from the running code, and a test compares the two.

- **A star, not a chain.** Every node returns to the lead, which reads the database and picks the next one.
  A chain would send every event through every specialist, and could not take up work after a crash.
- **One thread per piece of work:** `run_id/prospect_id/trace_id`. The trace id belongs to one event or one
  follow-up, so a repeated event finds the same thread.
- **The state holds ids and verdicts.** No message text, address or token. Nodes read the rest when needed.
- **Checkpoints are a bookmark.** They live in `graph.db`. Facts live in `operator.db`. If the two disagree,
  the database wins, because the lead asks it first. Deleting `graph.db` while the operator is off loses nothing.
- **`interrupt()` waits, and permits nothing.** The approval node ignores the value it is resumed with and reads
  the owner's stored decision. The outbox then asks policy again and compares the content.
- **Every node may run twice.** LangGraph repeats an interrupted node from its first line, so each effect
  checks and marks itself in one database transaction. A message is looked up by key before any retry.
- **Tracing to LangSmith is switched off in code**, whatever the environment says.

## Alternatives

| Option | Why not |
|---|---|
| Keep the loop | Fewer dependencies and faster, but no visible flow and no standard way to pause |
| One node around the old loop | LangGraph would decide nothing |
| Checkpoints in `operator.db` | A second writer there, and backups would carry a stale position |
| Business facts in the state | Two sources of truth; approvals could be changed by editing a checkpoint |
| A subgraph per specialist | Each specialist is one step. Nothing to put inside |

## Consequences

- 29 more packages, and a full test run takes about half as long again.
- `graph.db` grows by about 100 KB per thread and is not pruned. It can be deleted while the operator is off.
- Work on one person is finished before the next person's starts. The old loop alternated between people.
- The graph makes no decision better. Scores are the same; see [the comparison](../../evals/README.md).
- A model-backed specialist replaces the function behind a node. Lead, policy, approval and outbox stay.
