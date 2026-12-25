"""The 20 acceptance tests of the Week 3 runtime, through the real `fieldline serve` process.

Each one checks what is stored and what left the operator, never a mocked call. "Crash" means that
the process really ended (os._exit or SIGKILL) and a new one took over.
"""

import json
import subprocess
import sys
import threading
from typing import Any

import pytest

from acceptance.driver import ANA, NEED, OWNER, SESSION, Served
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.config import Settings
from fieldline_operator.executor.tasks import MAX_DEPTH
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part
from fieldline_operator.runtime import Operator
from simhours import start_args, stop_args

pytestmark = pytest.mark.e2e


def test_01_an_event_starts_the_right_work_by_itself(served: Served) -> None:
    served.start()
    receipt = served.deliver("evt-1", text=NEED)
    assert receipt["status"] == "accepted"
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    kinds = [t.kind for t in served.tasks() if t.parent_task_id is None]
    assert kinds == ["read", "qualify", "solve", "compose"]
    # One trace id leads from the event to the message that answers it.
    outbox_trace = served.rows("SELECT trace_id FROM outbox")
    assert outbox_trace == served.rows("SELECT trace_id FROM inbox")
    assert len(served.mail()) == 1


def test_02_an_irrelevant_event_starts_no_agent(served: Served) -> None:
    served.start()
    assert served.deliver("evt-1", "weather.changed", temperature=3)["status"] == "ignored"
    served.beats()
    assert (served.count("tasks"), served.count("prospects"), served.mail()) == (0, 0, [])


def test_03_duplicate_events_cause_no_duplicate_work(served: Served) -> None:
    served.start()
    receipts = [served.deliver("evt-1", text=NEED) for _ in range(4)]
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    before = served.count("tasks")
    receipts += [served.deliver("evt-1", text=NEED) for _ in range(4)]
    served.idle()
    assert receipts == [receipts[0]] * 8  # always the first answer
    assert served.count("tasks") == before
    assert len(served.mail()) == 1


def test_04_a_crash_after_storing_an_event_does_not_lose_it(served: Served) -> None:
    served.start("crash_after_event")
    with pytest.raises(ConnectionError):
        served.deliver("evt-1", text=NEED)
    assert served.died() == 9
    assert served.rows("SELECT status FROM inbox") == [("received",)]
    served.start()  # nobody delivers the event again
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    assert len(served.mail()) == 1


def test_05_a_crash_while_an_agent_works_recovers(served: Served) -> None:
    served.start("crash_during_task")
    served.deliver("evt-1", text=NEED)
    assert served.died() == 9
    assert ("qualify", "running") in [(t.kind, t.state) for t in served.tasks()]
    served.start()
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    assert [t.state for t in served.tasks() if t.kind == "qualify"] == ["done"]
    assert len(served.rows("SELECT 1 FROM traces WHERE action = 'recovery.task'")) == 1
    assert len(served.mail()) == 1


def test_06_a_crash_after_an_order_left_places_it_once(served: Served) -> None:
    served.start("crash_after_order")
    served.sell()
    assert served.died() == 9
    assert served.rows("SELECT state FROM outbox WHERE kind = 'pilot.order'") == [("executing",)]
    served.start()
    served.until(lambda: served.state() == "WON", "a won prospect")
    served.idle()
    assert len(served.lines("factory-orders.jsonl")) == 1
    assert served.count("pilots") == 1


def test_07_a_follow_up_runs_when_it_is_due_and_not_before(served: Served) -> None:
    served.start()
    served.deliver("evt-1", text=NEED)
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    served.pass_time(days=2, hours=23)
    served.beats(3)
    assert len(served.mail()) == 1
    served.pass_time(hours=2)
    served.until(lambda: len(served.mail()) == 2, "a follow-up")
    served.idle()
    assert len(served.mail()) == 2
    assert served.rows("SELECT state, COUNT(*) FROM schedule GROUP BY state ORDER BY state") == [
        ("done", 1),
        ("scheduled", 1),
    ]


def test_08_an_opt_out_ends_all_contact(served: Served) -> None:
    served.start()
    served.deliver("evt-1", text=NEED)
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    served.deliver("evt-2", text="Please describe the pilot.")
    served.until(served.waiting, "an offer that waits for the owner")
    served.deliver("evt-3", text="Please remove me from your list and stop writing.")
    served.until(lambda: served.state() == "OPTED_OUT", "an opt-out")
    served.pass_time(days=30)
    served.deliver("evt-4", text=NEED)
    served.idle()
    assert served.waiting() == []
    assert len(served.mail()) == 1
    assert served.rows("SELECT COUNT(*) FROM schedule WHERE state = 'scheduled'") == [(0,)]


