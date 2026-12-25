# Runbook: the day of a real run

For the owner. The steps that only you may take are marked **you**. This was rehearsed on one machine against a mock
world only. Never paste a secret or token into a chat, a commit or a log.

To practise without any real setting: [local-world.md](local-world.md).

## 1. Before anything starts

1. **You:** get the world's tool list, one example of each event, and the endpoint secret or a relay key. With
   them, follow [the plan](integrations/simhours-plan.md). Without the tool list, stop here.
2. **You:** decide, in `registry/`. What each decision means: [owner-decisions.md](owner-decisions.md).

   | What | File | Edit |
   |---|---|---|
   | Pilot price | `pricing/prices.yaml`, `dh-pilot` | `amount: "<0.00>"`, `currency: <EUR>`, `effective_date: "<not after the simulated date>"`, and the three lines below |
   | Templates | `templates/*.yaml` | the three lines below, for each one you accept |
   | Products | `products/*.yaml` | the same |
   | Claims | `claims/*.yaml` | the same. Not `dh-c5`: its evidence is only partial |
   | Domain | `rules/rules.yaml`, R01, **and** the pattern in `schemas/rule.schema.json` | only the domain that Sim Hours names |
   | Goal | `owners/owner.yaml` | `target`, `period_days`, `deadline`, `status: confirmed` |

   ```yaml
   approval_status: approved
   approved_by: owner-dev
   approved_on: "2026-12-25"
   ```

3. Run `uv run fieldline render-docs` and `uv run pytest tests/unit/test_registry.py`. One test then fails on purpose,
   `test_committed_registry_invents_no_price_and_no_approval`: change it to list what you approved.
4. `cp .env.example .env`, then set `FIELDLINE_MODE=simhours`, `FIELDLINE_HOME` (a **new** folder for each run),
   `FIELDLINE_SIMHOURS_MAP` and `SIMHOURS_OPERATOR_SECRET`. Git ignores `.env`.

**Decide before the first start.** The first command that opens a home copies the registry into it, even `status`.
After that, an edited file is only a proposal. `preflight` is the exception: it creates nothing.

## 2. Start

```bash
alias fl='uv run --env-file .env fieldline'
fl preflight                     # must end without BLOCKS; read each CHECK line yourself
fl serve-http --port 8080        # keep it open; it listens on this machine only
```

**You:** put a tunnel with TLS in front of port 8080, register its address with `/mcp` at the end, and run their contract check.
Then do one practice run, with its own home folder. Only then the graded one.

## 3. While it runs, in a second terminal

| How often | Command | Do |
|---|---|---|
| Every few minutes | `fl approvals` | Read the exact text **and what they wrote last**: the rules miss a withdrawal in unusual words. Then `fl approve <id>` or `fl deny <id>` |
| The same | `fl holds` | Read every message shown, then `fl review <contact> contact-ok --seen <code>`, `opt-out` or `keep-holding` |
| The same | `fl pauses` | **All mail waits.** Read the message, then `fl resume-sending <ref> --seen <code>` with `--from <address>` or, if you are sure, `--nobody-we-write-to` |
| The same | `fl notifications` | See below |
| Now and then | `fl status`, `fl progress` | Look for events that failed, and at the goal |

| You see | It means | Do |
|---|---|---|
| "no pilot price is approved", but you set one | The simulated date is before `effective_date`, or the home is older than your edit | `fl preflight` shows both |
| "the recipient is outside the sandbox" | R01 does not allow this domain | Stop. Decide, then start with a new home |
| Events are `deferred` | Their payload has another layout than the map | Correct the map, restart, then `fl retry-event <session> <event>` |
| An uncertain order | The factory cannot be reached | Nothing: it is looked up at every heartbeat. If it lasts, check the harness |
| An uncertain message | It may have arrived | Look in the world first, then `fl resolve <id> was-sent` or `not-sent` |
| "accepted a pilot", but no order | No factory is connected ([vdh.md](integrations/vdh.md)) | You place it by hand, or not at all |
| "restriction log" in a notification | Nothing is sent any more | Look for the file or its copy first. Then `fl rebuild-restrictions`, and answer `fl holds` |
| "an event id came back with new content" | Two contents under one id. The people in both are on hold | `fl holds` shows both. Answer as usual |
| Anything you cannot explain | | `fl explain <id>`; if in doubt, stop |

**Stop:** `fl stop`. It ends that run for good. If the program does not answer, create the file `KILL` in the home folder.
A crash needs nothing special: start `serve-http` again with the same `.env`.

## 4. Afterwards

```bash
fl backup <file>                 # facts, without tokens
fl export-traces <file>
fl progress
```

Traces and backups hold what people wrote. Look at them before you share them.
