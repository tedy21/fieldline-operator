"""What a person said last is what counts. If that is not clear, the operator asks, and never acts
on the older statement."""

import json
import shutil
from datetime import timedelta
from typing import Any

import pytest

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.common import iso
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow

SESSION = "run-1"
PROBLEM = "We have a backlog of changes for our Python backend service."
NEED = f"{PROBLEM} We have a budget and I decide. We want to start this month."
NO_BUDGET = "We do not have a budget yet."


def say(h: Any, event_id: str, text: str, *, days: float = 1, said: Any = None) -> None:
    """The person writes `days` after the last message, or the text is as old as `said`."""
    h.clock.advance(days=days)
    payload = {"from_address": "ana@acme.sim.test", "text": text}
    at = iso(said or h.clock.now())
    h.op.deliver(IncomingEvent(SESSION, event_id, "message.received", payload, at))
    h.op.work()


def budget(h: Any) -> str | None:
    return json.loads(h.prospect().qualification_json)["budget"]["value"]


def sent(h: Any) -> str:
    return "\n".join(m["body"] for m in h.mail.sent())


def actions(h: Any, purpose: str) -> list[str]:
    with h.op.db.read() as conn:
        return [
            repo.get_outbox(conn, a.outbox_id).state
            for a in workflow.actions_of(conn, h.prospect().prospect_id)
            if a.purpose == purpose
        ]


def approvals(h: Any) -> list[Any]:
    with h.op.db.read() as conn:
        return [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]


# ---------------------------------------------------------------- corrections and withdrawals


@pytest.mark.parametrize(
    ("first", "then", "state"),
    [
        (f"{PROBLEM} {NO_BUDGET} I decide.", "We have a budget. We want to start this month.",
         "SOLUTION_PROPOSED"),
        (f"{PROBLEM} We have a budget and I decide.", f"{NO_BUDGET} We want to start this month.",
         "NURTURE"),
        (f"{PROBLEM} We have a budget and I decide.",
         "The budget was cancelled. We want to start this month.", "NURTURE"),
        (f"{PROBLEM} We have a budget and I decide. We are just looking.",
         "We want to start this month.", "SOLUTION_PROPOSED"),
        (f"{NEED} We need a mobile app too.",
         "We do not need the mobile app. We want to start this month.", "SOLUTION_PROPOSED"),
    ],
    ids=["budget found", "budget lost", "budget cancelled", "now buying", "need withdrawn"],
)  # fmt: skip
def test_the_later_statement_counts(sales, first: str, then: str, state: str) -> None:
    say(sales, "e1", first)
    assert sales.prospect().state != "SOLUTION_PROPOSED"
    say(sales, "e2", then)
    assert sales.prospect().state == state


def test_what_was_said_in_an_earlier_session_is_older(sales) -> None:
    """Its virtual clock may have been ahead of ours, so times of two sessions do not compare."""
    say(sales, "e1", f"{PROBLEM} We have a budget and I decide.", days=30)
    sales.op.start_session("run-2", {})
    sales.clock.advance(days=-20)
    payload = {"from_address": "ana@acme.sim.test", "text": NO_BUDGET}
    sales.op.deliver(IncomingEvent("run-2", "e1", "message.received", payload))
    sales.op.work()
    with sales.op.db.read() as conn:
        prospect = workflow.find_prospect(conn, "run-2", sales.contact().contact_id)
    assert json.loads(prospect.qualification_json)["budget"]["value"] == "no"


# ---------------------------------------------------------------- no order, no certainty


def test_two_statements_of_the_same_moment_are_not_put_in_order(sales) -> None:
    say(sales, "e1", f"{PROBLEM} We have a budget and I decide.")
    say(sales, "e2", f"{NO_BUDGET} We want to start this month.", days=0)
    assert budget(sales) is None
    assert sales.prospect().state == "QUALIFICATION_PENDING"
    assert "budget" in sales.mail.sent()[-1]["body"].lower()  # it asks
    assert [t.result for t in sales.traces("evidence.unclear")] == ["budget"]
    say(sales, "e3", "Yes, we have a budget.")
    assert sales.prospect().state == "SOLUTION_PROPOSED"


def test_a_correction_that_says_so_needs_no_clock(sales) -> None:
    say(sales, "e1", f"{PROBLEM} We have a budget and I decide.")
    say(sales, "e2", f"Correction: {NO_BUDGET} We want to start this month.", days=0)
    assert budget(sales) == "no"


