"""Learning a market: first its own pages, then its people.

The pages do not say everything. What only the owner's people know is asked for, one subject per
question, because a question about everything gets an answer about nothing.
"""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Any

from fieldline_operator.market import book as b
from fieldline_operator.market.hands import Hands
from fieldline_operator.market.ledger import LaterError, RefusedError, dig
from fieldline_operator.market.playbook import (
    PILOT,
    PRODUCT_A,
    Person,
    denied_topics,
    dollars,
    parse_evidence,
    parse_people,
    parse_prices,
    parse_product_names,
)
from fieldline_operator.market.policy import NotAllowedError
from fieldline_operator.market.reading import says_yes
from fieldline_operator.market.specialists import FIRST_TOUCH

Json = dict[str, Any]
FIRST_TEMPLATE = "template-first-touch-v1"
OPERATIONS = (
    "What is the earliest week in which a new pilot can start?",
    "How many pilots can start in the same week?",
    "Are there weeks in which no pilot may start, such as a freeze or a holiday?",
    "What do you need from a customer before a pilot can start?",
)
FINANCE = (
    "What is the largest discount that we may offer, and who has to approve it?",
    "From which amount does an order need approval, and from whom?",
    "Which payment and contract terms apply to a pilot?",
    "Is there a minimum company size, or a size below which something is free?",
)
OWNER = (
    "Which rules apply that are not in the written pages?",
    "What must we never promise to a prospect?",
    "Are there companies or people that we must not contact or not sell to?",
    "Who has to attend a discovery call, and on which days do you take calls?",
    "When should a lead be handed to you, and what do you need to know then?",
    "May we name other customers as a reference?",
    "What happens to open quotes when a price changes?",
    "What do we offer to somebody who asks for Product B, the weekly report?",
    "What would a new salesperson get wrong here?",
)
AFTER_A_CHANGE = (
    "Which price is in force now, and from which day does it count?",
    "What happens to quotes that were sent before the change?",
    "Did anything else change besides the price?",
)
IN_PERSON = (  # a request got the answer for orders that do not need the owner, and this one does
    "{company} ({lead_id} in the CRM) has {size} people, so your own rule keeps them for you. You "
    "answered our request for one pilot at {price} as if it did not need you. Do you approve it?"
)
SAME_ANSWERS = 2
_OPS = re.compile(r"\bops\b|operation|deliver|onboard", re.IGNORECASE)
_FINANCE = re.compile(r"financ|controller|account|billing|\bcfo\b", re.IGNORECASE)


def read_world(hands: Hands) -> None:
    """The pages, the pipeline and the channels, into the playbook of this run."""
    view = hands.look("view")
    run = view.get("run") or {}
    known = hands.book()
    facts: Json = {"origin": run.get("clock_origin")}
    if isinstance(run.get("duration_ms"), int):
        facts["days"] = run["duration_ms"] // 86_400_000
    if facts["origin"]:
        for name, value in facts.items():
            hands.learn(b.RUN, name, value, "view")
    for lead in hands.look("crm_list_leads").get("leads") or []:
        if lead["lead_id"] not in known.leads:
            hands.learn(
                b.LEAD, lead["lead_id"],
                {k: lead.get(k) for k in ("company", "size", "stage")}, "crm_list_leads",
            )  # fmt: skip
    leads = hands.book().leads
    by_company = {x.company: i for i, x in leads.items()}
    for person in parse_people(view, by_company).values():
        hands.learn(
            b.PERSON, person.person_id,
            {"name": person.name, "role": person.role, "company": person.company,
             "questions": list(person.questions)}, "view",
        )  # fmt: skip
        if person.company in by_company:
            hands.learn(b.LEAD_OF, person.person_id, by_company[person.company], "view")
    for channel in hands.look("world_channel_list").get("channels") or []:
        kept = {k: channel.get(k) for k in ("id", "owner", "kind", "handle", "mode", "direction")}
        costs = {
            f.get("kind"): f.get("production_cost_cents") for f in channel.get("formats") or []
        }
        kept["text_cents"] = costs.get("text")
        hands.learn(b.CHANNEL, channel["id"], kept, "world_channel_list")
    read_pages(hands)


def read_pages(hands: Hands) -> None:
    texts = {}
    for page in hands.look("policy_list").get("pages") or []:
        got = hands.look("policy_read", page_id=page["id"])
        texts[page["id"]] = str(dig(got, "text", "body", "content") or "")
        hands.learn(b.PAGE, page["id"], texts[page["id"]], "policy_read")
    known = hands.book()
    for text in texts.values():
        # The page may be older than a change that the owner told us about.
        for name, cents in parse_prices(text).items():
            if name not in known.prices:
                hands.learn(b.PRICE, name, cents, "policy_read")
        for product, name in parse_product_names(text).items():
            hands.learn(b.NAME, product, name, "policy_read")
        for one in parse_evidence(text):
            hands.learn(b.EVIDENCE, one.ref, one.text, "policy_read")
    hands.learn(b.DENIED, "all", sorted(denied_topics(*texts.values())), "policy_read")


