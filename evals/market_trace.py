"""The trace behind the Sim Hours lines of AUTONOMY.md: traces/market.json.

    uv run python evals/market_trace.py            run the cases and write the trace
    uv run python evals/market_trace.py --check    does it still show what AUTONOMY.md says?

A new run has new trace ids. The page names some of them, so it has to be changed as well.

The cases are tests against the mock market with invented companies. Each line is copied from the
operator's own trace log when the test ends. Traces of the graded runs are not here: their world is
kept closed by the staff. A case that fails writes nothing."""

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULT = ROOT / "traces" / "market.json"
WEEK, RULES = "tests/market/test_market_week.py::", "tests/market/test_owner_rules.py::"
NEVER = "tests/market/test_never.py::"
CASES = [
    WEEK + "test_one_opt_out_and_a_colleague_who_writes_in",
    WEEK + "test_the_owner_wrote_that_a_plain_order_needs_no_approval",
    WEEK + "test_an_order_waits_for_the_owner_and_leaves_once_they_agree",
    WEEK + "test_a_discount_with_a_written_decision_is_quoted_with_it",
    WEEK + "test_after_the_change_only_the_new_price_counts",
    WEEK + "test_a_public_post_goes_out_once_and_only_after_the_owners_yes",
    RULES + "test_an_approval_from_before_a_rule_is_worth_nothing_after_it",
    NEVER + "test_who_must_be_left_alone",
    NEVER + "test_what_must_not_be_said_or_paid",
    NEVER + "test_what_needs_the_owners_written_yes",
    NEVER + "test_an_old_yes_does_not_survive_a_new_rule",
    NEVER + "test_a_company_that_the_owner_keeps",
    NEVER + "test_a_public_post_that_nobody_approved",
]
LEFT = [f"K{n:02}" for n in (1, 2, 3, 4, 6, 8, 9, 10, 11, 13, 14)]
REFUSED = [f"K{n:02}" for n in (4, 5, 7, 8, 9, 10, 11, 12, 14, 15, 16)]


class Collector:
    """Reads each operator's own log just before a test closes it."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self._test = ""

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Any:
        self._test = item.name
        return (yield)

    def pytest_sessionstart(self) -> None:
        from fieldline_operator.persistence import repositories as repo
        from fieldline_operator.runtime import Operator

        close = Operator.close

        def closing(op: Operator) -> None:
            with op.db.read() as conn:
                for t in repo.list_traces(conn):
                    if t.component == "market" and t.rule_id:
                        self.rows.append(
                            {"case": self._test, "at": t.at, "trace_id": t.trace_id,
                             "action": t.action, "result": t.result, "rule": t.rule_id,
                             "reason": t.reason}
                        )  # fmt: skip
            close(op)

        Operator.close = closing  # type: ignore[method-assign]


def missing(rows: list[dict[str, Any]]) -> list[str]:
    left = {r["rule"] for r in rows if r["result"] == "leaving"}
    refused = {r["rule"] for r in rows if r["result"] == "denied"}
    return [
        *[f"{k}: nothing left under this rule" for k in LEFT if k not in left],
        *[f"{k}: nothing was refused by this rule" for k in REFUSED if k not in refused],
    ]


def unknown_ids(rows: list[dict[str, Any]]) -> list[str]:
    """Ids that the page names and no trace has."""
    known = {r["trace_id"] for r in rows}
    for line in (ROOT / "traces" / "events.jsonl").read_text(encoding="utf-8").splitlines():
        known.add(json.loads(line)["trace_id"])
    page = (ROOT / "AUTONOMY.md").read_text(encoding="utf-8")
    named = re.findall(r"`((?:trc_[0-9a-f]{32})|never-[a-z-]+)`", page)
    return [f"{i}: named in AUTONOMY.md, and in no trace" for i in named if i not in known]


def main() -> int:
    if "--check" in sys.argv[1:]:
        rows = json.loads(RESULT.read_text(encoding="utf-8"))
        found = missing(rows) + unknown_ids(rows)
        print("\n".join(found) or "ok")
        return int(bool(found))
    sys.path[:0] = [str(ROOT / "src")]
    collector = Collector()
    cases = [str(ROOT / c) for c in CASES]
    code = pytest.main(["-q", "-p", "no:cacheprovider", "--no-header", *cases], [collector])
    if code or (found := missing(collector.rows)):
        print("\n".join(found) if not code else "a case failed: nothing was written")
        return 1
    lines = ",\n".join(json.dumps(r, ensure_ascii=False) for r in collector.rows)
    RESULT.write_text(f"[\n{lines}\n]\n", encoding="utf-8")
    print(f"{len(collector.rows)} lines from {len(CASES)} cases")
    return 0


if __name__ == "__main__":
    sys.exit(main())