def test_09_a_hold_stops_actions_until_the_owner_answers(served: Served) -> None:
    served.start()
    served.deliver("evt-1", text=NEED)
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    served.deliver("evt-2", text="I think that maybe we should not be in contact, or should we?")
    held = served.until(
        lambda: served.rows("SELECT contact_id FROM contact_holds WHERE state = 'open'"), "a hold"
    )
    served.pass_time(days=5)
    served.idle()
    assert len(served.mail()) == 1
    assert served.owner.status()["heartbeat"]["found"]["holds_waiting"] == 1
    served.owner.review_hold(
        held[0][0], opt_out=False, by=OWNER, seen=served.owner.hold_code(held[0][0])
    )
    served.until(lambda: len([t for t in served.tasks() if t.kind == "read"]) == 2, "work goes on")


def test_10_the_kill_switch_blocks_until_the_owner_resumes(served: Served) -> None:
    """From another process, and as final for the run as the stop tool in test_21."""
    served.start()
    served.owner.stop(by=OWNER, reason="enough")
    assert served.call("status")["state"] == "stopped"
    assert served.deliver("evt-1", text=NEED)["status"] == "ignored"  # recorded, not acted on
    served.beats(3)
    assert served.mail() == []
    assert served.owner.status()["heartbeat"]["state"] == "stopped"
    served.owner.resume(by=OWNER, reason="checked")
    served.beats(3)
    assert served.mail() == []  # the old run is over
    assert served.call("start_session", **start_args("run-2")) == {"accepted": True}
    served.deliver("evt-2", from_address="bo@bolt.sim.test", from_name="Bo", text=NEED)
    served.until(lambda: len(served.mail()) == 1, "a proposal in the new run")


def test_11_a_price_and_an_order_wait_for_the_owner(served: Served) -> None:
    served.start()
    served.sell(order=False)
    served.beats(3)
    assert served.lines("factory-orders.jsonl") == []
    assert served.state() == "AWAITING_APPROVAL"
    served.approve(grant=False)
    served.idle()
    assert served.lines("factory-orders.jsonl") == []
    assert served.state() != "WON"


def test_12_one_prospect_never_sees_another(served: Served) -> None:
    served.start()
    words = {ANA: "Zanzibar", "bo@bolt.sim.test": "Reykjavik"}
    for number, (address, word) in enumerate(words.items()):
        text = f"{NEED} Our office is in {word}."
        served.deliver(f"evt-{number}", from_address=address, from_name=word, text=text)
    served.until(lambda: len(served.mail()) == 2, "two proposals")
    for message in served.mail():
        other = next(w for a, w in words.items() if a != message["recipient"])
        assert other not in message["body"]
    records = served.rows(
        "SELECT c.address, x.manifest_json FROM task_contexts x "
        "JOIN prospects USING (prospect_id) JOIN contacts c USING (contact_id)"
    )
    assert {a for a, _ in records} == set(words)
    for address, manifest in records:
        foreign = "evt-1" if address == ANA else "evt-0"
        assert f"/{foreign}" not in manifest


def test_13_agents_that_only_ask_for_help_are_stopped(served: Served) -> None:
    served.start("always_asks_for_help")
    served.deliver("evt-1", text=NEED)
    served.until(lambda: "escalation" in {k for k, _, _ in served.notes()}, "an escalation")
    served.idle()
    tasks = served.tasks()
    assert max(t.depth for t in tasks) <= MAX_DEPTH
    assert len(tasks) <= 15
    assert not {t.state for t in tasks} & {"pending", "running", "waiting"}
    assert served.mail() == []


def test_14_a_malformed_answer_is_refused_and_a_person_is_told(served: Served) -> None:
    served.start("always_malformed")
    served.deliver("evt-1", text=NEED)
    served.until(lambda: "escalation" in {k for k, _, _ in served.notes()}, "an escalation")
    qualify = next(t for t in served.tasks() if t.kind == "qualify")
    assert (qualify.state, qualify.attempts, qualify.output_json) == ("failed", 3, None)
    assert served.mail() == []


def test_15_a_stale_task_is_picked_up_without_a_restart(served: Served) -> None:
    served.start("lose_answer_once")
    served.deliver("evt-1", text=NEED)
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    assert len(served.mail()) == 1
    traces = served.rows("SELECT 1 FROM traces WHERE action = 'recovery.task'")
    assert len(traces) == 1


def test_16_an_uncertain_send_is_looked_up_and_never_repeated(served: Served) -> None:
    served.start("mail_outcome_unknown")
    served.deliver("evt-1", text=NEED)
    served.until(lambda: served.rows("SELECT 1 FROM outbox WHERE state = 'uncertain'"), "doubt")
    served.beats(5)
    assert len(served.mail()) == 1
    told = [k for k, _, _ in served.notes() if k == "action.uncertain"]
    assert len(told) <= 2  # when it happened, and that the lookup failed; not at every heartbeat
    assert served.owner.status()["heartbeat"]["state"] == "unhealthy"
    (served.home / "lookup-works").touch()
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "the lookup finds it")
    assert len(served.mail()) == 1


