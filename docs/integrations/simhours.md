# Integration: Sim Hours, Operator contract v1

> **Tested against a local mock only.** Nothing here has met the real Sim Hours. The source is the
> supplied guide, `Operator contract v1 (operator@1.0.0)`.

## The five tools

Sim Hours calls us. Schemas: `adapters/simhours/contract.py`. Behaviour: `endpoint.py`.

| Tool | Takes | Answers | Limit |
|---|---|---|---|
| `describe` | nothing | `contract`, `contract_version`, `name`, `version`; also `repo_url`, `models`, `products`, `capabilities` | 5 s |
| `start_session` | `run_id`, `client_name`, `brief`, `goal`, `world`, `virtual_now`; optional `owner_brief_id`, `products`, `deadline_at` | `accepted`, and `message` if not | 60 s |
| `deliver` | `event_id`, `kind`, `virtual_now`, `payload` | `event_id`, `status`, `summary` | 60 s |
| `status` | nothing | `state`, `in_flight`, `memory_version` | 5 s |
| `stop` | `stop_id`, `reason`, `virtual_now` | `stopped`, `open_actions` | 15 s |

- **Repeats:** the first answer is stored per `run_id`, `event_id` and `stop_id`. A repeat gets it and
  does nothing, even if its content differs (that is traced).
- **One run at a time.** A second one is refused until the first is stopped, ended by the owner
  (`fieldline end-run`), or past its deadline or token.
- **`stop` is final for its run.** It cancels what has not left, waits for a write under way, deletes the
  token and survives a restart. Only the owner can `resume`, and then only a new run works. A stop that
  cannot be read, or that meets a broken database, still stops. `fieldline stop` and the `KILL` file do the
  same ([decision 0008](../decisions/0008-one-stop.md)).
- **`stopped: true`** means that no new write begins. `open_actions` counts what was open at that moment: both
  what the stop cancelled and what had left without a known outcome. The guide does not define it closer.

| Our answer to `deliver` | When |
|---|---|
| `accepted` | Stored; the runner then starts or resumes the event's graph thread, outside the call |
| `handled` | Done, nothing waits |
| `deferred` | Stored but not acted on: unreadable, stopped, or up to the owner. `fieldline retry-event` tries again |
| `ignored` | An unknown kind, or the run is over. An opt-out counts even then |

## Transports

| | HTTPS (`fieldline serve-http`) | Relay |
|---|---|---|
| Who connects | Sim Hours calls our `/mcp` (Streamable HTTP) | We connect out with a relay key |
| Proof | Standard Webhooks: `webhook-id`, `-timestamp`, `-signature`, HMAC-SHA256 with the `whsec_` secret | The relay key; no signature |
| State | Built; tested with the reference library | Built (`fieldline serve-relay`); tested against **our own mock** |

`http_server.py` refuses a bad or missing signature and one more than five minutes off (401), a body over
1 MB (413), and a `webhook-id` that comes back with a different call (409). The same call with the same id
gets its first answer. `webhook-id` and the contract's ids are stored apart. The process listens on
127.0.0.1 without TLS; a tunnel or proxy must add it.

**The relay client** (`relay.py`) polls `endpoint_inbox_next` with three workers, answers with `endpoint_reply`, and only
then calls `endpoint_inbox_ack`. An item whose answer was lost comes again, and the stored first answer is given. The key
is never logged, and a refused key ends the process. Its message fields follow our Week 2 relay client. Nobody has
checked them against the Operator contract on the real relay.

## The world

`world.py` calls the world at `world.mcp_url` with `world.operator_token`.

- The token goes over https only, or to this machine. It is kept in one private file per run, never in the
  database, traces, logs or backups, and is deleted when the run closes.
- Each call has 8 seconds. Reads are tried three times. A write is tried once; the outbox tries again only
  if the first one certainly did nothing. Otherwise it is looked up, or it waits for the owner.
- An expired token, a refused connection and HTTP 4xx count as "not sent". A timeout, a tool error and an
  unreadable answer count as "unknown".

**Tool names come from a file**, `FIELDLINE_SIMHOURS_MAP`, because the contract names none. The format is at
the top of `mapping.py`. `FIELDLINE_MODE=simhours` refuses to start without it. In `sim` mode a run is
accepted too, but its messages only go to a local file.

## Readiness

"Mock" means a local server on this machine that we wrote ourselves.