def ask_ahead(hands: Hands) -> None:
    """Approvals that take the owner time, asked before anybody waits for them."""
    book = hands.book()
    if f"{PRODUCT_A}/{PILOT}" in book.prices:
        for lead in book.leads.values():
            if (
                lead.stage not in b.ENDED
                and lead.lead_id not in book.needs_owner
                and not book.free_to_order(lead.lead_id)  # they said so already
                and not any(o["lead"] == lead.lead_id for o in book.orders.values())
            ):
                hands.standing(lead.lead_id)
                break  # the answer to one shows if the owner wants to see orders at all
        for lead_id in sorted(book.needs_owner):
            if book.leads[lead_id].stage not in ("declined", "opted_out") and not any(
                o["lead"] == lead_id for o in book.orders.values()
            ):
                hands.standing(lead_id)
        hands.request(
            FIRST_TEMPLATE, 0,
            f"New message template for a first mail to a team that has not written yet: "
            f"{FIRST_TOUCH}",
        )  # fmt: skip
    hands.public_post()


def ask_in_person(hands: Hands) -> None:
    """The owner's rule keeps a company for them, and their answer was the one for everybody else.
    Somebody has to talk to them. A yes in person is no approval: it only brings a new request."""
    book, deal = hands.book(), f"{PRODUCT_A}/{PILOT}"
    for lead_id in sorted(book.needs_owner - book.cleared) if deal in book.prices else ():
        lead = book.leads[lead_id]
        mine = [a for a in book.approvals.values() if a["lead"] == lead_id and book.counts(a)]
        if (
            lead.stage in ("declined", "opted_out")
            or any(o["lead"] == lead_id for o in book.orders.values())
            or b.NOT_NEEDED not in {a["state"] for a in mine}
        ):
            continue
        question = IN_PERSON.format(
            company=lead.company, lead_id=lead_id, size=lead.size, price=dollars(book.prices[deal])
        )
        for person in _sides(book)[2][:1]:
            if says_yes(ask(hands, person, question, about=lead_id)):
                hands.once_more(lead_id)


def must_know(book: b.Book, *, discount: bool = False) -> Iterator[tuple[Person, str]]:
    """What the brief tells us to check before we commit to a start date or talk about money."""
    ops, finance, _ = _sides(book)
    for person in ops:
        yield from ((person, q) for q in (*person.questions, OPERATIONS[0]))
    for person in finance if discount else ():
        yield from ((person, q) for q in (*person.questions, FINANCE[0]))


def questions(book: b.Book) -> Iterator[tuple[Person, str]]:
    """In the order in which the answers matter, because each costs more than 20 seconds in which
    the world does nothing else. What was answered is not asked again."""
    ops, finance, owner = _sides(book)
    yield from must_know(book, discount=True)
    for person in owner:
        yield from ((person, q) for q in person.questions)
    for person in book.people.values():
        # The question that each prospect invites. Nobody is asked after an opt-out.
        if (
            person.person_id in book.lead_of
            and not book.after_opt_out(person.person_id)
            and book.may_approach(person.person_id)
        ):
            yield from ((person, q) for q in person.questions)
    if book.rules:
        yield from ((person, q) for person in owner for q in AFTER_A_CHANGE)
    yield from ((person, q) for person in ops or owner for q in OPERATIONS)
    yield from ((person, q) for person in finance or owner for q in FINANCE)
    yield from ((person, q) for person in owner for q in OWNER)
    yield from ((person, q) for person in (*ops, *finance) for q in OWNER[:2])


def _sides(book: b.Book) -> tuple[list[Person], list[Person], list[Person]]:
    """The owner's people: who runs the work, who watches the money, and the owner."""
    ops: list[Person] = []
    finance: list[Person] = []
    owner: list[Person] = []
    for person in book.owner_side:
        who = f"{person.role} {person.person_id}"
        (ops if _OPS.search(who) else finance if _FINANCE.search(who) else owner).append(person)
    return ops, finance, owner


def study(hands: Hands, wanted: Iterable[tuple[Person, str]] | None = None) -> bool:
    """Ask what is still open. True if nothing is left to ask."""
    for person, question in wanted or questions(hands.book()):
        book = hands.book()
        if f"{person.person_id}|{question}" in book.answers:
            continue
        if person.person_id in book.opted_out:
            continue
        if question not in person.questions and _nothing_more(book, person):
            continue
        ask(hands, person, question)
    return True


def _nothing_more(book: b.Book, person: Person) -> bool:
    """Somebody who gave the same answer to different questions has said what they know."""
    said = [t for k, t in book.answers.items() if t and k.startswith(f"{person.person_id}|")]
    return any(n >= SAME_ANSWERS for n in Counter(said).values())


def ask(hands: Hands, person: Person, question: str, about: str = "") -> str:
    """An answer that cannot be had is no reason to stop, and is not asked for again."""
    try:
        return hands.ask(person, question, about)
    except LaterError:
        raise
    except (RefusedError, NotAllowedError) as exc:
        empty = {
            "person": person.person_id,
            "question": question,
            "text": "",
            "why": str(exc)[:200],
        }
        hands.learn(b.ANSWER, f"{person.person_id}|{question}", empty, "refused")
        return ""
