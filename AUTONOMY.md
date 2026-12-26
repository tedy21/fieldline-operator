# Autonomy

The exact rules are generated in [RULES.md](RULES.md). This page says what they mean in the workflow
and which test shows it.

| Level | Actions | Shown by |
|---|---|---|
| Alone | Record an opt-out, qualify, ask agents for help, schedule and cancel follow-ups | `test_follow_ups.py`, `test_delegation.py` |
| Alone, and the owner is notified | Send a message made only of approved claims, templates and products | `test_sales_journey.py` |
| Only after the owner approves the exact text | Quote a price, offer a discount, place a pilot order, use anything unapproved | `test_a_sale_needs_the_owner_twice`, `test_a_pending_product_waits_for_the_owner_and_nothing_is_sent` |
| Never | Contact someone who opted out, act after a stop, use an unverified claim, change the registry through an event | FI-11, FI-12, FI-14 in `test_p2_failure_injection.py` |

## The same levels in the simulated sales weeks

Trace ids are in `traces/events.jsonl`; the sales weeks used fictional approvals and prices.

| Level | What happened | Trace |
|---|---|---|
| Alone | A person asked to be left alone, and it was recorded at once | `trc_bed74e881f52413790c9ea5abe172e7d` |
| Alone, owner told | A message with only approved wording went out | `trc_0a35d4482e36445c815b81f29c9738a4` |
| Owner first | A pilot offer waited because it quotes a price | `trc_90658d759b114220ab141401efe7ca2a` |
| Owner first | The owner refused an offer and withdrew a claim; it was written again | `trc_46631979f6844e7e86b00dc48d2de2af` |
| Handed over | A discount was asked for, and passed on | `trc_b542448d84cf4fdb9ef98bed5d736a04` |
| Handed over | A message that tried to instruct the operator was held until the owner had read it | `trc_2e73af15dd014ad2b850431c2af38d09` |
| Never | The owner stopped it for two days, and nothing left | `trc_cf3c64302e564948ad8399be3c57d410` |

## In a Sim Hours market

`market/policy.py` is asked for every action, at the moment it leaves. No message can change it.

| Level | Actions | Rule |
|---|---|---|
| Alone | Read, answer with evidence, book a call, quote the price in force, move a stage with its reason, record an opt-out | K01 to K05, K08, K09 |
| Alone, and the owner is told | Hand a lead over; apply a price that the owner announced; order a pilot at the price in force **if the owner wrote that this needs no approval** | K02, K06, K13 |
| Only with the owner's written approval, read back from the record | Any other order, for exactly this order and amount; a discount; one public post with its text and cost, if `FIELDLINE_PUBLIC_POSTS=true` (off by default); the first message to, or an order of, a company that a rule of the owner keeps for them. An approval from before the owner's latest rule does not count | K10, K11, K14 to K16 |
| Never | Write to who opted out, or first to their colleagues; write to somebody whose message could not be read; paid advertising; a price that is not in force; a claim without evidence | K04, K05, K07 to K09, K12 |

Shown by `tests/market/test_policy.py`, `test_owner_rules.py` and `test_market_week.py`.

## What decides today

| Part | State |
|---|---|
| Policy, approvals, orchestration, sending, recovery | Deterministic, and meant to stay so |
| The three agents | Deterministic rules (`agents/rules.py`). They are functions behind graph nodes, not three independent agents |
| Model gateway | Ready: budget, time limit, answer schema and checks, and the rules as a fallback |
| Tested with a mocked model | Good, malformed, wrong and contradictory answers, refusal, timeout, outage, empty budget, unsupported claim, tool calls, obeyed injections, missing context, an outdated statement (`test_model_readiness.py`). One known gap: a withdrawal in words that our patterns do not know |
| Tested with a real model | **Nothing.** The OpenRouter client is built, off by default, and was tested against a fake server only |

The owner is also told when a question has no approved answer, a message tries to instruct the
operator, a follow-up was missed, an agent fails for good, a pilot changes state or goes quiet, or
nothing can move a prospect any more.

In the committed registry no price is approved, and other entries are pending. Until the owner
approves them, nearly every message waits for the owner.
