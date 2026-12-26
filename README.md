# Fieldline Operator

An operator agent that finds, qualifies and serves customers for a small set of registered
products, and hands signed pilots to a delivery factory. Language models only **propose**
(drafts, classifications, plans). Deterministic code decides whether anything is actually
sent, ordered or recorded, and every step is durable and traced.

> **Status: worked in Sim Hours, with rules and without a language model.** In `market` mode it answers mail, books calls, quotes
> and orders pilots in a Sim Hours world ([what happened](docs/integrations/simhours.md)). It has never met a real customer.
> In `sim` mode `fieldline serve` takes events and runs a whole sale from them, with
> approvals, follow-ups, a heartbeat and crash recovery ([results](RESULTS.md),
> [evaluation](evals/REPORT.md)). The agents decide by **rules**. A client for OpenRouter is built and
> off by default; it has only met a fake server, and no language model has ever run here. The five tools of the Sim Hours
> Operator contract v1 passed the real contract check on 26 Dec 2026. By default mail and orders go to
> local files, and nothing connects to the Week 2 Verified Delivery
> Harness (VDH). The owner can switch that on ([how, and what was tested](docs/integrations/vdh.md)).

## Why it is built this way

| Principle | What it means in the code |
|---|---|
| Code enforces, models propose | Every side effect goes through one executor, which asks the deterministic policy engine first |
| Registries are data | Owners, products, agents, rules and templates live in `registry/` as YAML and are checked against schemas. A new product or rule should need no change in `src/` |
| Durable state first | Inbox, outbox, approvals and memory live in SQLite. A process can stop at any line and pick up again without sending anything twice |
| One writer per prospect | Only the Conversation agent writes to a prospect |
| Ports and adapters | The core depends on interfaces (`ports/`). The sandbox, Sim Hours and VDH are separate adapters (`adapters/`) |
| The graph routes, the database knows | LangGraph decides which specialist or check comes next. Its checkpoints hold a position, never a fact or a permission |
| Simplest thing that works | No vector database, message broker or paid dependency |

## Architecture

One page with the whole flow: [ARCHITECTURE.md](ARCHITECTURE.md). `vdh_factory_v1` holds the contract
and the signed client. By default it talks to a simulated local factory.

```
            registry/ (YAML + JSON Schema)            market/ (simulation data)
                        │                                       │
┌───────────────────────▼───────────────────────────────────────▼──────────┐
│ src/fieldline_operator                                                    │
│                                                                           │
│  messaging ──► executor ──► context ──► gateway ──► OpenRouter, off       │
│  (inbox,        │   ▲        (recipes,   (budgets,                        │
│   scheduler)    │   │         budgets)    kill switch)                    │
│                 ▼   │  runner, heartbeat                                  │
│              policy ──► messaging.outbox ──► ports ──► adapters           │
│                 │                                     ├ sandbox           │
│   agents (registry records, run only by the executor) ├ simhours          │
│   memory · persistence · observability                ├ vdh_factory_v1    │
│                                                       ├ openrouter        │
│                                                       └ owner_manual      │
└───────────────────────────────────────────────────────────────────────────┘
```

| Package | Responsibility |
|---|---|
| `agents` | Maps agent registry records to executor inputs. No side effects |
| `executor` | The LangGraph graph (`flow.py`), the code its nodes call, the runner that starts it, and the heartbeat |
| `market` | The desk that works in a Sim Hours world: reading, evidence, rules, orders, one ledger for every write |
| `policy` | `decide(action) → tier + rule ids`, with one check per rule *kind* |
| `memory` | What a person said, the run's brief, what keeps failing in our own work, and the owner's corrections |
| `context` | Prompt assembly from recipes with token budgets, and context manifests |
| `persistence` | SQLite (WAL), migrations, repositories, and the graph's checkpoints. The only package that issues SQL |
| `messaging` | Inbox dedup, outbox with idempotency keys, scheduler |
| `delivery` | Sends an order to its product's channel and follows it. Uses `ports` only |
| `registry` | Registry loading, validation, versioning and rendered documents |
| `gateway` | Model access with a total budget, a time limit, kill switch and metering |
| `observability` | Append-only traces and their export |
| `ports` / `adapters` | Service interfaces and their concrete implementations |

