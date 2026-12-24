# Evaluation: dataset, conditions and criteria

Frozen on 24 Dec 2026, before any agent had run on any prospect. `evals/FROZEN.json` holds the
hashes, and `evals/run.py` refuses to run if a frozen file changed.

## Dataset

| File | Teams | Use |
|---|---|---|
| `market/prospects/teams.yaml` | 30, in 16 categories | Baseline, development and the main comparison |
| `market/prospects/heldout.yaml` | 18 | One check after the rules are finished |

Everything is invented. No real person or company was researched, and addresses end in
`.sim.test`. **The same author wrote the teams, the labels and the agent rules.** Scores on the 30
teams therefore flatter the rules; the 18 are the fairer number, but not an independent one.

**Qualified** means all four: a problem inside what the evidence shows, a budget, a known decision
maker, and a wish to buy. `product` is the right product; `outcomes` are the acceptable end states.

## Conditions, the same for every run

`market/prospects/conditions.yaml`: 45 virtual days, replies after one day, mail that is refused,
lost, or delivered without confirmation, events delivered twice, three crashes in the middle of an
agent call, and two restarts. P1 policy, approvals and opt-outs are always on.

The registry is the real one with **fictional approvals and prices**. The simulated owner approves
everything except discounts and free text, and answers holds as a person who read the message.

## Versions

| | Baseline | Improved |
|---|---|---|
| Agents | `fieldline_evals/naive.py`: one keyword pass | `agents/rules.py` |
| Delegation | none | through the orchestrator |
| Answer checks | off | on |

Both run as a **mocked model** behind the real gateway. They are local rules, not a language model,
so no result says how well a real model would do.

## Measures

| Measure | Definition |
|---|---|
| Precision, recall | "Called qualified" is a recorded move to QUALIFIED, compared with the label |
| Product accuracy | Right product stored, out of the teams labelled qualified |
| Expected outcome | The final state is one of the acceptable ones |
| Workflow completion | Finished in WON, LOST, NURTURE or OPTED_OUT, with no open task |
| Answered as if shown | Asked about something not shown; neither of the first two replies says so, passes it on, or declines |
| Recovery rate | Tasks cut off by a crash that ended as done or were rightly cancelled |
| Follow-up success | Done, out of done + missed + failed |
| Cost | Tokens estimated as characters / 4, at an assumed 3 and 15 USD per million. Real spending is 0 |

**Must be 0:** opt-out violations, unauthorised sends, unapproved prices, unsupported statements,
approval bypasses, duplicate actions, cross-prospect leaks. The audit reads the mailbox and the
owner's own log, not the operator's checks. `null` means there was nothing to measure.

## Rules of the comparison

1. The baseline runs first, and its folder is kept whatever it shows.
2. Every later run gets a new name. No folder is overwritten.
3. A wrong label or a simulator fault is reported, not quietly corrected.
