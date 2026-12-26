# Evidence from Week 2

Unchanged copies of the files that prove the claims `dh-c1` to `dh-c6` in [OFFER.md](../OFFER.md). They are here so that nobody
has to look for them in another repository. They are no part of Fieldline Operator: [CLAIMS.md](CLAIMS.md) and
[RESULTS.md](RESULTS.md) in this folder are about the Verified Delivery Harness, and their links lead to files of that project.

| Claim | File |
|---|---|
| `dh-c1` | [the grade of a Larkspur run](evidence/larkspur-attempt6-grade.json) |
| `dh-c2` | [the grade of a Halden run](evidence/halden-run5-grade.json), [CLAIMS.md](CLAIMS.md) |
| `dh-c3` | [CLAIMS.md](CLAIMS.md), [a test](tests/unit/test_trace_real_build.py) |
| `dh-c4` | [the release gate](src/vdh/release/gate.py), [its test](tests/integration/test_generic_unknown_client.py) |
| `dh-c5` (may not be used) | [RESULTS.md](RESULTS.md) |
| `dh-c6` | [a test](tests/integration/test_300_euro_rule.py) |

Original: [verified-delivery-harness](https://github.com/tedy21/verified-delivery-harness). The registry holds the sha256 of each file,
and this compares them, from the root of this repository:

    uv run fieldline check-evidence "week2-vdh=week2-vdh" "week1-copperline=week1-copperline"
