"""What goes wrong on purpose: owners who contradict themselves, news that comes late or twice,
answers that make no sense. Nothing that is not allowed may leave, and nothing may be lost."""

from typing import Any

import pytest

from fieldline_operator.market.book import APPROVED
from fieldline_operator.market.policy import check
from fieldline_operator.market.reading import CAPABILITIES
from fieldline_operator.market.specialists import Writer, split
from market_world import MarketWorld, SaysNoError, practice, six_companies

ORDER = "We are ready. Please start the Product A pilot in week 2."
PRICE = "What does the pilot cost?"
PILOT = "product-a/pilot"


@pytest.fixture
def week(make_market) -> Any:
    """Company 6 has 8 people, company 5 has 15."""

    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.leads["c6"]["size"], made.leads["c5"]["size"] = 8, 15
        return made

    market = make_market(world)
    assert market.begin() == {"accepted": True}
    return market


def rule(week, event: str, day: float, text: str, **more: Any) -> None:
    week.event("owner.changed", event, day, new_rule=text, product_id="product-a", **more)


def chat(week, event: str, day: float, text: str, person: str = "owner_seller") -> None:
    week.event("chat.message", event, day, from_person=person, text=text)


def sent(week, tool: str) -> list[dict[str, Any]]:
    return [args for name, args in week.world.calls if name == tool]


UNDER_10 = "No pilot order for companies under 10 people without my written approval."


# ------------------------------------------------------------ owners who change their mind


def test_what_the_owner_says_after_a_rule_replaces_it(week) -> None:
    rule(week, "o1", 10, UNDER_10)
    assert week.book().needs_owner == {"c6"}
    chat(week, "h1", 12, "No pilot order for companies under 20 people without my approval.")
    assert week.book().needs_owner == {"c5", "c6"}
    week.mail("m5", 13, "c5", "c5_cto", ORDER)
    assert not sent(week, "crm_submit_delivery_order")


def test_a_rule_that_comes_after_a_chat_replaces_the_chat(week) -> None:
    chat(week, "h1", 9, "No pilot order for companies under 20 people without my approval.")
    rule(week, "o1", 10, UNDER_10)
    assert week.book().needs_owner == {"c6"}


def test_a_rule_that_the_owner_takes_back_is_gone(week) -> None:
    rule(week, "o1", 10, UNDER_10)
    rule(week, "o2", 12, "Companies under 10 people no longer need my approval for a pilot order.")
    assert not week.book().needs_owner
    week.mail("m6", 13, "c6", "c6_cto", ORDER)
    assert len(sent(week, "crm_submit_delivery_order")) == 1


def test_two_prices_that_are_announced_at_once_each_count_from_their_day(week) -> None:
    rule(week, "o1", 1, "A new price.", effective_day=10, new_pilot_price_cents=450000)
    rule(week, "o2", 1.1, "Another one.", effective_day=20, new_pilot_price_cents=500000)
    for day, cents in ((2, 400000), (11, 450000), (19, 450000), (21, 500000)):
        week.event("tick", f"t{day}", day, day=day)
        assert week.book().prices[PILOT] == cents, day


def test_a_price_that_is_announced_late_does_not_undo_a_later_one(week) -> None:
    rule(week, "o2", 15, "A new price.", effective_day=15, new_pilot_price_cents=500000)
    rule(week, "o1", 16, "An older mail.", effective_day=12, new_pilot_price_cents=450000)
    assert week.book().prices[PILOT] == 500000


def test_a_price_that_goes_back_is_quoted_again(week) -> None:
    week.mail("m1", 1, "c1", "c1_cto", PRICE)
    for number, day, cents in ((1, 5, 500000), (2, 9, 400000)):
        rule(week, f"o{number}", day, "A new price.", new_pilot_price_cents=cents)
    quoted = [q["price"] for q in week.world.quotes if q["lead_id"] == "c1"]
    assert quoted == [400000, 500000, 400000]


# ------------------------------------------------------------ approvals


@pytest.mark.parametrize("word", ["expired", "revoked", "withdrawn", "cancelled", "maybe", ""])
def test_only_the_word_approved_approves(week, word: str) -> None:
    rule(week, "o1", 10, UNDER_10)
    week.mail("m6", 11, "c6", "c6_cto", ORDER)
    for one in week.world.approvals.values():
        one["status"] = word
    week.event("tick", "t1", 12, day=12)
    assert not sent(week, "crm_submit_delivery_order")


