# Traces of the simulated sales weeks

| File | One line per |
|---|---|
| `steps.jsonl` | Agent step: what started it, its context (sources and hashes), mocked model use and assumed cost, its answer |
| `events.jsonl` | Recorded decision, with its reason and rule. The same `trace_id` links an event to everything it caused |
| `market.json` | Decision of the policy in the mock Sim Hours market: what left, what was refused, and by which rule |

The first two are written by `evals/salesweek.py`, the last by `evals/market_trace.py`. Everyone in here is invented, and
addresses in the sales weeks end in `.sim.test`.