### Boundaries

- **Week 2 VDH** is reached only through `ports` → `adapters/vdh_factory_v1`, over the
  network (Factory contract v1). The Week 2 repository is never imported, vendored or modified.
  See [docs/integrations/vdh.md](docs/integrations/vdh.md).
- **Sim Hours world configuration** is data in `market/world/`. It never goes in `src/`.
  See [docs/integrations/simhours.md](docs/integrations/simhours.md).
- **Planning and interim work** stay outside this repository, in the sibling `plan/` and
  `interim/` folders. Nothing from them is copied into the package.

## Repository layout

```
src/fieldline_operator/   application package (see the table above)
registry/                 configuration-driven registries (`registries` is a link to it)
market/                   simulated-market data: world export, prospect personas (no code that runs the app)
evals/                    simulators (fieldline_evals, fieldline_world), scoring, results and report
tests/                    unit / integration / recovery / security / contract / e2e / acceptance / world
traces/, memory/          what the simulated sales weeks left behind
docs/                     integration notes and decision records
```

## Run it

```bash
uv sync
uv run python evals/salesweek.py my-run   # the sales weeks: writes RESULTS.md, traces/ and memory/
uv run fieldline world serve              # a made-up market in your browser, at http://127.0.0.1:8765
uv run pytest tests/acceptance            # the same operator as a real process, killed and restarted
uv run fieldline serve                    # wait for events on stdio, as an MCP server
SIMHOURS_OPERATOR_SECRET=whsec_... uv run fieldline serve-http   # the same over signed HTTP, at /mcp
```

The sales weeks take about 25 seconds, need no key and reach no network. They replace the
committed pages with those of the new run; `git restore RESULTS.md traces memory` brings them back.

## Development

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                      # creates .venv and installs the dev tools

uv run pytest                # tests
uv run ruff check .          # lint
uv run ruff format --check . # formatting
uv run mypy                  # type check (strict)