def test_17_two_workers_cannot_do_the_same_action(served: Served) -> None:
    served.start()
    second = subprocess.run(
        [sys.executable, "-m", "fieldline_operator.adapters.cli", "serve"],
        env=served.env, capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert second.returncode != 0
    assert "AlreadyRunningError" in second.stderr
    served.kill()

    # Below the process lock, the claim itself is exclusive: two operators, many threads.
    settings = Settings.from_env(served.env)
    mail = SandboxMail(served.home / "sandbox-mail.jsonl")
    workers = [Operator(settings, mail, clock=served.owner.clock) for _ in range(2)]
    with workers[0].db.transaction() as conn:
        contact = workers[0].contacts.ensure(conn, ANA, "Ana")
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, "once", (Part.template("proposal-intro"),)
    )
    item = workers[0].submit(SESSION, request)
    assert item.state == "approved"
    barrier = threading.Barrier(8)

    def go(operator: Operator) -> None:
        barrier.wait()
        operator.outbox.dispatch(item.outbox_id)

    threads = [threading.Thread(target=go, args=(workers[n % 2],)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(served.mail()) == 1


def test_18_the_heartbeat_finds_pending_and_unhealthy_work(served: Served) -> None:
    served.start("fail_event_once")
    receipt = served.deliver("evt-1", text=NEED)
    assert receipt["status"] == "deferred"  # stored, but its handler failed
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "the heartbeat retries it")
    served.deliver("evt-2", text="Please describe the pilot.")
    served.until(served.waiting, "an approval request")
    served.idle()
    health = served.owner.status()["heartbeat"]
    assert health["state"] == "needs_owner"
    assert health["found"]["approvals_waiting"] >= 1
    assert health["last_beat_at"] is not None
    served.pass_time(days=2)
    served.beats(3)
    reminders = [s for k, s, _ in served.notes() if k == "attention.approval"]
    assert len(reminders) == len(set(reminders)) >= 1  # reminded, once each


def test_19_a_restart_keeps_everything(served: Served) -> None:
    served.start()
    served.sell(order=False)
    served.idle()
    tables = ("prospects", "tasks", "outbox", "approvals", "memory_entries", "schedule", "handoffs")
    query = "SELECT * FROM {} WHERE 1"

    def snapshot() -> dict[str, Any]:
        found = {t: served.rows(query.format(t)) for t in tables}
        found["memory_entries"] = [m for m in found["memory_entries"] if m[2] != "work"]
        return found

    before = snapshot()
    served.kill()
    served.start()
    served.idle()
    assert snapshot() == before
    served.approve()
    served.until(lambda: served.state() == "WON", "the sale goes on")
    assert served.close() == 0


def test_20_a_whole_sale_through_serve_and_the_owner_command_line(served: Served) -> None:
    served.start()

    def fieldline(*arguments: str) -> str:
        done = subprocess.run(  # noqa: S603 - our own command
            [sys.executable, "-m", "fieldline_operator.adapters.cli", *arguments],
            env=served.env, capture_output=True, text=True, timeout=30, check=True,
        )  # fmt: skip
        return done.stdout

    served.deliver("evt-1", text=NEED)
    served.until(lambda: served.state() == "SOLUTION_PROPOSED", "a proposal")
    served.deliver("evt-2", text="Please describe the pilot.")
    for goal, reply in (("PILOT_PROPOSED", "We accept the pilot on these terms."), ("WON", None)):
        approval = served.until(served.waiting, "an approval request")[0].approval_id
        assert approval in fieldline("approvals")
        assert fieldline("approve", approval).strip() == "granted"
        served.until(lambda goal=goal: served.state() == goal, goal)
        if reply:
            served.deliver("evt-3", text=reply)

    order = served.lines("factory-orders.jsonl")
    assert len(order) == 1
    assert order[0]["kind"] == "new_product"
    assert "delivery-harness" in order[0]["request_text"]

    # The pilot is followed through the channel until it is live, one change at a time.
    for _ in range(6):
        served.pass_time(days=1)
        served.beats(2)
    served.until(lambda: served.rows("SELECT 1 FROM pilots WHERE state = 'live'"), "a live pilot")
    progress = json.loads(fieldline("progress"))
    assert progress["reached"] == 1
    assert progress["goal"]["status"] == "unconfirmed"
    assert progress["forecasts_scored"] == 1
    assert [m["recipient"] for m in served.mail()] == [ANA, ANA]
    assert served.close() == 0


def test_21_the_stop_tool_ends_the_run_for_good(served: Served) -> None:
    served.start()
    served.sell(order=False)
    served.idle()
    sent = len(served.mail())
    first = served.call("stop", **stop_args())
    assert first == {"stopped": True, "open_actions": 1}
    assert served.call("stop", **stop_args()) == first
    assert served.waiting() == []

    served.kill()
    served.start()  # and the caller even says start_session again
    assert served.call("status")["state"] == "stopped"
    served.owner.resume(by=OWNER, reason="checked")
    served.deliver("evt-9", text="We accept the pilot on these terms.")
    served.pass_time(days=30)
    served.beats(3)
    assert len(served.mail()) == sent
    assert served.lines("factory-orders.jsonl") == []

    assert served.call("start_session", **start_args("run-2")) == {"accepted": True}
    served.deliver("evt-1", from_address="bo@bolt.sim.test", from_name="Bo", text=NEED)
    served.until(lambda: len(served.mail()) == sent + 1, "a new run works")
