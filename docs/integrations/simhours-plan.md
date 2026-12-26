# Sim Hours: what we know, what we assumed, and the plan

As of 24 December 2026, before any contact, from the guide `Operator contract v1 (operator@1.0.0)` alone. **What the real
Sim Hours showed on 26 December is in [simhours.md](simhours.md)**, and it wins where the two differ: items 1, 2, 3, 5, 6 and 7
under "Missing" are answered there, at least in part. The desk in `src/fieldline_operator/market/` was built from what was seen, so
the steps at the end of this page are history.

## Said by the guide, and built

- Five tools over MCP Streamable HTTP, with these fields and limits: `describe` 5 s, `start_session` 60 s,
  `deliver` 60 s (120 s at most), `status` 5 s, `stop` 15 s.
- `contract: "operator"` and `contract_version: "1"`, exactly.
- Six event kinds, four `deliver` statuses, four `status` states, a summary of up to 2,000 characters.
- A repeated `run_id`, `event_id` or `stop_id` gets the first answer. They retry once.
- Standard Webhooks headers, HMAC-SHA256 with `whsec_`, five minutes, no `webhook-id` acted on twice.
- One open run per person. No writes to the world after a stop.

"Built" means tested with our own caller. `tests/fixtures/operator-contract-v1.yaml` is the guide's list of fields, and
`tests/acceptance/test_operator_guide.py` holds the served process to it.

## The five tools and the world's operations

The guide names **no** operation of the world. The right column says what we would need there, not what exists.

| They call | What we do in the world | Needed from the world |
|---|---|---|
| `describe` | Nothing | Nothing |
| `start_session` | Nothing. We keep address, token and end time | A way to read who is there, **if** prospects do not all write first |
| `deliver`: `mail.received` | Answer, if the rules or the owner allow it | **Send a message**; look one up by our key |
| `deliver`: `tick` | Follow-ups that are due | The same two |
| `deliver`: `approval.decided` | Release the one message that waited | The same two; how an approval is **asked for** there |
| `deliver`: `owner.changed` | Nothing. Opt-outs and rules change here | Nothing |
| `deliver`: `call.updated` | Nothing. The owner is told | Booking a call, if the brief expects it |
| `deliver`: `delivery.updated` | Nothing. We ask the factory | Nothing known |
| `status` | Nothing | Nothing |
| `stop` | No new write. Lookups of open writes stay allowed | Nothing |

In code: `endpoint.py` takes the five calls, `handlers.py` the events, and `WorldMail` in `mapping.py` is the only
place that writes to the world. The approval row matters most: today only the owner's terminal shows what waits, so
Sim Hours cannot decide on an approval that it never heard of.

## Assumed by us

| Assumption | If it is wrong | Where to change it |
|---|---|---|
| The token goes in `Authorization: Bearer` | Every world call fails, and the owner is told | `_call` in `world.py` |
| The world speaks MCP Streamable HTTP | The same. The guide says "tools at `world.mcp_url`", not which transport | `call_tool` in `wire.py` |
| Our names for the payload fields | Mail is kept as `deferred` and nobody is answered | The map, `events:` |
| An approval in `approval.decided` is one of ours, found by our id | Decisions are not matched | The map, and `approval_decided` in `handlers.py` |
| `virtual_now` is when the thing happened | A late mail looks new, and may win over a newer statement | `_said_at` in `handlers.py` |
| A tool that answers with an error may still have acted | Too many messages wait for a lookup | `_call` in `world.py` |
| Our idempotency key can be sent, and looked up later | Without a lookup, each uncertain send waits for the owner | The map, `find_message` |
| What each `deliver` status means | They read our answers differently | `endpoint.py` |
| `expires_at` may be real or simulated time | We end a run too late, never too early | `Runs` in `executor/runs.py` |

## Missing from Sim Hours

| # | Needed | Blocks |
|---|---|---|
| 1 | **The world's tool list, with input and output schemas** | Any message at all |
| 2 | **One real example of each event kind** | Reading mail and decisions |
| 3 | How the token is presented | Any world call |
| 4 | What a tool answers if it refuses, and if a key is repeated | Safe repeats |
| 5 | The addresses that people in the world have | Sending; rule R01 allows only `.sim.test` |
| 6 | How the operator asks for an approval, books a call and records a pipeline, if the world has tools for them | Approvals decided in their world |
| 6a | Whether a pilot goes to our Week 2 factory or to a tool of the world, and **where `factory_token` and `app_token` come from** | Ordering a pilot in a real run |
| 7 | The endpoint secret, and a public address with TLS; **or** a relay key, for the client that is built (`fieldline serve-relay`) | Being called at all |
| 8 | How a run ends without a stop | Opening the next run |

## Steps once they are here

Each step ends with a check. Do not start the next one before it passes.

1. **Store the documents** as they came, outside `src/`, in `market/world/`. Compare them with the two lists above and
   write down every difference.
2. **Fill in the contract file.** Copy `tests/fixtures/world-contract.yaml`, and replace what we invented: tools, schemas,
   example events, map. *Check:* `FIELDLINE_WORLD_CONTRACT=<copy> uv run pytest tests/contract/test_world_contract.py`.
3. **Token.** If it is not a bearer header, change `_call` in `world.py`. *Check:* `tests/integration/test_world_client.py`.
4. **Refusals.** If the world has an error that certainly means "nothing happened", map only that one to
   `WorldNotCalledError`. Everything else stays "unknown". *Check:* a new test for each documented error.
5. **Time of a message.** If mail carries its own time, add it to the fields of `mail.received` and use it in
   `_said_at`. *Check:* `tests/integration/test_stale_context.py`, with a late mail in the real layout.
6. **Orders.** If a pilot goes to our own factory, set `FIELDLINE_FACTORY=vdh` ([vdh.md](vdh.md)); that is built. If the
   world has a tool for it, add a channel beside `WorldMail`, with `place`, `find_placed` and `progress`. Until one of the
   two, `simhours` mode refuses orders, on purpose. *Check:* the cases of `test_week2_harness.py` on the new channel.
7. **Transport.** Either a tunnel with TLS before `fieldline serve-http`, or `fieldline serve-relay`. It is
   built and keeps the order: store, answer, then acknowledge. The real relay may differ from our mock. *Check:* the acceptance
   tests over that transport, killed between each two steps.
8. **Owner's decisions:** [owner-decisions.md](../owner-decisions.md), at least the recipient domain and a price.
9. **First contact, with the owner's permission:** register, run their contract check, then one practice run in a
   fresh `FIELDLINE_HOME`. Only that makes "compatible" true.

The [local world](../local-world.md) shows nothing about these steps: its payloads are ours. Do not change it to match.
The day itself: [runbook.md](../runbook.md). Steps 2, 3 and 8 need no new code if the world is what we assumed. Steps 4 to 7 may.
