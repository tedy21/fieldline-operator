# Evidence from Week 1

Unchanged copies of the files that prove the claims `cr-c1` and `cr-c2` in [OFFER.md](../OFFER.md). They are here so that
nobody has to look for them in another repository. They are no part of Fieldline Operator.

| Claim | File |
|---|---|
| `cr-c1` | [the experiment with the route command](docs/experiments/2026-12-11-t21-route-command.md) |
| `cr-c2` | [the policy](src/policy/decide.ts) and [its tests](test/rules-engine.test.ts) |

Original: [pi-cache-aware-router](https://github.com/tedy21/pi-cache-aware-router). The registry holds the sha256 of each file, and
this compares them, from the root of this repository:

    uv run fieldline check-evidence "week2-vdh=week2-vdh" "week1-copperline=week1-copperline"