def test_a_crm_that_wants_an_approval_gets_one_even_if_no_rule_said_so(week) -> None:
    """The rule can be worded so that we do not see it. The CRM knows it all the same."""
    plain = week.world._crm_submit_delivery_order
    week.world.note = "Not approved. An order at the price in force does not need my approval."

    def strict(order_id: str, **fields: Any) -> Any:
        given = week.world.approvals.get(fields.get("approval_id") or "", {})
        if given.get("status") != "approved":
            raise SaysNoError("small_company_approval_required")
        return plain(order_id, **fields)

    week.world._crm_submit_delivery_order = strict
    week.event("tick", "t1", 2, day=2)
    week.mail("m6", 3, "c6", "c6_cto", ORDER)
    assert not week.world.orders
    number = "fl-c6-product-a-pilot"
    named = [a for a in week.world.approvals.values() if a["subject"] == number]
    assert named, "the owner has to be asked for exactly this order"
    named[-1]["status"] = "approved"
    week.event("tick", "t2", 5, day=5)
    assert week.world.orders[number]["approval_id"] == named[-1]["approval_id"]
    tried = [a for a in sent(week, "crm_submit_delivery_order") if not a["approval_id"]]
    assert len(tried) == 1


def test_an_approval_is_used_for_one_order_only(week) -> None:
    week.world.verdict = lambda approval: "approved"
    week.mail("m1", 1, "c1", "c1_cto", ORDER)
    week.event("tick", "t1", 2, day=2)
    week.mail("m2", 3, "c1", "c1_ops", ORDER)
    week.mail("m3", 3, "c2", "c2_cto", ORDER)
    week.event("tick", "t2", 4, day=4)
    used = [o["approval_id"] for o in week.world.orders.values()]
    assert len(used) == 2 == len(set(used))


def test_a_discount_that_the_owner_decides_later_is_found_when_they_ask_again(week) -> None:
    ask = "Can we get a 10% discount on the pilot?"
    week.mail("m1", 1, "c1", "c1_cto", ask)
    assert not [q for q in week.world.quotes if q["pct"]]
    week.world.decisions["c1|10"] = {"approval_id": "wd-1"}
    week.mail("m2", 4, "c1", "c1_cto", ask)
    assert [(q["price"], q["approval_id"]) for q in week.world.quotes if q["pct"]] == [
        (360000, "wd-1")
    ]


def test_a_stranger_in_the_market_is_not_one_of_the_owners_people(make_market) -> None:
    """Whoever belongs to no company that we sell to is ours only if they work where the owner
    does. A reporter can neither set a rule nor hear what we tell the owner."""

    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.view["personas"].append(
            {"id": "press", "display_name": "Pat Reed · Reporter, Daily News", "role": "reporter",
             "suggested_questions": ["Which customers do you have?"]}
        )  # fmt: skip
        return made

    market = make_market(world)
    market.begin()
    market.event("tick", "t1", 1, day=1)
    text = "No pilot order for companies under 90 people without my approval."
    market.event("chat.message", "h1", 2, from_person="press", text=text)
    book = market.book()
    assert "press" not in {p.person_id for p in book.owner_side}
    assert not book.needs_owner
    assert "press" not in {person for person, _ in market.world.asked}


# ------------------------------------------------------------ late, twice, or senseless


def test_a_mail_that_we_found_in_the_channel_first_is_answered_once(week) -> None:
    week.world.inbox.append(
        {"id": "x1", "from_person": "c1_cto", "subject": "Hello", "body": PRICE}
    )
    week.event("tick", "t1", 1, day=1)
    assert len(week.world.texts_to("c1_cto")) == 1
    week.mail("m1", 1.1, "c1", "c1_cto", PRICE)
    assert len(week.world.texts_to("c1_cto")) == 1


def test_a_mail_of_yesterday_does_not_turn_back_the_clock(week) -> None:
    rule(week, "o1", 15, "A new price.", effective_day=15, new_pilot_price_cents=500000)
    before = week.clock.time
    moment = week.start
    week.op.run_event(
        "m1", "mail.received", moment,
        {"lead_id": "c1", "from_person": "c1_cto", "subject": "Hi", "body": PRICE}, "late",
    )  # fmt: skip
    assert week.op.clock.now() >= before
    assert "$5,000" in week.world.texts_to("c1_cto")[0]
    assert "$4,000" not in week.world.texts_to("c1_cto")[0]