def test_a_message_that_contradicts_itself_is_asked_about(sales) -> None:
    say(sales, "e1", f"{NEED} {NO_BUDGET}")
    assert budget(sales) is None
    assert sales.prospect().state == "QUALIFICATION_PENDING"


def test_a_contradiction_that_stays_goes_to_the_owner(sales) -> None:
    for n in range(4):
        say(sales, f"e{n}", f"{NEED} {NO_BUDGET}")
    assert "SOLUTION_PROPOSED" not in {t.result for t in sales.traces("prospect.moved")}
    assert any("still unclear: budget" in note for note in sales.notes())


# ---------------------------------------------------------------- late and repeated events


def test_an_older_statement_that_arrives_late_does_not_win(sales) -> None:
    start = sales.clock.now()
    say(sales, "e2", f"{PROBLEM} {NO_BUDGET} I decide. We want to start this month.", days=3)
    say(sales, "e1", "We have a budget.", said=start)
    assert budget(sales) == "no"
    assert sales.prospect().state == "NURTURE"


def test_a_repeated_event_is_not_a_new_statement(sales) -> None:
    first = f"{PROBLEM} We have a budget and I decide."
    say(sales, "e1", first)
    said = sales.clock.now()
    say(sales, "e2", f"{NO_BUDGET} We want to start this month.")
    before = sales.mail.sent()
    say(sales, "e1", first, said=said)
    assert budget(sales) == "no"
    assert sales.mail.sent() == before


def test_an_old_text_under_a_new_id_does_not_undo_a_correction(sales) -> None:
    first = f"{PROBLEM} We have a budget and I decide."
    say(sales, "e1", first)
    say(sales, "e2", f"{NO_BUDGET} We want to start this month.")
    say(sales, "e3", first)
    assert budget(sales) is None  # meant again, or only sent again? It asks
    assert "SOLUTION_PROPOSED" not in {t.result for t in sales.traces("prospect.moved")}


# ---------------------------------------------------------------- after an offer


@pytest.fixture
def offered(sales) -> Any:
    """The pilot terms were approved and sent."""
    say(sales, "e1", NEED)
    say(sales, "e2", "Please describe the pilot.")
    sales.approve_all()
    assert sales.prospect().state == "PILOT_PROPOSED"
    return sales


class LosesTheAnswer(SandboxOrders):
    """Takes the order, and the connection breaks before it can say so."""

    def place(self, order: Any) -> str:
        super().place(order)
        raise TimeoutError


class LosesPilotAnswers(SandboxMail):
    def send(self, message: Any) -> str:
        reference = super().send(message)
        if "100.00" in message.body:
            raise TimeoutError
        return reference


@pytest.fixture
def maybe_offered(make_harness, sales_settings) -> Any:
    """The pilot terms were approved, and nobody knows if they arrived."""
    mail = LosesPilotAnswers(sales_settings.home / "sandbox-mail.jsonl")
    orders = SandboxOrders(sales_settings.home / "orders.jsonl")
    h = make_harness(using=sales_settings, mail=mail, orders=orders)
    say(h, "e1", NEED)
    say(h, "e2", "Please describe the pilot.")
    h.approve_all()
    return h


def test_a_withdrawal_after_the_proposal_ends_the_offer(sales) -> None:
    say(sales, "e1", NEED)
    assert sales.prospect().state == "SOLUTION_PROPOSED"
    say(sales, "e2", NO_BUDGET)
    assert sales.prospect().state == "NURTURE"
    say(sales, "e3", "Please describe the pilot.")
    assert actions(sales, "pilot") == []
    assert any("took back" in note and "budget" in note for note in sales.notes())


def test_an_acceptance_with_a_withdrawal_orders_nothing(offered) -> None:
    say(offered, "e3", f"We accept the pilot. Correction: {NO_BUDGET}")
    assert approvals(offered) == []
    assert actions(offered, "order") == []


def test_an_order_that_waits_is_withdrawn(offered) -> None:
    say(offered, "e3", "We accept the pilot.")
    assert actions(offered, "order") == ["pending"]
    say(offered, "e4", "The budget was cancelled.")
    assert actions(offered, "order") == ["cancelled"]
    assert offered.approve_all() == 0
    assert offered.orders.placed() == []


def test_the_withdrawal_counts_from_the_moment_it_is_stored(offered) -> None:
    """No agent has read it yet, and the owner says yes to the order in between."""
    say(offered, "e3", "We accept the pilot.")
    (waiting,) = approvals(offered)
    offered.deliver("e4", text="The budget was cancelled.")
    assert offered.outbox_state(waiting.subject_id) == "cancelled"
    assert approvals(offered) == []
    offered.op.work()
    assert offered.orders.placed() == []


