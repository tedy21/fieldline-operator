# Fieldline Operator

An operator agent that finds, qualifies and serves customers for a small set of registered
products, and hands signed pilots to a delivery factory. Language models only **propose**
(drafts, classifications, plans). Deterministic code decides whether anything is actually
sent, ordered or recorded, and every step is durable and traced.

> **Status: foundation only (v0.1.0).** This repository has its layout, tooling, and
> documentation placeholders. **No agents, policies or business workflows are built yet**, and
> nothing connects to Sim Hours or to the Week 2 Verified Delivery Harness (VDH). Treat every
> architecture statement below as a plan, not as a claim.

## Why it is built this way

| Principle | What it means in the code |
|---|---|
| Code enforces, models propose | Every side effect goes through one executor, which asks the deterministic policy engine first |
| Registries are data | Owners, products, agents, rules and templates live in `registry/` as YAML and are checked against schemas. A new product or rule should need no change in `src/` |
| Durable state first | Inbox, outbox, checkpoints and memory live in SQLite. A process can stop at any line and pick up again without sending anything twice |
| One writer per prospect | Only the Correspondent agent writes to a prospect |
| Ports and adapters | The core depends on interfaces (`ports/`). The sandbox, Sim Hours and VDH are separate adapters (`adapters/`) |
| Simplest thing that works | No agent framework, vector database, message broker or paid dependency |

## Planned architecture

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
cp .env.example .env         # then fill in values locally (never commit .env)

uv run pytest                # tests
uv run ruff check .          # lint
uv run ruff format --check . # formatting
uv run mypy                  # type check (strict)
```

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
| `RESULTS.md`, `OFFER.md`, `RULES.md` | Will be **generated** from traces and registries, never written by hand |
| [docs/decisions/](docs/decisions/) | Architecture decision records |

## Credits

The model gateway, Standard Webhooks signing and SQLite store designs will be adapted from the
Week 2 Verified Delivery Harness (`tedy21/verified-delivery-harness`). Specific credits will be
added as each piece is ported.