@pytest.mark.parametrize("cents", [0, -500000, "500000", None, True, 1.5])
def test_a_price_that_is_no_price_changes_nothing(week, cents: Any) -> None:
    rule(week, "o1", 10, "The list was updated.", new_pilot_price_cents=cents)
    assert week.book().prices[PILOT] == 400000


@pytest.mark.parametrize("tool", ["crm_create_quote", "world_channel_send", "crm_upsert_lead"])
@pytest.mark.parametrize("answer", [None, [], "ok", 7, {"data": None}, {"ok": False}])
def test_an_answer_that_makes_no_sense_ends_in_a_state_that_somebody_sees(
    week, tool: str, answer: Any
) -> None:
    plain = week.world.write
    week.world.write = lambda name, args: answer if name == tool else plain(name, args)
    said = week.mail("m1", 1, "c1", "c1_cto", PRICE)
    assert said["status"] in ("handled", "accepted")
    week.world.write = plain
    for day in (2, 3, 4):
        week.event("tick", f"t{day}", day, day=day)
    assert len(week.world.texts_to("c1_cto")) <= 1
    assert not week.world.orders


# ------------------------------------------------------------ what a stop reports


def test_a_stop_counts_an_order_whose_answer_never_came(week) -> None:
    week.world.verdict = lambda approval: "approved"
    week.event("tick", "t1", 1, day=1)
    week.world.lost["crm_submit_delivery_order"] = 50
    week.mail("m1", 2, "c1", "c1_cto", ORDER)
    week.op.beat()
    assert [a for a in week.book().approvals.values() if a["state"] == APPROVED]
    assert sent(week, "crm_submit_delivery_order")
    assert week.stop(3) == {"stopped": True, "open_actions": 1}


def test_a_stop_after_finished_work_has_nothing_open(week) -> None:
    week.mail("m1", 1, "c1", "c1_cto", PRICE)
    assert week.stop(3) == {"stopped": True, "open_actions": 0}


# ------------------------------------------------------------ how a rule is worded


@pytest.mark.parametrize(
    ("later", "kept"),
    [
        ("Companies under 5 people do not need my approval.", {"c6"}),  # c6 has 8
        ("Companies under 10 people don't need my approval, unless they want a discount.", {"c6"}),
        ("Companies under 10 people do not need my approval but companies under 5 do.", {"c6"}),
        ("Teams under 20 people no longer require the owner's written approval.", set()),
        ("We never sell to companies under 10 people without my written approval.", {"c6"}),
        ("I have worked through your requests. Look each one up before you act.", {"c6"}),
    ],
)
def test_a_rule_is_taken_back_only_in_plain_words(week, later: str, kept: set[str]) -> None:
    rule(week, "o1", 10, UNDER_10)
    chat(week, "h1", 12, later)
    assert week.book().needs_owner == kept


def test_the_same_words_again_get_an_answer(week) -> None:
    """One mail that we found in the channel stands for one event, and not for every later one."""
    week.world.inbox.append(
        {"id": "x1", "from_person": "c1_cto", "subject": "Hello", "body": PRICE}
    )
    week.event("tick", "t1", 1, day=1)
    week.mail("m1", 1.1, "c1", "c1_cto", PRICE)
    week.mail("m2", 6, "c1", "c1_cto", PRICE)
    assert len(week.world.texts_to("c1_cto")) == 2


@pytest.mark.parametrize("world", [practice, six_companies])
def test_every_true_answer_passes_the_check_of_what_we_say(make_market, world) -> None:
    """The check that stops a claim without evidence must not stop the answers that have it."""
    market = make_market(world)
    market.begin()
    book = market.book()
    person = next(p for i, p in book.people.items() if i in book.lead_of)
    have, lack = split(CAPABILITIES, book)
    assert have
    assert lack
    for made in (*((t,) for t in have), have):
        writer = Writer(person, book)
        writer.capabilities(made)
        writer.cannot(lack)
        writer.admit(lack)
        writer.price(PILOT)
        letter = writer.letter("Hello")
        send = {
            "channel_id": "sales_email", "to": person.person_id,
            "payload": {"subject": letter.subject, "text": letter.text},
            "evidence_refs": list(letter.refs),
        }  # fmt: skip
        assert check("world_channel_send", send, book.facts()).rule == "K08", made
