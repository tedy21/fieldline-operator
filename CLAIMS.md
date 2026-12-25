# Claims

What we say about this system, and the file that shows it. Everything was seen in a **simulation**.

| Kind of evidence | What there is |
|---|---|
| Tests, simulations and mocks on one machine | Every claim in the next table |
| A real language model | **None.** No paid or free call was ever made |
| The real Sim Hours: relay, checks, practice or graded run | **None** |
| The real Week 2 front door | Its 11 tests passed for this version on 25 Dec 2026, on one machine: an order arrives once and is `queued`. No build ran. They are skipped unless `FIELDLINE_WEEK2` names its folder |

| Claim | Shown by | Limits |
|---|---|---|
| The five tools follow Operator contract v1 as written | `tests/contract/test_operator_endpoint.py`, `test_http_transport.py` | Read from the guide. The real Sim Hours has never called them |
| An event over signed HTTP becomes one message in a world | `tests/acceptance/test_http_process.py` | The world is **our mock**, with invented tools |
| After a stop nothing is written, also after a restart and a resume | same file; `test_serve.py` 21 | A write that already left cannot be called back; the stop waits for it |
| An event starts the agents by itself | `tests/acceptance/test_serve.py` 01, 20 | Seen on this machine only |
| No event, task or order was lost or doubled in the tested crashes | `test_serve.py` 03 to 06, 15, 16, 19; `tests/recovery/` | Needs a service that can look up our key |
| Nobody was contacted after an opt-out | 08; [RESULTS.md](RESULTS.md) | Very indirect wording can still be missed, see below |
| By default a mail to somebody who has written leaves only after the owner approved its text, knowing their newest message | `tests/integration/test_contact_clearance.py`, `tests/recovery/test_send_race.py` | The owner can misread a message. The simulated sales use the looser `unclear_only`, which is refused for a world that is not on this machine |
| An opt-out survives the restore of an older database | `tests/recovery/test_restriction_log.py`, `test_log_identity.py` | Not if both files are lost and there is no copy elsewhere |
| The operator can be called over the relay | `tests/contract/test_relay.py` | The relay is **our mock**. Its message fields come from our Week 2 client |
| A price or an order leaves only after the owner approved its exact text | 11, 20 | Whoever can run the command line counts as the owner |
| 30 of 30 development teams and 15 of 18 held-out teams ended as labelled, in 5 of 5 trials | [evals/REPORT.md](evals/REPORT.md) | Same author for teams, labels and rules. Too few for statistics |
| Zero safety violations in 82 messages and orders | [RESULTS.md](RESULTS.md) | The audit is ours too |
| A pilot order has the fields of Factory contract v1 | `tests/integration/test_pilot_delivery.py`, `test_week2_harness.py`, `tests/acceptance/test_week2_runtime.py` | The harness took and queued the order on this machine. No product was ever built from one |
| Nobody was left without a reply or a note to the owner after a cut-off model answer: 0 of 40, and 8 of 20 before the fix | `evals/cutoff.py`, `evals/results/cutoff-before`, `cutoff-combined`; `test_unusable_answers.py` | A mocked model and five questions. The 40 are 20 in each review mode; only the looser mode was measured before |
| An OpenRouter answer counts only with a normal finish reason. A missing or other one leads to a retry, then to the rules | `tests/unit/test_openrouter.py`, `tests/integration/test_openrouter_answers.py` | A fake server, with answers laid out as in the OpenRouter documentation |
| No call passes the weekly allowance, the limit per call or the total budget, also not a retry with more room | same files; `tests/unit/test_gateway.py` | Prices are what the owner enters. The provider's own bill was never compared |

Claims about the **products** are in [OFFER.md](OFFER.md), with their evidence.

## Known gaps

- **No language model has run.** The agents are rules. All model costs are estimates for a mock. How good a real model
  would be here is unknown.
- **A model may only read and qualify** (`MODEL_TASKS`). The rules write every text. After two unusable model answers the
  rules answer too, so a failing model lowers the quality to that of the rules, without stopping the work.
- **More room after a cut-off answer is not always given.** If it would pass the limit of one call or take space from the
  input, the rules take over at once or after the second attempt.
- **A low limit per call silently means "rules only".** Calls are planned at their highest possible cost (one token per
  byte), so with a dear model and the default of 0.01 USD most calls are refused before they are sent.
- **Never verified against Sim Hours.** Contract v1 names no world tool and no payload layout, so a map
  file must supply them ([details](docs/integrations/simhours.md)). The relay client has only met our own mock.
- **No pilot can be ordered in a Sim Hours world**: no order tool is described. Orders are refused there unless the owner
  connects the Week 2 harness, and that was tested on one machine only, without a build.
- **A customer is not told how their pilot goes.** The owner is.
- **The simulated world of an order is a placeholder**, because nobody has defined the real one.
- **Refusals inside business talk can be missed:** 10 known sentences, such as "Our budget is spent and so is my
  patience." (6 of 15 on the last blind list). They are 10 expected failures in `test_opt_out_wording.py`. By default
  the owner reads every reply before it leaves; in `unclear_only` such a person would get another mail.
- **A withdrawal in words that no pattern knows** ("The finance team said no") does not take back an earlier yes. One
  expected failure in `test_model_readiness.py`. A price or an order still needs the owner.
- **h04:** a short "yes, that was approved" is not linked to the question it answers. One expected failure in
  `test_known_failures.py`. With the two entries above that makes all 12 expected failures of the suite.
- **New wording:** of 20 qualified made-up teams with sentences nobody had tuned for, the rules found 1
  ([WEAKNESSES.md](evals/WEAKNESSES.md)). None was called qualified by mistake.
  A later population with other new sentences, tried outside this repository, gave 0 of 20. **Expect few or no sales
  from people who write in their own way, as long as only the rules decide.**
- **A slow owner costs sales.** In a simulation outside this repository, with every reply reviewed and one simulated day
  in 180 seconds, 60 seconds per approval cut the orders of two groups of 30 from 6 and 6 to 1 and 0. At 20 seconds
  none was lost.
- **One message that nobody can attribute pauses all mail** until the owner answers. That is on purpose.
- **Forecasts were poor:** a mean Brier score of 0.335 on 20, where always saying 50% scores 0.25. The
  first outcomes to arrive are refusals, so the forecasts that followed were too low. Nothing depends on them.
- **Learning is narrow:** the owner can take a claim away. Repeated failures are noted for the agents and
  reported, but the rule-based agents do not act on the note.

## For the owner

Five things wait for you: a relay key or a public address for the endpoint; a target, a period and a deadline for the
goal; the approval of product descriptions, claims and templates; a price for each product; and whether you can read
every reply in time. Until then nearly every real message would stop at your desk.
