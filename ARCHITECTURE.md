# Architecture

A LangGraph graph routes the work between a lead and three specialists. Specialists answer questions;
deterministic code decides and acts.

```text
signed call -> endpoint -> inbox (stored, deduplicated, its handler adds a task) --wake--+
owner's decisions, due follow-ups --------------------------------------------------tick--> runner
                                                                                           |
  operator.db <--- reads what is still to do --- LEAD <---- every node returns ------------+
  (all facts)                                     |
      ^        +-------------+-------------+------+------+----------+----------+----------+
      |        v             v             v             v          v          v          v
      |  qualification    product    conversation     policy    approval    outbox     record,
      |        |             |             |          engine    interrupt      |       handoff,
      |        +-- ContextAssembler, then the agent -+   |          |          |       follow_up
      +------------------ each node stores its effect ---+----------+          v
                                                              mail, world client, delivery desk
  graph.db: where each thread is. Ids and verdicts only; safe to delete while the operator is off
  heartbeat: retries stored events, picks up abandoned tasks and unanswered people, looks up uncertain sends,
             follows pilots, reminds the owner once
```

| Part | Does | Code |
|---|---|---|
| Endpoint | Operator contract v1: five MCP tools over signed HTTP or stdio. Stores events and wakes the runner. No agent runs inside a call | `adapters/simhours/` |
| World client | Calls the world's tools with the run's token. Reads repeat, and nothing is written after a stop | `adapters/simhours/world.py` |
| Market desk | Works in a Sim Hours world: mail, CRM, calendar, quotes, orders, approvals | `market/` |
| Runner | One thread. Works when woken, and at a tick for what nobody announces | `executor/runner.py` |
| Heartbeat | Repairs what is safe to repair; reports the rest through `status` | `executor/heartbeat.py` |
| Graph | The lead picks the next node; `interrupt` pauses for the owner. No model | `executor/flow.py` |
| Orchestrator | What the nodes call: builds context, checks and stores answers, moves the workflow | `executor/` |
| Qualification agent | Fills in the record, with a quote for every fact, and decides on fit | `qualify`, `summarise_need` |
| Product agent | Says what is shown, not shown or unknown; recommends a product with its limits | `assess`, `solve` |
| Conversation agent | Reads messages, and writes replies and follow-ups from registered parts | `read`, `compose` |

**Two desks, one endpoint.** `FIELDLINE_MODE` decides which one works. `sim` runs the graph above on local prospects.
`market` runs the desk of `market/` in a Sim Hours world. Both use the same inbox, kill switch, traces and runner.

The agents are not three systems talking to each other. Each is a graph node, a registry record
(instructions, context recipe, what it may ask for) and a function that answers one task. Today that function is
**rules** (`agents/rules.py`). A model takes over reading and qualifying
through the gateway if the owner switches one on (`adapters/openrouter.py`, off by default). None has run yet, and
only an answer with a normal finish reason counts. What each agent sees: [CONTEXT.md](CONTEXT.md).

**Why several roles in one graph.** The agent that judges evidence never gets a prospect's messages, so a message cannot
talk it into a claim. The one that writes never sees another person's words. One lead keeps one writer per prospect.

What the split changes, from the contexts of the simulated weeks ([script](evals/split.py), [result](evals/results/split.json)):

| | Three roles, as they ran | One agent with the same items at once |
|---|---|---|
| Contexts in which evidence is judged next to the prospect's messages | 0 of 32 | 28 of 28 |
| Largest context, characters | 7,794 | 12,009 |
| All contexts together, characters | 796,155 | 512,075 |

So the split keeps the messages away from the evidence and makes the largest context 35% smaller, and it costs 55% more text.
We accept that cost: a wrong promise cannot be taken back. Two limits. The right column is computed from the recorded contexts;
nobody built that agent, and no answers were compared. And the qualification record can quote single sentences of a prospect to
the product agent, marked as not trusted.

**Why not more agents.** Policy, approvals and sending are code, not agents: they need the same answer every time.

**A second product, from its registry entry.** Of the 15 simulated pilots, 11 were the delivery harness and 4 the router setup,
through the same three agents ([results](RESULTS.md)). One file of the code still names both products: the word patterns
with which the rule-based reader recognises them (`agents/language.py`). A third product would need its words there.

