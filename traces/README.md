# Traces of the simulated sales weeks

| File | One line per |
|---|---|
| `steps.jsonl` | Agent step: what started it, its context (sources and hashes), mocked model use and assumed cost, its answer |
| `events.jsonl` | Recorded decision, with its reason and rule. The same `trace_id` links an event to everything it caused |

Written by `evals/salesweek.py`. Everyone in here is invented, and addresses end in `.sim.test`.
