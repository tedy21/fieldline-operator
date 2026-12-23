# Fieldline Operator

An operator agent that finds, qualifies and serves customers for a small set of registered
products, and hands signed pilots to a delivery factory. Language models only **propose**
(drafts, classifications, plans). Deterministic code decides whether anything is actually
sent, ordered or recorded, and every step is durable and traced.

> **Status: P1 foundation (v0.1.0).** Storage, registries, the policy engine, opt-outs, the
> inbox and outbox, memory, traces, the model gateway and a **provisional** five-tool endpoint
> work and are tested. **There are no agents yet.** Mail goes to a local file only, no model
> provider is connected, and nothing connects to Sim Hours or to the Week 2 Verified Delivery
> Harness (VDH).

## Why it is built this way

| Principle | What it means in the code |
|---|---|
| Code enforces, models propose | Every side effect goes through one executor, which asks the deterministic policy engine first |
| Registries are data | Owners, products, agents, rules and templates live in `registry/` as YAML and are checked against schemas. A new product or rule should need no change in `src/` |
| Durable state first | Inbox, outbox, checkpoints and memory live in SQLite. A process can stop at any line and pick up again without sending anything twice |
| One writer per prospect | Only the Correspondent agent writes to a prospect |
| Ports and adapters | The core depends on interfaces (`ports/`). The sandbox, Sim Hours and VDH are separate adapters (`adapters/`) |
| Simplest thing that works | No agent framework, vector database, message broker or paid dependency |

## Architecture

The executor, agents, scheduler, heartbeat, `delivery`, `vdh_factory_v1` and `owner_manual` are
planned (P2 and P3). The rest exists.

```
            registry/ (YAML + JSON Schema)            market/ (simulation data)
                        │                                       │
┌───────────────────────▼───────────────────────────────────────▼──────────┐
│ src/fieldline_operator                                                    │
│                                                                           │
│  messaging ──► executor ──► context ──► gateway ──► model provider        │
│  (inbox,        │   ▲        (recipes,   (budgets,                        │
│   scheduler,    │   │         budgets)    kill switch)                    │
│   heartbeat)    ▼   │                                                     │
│              policy ──► messaging.outbox ──► ports ──► adapters           │
│                 │                                     ├ sandbox           │
│   agents (registry records, run only by the executor) ├ simhours          │
│   memory · persistence · observability                ├ vdh_factory_v1    │
│                                                       └ owner_manual      │
└───────────────────────────────────────────────────────────────────────────┘
```

| Package | Responsibility |
|---|---|
| `agents` | Maps agent registry records to executor inputs. No side effects |
| `executor` | The single loop that runs every agent step |
| `policy` | `decide(action) → tier + rule ids`, with one check per rule *kind* |
| `memory` | Prospect, work and business memory, plus the suppression list |
| `context` | Prompt assembly from recipes with token budgets, and context manifests |
| `persistence` | SQLite (WAL), migrations, repositories. The only package that issues SQL |
| `messaging` | Inbox dedup, outbox with idempotency keys, virtual clock, scheduler, heartbeat |
| `delivery` | Pilot order domain. Uses `ports` only and never imports an adapter |
| `registry` | Registry loading, validation, versioning and rendered documents |
| `gateway` | Model access with per-agent budgets, retries, kill switch and metering |
| `observability` | JSONL traces, prompt blobs, redaction, cost roll-ups |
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
registry/                 configuration-driven registries: schemas, owners, products, agents, rules, templates
market/                   simulated-market data: world export, prospect personas (no code that runs the app)
evals/                    evaluation cases and results
tests/                    unit / integration / recovery / security / e2e
scripts/                  report generators (RESULTS.md, autonomy index, memory export)
docs/                     integration notes and decision records
```

## Development

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                      # creates .venv and installs the dev tools

uv run pytest                # tests
uv run ruff check .          # lint
uv run ruff format --check . # formatting
uv run mypy                  # type check (strict)
```

### Owner commands

```bash
uv run fieldline status              # counts and flags, no personal data
uv run fieldline approvals           # what waits for you, with the exact text
uv run fieldline approve <id>        # or: deny <id>
uv run fieldline holds               # unclear messages; contact is suspended until you answer
uv run fieldline review <contact> contact-ok   # or: opt-out
uv run fieldline resolve <outbox id> was-sent  # or: not-sent, for an uncertain outcome
uv run fieldline retry-event <session> <event> # a failed event never retries by itself
uv run fieldline explain <outbox id>  # why an action happened
uv run fieldline backup <file>       # safe while running; `restore <file>` starts stopped
uv run fieldline stop                # kill switch; creating $FIELDLINE_HOME/KILL also works
uv run fieldline resume
uv run fieldline render-docs         # regenerate OFFER.md and RULES.md (--check to compare only)
uv run fieldline check-evidence "week2-vdh=<folder>" "week1-copperline=<folder>"
uv run fieldline export-traces traces.jsonl
uv run fieldline serve               # the five provisional tools over local stdio
```

Settings are environment variables, listed in `.env.example`. The program does not read `.env`
itself; use `uv run --env-file .env fieldline ...`.

Runtime data (SQLite databases, the KILL file, local traces) goes in `FIELDLINE_HOME`, which
defaults to `./var/` and is git-ignored.

## Project documents

| Document | Status |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Placeholder. Will be no more than two pages |
| [CLAIMS.md](CLAIMS.md) | Placeholder. Every claim will point to evidence |
| [FAILURES.md](FAILURES.md) | Placeholder |
| [CONTEXT.md](CONTEXT.md) | Placeholder |
| [AUTONOMY.md](AUTONOMY.md) | Placeholder |
| [OFFER.md](OFFER.md), [RULES.md](RULES.md) | **Generated** from `registry/`. A test fails when they are stale |
| `RESULTS.md` | Will be generated from traces |
| [docs/decisions/](docs/decisions/) | Architecture decision records |

## Credits

The gateway's reserve-before-call budget and the SQLite settings follow designs from the Week 2
Verified Delivery Harness (`tedy21/verified-delivery-harness`); no code was copied. Libraries:
`mcp` (transport), `jsonschema` (validation) and `pyyaml` (registry files).
