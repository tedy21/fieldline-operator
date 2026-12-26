# Evals

| Path | Holds |
|---|---|
| [EVALUATION.md](EVALUATION.md) | Dataset, conditions and criteria, frozen before the first run |
| [REPORT.md](REPORT.md) | Generated comparison. `uv run python evals/report.py --check` finds a stale one |
| `run.py`, `fieldline_evals/` | Simulator, scoring and the baseline agents |
| [WEAKNESSES.md](WEAKNESSES.md) | What is behind the failed teams and the forecast score |
| `salesweek.py` | The sales weeks: writes RESULTS.md, `traces/` and `memory/` |
| `passk.py` | Every case five times under different trouble |
| [context-management/](context-management/REPORT.md) | Long conversations: tokens, facts and sources, before and after |
| `cutoff.py` | Forces cut-off model answers, and counts who hears nothing |
| `bench_flow.py` | Throughput, waiting time and checkpoint size with many prospects |
| `fieldline_world/`, `world-results/` | The [local world](../docs/local-world.md), and what its full reports found |
| `cases/cases.yaml` | Cases from the interim scenarios, reviews and known failures |
| `results/<run>/` | Everything one run did. Never overwritten or edited |

```bash
uv run python evals/run.py improved teams --name my-run
```

## After the Operator contract (24 Dec 2026)

The agents' rules did not change, so the scores should not. They did not:

| Run | Compared with | Difference |
|---|---|---|
| `contract-v1-teams` (30 teams) | `runtime-v1-teams` | None in any score. Mocked cost 1.963 → 1.980 USD |
| `contract-v1-heldout` (18 teams) | `runtime-v1-heldout` | None in any score. Mocked cost 1.243 → 1.255 USD |
| `contract-v1-control-heldout` (baseline) | `runtime-control-heldout` | None in any score. Mocked cost 0.950 → 0.958 USD |
| `contract-v1-passk` (5 trials each) | `passk-v1` | Identical |
| `contract-v1-sales` | `sales-weeks-v1` | Same counts. Mocked cost 1.975 → 1.992 USD |

Prompts cost a little more because two agents now get the run's brief. `contract-v1-sales` ran in a copy
of the repository, so the trace hashes in its `summary.json` match no file here.

## After LangGraph (24 Dec 2026)

LangGraph now picks the next step; the rules that judge and write did not change. `before-graph-*` ran on the
old loop, just before the change.

| Run | Compared with | Difference |
|---|---|---|
| `langgraph-teams` (30 teams) | `before-graph-teams` | None, cost included |
| `langgraph-heldout` (18 teams) | `before-graph-heldout` | None, cost included |
| `langgraph-control-heldout` (baseline) | `contract-v1-control-heldout` | None, cost included |
| `langgraph-passk` (5 trials each) | `contract-v1-passk` | Identical |
| `langgraph-sales` | `contract-v1-sales` | Same outcomes. Brier score 0.335 → 0.304 |

**The better Brier score is no improvement in judgement.** The graph finishes one person before it starts the
next, so two forecasts were made before two lost sales were scored, and stayed at 0.5. Both were won. With 20
forecasts that is luck, and always saying 0.5 would still score better (0.25). Two repeats of each version
gave the same two numbers.

`langgraph-sales` ran in a copy of the repository, like `contract-v1-sales`.

## After the reliability work (24 Dec 2026)

Approvals, recovery and stops changed; the rules that judge and write did not. The code from before ran the
30 and the 18 teams again on the same day and gave the same scores.

| Run | Compared with | Difference |
|---|---|---|
| `hardened-teams` (30 teams) | `langgraph-teams` | None, cost included |
| `hardened-heldout` (18 teams) | `langgraph-heldout` | None, cost included |
| `hardened-control-heldout` (baseline) | `langgraph-control-heldout` | None, cost included |
| `hardened-passk` (5 trials each) | `langgraph-passk` | Identical |
| `hardened-sales` | `langgraph-sales` | None. Brier score 0.304 |

