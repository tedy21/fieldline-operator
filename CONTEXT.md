# Context

What each agent sees, and how it is put together. Code: `src/fieldline_operator/context/`.

```text
a specialist node of the graph runs, and the orchestrator claims its task
  -> ContextAssembler.assemble            (one database transaction)
       1. subject check   task, prospect and session match; contact not opted out or on hold
       2. recipe          from the agent's record in registry/agents/
       3. read            ContextRetriever, the only reader
       4. isolation check every personal item names this contact
       5. section budgets whole items only
       6. record          stored in task_contexts
  -> agent runs with that context -> answer is checked -> effects
```

## Recipes

| Agent | Task | Sees, besides its instructions, the request and any help it asked for |
|---|---|---|
| conversation | read | the one message, work notes |
| conversation | compose | solution, templates, claims, products, prices, brief, work notes |
| qualification | qualify | profile, conversation, products, brief, work notes |
| qualification | summarise_need | qualification record |
| product | solve | qualification record, products, claims, prices, work notes |
| product | assess | products, claims |

An agent that helps another one never gets the message, conversation or profile.

## Every item carries

Its id, source, time, trust, content and, where they apply, registry version and approval status.
Only registry facts are trusted. What a prospect or an agent wrote never is.

## Approval

- Every product is shown with its approval status and all its limitations.
- Claims appear only when they are proven and approved. Others are listed by id, without wording.
- Prices show whether they may be quoted, never the amount.
- An answer that reports the wrong approval status is refused. Policy then checks every message
  again before it is sent, whatever the agent said.

## Budgets

Characters per section, set in each agent record. Sections never borrow from each other.

| Section | Holds | When it is full |
|---|---|---|
| task | instructions, request, help, templates, brief, work notes | drops the brief and the notes; fails for the rest |
| product | products, prices | fails |
| claims | usable claims | drops claims of other products first |
| conversation | message or conversation, in the order in which it was said | drops the oldest; never the newest |
| prospect | qualification, solution, profile | drops profile notes; fails for the records |

Items are never cut. What was left out is recorded, and the agent is told. "Fails" means that no
agent runs and the owner gets the task.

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
of their own, so dropping old messages from a context cannot lose one.

## Memory, opt-outs and deletion

- Messages belong to the person, so a returning prospect is remembered in a later session.
  Qualification and solution records belong to one session.
- Nothing is assembled for a contact who opted out or is on hold.
- Deleting a person erases their words, their agent records and their context records, and ends
  their open tasks and follow-ups. An opt-out survives.
- Deletion reaches this database only. Backups made earlier, exported traces, and what a mail service or
  factory already received keep their copy; the owner has to handle those.

## The stored record

One per attempt: ids, sources, versions, sizes and hashes, but no text. The database refuses to
change or delete it, except to erase it. `verify_record` confirms that it is what was written.
