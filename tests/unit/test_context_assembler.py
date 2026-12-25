"""The Context Assembler on its own: recipes, isolation, budgets, provenance and records."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.agents.model import AGENT_OF, TaskKind
from fieldline_operator.common import new_id, sha256_text
from fieldline_operator.context.assembler import (
    ALWAYS,
    SECTION_OF,
    Assembled,
    ContextError,
    Section,
    SuppliedItem,
    fit,
    verify_record,
)
from fieldline_operator.context.retrieval import ContextItem
from fieldline_operator.memory.service import Scope
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.workflow import Prospect, Task
from fieldline_operator.registry.catalog import load_catalog

ANA, BO = "ana@acme.sim.test", "bo@beta.sim.test"
INPUTS: dict[TaskKind, dict[str, Any]] = {
    TaskKind.READ: {"event_id": "evt-1", "offer": "none"},
    TaskKind.QUALIFY: {"asked": []},
    TaskKind.SOLVE: {},
    TaskKind.ASSESS: {"question": "Does it work?"},
    TaskKind.SUMMARISE_NEED: {"question": "What is needed?"},
    TaskKind.COMPOSE: {
        "purpose": "answer", "topics": [], "questions": [], "product_id": None,
        "first_contact": False, "call_requested": False,
    },
}  # fmt: skip


def arrive(h: Any, address: str, event_id: str, secret: str, session: str = "run-1") -> None:
    payload = {
        "from_address": address,
        "text": f"Hello, we need help with {secret} please",
        "profile": {"business": f"Company of {secret}"},
    }
    h.op.deliver(IncomingEvent(session, event_id, "prospect.arrived", payload))


def prospect(h: Any, address: str = ANA, session: str = "run-1") -> Prospect:
    with h.op.db.read() as conn:
        found = workflow.find_prospect(conn, session, h.contact(address).contact_id)
    assert found is not None
    return found


def finished(h: Any, who: Prospect, kind: TaskKind, record: dict[str, Any], column: str) -> None:
    """Store an earlier agent conclusion the way the workflow does."""
    task = add_task(h, who, kind)
    with h.op.db.transaction() as conn:
        workflow.set_task_state(conn, task.task_id, "done", "2026-12-25T06:00:00.000000Z")
        workflow.update_prospect(conn, who.prospect_id, "x", **{column: json.dumps(record)})


def add_task(
    h: Any, who: Prospect, kind: TaskKind, task_input: Any = None, parent: Task | None = None
) -> Task:
    with h.op.db.transaction() as conn:
        task = h.op.orchestrator._board.add(
            conn,
            TraceContext(new_id("trc"), who.session_id, "evt-1"),
            who.prospect_id,
            kind,
            task_input or INPUTS[kind],
            dedup_key=new_id("key"),
            parent=parent,
        )
        stored = workflow.get_task(conn, task.task_id)
    assert stored is not None
    return stored


def build(h: Any, task: Task) -> Assembled:
    with h.op.db.transaction() as conn:
        result: Assembled = h.op.assembler.assemble(conn, task)
    return result


def everything(assembled: Assembled) -> str:
    return "\n".join(i.content for i in assembled.items)


# ---------------------------------------------------------------- recipes

EXPECTED = {
    TaskKind.READ: {"message"},
    TaskKind.QUALIFY: {"profile", "conversation", "products"},
    TaskKind.SUMMARISE_NEED: {"qualification"},
    TaskKind.SOLVE: {"qualification", "products", "claims", "prices"},
    TaskKind.ASSESS: {"products", "claims"},
    TaskKind.COMPOSE: {"solution", "templates", "claims", "products", "prices", "recent"},
}


@pytest.mark.parametrize("kind", list(TaskKind))
def test_each_agent_task_gets_exactly_its_recipe(h, kind: TaskKind) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    who = prospect(h)
    finished(h, who, TaskKind.QUALIFY, {"result": "QUALIFIED"}, "qualification_json")
    finished(h, who, TaskKind.SOLVE, {"product_id": "delivery-harness"}, "solution_json")
    assembled = build(h, add_task(h, who, kind))
    assert {i.recipe for i in assembled.items} == EXPECTED[kind] | {"instructions", "request"}
    record = h.op.registry
    with h.op.db.read() as conn:
        agent = record.catalog(conn).get("agent", AGENT_OF[kind])
    assert assembled.of("instructions")[0].content == agent["instructions"]


def test_every_known_recipe_is_used_and_every_used_recipe_is_known(repo_root: Path) -> None:
    agents = load_catalog(repo_root / "registry").all("agent")
    used = {r for a in agents for t in a["tasks"].values() for r in t["context"]}
    assert used == set(SECTION_OF) - set(ALWAYS)
    assert {(a["id"], k) for a in agents for k in a["tasks"]} == {
        (agent.value, kind.value) for kind, agent in AGENT_OF.items()
    }


def test_the_real_registry_fits_its_budgets_with_room_to_spare(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    for kind in (TaskKind.QUALIFY, TaskKind.COMPOSE):
        assembled = build(h, add_task(h, prospect(h), kind))
        assert assembled.dropped == ()
        size = sum(len(i.content) for i in assembled.items if i.section is Section.PRODUCT)
        assert size < 6000


# ---------------------------------------------------------------- isolation


@pytest.mark.parametrize("kind", list(TaskKind))
@pytest.mark.parametrize(("mine", "theirs"), [(ANA, BO), (BO, ANA)])
def test_no_task_ever_sees_another_prospect(h, kind: TaskKind, mine: str, theirs: str) -> None:
    secrets = {ANA: "ana-secret", BO: "bo-secret"}
    for number, (address, secret) in enumerate(secrets.items(), start=1):
        arrive(h, address, f"evt-{number}", secret)
        who = prospect(h, address)
        note = {"result": "QUALIFIED", "problem": secret}
        finished(h, who, TaskKind.QUALIFY, note, "qualification_json")
        finished(h, who, TaskKind.SOLVE, note, "solution_json")
    task_input = {"event_id": "evt-1" if mine == ANA else "evt-2", "offer": "none"}
    task = add_task(
        h, prospect(h, mine), kind, task_input if kind is TaskKind.READ else INPUTS[kind]
    )
    text = everything(build(h, task))
    assert secrets[theirs] not in text
    shows_person = kind not in (TaskKind.ASSESS,)
    assert (secrets[mine] in text) is shows_person


def test_a_message_of_another_contact_is_refused(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    arrive(h, BO, "evt-2", "bo-secret")
    task = add_task(h, prospect(h), TaskKind.READ, {"event_id": "evt-2", "offer": "none"})
    with pytest.raises(ContextError, match="belongs to someone else"):
        build(h, task)


def test_a_task_from_another_session_is_refused(h) -> None:
    h.op.start_session("run-2", {})
    arrive(h, ANA, "evt-1", "one")
    arrive(h, ANA, "evt-1", "two", session="run-2")
    task = add_task(h, prospect(h), TaskKind.READ)
    foreign = Task(**{**vars(task), "session_id": "run-2"})
    with pytest.raises(ContextError, match="do not belong together"):
        build(h, foreign)


@pytest.mark.parametrize(
    ("kind", "query"),
    [
        (TaskKind.QUALIFY, "shortened"),
        (TaskKind.COMPOSE, "recent"),
        (TaskKind.COMPOSE, "summary"),
        (TaskKind.COMPOSE, "decisions"),
    ],
)
def test_isolation_holds_even_if_a_query_is_wrong(h, monkeypatch, kind, query) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    for n in range(2, 7):
        arrive(h, BO, f"evt-{n}", "bo-secret")
    bo, original = prospect(h, BO), getattr(h.op.context, query)
    if query == "decisions":  # the owner decided nothing here, so stand in for a record of Bo
        items = h.op.context.recent
        monkeypatch.setattr(h.op.context, query, lambda conn, _: items(conn, bo.contact_id))
    else:
        who = bo if query == "summary" else bo.contact_id
        monkeypatch.setattr(h.op.context, query, lambda conn, _, *rest: original(conn, who, *rest))
    with pytest.raises(ContextError, match="belongs to someone else"):
        build(h, add_task(h, prospect(h), kind))


def test_a_helper_does_not_get_the_conversation(h, monkeypatch) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    who = prospect(h)
    parent = add_task(h, who, TaskKind.COMPOSE)
    child = add_task(h, who, TaskKind.QUALIFY, parent=parent)
    recipes = {i.recipe for i in build(h, child).items}
    assert recipes == {"instructions", "request", "products"}


# ---------------------------------------------------------------- contact wishes and deletion


def test_an_opted_out_or_held_contact_gets_no_context(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    arrive(h, BO, "evt-2", "bo-secret")
    tasks = [add_task(h, prospect(h, a), TaskKind.QUALIFY) for a in (ANA, BO)]
    h.deliver("evt-3", text="unsubscribe")
    h.deliver("evt-4", from_address=BO, text="Not interested, who gave you my address?")
    for task, reason in zip(tasks, ("opted out", "on hold"), strict=True):
        with pytest.raises(ContextError, match=reason):
            build(h, task)


def test_deleting_a_person_removes_them_from_every_later_context_and_record(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    who = prospect(h)
    finished(h, who, TaskKind.QUALIFY, {"problem": "ana-secret"}, "qualification_json")
    task = add_task(h, who, TaskKind.QUALIFY)
    build(h, task)
    with h.op.db.transaction() as conn:
        h.op.memory.forget_contact(conn, who.contact_id)
        assert "ana-secret" not in "\n".join(conn.iterdump())
        erased = workflow.contexts_of(conn, task.task_id)[0]
        after = workflow.get_task(conn, task.task_id)
    assert (erased.manifest_json, verify_record(erased)) == ('{"erased":true}', False)
    assert after is not None
    assert after.state == "cancelled"
    with pytest.raises(ContextError, match="erased"):
        build(h, after)
    later = build(h, add_task(h, who, TaskKind.QUALIFY))
    assert {i.recipe for i in later.items} == {"instructions", "request", "products"}


# ---------------------------------------------------------------- memory across sessions


def test_a_returning_person_is_remembered_and_messages_are_not_mixed_up(h) -> None:
    h.op.start_session("run-2", {})
    arrive(h, ANA, "evt-1", "the-old-topic")
    h.clock.advance(days=3)
    arrive(h, ANA, "evt-1", "the-new-topic", session="run-2")  # the same event id again
    arrive(h, BO, "evt-2", "bo-secret", session="run-2")
    who = prospect(h, session="run-2")

    history = build(h, add_task(h, who, TaskKind.QUALIFY)).of("conversation")
    assert ["the-old-topic" in i.content for i in history] == [True, False]
    assert len({i.id for i in history}) == 2
    assert history[0].item.at < history[1].item.at

    message = build(h, add_task(h, who, TaskKind.READ)).of("message")[0]
    assert "the-new-topic" in message.content
    assert message.item.source == "event:run-2/evt-1"


# ---------------------------------------------------------------- provenance and approval


def test_every_item_says_where_it_is_from_when_and_how_far_to_trust_it(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    who = prospect(h)
    finished(h, who, TaskKind.QUALIFY, {"result": "x"}, "qualification_json")
    finished(h, who, TaskKind.SOLVE, {"product_id": None}, "solution_json")
    for kind in TaskKind:
        for supplied in build(h, add_task(h, who, kind)).items:
            item = supplied.item
            assert item.source
            assert item.at
            registered = item.source.startswith("registry:")
            assert item.trusted is registered, "only registry facts are trusted"
            assert (item.version is not None) is registered
            if registered:
                assert item.source.endswith(f"@{item.version}")


def test_a_registry_change_shows_up_as_a_new_version_only_after_approval(h, registry_dir) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")

    def product() -> ContextItem:
        assembled = build(h, add_task(h, prospect(h), TaskKind.QUALIFY))
        return next(i.item for i in assembled.of("products") if i.id == "delivery-harness")

    before = product()
    entry = dict(load_catalog(registry_dir).get("product", "delivery-harness") or {})
    entry["limitations"] = [*entry["limitations"], "A new limit."]
    h.clock.advance(hours=1)
    approval = h.op.propose_registry_change("product", entry)
    assert product() == before
    h.op.decide(approval.approval_id, grant=True, by="owner-dev")
    after = product()
    assert (before.version, after.version) == (1, 2)
    assert after.source == "registry:product:delivery-harness@2"
    assert after.at > before.at
    assert "A new limit." in after.content


def test_agents_are_told_that_a_product_is_only_pending(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    who = prospect(h)
    finished(h, who, TaskKind.QUALIFY, {"result": "x"}, "qualification_json")
    for kind in (TaskKind.QUALIFY, TaskKind.SOLVE, TaskKind.ASSESS, TaskKind.COMPOSE):
        for supplied in build(h, add_task(h, who, kind)).of("products"):
            shown = json.loads(supplied.content)
            assert supplied.item.approval == shown["approval_status"] == "pending"
            assert shown["limitations"]


def test_unapproved_claims_and_prices_are_named_but_never_worded(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    assembled = build(h, add_task(h, prospect(h), TaskKind.COMPOSE))
    assert [i.id for i in assembled.of("claims")] == ["dh-c1", "dh-c4"]
    harness = next(i for i in assembled.of("products") if i.id == "delivery-harness")
    waiting = json.loads(harness.content)["claims_waiting_for_approval"]
    assert waiting == ["dh-c2", "dh-c3", "dh-c6"]
    text = everything(assembled)
    with h.op.db.read() as conn:
        catalog = h.op.registry.catalog(conn)
    for claim_id in (*waiting, "dh-c5"):
        assert catalog.get("claim", claim_id)["wording"] not in text
    prices = {i.id: json.loads(i.content) for i in assembled.of("prices")}
    assert {k: v["may_be_quoted"] for k, v in prices.items()} == {
        "cr-setup": False,
        "dh-per-change": False,
        "dh-pilot": True,
    }
    assert "100.00" not in text


# ---------------------------------------------------------------- section budgets

ROOMY = dict.fromkeys((s.value for s in Section), 1000)


def supplied(recipe: str, item_id: str, chars: int) -> SuppliedItem:
    item = ContextItem(item_id, Scope.PRODUCT, "test", "now", "x" * chars, True)
    return SuppliedItem(recipe, item)


def ids(items: list[SuppliedItem]) -> list[str]:
    return [i.id for i in items]


def test_the_oldest_messages_go_first_and_only_as_many_as_needed() -> None:
    items = [supplied("conversation", f"m{n}", 100) for n in range(5)]
    kept, dropped = fit(items, {**ROOMY, "conversation": 300})
    assert (ids(kept), ids(dropped)) == (["m2", "m3", "m4"], ["m0", "m1"])
    assert fit(items, {**ROOMY, "conversation": 500}) == (items, [])  # exactly full is fine


def test_the_newest_message_is_never_dropped() -> None:
    items = [supplied("conversation", "old", 10), supplied("conversation", "new", 301)]
    with pytest.raises(ContextError, match="conversation context does not fit"):
        fit(items, {**ROOMY, "conversation": 300})


# Written out on purpose: a list taken from the code could not catch a mistake in the code.
REQUIRED = (
    "instructions", "request", "help", "templates", "products", "prices", "message",
    "qualification", "solution",
)  # fmt: skip


def test_only_history_claims_profile_and_run_notes_may_be_left_out() -> None:
    optional = {"conversation", "claims", "profile", "brief", "work", "commitments"}
    optional |= {"recent", "summary", "decisions"}
    assert set(SECTION_OF) - set(REQUIRED) == optional


@pytest.mark.parametrize("recipe", REQUIRED)
def test_required_context_fails_instead_of_being_dropped(recipe: str) -> None:
    section = SECTION_OF[recipe]
    items = [supplied(recipe, "needed", 101)]
    with pytest.raises(ContextError, match="does not fit"):
        fit(items, {**ROOMY, section: 100})


def test_a_full_section_neither_borrows_nor_takes_room_from_others() -> None:
    items = [
        supplied("products", "p", 900),
        *[supplied("conversation", f"m{n}", 400) for n in range(3)],
        supplied("claims", "ours", 600),
        supplied("claims", "other", 600),
    ]
    kept, dropped = fit(items, ROOMY)
    assert ids(kept) == ["p", "m1", "m2", "ours"]
    assert ids(dropped) == ["m0", "other"]


def test_claims_of_the_product_under_discussion_are_kept_longest(h, registry_dir) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    who = prospect(h)
    with h.op.db.transaction() as conn:
        workflow.update_prospect(conn, who.prospect_id, "x", product_id="delivery-harness")
    first = build(h, add_task(h, who, TaskKind.COMPOSE)).of("claims")
    assert json.loads(first[0].content)["product_id"] == "delivery-harness"


def test_what_was_left_out_is_recorded_and_the_rest_is_whole(h) -> None:
    for n in range(5):
        h.deliver(f"evt-{n}", text=f"Hello, please read part {n} " + "of our long story " * 300)
    task = add_task(h, prospect(h), TaskKind.QUALIFY)
    assembled = build(h, task)
    assert len(assembled.of("conversation")) + len(assembled.dropped) == 5
    assert assembled.dropped
    assert "part 4" in assembled.of("conversation")[-1].content
    with h.op.db.read() as conn:
        manifest = json.loads(workflow.contexts_of(conn, task.task_id)[0].manifest_json)
    assert [d["id"] for d in manifest["dropped"]] == [d.id for d in assembled.dropped]


def test_a_message_that_is_too_long_fails_safely(h) -> None:
    h.deliver("evt-1", text="Hello, please read this. " * 2000)
    with pytest.raises(ContextError, match="required conversation context does not fit"):
        build(h, add_task(h, prospect(h), TaskKind.READ))


# ---------------------------------------------------------------- the stored record


def test_the_record_matches_the_context_and_holds_no_text(h) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    task = add_task(h, prospect(h), TaskKind.QUALIFY)
    assembled = build(h, task)
    with h.op.db.read() as conn:
        (record,) = workflow.contexts_of(conn, task.task_id)
    assert verify_record(record)
    assert record.context_id == assembled.context_id
    manifest = json.loads(record.manifest_json)
    assert [(i["id"], i["sha256"], i["chars"]) for i in manifest["items"]] == [
        (i.id, sha256_text(i.content), len(i.content)) for i in assembled.items
    ]
    assert manifest["budgets"].keys() == {s.value for s in Section}
    assert "ana-secret" not in record.manifest_json


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM task_contexts",
        "UPDATE task_contexts SET manifest_json = '{}'",
        "UPDATE task_contexts SET task_id = 'x', manifest_json = '{\"erased\":true}'",
    ],
)
def test_a_record_cannot_be_changed_or_deleted(h, statement: str) -> None:
    arrive(h, ANA, "evt-1", "ana-secret")
    build(h, add_task(h, prospect(h), TaskKind.QUALIFY))
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
        h.op.db.transaction() as conn,
    ):
        conn.execute(statement)


def test_nothing_is_recorded_when_assembly_fails(h) -> None:
    h.deliver("evt-1", text="Hello, please read this. " * 2000)
    task = add_task(h, prospect(h), TaskKind.READ)
    with pytest.raises(ContextError):
        build(h, task)
    with h.op.db.read() as conn:
        assert workflow.contexts_of(conn, task.task_id) == []