def test_a_message_that_waits_is_withdrawn_before_anybody_reads_the_new_one(sales) -> None:
    say(sales, "e1", NEED)
    say(sales, "e2", "Please describe the pilot.")
    (waiting,) = approvals(sales)
    sales.deliver("e3", text="The budget was cancelled.")
    assert sales.outbox_state(waiting.subject_id) == "cancelled"
    assert approvals(sales) == []


def test_an_offer_that_was_on_its_way_does_not_bring_the_sale_back(maybe_offered) -> None:
    """The pilot terms may have left when the person writes. Later we learn that they had."""
    h = maybe_offered
    assert actions(h, "pilot") == ["uncertain"]
    say(h, "e3", "The budget was cancelled.")
    assert actions(h, "pilot") == ["sent"]
    assert budget(h) == "no"
    say(h, "e4", "We accept the pilot.")
    assert actions(h, "order") == []


def test_an_order_that_was_on_its_way_is_not_forgotten(make_harness, sales_settings) -> None:
    """It cannot be called back. The owner hears both: it was placed, and the budget is gone."""
    orders = LosesTheAnswer(sales_settings.home / "orders.jsonl")
    h = make_harness(using=sales_settings, orders=orders)
    for n, text in enumerate([NEED, "Please describe the pilot.", "We accept the pilot."]):
        say(h, f"e{n}", text)
        h.approve_all()
    assert actions(h, "order") == ["uncertain"]
    say(h, "e9", "The budget was cancelled.")
    assert len(orders.placed()) == 1
    assert h.prospect().state == "WON"
    assert any("an order is already under way" in note for note in h.notes())


def test_a_withdrawal_inside_a_held_message_counts_when_the_hold_ends(offered) -> None:
    """So short a no could also mean the contact, so nothing goes out until the owner looked."""
    say(offered, "e3", "We accept the pilot.")
    say(offered, "e4", "We have no budget.")
    offered.approve_all()
    assert offered.orders.placed() == []
    offered.op.review_hold(
        offered.contact().contact_id,
        opt_out=False,
        by="owner-dev",
        seen=offered.op.hold_code(offered.contact().contact_id),
    )
    offered.op.work()
    assert offered.orders.placed() == []
    assert budget(offered) == "no"


def test_a_budget_that_came_back_is_offered_again_and_needs_approval_again(offered) -> None:
    say(offered, "e3", NO_BUDGET)
    say(offered, "e4", "We accept the pilot.")
    assert actions(offered, "order") == []
    say(offered, "e5", "We have a budget again. We want to start this month.")
    assert offered.prospect().state == "SOLUTION_PROPOSED"
    say(offered, "e6", "Please describe the pilot.")
    assert len(approvals(offered)) == 1


def test_a_harmless_message_does_not_end_the_offer(offered) -> None:
    say(offered, "e3", "Thank you. The budget is not a problem. Is it built with Python?")
    assert offered.prospect().offer == "pilot"
    say(offered, "e4", "We accept the pilot.")
    offered.approve_all()
    assert offered.prospect().state == "WON"


@pytest.mark.parametrize("text", ["We accept the pilot.", "We decided against the pilot."])
def test_a_late_yes_or_no_goes_to_the_owner(offered, text: str) -> None:
    before = offered.clock.now()
    say(offered, "e4", "Is it built with Python?", days=2)
    say(offered, "e3", text, said=before + timedelta(days=1))
    assert actions(offered, "order") == []
    assert offered.prospect().state == "PILOT_PROPOSED"
    assert any("arrived late" in note for note in offered.notes())


def test_an_old_checkpoint_does_not_bring_a_statement_back(offered) -> None:
    """`graph.db` from the time when the order waited for the owner."""
    say(offered, "e3", "We accept the pilot.")
    home = offered.settings.home
    offered.op.close()
    for path in home.glob("graph.db*"):
        shutil.copy(path, home / f"old-{path.name}")
    offered.op = offered._open()
    say(offered, "e4", "The budget was cancelled.")
    offered.op.close()
    for path in home.glob("graph.db*"):
        path.unlink()
    for path in home.glob("old-graph.db*"):
        path.rename(home / path.name.removeprefix("old-"))
    offered.op = offered._open()
    offered.op.work()
    offered.approve_all()
    offered.op.beat()
    assert offered.orders.placed() == []
    assert budget(offered) == "no"
    assert offered.prospect().offer == "none"
