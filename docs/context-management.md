# Context management

How an agent gets what it needs from a long conversation, and no more. The reasons are in
[decision 0012](decisions/0012-token-budgets-and-compaction.md), the measurements in
[the report](../evals/context-management/REPORT.md).

## Three things that are kept apart

| | Holds | Where | In a prompt |
|---|---|---|---|
| Memory and records | Every message, offer, approval, opt-out and date | `operator.db` | Only what a recipe reads |
| Checkpoints | Ids and verdicts: where a graph stopped | `graph.db` | Never |
| Context | What one agent gets for one task | Built new each time; `task_contexts` keeps ids and hashes | Yes |

## Token budget

```text
room = min(context window - reserved answer, the agent's limit)
need = tokens(everything sent) + margin (20% for an estimate, 2% for a real tokenizer) + 64
```

- The agent's limit is `context_tokens` in `registry/agents/`: 12 000 in all, 6 000 for the conversation.
- A model's window and tokenizer are entered in `GatewayConfig.limits`. Without an entry, 32 000 and the estimate count.
- If it does not fit, whole items leave in this order: work notes, brief, claims, commitments, recent messages,
  messages that decide nothing, profile. Instructions, the task, products, prices, records, owner decisions
  and the summary never leave.
- If it still does not fit, no agent runs and the owner gets the task (`context.refused`).
- `ModelGateway` checks again before it reserves money, whoever calls it.

## Shortening a conversation

The share is 6 000 tokens or what the rest of the request leaves, labels included. When a conversation needs more, `context/compaction.py` works without a model:

1. The newest messages (up to 6) stay whole.
2. Of older ones, the sentences that state something stay, word for word, under the id of their message.
3. Sentences without which "what counts now?" would change come first. The room that is left is shared: half for other
   sentences that a pattern reads, the rest for those that none reads, the most unusual first.
4. The code that decides which statement counts runs on both versions. If the result differs, more is kept.

Nothing in memory changes. `ContextRetriever.original` reads a message again by its id.

## What a reply gets

| Recipe | Content | Trusted |
|---|---|---|
| `recent` | The last 3 messages | no |
| `summary` | Facts from before those, each with id, source, time, authority and status; what nobody said; what contradicts our records; old sentences that fit an open question | no |
| `decisions` | The newest approval or refusal of each kind by the owner, with its id and time | yes |

Authority is one of `customer_stated`, `unverified_claim` (a customer about our terms), `owner_confirmed`,
`application_record`, `model_inference`. Status is `current`, `superseded` (with `replaced_by`), `unclear` or `stated`.

A summary is stored once for one set of messages (`conversation_summaries`: version, range, time, hash). Another
message gives another summary. It is erased with the person. No code reads it to decide anything: opt-outs,
approvals and prices are checked in their own tables.

## What the trace shows

`context.assembled` has the run, prospect, agent, task, model, budget, estimated and reserved tokens, records read,
recent messages, excerpts, summaries, items left out, whether it was shortened, and the time. `model_calls` has the
same `context_id` and what the provider counted. Neither holds text.
