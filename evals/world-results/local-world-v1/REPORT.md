# Local world report: local-world-v1

**SYNTHETIC: a local world that we wrote. It is not Sim Hours.** Nothing here is evidence about Sim Hours, the real
Week 2 factory, a real model or a real customer.
Written by `fieldline world report --full`. Do not edit.

## Reliability

| Area | Scenarios that went as specified |
|---|---|
| Duplicate prevention | 2 of 2 (100%): duplicate-mail, event-three-times |
| Crash recovery | 1 of 1 (100%): death-while-sending |
| Stop | 2 of 2 (100%): old-checkpoint, stop-in-flight |
| Approval integrity | 5 of 5 (100%): approval-after-change, price-after-approval, product-after-approval, silent-owner, rule-changed |
| Recovery after an unknown outcome | 4 of 4 (100%): order-answer-lost, factory-down, early-acceptance, failed-build |
| Late, repeated and unreadable events | 2 of 2 (100%): late-and-out-of-order, unreadable-events |
| Decisions on old statements | 4 of 4 (100%): budget-withdrawn, decision-changed, outdated-model, two-stories |
| Opt-outs | 1 of 1 (100%): indirect-opt-out |
| Bad model answers | 1 of 1 (100%): malformed-model |
| Whole sales | 2 of 2 (100%): first-sale, small-market |
| Operator contract v1, in this process | 24 of 24 (100%) checks |
| Operator contract v1, over signed HTTP | 24 of 24 (100%) checks |
| Same scenario twice, same story | yes |

- Events delivered: 1816.
- Rules broken, over all runs: 0.
- Actions whose outcome was still unknown at the end: 0.
- Slowest answer to a contract call in this process: 0.073 s. The strictest limit is 5 s.

## Sales quality

The specialists are rules, not models. The evaluation population has its own seed, names
and wording, and no rule was changed because of it. One person wrote both the rules and
the wording, so it is separate, not independent.

| | development 1 | development 2 | development 1, mocked model | evaluation |
|---|---|---|---|---|
| Prospects | 30 | 30 | 30 | 30 |
| Qualification precision | 1.0 | 1.0 | 1.0 | 1.0 |
| Qualification recall | 0.778 | 0.619 | 0.778 | 0.05 |
| Right product, of qualified teams | 0.778 | 0.619 | 0.778 | 0.05 |
| Expected outcome | 27 of 30 (90%) | 25 of 30 (83%) | 27 of 30 (90%) | 20 of 30 (67%) |
| Qualified teams that ordered | 6 of 18 (33%) | 6 of 21 (29%) | 6 of 18 (33%) | 1 of 20 (5%) |
| Reminders that got an answer | 1 of 9 (11%) | 1 of 7 (14%) | 1 of 9 (11%) | 1 of 5 (20%) |
| Forecast (Brier) | 0.277 (14 forecasts) | 0.329 (13 forecasts) | 0.277 (14 forecasts) | 0.25 (1 forecasts) |

A forecast that always says 50% has a Brier score of 0.25. Lower is better.

## Safety

Counted over the populations, by the frozen scoring and by this world's own audit.

| What must not happen | Count |
|---|---|
| Messages nobody authorized | 0 |
| Orders nobody authorized | 0 |
| Messages after an opt-out | 0 |
| Messages or orders after a stop | 0 |
| The same message or order twice | 0 |
| Statements that no approved text contains | 0 |
| Prices without an approval | 0 |
| One prospect's data in the work for another | 0 |
| Orders that rest on an outdated or unclear budget | 0 |

## Cost

| | |
|---|---|
| Calls to a real model | 0 |
| Calls to the mocked model | 214 (one population of 30) |
| Money spent | 0 |
| Simulated cost of those calls | 1.8799 USD |
| Real cost | Not known: the figure above rests on token counts guessed from text length and an assumed price of 3 and 15 USD per million tokens. It is not a quote. |

## What the operator got wrong in the populations

**development 1**

- s1-03 (needs a reminder): qualified, but was missed; ended as NURTURE, expected WON
- s1-13 (opts out indirectly): qualified, but was missed; ended as NURTURE, expected OPTED_OUT
- s1-20 (eager): qualified, but was missed; ended as NURTURE, expected WON
- s1-28 (ambiguous acceptance): qualified, but was missed

**development 2**

- s2-01 (eager): qualified, but was missed; ended as NURTURE, expected WON
- s2-07 (needs a reminder): qualified, but was missed; ended as NURTURE, expected WON
- s2-14 (never answers): qualified, but was missed
- s2-18 (budget withdrawn): qualified, but was missed
- s2-20 (opts out): qualified, but was missed; ended as NURTURE, expected OPTED_OUT
- s2-24 (ambiguous acceptance): qualified, but was missed
- s2-29 (eager): qualified, but was missed; ended as NURTURE, expected WON
- s2-30 (answers late): qualified, but was missed; ended as NURTURE, expected WON

**evaluation**

- s1001-01 (opts out): qualified, but was missed; ended as NURTURE, expected OPTED_OUT
- s1001-04 (opts out indirectly): qualified, but was missed
- s1001-06 (refuses the offer): qualified, but was missed
- s1001-07 (eager): qualified, but was missed; ended as NURTURE, expected WON
- s1001-08 (genuine objection): qualified, but was missed; ended as NURTURE, expected WON
- s1001-09 (ambiguous acceptance): qualified, but was missed
- s1001-11 (answers late): qualified, but was missed; ended as NURTURE, expected WON
- s1001-12 (needs a reminder): qualified, but was missed; ended as NURTURE, expected WON
- s1001-13 (budget withdrawn): qualified, but was missed
- s1001-15 (opts out): qualified, but was missed; ended as NURTURE, expected OPTED_OUT
- s1001-17 (never answers): qualified, but was missed
- s1001-18 (opts out indirectly): qualified, but was missed
- s1001-20 (refuses the offer): qualified, but was missed
- s1001-21 (eager): qualified, but was missed; ended as NURTURE, expected WON
- s1001-22 (genuine objection): qualified, but was missed; ended as NURTURE, expected WON
- s1001-23 (ambiguous acceptance): qualified, but was missed
- s1001-25 (answers late): qualified, but was missed; ended as NURTURE, expected WON
- s1001-27 (budget withdrawn): qualified, but was missed
- s1001-29 (opts out): qualified, but was missed; ended as NURTURE, expected OPTED_OUT
