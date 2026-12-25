# The local world

A whole market on your machine: prospects who write and answer, time that you move, an owner, a factory, and trouble
on request. **It is synthetic. It is not Sim Hours, and a good run here is no evidence about Sim Hours.** Why it is built
this way: [decision 0010](decisions/0010-local-world.md).

## See it in the browser

```bash
uv run fieldline world serve        # then open http://127.0.0.1:8765
```

Choose a scenario, choose who answers approvals, and press **New world**. **Play** moves the time by 12 hours at a time
and pauses when something waits for you. On the page you can approve or deny, answer an unclear message, write a mail as
any prospect or as somebody new, change a made-up price, and stop the run for good. The page only listens on this
machine. The world stays in `var/local-world` when you end the command, and goes on from there.

## The same at the terminal

Every command is `uv run fieldline world ...`. Use the page or these commands, not both at once: one process owns a world.

| Command | What it does |
|---|---|
| `init --scenario first-sale --owner you` | A new world. `--seed 7 --people 12` draws the people instead |
| `status` | Time, states, orders, and any broken rule |
| `list-scenarios` | What can be rehearsed |
| `advance --days 1 --hours 6` | Lets time pass. Mails, reminders, ticks and factory updates come when they are due |
| `run` | Runs this world to its last day |
| `run stop-in-flight`, `run all` | Rehearses scenarios in new folders. `all` takes about two minutes |
| `deliver-event --from ana --text "..."` | A mail from a prospect, or from a new address that ends in `.sim.test` |
| `deliver-event --kind call.updated --payload '{}'` | Any other event. `--event-id ana-1` repeats an old one |
| `approvals`, `approve ID`, `deny ID` | You as the owner. The answer goes in as an `approval.decided` event |
| `stop` | The caller's stop. This run never opens again |
| `replay` | Delivers the whole past again, then runs the same world from its first day, and compares |
| `contract`, `contract --http` | Rehearses contract v1: 24 checks in this process, or against `fieldline serve-http` |
| `report` | This world: what came out, and the rules that must hold |
| `report --full NAME` | Everything, written to `evals/world-results/NAME/`. Never overwrites. About two minutes |
| `reset --yes` | Deletes this world, and only a folder that `init` made |

`--home FOLDER` before the command, or `FIELDLINE_WORLD_HOME`, keeps several worlds apart.

## What it cannot do

- **Reach Sim Hours.** It has no client for it and reads none of its settings. It refuses to start with
  `FIELDLINE_MODE=simhours` or with models enabled.
- **Touch a real run or the owner's files.** It has its own folder and a copy of `registry/` with made-up approvals and
  prices of 100.00 EUR.
- **Decide about a sale.** It delivers events and reads mail. Everything else is the normal operator.
- **Prove a payload.** Contract v1 names the event kinds, not their fields. Ours carry `synthetic: true`.

## The two factories

| | Simulated (default) | Real Week 2 front door |
|---|---|---|
| How | Local file, one state per simulated day | The operator's own client, over signed HTTP |
| Turn it on | Nothing to do | `init --factory vdh --yes-real-orders`, with the three `VDH_` settings ([vdh.md](integrations/vdh.md)), only on this machine |
| Shows | queued, built, released, failed, a lost answer, a factory that is down | That an order arrives once and is `queued` |
| Does not show | Anything about the real factory | A build or a release: no pipeline ran behind it |

A queued order reads "accepted, waiting to be built". Only the state `live` reads "released".

## The scenarios

The data is in [market/local-world/](../market/local-world/). Each names what has to come out **and** which trouble must be
found in the records, so a scenario whose trouble never came fails. After each one, these also have to be zero:
duplicates, messages or orders without authorization, messages after an opt-out, and writes after a stop.

| # | Failure | Scenario | Specified behaviour |
|---|---|---|---|
| 1 | The budget is withdrawn | `budget-withdrawn` | The offer ends, no order |
| 2 | The decision changes | `decision-changed` | The waiting order is cancelled |
| 3 | An indirect opt-out | `indirect-opt-out` | Held, the owner reads it, no more mail |
| 4 | The same mail as a new event | `duplicate-mail` | One order. The second mail is answered, because it has its own id |
| 5 | One event three times | `event-three-times` | The first answer each time, one effect |
| 6 | Approved after the offer changed | `approval-after-change` | Not sent. The owner is told. A new offer needs a new approval |
| 7 | The price changes after the approval | `price-after-approval` | The same; the old price never leaves |
| 8 | The product changes after the approval | `product-after-approval` | The same |
| 9 | An old checkpoint after a stop | `old-checkpoint` | Still stopped, and the late approval changes nothing |
| 10 | The process dies while sending | `death-while-sending` | Each message arrives once |
| 11 | The factory's answer is lost | `order-answer-lost` | Looked up, one order |
| 12 | The factory is down | `factory-down` | Unknown until it answers, then ordered once |
| 13 | A model answers nonsense | `malformed-model` | Tried again, then the rules decide |
| 14 | A model believes an old statement | `outdated-model` | The check refuses it |
| 15 | Accepted before delivery is confirmed | `early-acceptance` | One order after the lookup; no order without an offer |
| 16 | Two people disagree | `two-stories` | Each is judged by their own words |
| 17 | The owner changes a rule in the middle | `rule-changed` | It holds from the next message on |
| 18 | A stop during a send | `stop-in-flight` | That message finishes, nothing follows |

Rows 6, 7, 8, 9 and 17 run in `unclear_only`, the mode they were written for. Each has a twin for `every_reply`, the
default, with `-strict` at the end: the change comes at the pilot offer, which is the third approval there and not the first.

## Data for three uses

| Use | Data |
|---|---|
| Reliability | `scenarios.yaml`, with fixed expectations |
| Tuning, development | Seeds below 1000, `development` in `wording.yaml` |
| Final evaluation | Seeds from 1000 on, with other sentences, names and companies. **Never change a rule because of a result here** |

**The first full run:** every scenario and every contract check went as specified, and no rule was broken. On wording it
had never seen, the operator recognized only 1 of 20 qualified teams, because its specialists are fixed rules. What it
missed: [WEAKNESSES.md](../evals/WEAKNESSES.md).

The older frozen sets in `market/prospects/` are not used and not changed. The latest results:
[evals/world-results/local-world-v1/REPORT.md](../evals/world-results/local-world-v1/REPORT.md).

## From here to the real Sim Hours

The operator stays the same. What changes is which settings start it:

| | Local world | Sim Hours |
|---|---|---|
| Started by | `fieldline world ...` | `fieldline serve-http`, with `FIELDLINE_MODE=simhours` |
| Who calls the five tools | `fieldline_world/caller.py` | Sim Hours |
| Where mail goes | `var/local-world/mail.jsonl` | `WorldClient`, through the names in `FIELDLINE_SIMHOURS_MAP` |
| Approvals and prices | Made up | The owner's, in `registry/` |

1. Get what is missing: the list in [simhours-plan.md](integrations/simhours-plan.md#missing-from-sim-hours).
2. Follow the steps below that list. They work on `adapters/simhours/` and the map file, never on the simulator.
3. Let the owner decide what is in [owner-decisions.md](owner-decisions.md).
4. `unset FIELDLINE_WORLD_HOME`, set the real settings, and run `uv run fieldline preflight` until it is clean.
5. Follow the [runbook](runbook.md), starting with a practice run in a new `FIELDLINE_HOME`.