## The market desk

```text
event -> intake (stored; an opt-out or a new price counts from here) -> desk, one case at a time
  -> qualification reads -> product checks the evidence -> conversation writes -> policy K01 to K16 -> ledger -> world
```

`market/desk.py` orchestrates. The three specialists read and write text and cannot act. `discovery.py` reads the world's
pages and asks the owner's people. `ledger.py` is the only way out: each action is checked, written down with its key, then
sent. A case runs again from the top until it is done, and the ledger skips what already happened. No LangGraph and no model
here: a case has one path. A decision that comes back (`approval.decided`) is a reason to read the record, never the approval.

## Threads

One graph thread is one piece of work: `run_id/prospect_id/trace_id`, for one event or one follow-up. The
lead takes a person's oldest task first, so a newer message can still cancel an older reply. Resuming
a thread permits nothing: approval, policy, content and the kill switch are read again from `operator.db`.
`fieldline graph <trace id>` shows the way a thread took. Why LangGraph:
[decision 0006](docs/decisions/0006-langgraph.md).

## Workflow

`NEW → CONTACTED → ENGAGED → QUALIFICATION_PENDING → QUALIFIED → SOLUTION_PROPOSED →
PILOT_PROPOSED → WON`, with `AWAITING_APPROVAL` and `FOLLOW_UP_PENDING` in between, and `LOST`,
`NURTURE` and `OPTED_OUT` as other ends. A proposal counts once it was delivered, and a win needs a
placed order that the owner approved. An order carries the terms that were accepted; if they changed
since, the owner decides. If the prospect takes back what the sale rests on, the offer ends at once
([decision 0009](docs/decisions/0009-which-statement-counts.md)). An approval covers one action, content, recipient and set of rules: if one of them
changes before the action leaves, it is cancelled and the owner is told.

## Runs

`start_session` opens a run, one at a time. Its events carry simulated time, which only moves forward.
Every stop (the contract's, the owner's, the `KILL` file) ends the run for good and cancels what has not left;
after a `resume` only a new run works ([decision 0008](docs/decisions/0008-one-stop.md)). Every first answer is stored by run, event or stop id; a repeat gets that answer.

## Policy tiers

`ALLOW`, `ALLOW_AND_NOTIFY`, `REQUIRE_APPROVAL`, `DENY`, set per rule in `registry/rules/` and never
looser than a floor in code. Checked when an action is written and again when it leaves. See
[RULES.md](RULES.md) and [AUTONOMY.md](AUTONOMY.md).

## Delegation

An agent can only ask for a capability. The orchestrator picks the helper, stores the task, shares the
question and registry facts, and returns the result. Limits: 3 levels, 2 rounds of help, 3 attempts,
15 tasks per trigger, 80 per prospect, and never an agent that already waits further up.

## What survives a crash

| What | Guarantee |
|---|---|
| Events | Processed **once in effect**. The handler and the "processed" mark share one transaction, and the event id is unique per session |
| Graph nodes | An interrupted node runs again from its start. Its effect happens once, because it checks and marks itself in one transaction |
| Agent work | May run **more than once**; its answer takes effect once. It is stored before it is applied |
| Messages and orders | Sent **at most once per attempt**, then looked up by key. If the service cannot tell, the action stays `uncertain` until it can or the owner settles it. Never sent again on a guess |
| Follow-ups | Fire once per key. Over 14 days late they are dropped and reported |

This rests on a service that can look an order or message up by our key. Exactly-once delivery does
not exist without that. One process owns a home folder, by a file lock. Limits, measurements and what to do
after damage: [docs/reliability.md](docs/reliability.md).

## Adding things

A product, claim, price, rule, template or agent is a YAML file checked against a schema. After the
first start a changed file is a proposal that the owner approves. A new product needs a `channel`: the
factory or the owner's own job list. A new kind of agent task needs code, and a new specialist also a node.

## Not built

Real mail and calendar outside Sim Hours. In `sim` mode a customer is not told how their pilot goes, only the owner is. The
client for the Week 2 factory is built, off by default, and saw no build.

Built, but never used with the real service: the OpenRouter client and the signed endpoint. The relay client and the
market desk worked in real runs of Sim Hours. See [CLAIMS.md](CLAIMS.md).
