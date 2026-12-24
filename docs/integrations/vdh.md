# Integration: Week 2 Verified Delivery Harness (VDH)

> **The normal runtime can place an approved pilot at the real front door.** It is off by default. Tested with both
> as processes on one machine, with fake tokens and without the harness's build pipeline: an order is stored there and
> stays `queued`. **No order of ours was ever built, released or placed over the internet.**

The Week 2 code is never imported, copied or changed.

```bash
export FIELDLINE_WEEK2="<path to week-2-tech>"
uv run pytest tests/acceptance/test_week2_runtime.py    # `fieldline serve` and `serve-http` against the front door
uv run pytest tests/integration/test_week2_harness.py   # the same client inside the test process
uv run pytest tests/integration/test_factory_client.py  # needs no harness: bad answers, settings, secrets
```

## Switching it on

`FIELDLINE_FACTORY=vdh`, with `VDH_FRONTDOOR_URL` (https, or this machine), `VDH_WEBHOOK_SECRET` (`whsec_...`) and
`VDH_WORLD_FILE`: a YAML file with `mcp_url`, `factory_token` and `app_token`, readable by you alone. If one is
missing, nothing starts. Default is `simulated`: a local file in `sim` mode, and no orders at all in `simhours` mode.
Each order still needs your approval (R14).

## What is connected

| Operation | State | Evidence |
|---|---|---|
| `describe` | Asked before each order. Another contract version gets none | `test_another_contract_version_gets_no_order` |
| `submit_order`, a new product | **Works from the normal runtime**, in both modes | `test_an_approved_pilot_reaches_the_harness_once`, `test_an_order_out_of_a_run_in_a_world` |
| `order_status` | Works. Only `queued` was seen; the later states only in the simulated factory | the same; `test_pilot_delivery.py` |
| A build, a release, a live product | **Never run from an order of ours** | |
| `submit_order`, a change | **Missing.** The channel drops the `product_id` that the harness returns, and a change needs it | `FactoryV1Channel.place` |
| `deliver` | **Missing.** Nothing a customer writes about a running product is passed on | |
| Cancelling an order | **Not in Factory contract v1.** After a withdrawal the owner has to act | |
| Telling the customer about progress | **Missing.** Only the owner is told | |
| Router setup | Another channel: the owner's own list of jobs. In `simhours` mode refused | `test_each_product_uses_its_own_channel` |

## What holds, checked against the real front door

| Question | Result | Test |
|---|---|---|
| Can an order leave without the owner? | No, nor after a withdrawal | `test_an_approved_pilot_reaches_the_harness_once`, `test_the_harness_never_hears_of_a_refused_or_withdrawn_order` |
| After a stop and a restart? | No | `test_a_stop_keeps_an_approved_order_away_from_the_harness` |
| Our process dies after the harness took it? | Looked up after the restart. One order | `test_a_crash_after_the_harness_took_the_order` |
| The answer is lost? | Looked up, not sent again | `test_a_lost_answer_is_looked_up_and_not_ordered_again` |
| The harness is down? | The order waits as "uncertain", however long, and then arrives once | `test_a_harness_that_is_down_leaves_the_order_open_and_then_gets_it_once` |
| The same order twice, also after its restart? | One order | `test_the_same_order_twice_is_one_order_there` |
| An unsigned call? | Refused with 401 | `test_an_unsigned_order_is_refused_there` |
| Do secrets stay out of our files and log? | Yes | `test_an_approved_pilot_reaches_the_harness_once` |

This rests on our outbox key: it gives the `order_id`, and the harness accepts an id once per `run_id`. "Unknown order"
is recognised by the harness's own words, because the contract has no code for it. If those words change, an order
that never arrived stays open instead of being sent again.

## Before a real order

1. **Where the client's `world` comes from** in Week 3 is not documented. The operator's own `world.operator_token` is
   not it: Factory v1 wants a `factory_token` and an `app_token`. The file is the same for all orders, so it fits one client
   at a time.
2. The harness runs on the same machine, or gets a public address with TLS.
3. One order is built to the end. That costs model calls in Week 2 and needs the owner's permission.
