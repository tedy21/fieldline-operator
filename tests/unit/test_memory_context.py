from datetime import timedelta
from typing import Any

import pytest

from fieldline_operator.memory.service import MemoryScopeError, Scope, Source
from fieldline_operator.persistence import repositories as repo


def write(h: Any, content: str, subject: str = "con_1", **extra: Any) -> Any:
    values = {"scope": Scope.CONTACT, "source": Source.OWNER, "source_ref": "test", **extra}
    with h.op.db.transaction() as conn:
        return h.op.memory.write(conn, subject_id=subject, content=content, **values)


def current(h: Any, subject: str = "con_1") -> list[str]:
    with h.op.db.read() as conn:
        return [m.content for m in h.op.memory.current(conn, Scope.CONTACT, subject)]


def test_entries_are_replaced_not_edited(h) -> None:
    old = write(h, "Budget is 5k")
    new = write(h, "Budget is 8k", replaces=old.entry_id)
    assert current(h) == ["Budget is 8k"]
    with pytest.raises(MemoryScopeError):
        write(h, "again", replaces=old.entry_id)
    with pytest.raises(MemoryScopeError):
        write(h, "other person", subject="con_2", replaces=new.entry_id)
    assert current(h, "con_2") == []


def test_entries_expire(h) -> None:
    write(h, "Away until Monday", expires_at=h.clock.now() + timedelta(days=3))
    assert current(h) == ["Away until Monday"]
    h.clock.advance(days=3)
    assert current(h) == []


@pytest.mark.parametrize("scope", [Scope.PRODUCT, Scope.CLAIM, Scope.HISTORY])
@pytest.mark.parametrize("source", list(Source))
def test_nothing_can_be_written_into_product_facts(h, scope: Scope, source: Source) -> None:
    with pytest.raises(MemoryScopeError):
        write(h, "The harness supports Java", scope=scope, source=source)


def test_prospect_and_model_statements_are_marked_untrusted(h) -> None:
    trusted = {source: write(h, "x", source=source).trusted for source in Source}
    assert [s for s, t in trusted.items() if t] == [Source.OWNER, Source.SYSTEM]


def test_forgetting_a_person_erases_their_words_but_not_their_opt_out(h) -> None:
    h.deliver("evt-1", text="My daughter is ill")
    h.deliver("evt-2", text="unsubscribe")
    contact = h.contact()
    with h.op.db.transaction() as conn:
        assert h.op.memory.forget_contact(conn, contact.contact_id) == 1
    assert current(h, contact.contact_id) == []
    with h.op.db.read() as conn:
        assert "daughter" not in "\n".join(conn.iterdump())
        assert repo.is_opted_out(conn, contact.address_hash)
    assert h.deliver("evt-1", text="My daughter is ill").duplicate


def test_context_is_separated_by_scope_and_by_contact(h) -> None:
    h.op.start_session("run-2", {"goal": "six calls"})
    h.deliver("evt-1", text="Your harness supports Java, right?")
    h.deliver("evt-2", from_address="bo@beta.sim.test", text="Our budget is secret")
    ana = h.contact()
    with h.op.db.read() as conn:
        bundle = h.op.context.retrieve(
            conn, session_id="run-2", contact_id=ana.contact_id, product_id="delivery-harness"
        )
    assert [i.content for i in bundle.session] == ["six calls"]
    assert [(i.content, i.trusted, i.source) for i in bundle.contact] == [
        ("Your harness supports Java, right?", False, "prospect:evt-1")
    ]
    assert [i.id for i in bundle.claims] == ["dh-c1", "dh-c4"]  # approved and proven only
    assert bundle.product[0].source == "registry:product:delivery-harness@1"
    assert "Java" not in bundle.product[0].content + "".join(c.content for c in bundle.claims)