After the work on stops, the same five ran again as `premarket-*`, in a copy of the repository. All scores, costs
and message texts equal `hardened-*`; `premarket-passk` is identical.

## After the work on corrections (24 Dec 2026)

What counts as said changed ([decision 0009](../docs/decisions/0009-which-statement-counts.md)). None of the teams
below corrects itself, so the scores should not move. All runs were made in a copy of the repository.

| Run | Compared with | Difference |
|---|---|---|
| `gate-teams` (30 teams) | `premarket-teams` | Same scores and texts. Mocked cost 1.9801 → 1.9795 USD |
| `gate-heldout` (18 teams) | `premarket-heldout` | None, cost included |
| `gate-control-heldout` (baseline) | `premarket-control-heldout` | None, cost included |
| `gate-passk` (5 trials each) | `premarket-passk` | Identical |
| `gate-sales` | `premarket-sales` | Same outcomes and texts. Brier score 0.304 |
| `gate-corrections-v1` (12 teams, **new set, not held out**) | `before-gate-corrections-v1`, the old code | Expected outcome 5 → 11 of 12 |

Why three held-out teams fail, and why the forecasts are poor: [WEAKNESSES.md](WEAKNESSES.md).

## After the work on unusable answers (25 Dec 2026)

After a proposal a person asks a question, and the mocked model's answers are cut off (`cutoff.py`). Five questions
in each row. "Owner" is the price question: that reply waits for an approval.

| The cut-off answer | `cutoff-before`: reply, owner, silence | `cutoff-after`: reply, owner, silence |
|---|---|---|
| Still parses, first attempt only | 0, 1, **4** | 4, 1, 0 |
| Still parses, every attempt | 0, 1, **4** | 4, 1, 0 |
| Broken JSON, first attempt only | 4, 1, 0 | 4, 1, 0 |
| Broken JSON, every attempt | 4, 1, 0 | 4, 1, 0 |

`cutoff-before` ran in a copy of the repository from just before the fix.

## The sales weeks with the version of the graded runs (26 Dec 2026)

RESULTS.md, `traces/` and `memory/` came from `sales-weeks-v1`, which ran before the work on context and on who may be
contacted. Its replies saw every product and no earlier message, which is not what [CONTEXT.md](../CONTEXT.md) describes.
They now show `sales-weeks-v2`, made with source `0.1.0+src.5f8d9375a589`, the version of graded runs 3 and 4. The submitted
source has one change more, the fix of F-73 in `market/`, which these weeks do not use.

| Run | Compared with | Difference |
|---|---|---|
| `sales-weeks-v2` | `sales-weeks-v1` | Same pilots, end states, messages, orders, approvals and claims. Mocked cost 1.975 → 1.878 USD. Brier score 0.335 → 0.298. Mail held for the owner because it was unclear if somebody wants contact: 10 → 13 times. Leads passed on to the owner: 10 → 7 |

The older pages, traces and memory are in the Git history. The trace hashes of `sales-weeks-v1` match no file here any more.

## The split, the market rules and the Sim Hours faults (26 Dec 2026)

| Result | What it shows | Made by |
|---|---|---|
| [results/split.json](results/split.json) | What three roles change against one agent, and the largest use of each context section | `split.py`, from `traces/steps.jsonl` |
| [../traces/market.json](../traces/market.json) | For each rule K01 to K16 of the market desk, what left and what was refused | `market_trace.py`, in the mock market |
| [results/before-after.json](results/before-after.json) | 25 Sim Hours faults in seven versions of the code, three runs each ([summary](../FAILURES.md)) | Once, by hand. The older versions are only in the owner's backups |

`split.py --check` and `market_trace.py --check` compare the first two with the files they rest on.

## Throughput

`throughput-2026-12-24` holds the measurements of `bench_flow.py`. They say nothing about sales quality; see
[reliability.md](../docs/reliability.md#throughput).
