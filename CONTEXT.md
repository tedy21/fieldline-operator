# Context

What each agent sees, and how it is put together. Code: `src/fieldline_operator/context/`. The contexts of the simulated sales
weeks are in `traces/steps.jsonl`.

This page is about `sim` mode. In a Sim Hours world the market desk uses no context assembler: its specialists are plain functions,
and it works on one case at a time ([the market desk](ARCHITECTURE.md#the-market-desk), [known gaps](CLAIMS.md#known-gaps)).

```text
a specialist node of the graph runs, and the orchestrator claims its task
  -> ContextAssembler.assemble            (one database transaction)
       1. subject check   task, prospect and session match; contact not opted out or on hold
       2. recipe          from the agent's record in registry/agents/
       3. read            ContextRetriever, the only reader
       4. isolation check every personal item names this contact
       5. section budgets whole items only
       6. token budget    everything that would be sent, measured; too long: leave out or refuse
       7. record          stored in task_contexts, numbers in the trace
  -> agent runs with that context -> answer is checked -> effects
```

## Recipes

| Agent | Task | Sees, besides its instructions, the request and any help it asked for |
|---|---|---|
| conversation | read | the one message, work notes |
| conversation | compose | solution, templates, claims, products, prices, decisions, commitments, recent, summary, brief, work notes |
| qualification | qualify | profile, conversation, products, brief, work notes |
| qualification | summarise_need | qualification record |
| product | solve | qualification record, products, claims, prices, work notes |
| product | assess | products, claims |

An agent that helps another one never gets the message, conversation, summary, profile, decisions or commitments.

**A reply gets only what it is about** ([decision 0011](docs/decisions/0011-commitments-and-smaller-replies.md)):
the product under discussion with its claims and prices, and none when it only asks, reminds or says goodbye.
All products are shown when the person compares them or no product is chosen yet. A proposal gets the claims
of its solution. Choosing a product (`solve`) and judging a question (`assess`) always see the whole range.

## Every item carries

Its id, source, time, trust, content and, where they apply, registry version and approval status.
Only registry facts and records of the owner and the application are trusted. What a prospect or an agent wrote never is.

## Approval

- Every product is shown with its approval status and all its limitations.
- Claims appear only when they are proven and approved. Others are listed by id, without wording.
- Prices show whether they may be quoted, never the amount.
- An answer that reports the wrong approval status is refused. Policy then checks every message
  again before it is sent, whatever the agent said.

## One source for every shared fact

Agents keep no facts. Each fact has one place in `operator.db`, and whoever needs it reads it there, at that moment.

| Fact | Its one source | What counts |
|---|---|---|
| Product, claim, price and rule, with their approval | `registry_entries` | The newest approved version |
| A decision of the owner | `approvals` | The record, never a message or an event that claims it |
| Who wants no contact | `opt_outs` | It is permanent, by a hash of the address |
| What a person said | `contact_messages` | The newest statement on a subject |
| What we know about their need | the qualification record in `prospects` | Each fact has its quote |
| What we sent, offered and ordered | `outbox` | Sent means that the service confirmed it |
| Follow-ups and calls on a day | `schedule` | The newest day |
| Stopped or not | `system_state` | It is read again before every send |
| In a Sim Hours world: prices, the owner's rules and decisions, opt-outs | `market_facts` | The newest entry; the older ones stay beside it |

The files in `registry/` only propose: a changed file waits for the owner. One nuisance is left. After a restart an older price
in a file is proposed again, although the owner has replaced it ([known gaps](CLAIMS.md#known-gaps)).

If a fact that a task needs is missing or cannot be read, no agent runs. Memory can take a claim away and never add one: no
product fact, price or approval is read from it, so an old note cannot override them.

Four other places hold something about the same work. None of them is a source of these facts:

| Place | Holds | If it is lost |
|---|---|---|
| The context of one attempt | Copies of the facts, for one agent and one task. It is built again for each attempt | Nothing. The next attempt reads the facts again |
| `task_contexts` | A record of each context: id, source, version, size and hash of every item, and what was left out. No text | We cannot show any more what an agent saw |
| `graph.db` | The LangGraph checkpoints: where each thread is, as ids and verdicts | The graph starts at its first node and reads in `operator.db` what is still to do |
| `traces` | What happened and why. It can only be added to. Two checks read it: who was left without an answer, and whether a model or the rules read a person last | The history |

## Budgets

Tokens for the whole request, and a share for the conversation. Long conversations are shortened with their
sources. How: [docs/context-management.md](docs/context-management.md).

Besides that, characters per section, set in each agent record. Sections never borrow from each other.

| Section | Holds | When it is full |
|---|---|---|
| task | instructions, request, help, templates, decisions, commitments, brief, work notes | drops notes, brief, then the oldest commitments; fails for the rest |
| product | products, prices | fails |
| claims | usable claims | drops claims of other products first |
| conversation | message, conversation, recent messages or summary | drops the oldest; never the newest |
| prospect | qualification, solution, profile | drops profile notes; fails for the records |

Items are never cut. What was left out is recorded, and the agent is told. "Fails" means that no
agent runs and the owner gets the task.

Measured over the 235 contexts of the simulated weeks ([result](evals/results/split.json)), in characters:

| Section | Budget | Largest use |
|---|---|---|
| task | 10,000 | 2,732 |
| product | 8,000 | 2,683 |
| claims | 8,000 | 2,307 |
| conversation | 16,000 | 1,824 |
| prospect | 8,000 | 2,206 |

Those conversations are short. In one of 400 messages the qualification request had 39,517 estimated tokens before we added
compaction, and none of its 4 early facts was left. Now it has 9,130, and all 4 are there. Of 30 facts in unusual wording, 27
survive 400 messages ([measurements](evals/context-management/REPORT.md)).

## When a person changes their mind

Every message carries its source, the time it was said and its session. The newest statement about the budget,
the decision maker or the wish to buy counts, and a later one replaces it. If the order is not certain, or the
newest message is in doubt, the topic is unclear: the operator asks, and later tells the owner. An answer that
rests on an outdated statement is refused. The reading uses fixed patterns, so unusual wording can be missed. See
[decision 0009](docs/decisions/0009-which-statement-counts.md).

## Memory scopes

| Scope | Holds | Written by | Trusted | Used for |
|---|---|---|---|---|
| contact | What one person wrote | the inbox | no | Reading and qualifying that person only |
| session | The brief and the goal of a run | the caller | no | Qualifying and writing in that run only |
| work | How often each kind of task failed for good and which check failed; what the last start found open | the runtime | yes | The next agent with that kind of task gets the note. The owner is told at every third failure |
| business | Claims the owner told us to avoid, and why | `deny --avoid` | yes | Takes the claim out of every context, check and message |

Each entry has a source, a time and, where given, an expiry. A newer entry replaces an older one, which
stays in the table but is no longer current. Prospects and models cannot write the last two.

**A work note helps a model, not the rules.** The rule-based agents get it and do not act on it. It names no
person and quotes no answer, because it travels between prospects. It changes no claim, price or rule.

**Commitments are not kept in memory.** Offers, orders, opt-outs, follow-ups and approvals are records
of their own, so dropping old messages from a context cannot lose one. The agent that writes a reply is
shown them: what we sent (part ids, free text in full) and the days that are open. It cannot change them.
Tested: an opt-out and an owner's decision from before a summary still count (`test_long_conversations.py`), and the
writer sees what we said and the open call (`test_commitments.py`).

**A call on a day** ("a call on Tuesday") is kept with its date. It survives restarts, holds and new messages;
a newer day, a refusal or an opt-out ends it. On the day (UTC) the owner is told. Nothing is booked, and the
prospect is not promised a day. If no single day is clear, the owner hears of the wish without a date.

## Memory, opt-outs and deletion

- Messages belong to the person, so a returning prospect is remembered in a later session.
  Qualification and solution records belong to one session.
- Nothing is assembled for a contact who opted out or is on hold.
- Deleting a person erases their words, their agent records and their context records, and ends
  their open tasks and follow-ups. An opt-out survives, and so do the address hashes in the restriction log.
- Deletion reaches this database only. Backups made earlier, exported traces, and what a mail service or
  factory already received keep their copy; the owner has to handle those.

## The stored record

One per attempt: ids, sources, versions, sizes and hashes, but no text. The database refuses to
change or delete it, except to erase it. `verify_record` confirms that it is what was written.