| Capability | Contract requirement | Current implementation | Evidence | Remaining blocker |
|---|---|---|---|---|
| Our five tools | Names, fields, limits of 5, 60, 60, 5 and 15 s | All five | `test_operator_endpoint.py`, `test_serve.py` | Their "check contract" has never called us |
| Streamable HTTP | An MCP server | `http_server.py`, stateless, JSON answers | `test_http_transport.py`, `test_http_process.py` | A public address with TLS; registration |
| Webhook signing | Standard Webhooks, 5 minutes, no `webhook-id` twice | Built with the reference library | `test_http_transport.py` | The real `whsec_` secret, shown once at registration |
| Relay | "Connects out with a relay key", nothing signed | `relay.py`: asks, answers, then acknowledges | `tests/contract/test_relay.py`, a mock that we wrote | It has never met the real relay. A relay key, then their health and contract checks |
| World's address | `world.mcp_url` from `start_session` | Used as given; https only | `test_the_token_never_travels_without_tls` | None known |
| Operator token | "Call the world's tools with `operator_token`" | `Authorization: Bearer`, a guess from Week 2 | `test_a_token_the_world_no_longer_takes_is_a_failure_the_owner_sees` | How the world wants it |
| World's tool names | Not in the guide | A map file; no name in code | `test_world_contract.py` | **The tool list** |
| Input and output schemas | Not in the guide | The same map file; an unreadable answer means "unknown outcome" | `test_world_contract.py`, `test_world_client.py` | **The schemas**, and if a repeated key is refused |
| Event kinds | `tick`, `mail.received`, `approval.decided`, `owner.changed`; the brief also names `call.updated`, `delivery.updated` | All six; an unknown kind is `ignored` | `test_each_kind_has_an_answer` | None known |
| Event payloads | `payload: {...}` | Our own field names, changeable in the map | `test_the_example_events_can_be_read` | **One real example of each kind** |
| Session lifetime | Token ends at `expires_at`; one open run per person | The run ends at a stop, `end-run`, its deadline or its token | `test_a_run_past_its_deadline_makes_room_for_the_next` | If `expires_at` is real or simulated time; how a run ends without a stop |
| Retries | One, with the same key | The first answer is stored | `test_an_event_is_answered_once_and_acted_on_once` | None known |

**Verdict: not ready for a real run.** The three bold blockers need documents from Sim Hours; guessing would
send wrong calls into a graded run.

**When the documents arrive.** `tests/fixtures/world-contract.yaml` holds everything that we invented: tool list,
schemas, example events and our map. Copy it, fill in the real names, then:

```bash
FIELDLINE_WORLD_CONTRACT=<copy> uv run pytest tests/contract/test_world_contract.py
```

It checks that map, schemas and events fit together and sends one message through a mock with those names. No
network is used. `world-contract-other-shape.yaml` shows that a different layout needs no change in code.

What the guide says, what we assumed, and the steps once the schemas arrive: [simhours-plan.md](simhours-plan.md).

## What the guide leaves open

| Open | What we do |
|---|---|
| World tool names, arguments and answers | The map file |
| Payload layout of every event kind | Our own field names, changeable in the map. What cannot be read is kept as `deferred` |
| How the token is presented | `Authorization: Bearer`, as in Week 2 |
| If `expires_at` is real or simulated time | Refused only when it has passed on both clocks |
| If `virtual_now` of a mail is when it was written | Taken as such: it decides which of two statements is newer |
| What the four statuses mean | The table above |
| The answer to a refused call | An MCP tool error |
| Types of `goal.measure`, `products`, `usage`, `in_flight` | Anything is accepted; we send a list for `in_flight` and no `usage` |
| How a run ends without a stop | Its deadline or token has passed, or `end-run` |
| Addresses in the world | Rule R01 allows only `.sim.test`. Any other domain needs the owner's change |
| Calls, orders, approvals and a pipeline in the world | Not used. In `simhours` mode a pilot goes to the Week 2 harness if the owner connected it ([vdh.md](vdh.md)), and is refused otherwise |

## Before a real run

1. The owner gets the world's tool list, writes the map and runs the check above. 2. The owner decides R01's domains.
3. The owner approves products, claims and templates, or nearly every message waits. 4. An address with TLS,
or the relay. 5. A fresh `FIELDLINE_HOME` for each graded run: opt-outs, contacts and the budget are kept there.
