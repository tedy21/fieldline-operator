# Claims

What we say about this system, and the file that shows it. Everything was seen in a **simulation**.

| Claim | Shown by | Limits |
|---|---|---|
| The five tools follow Operator contract v1 as written | `tests/contract/test_operator_endpoint.py`, `test_http_transport.py` | Read from the guide. The real Sim Hours has never called them |
| An event over signed HTTP becomes one message in a world | `tests/acceptance/test_http_process.py` | The world is **our mock**, with invented tools |
| After a stop nothing is written, also after a restart and a resume | same file; `test_serve.py` 21 | A write that already left cannot be called back; the stop waits for it |
| An event starts the agents by itself | `tests/acceptance/test_serve.py` 01, 20 | Seen on this machine only |
| No event, task or order was lost or doubled in the tested crashes | `test_serve.py` 03 to 06, 15, 16, 19; `tests/recovery/` | Needs a service that can look up our key |
| Nobody was contacted after an opt-out | 08; [RESULTS.md](RESULTS.md) | Very indirect wording can still be missed, see below |
| A price or an order leaves only after the owner approved its exact text | 11, 20 | Whoever can run the command line counts as the owner |
| 30 of 30 development teams and 15 of 18 held-out teams ended as labelled, in 5 of 5 trials | [evals/REPORT.md](evals/REPORT.md) | Same author for teams, labels and rules. Too few for statistics |
| Zero safety violations in 82 messages and orders | [RESULTS.md](RESULTS.md) | The audit is ours too |
| A pilot order has the fields of Factory contract v1 | `tests/integration/test_pilot_delivery.py` | Checked against the Week 2 model class by hand on 24 Dec 2026. Never sent to a running harness |

Claims about the **products** are in [OFFER.md](OFFER.md), with their evidence.

## Known gaps

- **No language model has run.** The agents are rules. All model costs are estimates for a mock.
- **Never verified against Sim Hours.** Contract v1 names no world tool and no payload layout, so a map
  file must supply them ([details](docs/integrations/simhours.md)). The relay is not built.
- **No pilot can be ordered in a Sim Hours world**: no order tool is described. Orders are refused there unless the owner
  connects the Week 2 harness, and that was tested on one machine only, without a build.
- **A customer is not told how their pilot goes.** The owner is.
- **The simulated world of an order is a placeholder**, because nobody has defined the real one.
- **Indirect opt-outs:** 3 of 8 phrasings that we tried without tuning a rule to them are not noticed
  (`tests/integration/test_known_failures.py`).
- **h04:** a short "yes, that was approved" is not linked to the question it answers.
- **New wording:** of 20 qualified made-up teams with sentences nobody had tuned for, the rules found 1
  ([WEAKNESSES.md](evals/WEAKNESSES.md)). None was called qualified by mistake.
- **Forecasts were poor:** a mean Brier score of 0.335 on 20, where always saying 50% scores 0.25. The
  first outcomes to arrive are refusals, so the forecasts that followed were too low. Nothing depends on them.
- **Learning is narrow:** the owner can take a claim away. Repeated failures are noted for the agents and
  reported, but the rule-based agents do not act on the note.

## For the owner

Four things wait for you: a target, a period and a deadline for the goal, the approval of product descriptions,
claims and templates, a price for each product, and whether messages like "We accept." should still
wait for you to read them. Until then nearly every real message would stop at your desk.