uv run pytest tests/integration/test_flow.py tests/recovery/test_flow_recovery.py   # the graph
uv run python evals/bench_flow.py 10 50   # throughput and checkpoint size, about 40 seconds
FIELDLINE_WEEK2=<folder> uv run pytest tests/integration/test_week2_harness.py tests/acceptance/test_week2_runtime.py   # orders to the real Week 2 front door, on this machine
```

The recovery tests end the operator before and after every graph node, and compare the finished sale with
one that nobody disturbed. To change the flow, edit `SalesFlow.build` and `_choose` in `executor/flow.py`. A
node with an effect must be safe to run twice. Then paste the output of `fieldline graph` into
`docs/decisions/0006-langgraph.md`; a test fails until they match.

### Owner commands

The steps of a real run are in [docs/runbook.md](docs/runbook.md).

```bash
uv run fieldline preflight           # what is still missing for a real run; changes nothing
uv run fieldline status              # counts and flags, no personal data
uv run fieldline approvals           # what waits for you, with the exact text
uv run fieldline approve <id>        # or: deny <id>
uv run fieldline deny <id> --avoid dh-c4 --note "why"   # write it again without this claim, for good
uv run fieldline corrections         # what you told it to avoid; `take-back <id>` ends one
uv run fieldline progress            # goal, pilots and forecasts
uv run fieldline notifications       # everything it told you
uv run fieldline security            # what looked like an attack, and what was refused
uv run fieldline holds               # unclear messages; contact is suspended until you answer
uv run fieldline review <contact> contact-ok --seen <code>   # or: opt-out, keep-holding
uv run fieldline pauses              # messages from nobody knows whom; all mail waits until you answer
uv run fieldline resume-sending <ref> --seen <code> --from <address>   # or: --nobody-we-write-to
uv run fieldline rebuild-restrictions   # after the restriction log was lost or damaged
uv run fieldline resolve <outbox id> was-sent  # or: not-sent, for an uncertain outcome
uv run fieldline retry-event <session> <event> # a failed event never retries by itself
uv run fieldline explain <outbox id>  # why an action happened
uv run fieldline graph               # draw the sales graph (Mermaid)
uv run fieldline graph <trace or outbox id>   # the nodes this work went through, and where it waits
uv run fieldline prune-graph         # delete old checkpoints of finished work (--keep-days, --dry-run)
uv run fieldline backup <file>       # safe while running; `restore <file>` starts stopped
uv run fieldline stop                # kill switch, ends the run for good; creating $FIELDLINE_HOME/KILL also works
uv run fieldline resume              # allow new work; only a new run can start
uv run fieldline render-docs         # regenerate OFFER.md and RULES.md (--check to compare only)
uv run fieldline check-evidence "week2-vdh=week2-vdh" "week1-copperline=week1-copperline"
uv run fieldline export-traces traces.jsonl
uv run fieldline end-run             # close the open run, so that another can open
uv run fieldline serve               # the five contract tools over local stdio, and the agents
uv run fieldline serve-http          # the same over signed Streamable HTTP (--host, --port)
uv run fieldline serve-relay         # the same over the Sim Hours relay
```

Settings are environment variables, listed in `.env.example`. The program does not read `.env`
itself; use `uv run --env-file .env fieldline ...`.

Runtime data (SQLite databases, the KILL file, local traces) goes in `FIELDLINE_HOME`, which
defaults to `./var/` and is git-ignored. `operator.db` holds every fact. `graph.db` holds LangGraph's
checkpoints, is in no backup, and can be deleted while the operator is off. `restrictions.db` is the log of who may not be written
to: never delete it or replace it with an older one.

## Project documents

| Document | Status |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Graph, roles, workflow, limits and recovery |
| [CLAIMS.md](CLAIMS.md) | What we say, the file that shows it, and the known gaps |
| [FAILURES.md](FAILURES.md) | What failed, why, and what still does |
| [CONTEXT.md](CONTEXT.md) | What each agent sees |
| [AUTONOMY.md](AUTONOMY.md) | What needs the owner |
| [evals/WEAKNESSES.md](evals/WEAKNESSES.md) | Why teams are missed, above all with new wording, and why the forecasts are poor |
| [evals/REPORT.md](evals/REPORT.md) | **Generated.** Baseline and improved agents, compared |
| [OFFER.md](OFFER.md), [RULES.md](RULES.md) | **Generated** from `registry/`. A test fails when they are stale |
| [RESULTS.md](RESULTS.md) | **Generated** from the simulated sales weeks |
| [traces/](traces/), [memory/](memory/) | Every step of those weeks, and the memory after each |
| [docs/integrations/simhours.md](docs/integrations/simhours.md) | The Operator contract: tools, signatures, transports, open questions |
| [docs/integrations/simhours-plan.md](docs/integrations/simhours-plan.md) | What the guide says, what we assumed, and the steps once the schemas are here |
| [docs/owner-decisions.md](docs/owner-decisions.md) | Eight open decisions, what each one blocks, and a recommendation |
| [docs/local-world.md](docs/local-world.md) | **Synthetic.** Rehearse a whole market in the browser or at the terminal |
| [docs/runbook.md](docs/runbook.md) | The day of a real run, step by step |
| [docs/proposals/](docs/proposals/) | Not built: approval expiry and re-asking, parallel specialists |
| [docs/failure-cases.md](docs/failure-cases.md) | 68 failures, what happens, and the test |
| [docs/reliability.md](docs/reliability.md) | What is guaranteed after a failure and what is not, recovery steps, measurements |
| [docs/decisions/](docs/decisions/) | Architecture decision records |

## Credits

**Own work:** everything in this repository was written for this project with an AI coding assistant,
under the owner's direction. **No model has run**: every token count and
cost in the reports is an estimate for a mocked model.

The gateway's reserve-before-call budget and the SQLite settings follow designs from the Week 2
Verified Delivery Harness (`tedy21/verified-delivery-harness`); no code was copied. Libraries:
`langgraph` and `langgraph-checkpoint-sqlite` (routing, pauses, checkpoints), `mcp`, `starlette`, `uvicorn` and `httpx` (transport), `standardwebhooks` (signatures), `jsonschema`
(validation) and `pyyaml` (registry files).
