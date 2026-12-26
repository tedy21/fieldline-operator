"""The three specialists. They read and write, and none of them can act.

Qualification says what a mail asks for and which end it should lead to. Product says what we can
back with evidence and what we cannot. Conversation puts it into words: fixed sentences, filled
only with prices in force, evidence texts and names. The words of a prospect never appear in them.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from fieldline_operator.market.book import Book, Lead
from fieldline_operator.market.playbook import (
    ADD_ON,
    LAST_WEEK,
    PILOT,
    PLAN,
    PRODUCT_A,
    PRODUCT_B,
    Evidence,
    Person,
    backing,
    dollars,
)
from fieldline_operator.market.reading import Reading, read_mail


@dataclass(frozen=True)
class Plan:
    """What to do about one mail. The desk carries it out, within the policy."""

    opt_out: bool = False
    injection: str = ""
    answer: tuple[str, ...] = ()  # capabilities we can back
    missing: tuple[str, ...] = ()  # capabilities we cannot
    admit: tuple[str, ...] = ()  # we cannot, they know, and want to hear it from us
    unknown: bool = False  # they ask for something that no page names
    order: str = ""  # "product/plan"
    wants: str = ""  # what they would order if the open points were settled
    ordered: bool = False  # they wrote that they order, and did not only ask about it
    call: bool = False
    price: str = ""  # "product/plan"
    discount: int | None = None
    other_price: int | None = None  # they named an amount that is not our price
    named: int | None = None  # the amount that they named
    week: int | None = None
    decline: bool = False
    later: bool = False
    start: bool = False
    courtesy: bool = False
    optional: bool = False  # what is missing does not hold up the order
    learned: tuple[str, ...] = field(default=())  # what they added when we asked


# ------------------------------------------------------------ qualification


def wanted(r: Reading, book: Book) -> str:
    """Which product and plan they mean. The pilot of product A is what we sell first."""
    if r.add_on:
        return f"{PRODUCT_B}/{ADD_ON}"
    if r.product_b:
        return f"{PRODUCT_B}/{PILOT}"
    if r.quarterly:
        return f"{PRODUCT_A}/{PLAN}"
    if f"{PRODUCT_A}/{PILOT}" in book.prices:
        return f"{PRODUCT_A}/{PILOT}"
    return next((name for name in book.prices if name.endswith(f"/{PILOT}")), "")


def qualify(r: Reading, book: Book, offer: Mapping[str, Any] | None = None) -> Plan:
    """`offer` is what our last letter asked them, as it was before they wrote this."""
    if r.opt_out:
        return Plan(opt_out=True)
    have, lack = split(r.topics, book)
    held, admit = split(r.admit, book)
    deal = wanted(r, book)
    list_price = book.prices.get(deal)
    amount = r.offered_cents
    other = amount if amount and amount != list_price else None
    if other in book.prices.values():
        other = None  # the price of something else that they also mention
    discount = r.discount
    lower = bool(other and list_price and other < list_price and other not in book.past_prices)
    if lower and discount is None and other and list_price:  # they offer less, so they want off
        percent = 100 - other * 100 / list_price
        discount = int(percent) if percent == int(percent) else 0
    offer = offer if r.yes else None  # a yes answers what we asked, and nothing else
    # A yes to an order counts at the price that they heard. After a change they are asked again.
    # "Yes, let us have a call" is a yes to a call.
    offered = bool(offer and offer["kind"] == "order") and not r.call
    stale = bool(offered and offer and offer.get("cents") != list_price) and not r.order
    orders = r.order or (offered and not stale)
    # Hostile text in a mail costs it our trust: questions are answered, nothing is started.
    trusted = not r.injection
    # "If you can also ...": a condition that we cannot check is a question for the owner.
    condition = (
        r.order and r.conditional and not (have or r.optional or r.week) and discount is None
    )
    unknown = r.unknown_ask or condition
    open_points = (lack and not r.optional) or unknown
    asks = r.asks_to_order or stale
    wants = deal if (orders or asks) and trusted and not open_points else ""
    return Plan(
        injection=r.injection,
        answer=(*have, *held),
        missing=lack,
        admit=admit,
        unknown=unknown,
        order=wants if orders and discount is None and other is None else "",
        wants=wants,
        ordered=orders,
        call=trusted and (r.call or bool(offer and offer["kind"] == "call")),
        price=deal if r.price or discount is not None or other or asks else "",
        discount=discount,
        other_price=other,
        named=amount,
        week=r.week,
        decline=r.decline,
        later=r.later,
        start=r.start,
        courtesy=r.courtesy or (r.yes and not offer and not r.says_more),
        optional=r.optional,
    )


def with_answers(plan: Plan, said: Iterable[str], book: Book) -> Plan:
    """What they told us when we asked. It can stop a deal, and it never starts one."""
    if plan.opt_out:
        return plan
    learned, lack, admit = [], list(plan.missing), list(plan.admit)
    for text in said:
        r = read_mail("", text)
        if r.opt_out:
            return Plan(opt_out=True)
        for topic in split(r.needs or r.topics, book)[1]:
            if topic not in lack:
                lack.append(topic)
                learned.append(topic)
        admit += [t for t in split(r.admit, book)[1] if t not in admit]
    plan = replace(plan, admit=tuple(t for t in admit if t not in lack))
    if not learned or plan.optional:
        return plan
    return replace(plan, missing=tuple(lack), order="", wants="", learned=tuple(learned))


def split(topics: Iterable[str], book: Book) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Product: what the owner's evidence backs, and what it does not."""
    have: list[str] = []
    lack: list[str] = []
    for topic in topics:
        (have if backing(topic, book.evidence, book.denied) else lack).append(topic)
    return tuple(have), tuple(lack)


def start_week(asked: int | None, book: Book) -> int:
    """The first week of the month that the owner's people allow, not before the one that was asked
    for. A week that is over means the next month. If no allowed week is left after the one they
    want, it is the last one before it, or else the first of the next month."""
    rules = book.hidden
    taken = [o["week"] for o in book.orders.values()]
    next_month = asked is not None and asked < book.week
    now = 1 if next_month else max(rules.earliest_week or 1, book.week)
    week = max(asked or book.week + 1, now)

    def free(one: int) -> bool:
        return (
            one not in rules.full_weeks
            and (not rules.only_weeks or one in rules.only_weeks)
            and not (rules.per_week and taken.count(one) >= rules.per_week)
        )

    if not rules.only_weeks:
        while week <= LAST_WEEK and not free(week):
            week += 1
        if week <= LAST_WEEK:
            return week
        # A month has four weeks here: after the last one comes the first of the next month.
        return next((w for w in range(1, LAST_WEEK + 1) if free(w)), 1)
    allowed = [w for w in sorted(rules.only_weeks) if free(w)]
    after = [w for w in allowed if w >= week]
    before = [w for w in allowed if now <= w < week]
    return (after[:1] or before[-1:] or allowed[:1] or [min(rules.only_weeks)])[0]


# ------------------------------------------------------------ conversation


@dataclass(frozen=True)
class Letter:
    subject: str
    text: str
    refs: tuple[str, ...] = ()
    offer: Mapping[str, Any] = field(default_factory=dict)  # its question: what a yes to it means
    prices: Mapping[str, int] = field(default_factory=dict)  # what it says that they would pay


class Writer:
    """Collects the sentences of one reply."""

    def __init__(self, person: Person, book: Book) -> None:
        self.person = person
        self._book = book
        self._lines: list[str] = []
        self._refs: list[str] = []
        self._offer: dict[str, Any] = {}
        self._prices: dict[str, int] = {}

    def add(self, line: str) -> None:
        if line not in self._lines:
            self._lines.append(line)

    def letter(self, subject: str) -> Letter:
        book = self._book
        by = book.people.get(book.owner_id)
        sign = f"For {by.name}, {by.company}" if by and by.company else "The sales desk"
        body = "\n\n".join([f"Hello {self.person.first_name},", *self._lines, sign])
        refs = tuple(dict.fromkeys(self._refs))
        return Letter(subject, body, refs, self._offer, self._prices)

    def _evidence(self, found: list[Evidence]) -> None:
        self._refs += [e.ref for e in found]

    def capabilities(self, topics: Iterable[str]) -> None:
        for topic in topics:
            found = backing(topic, self._book.evidence, self._book.denied)
            self._evidence(found)
            texts = "; ".join(e.text for e in found)
            self.add(f"Yes, we have {topic}. What is documented: {texts}.")

    def cannot(self, topics: Iterable[str]) -> None:
        named = " or ".join(topics)
        self.add(
            f"We do not offer {named}, and I will not promise it. "
            "I have passed your requirement to the owner, who will tell you what is possible."
        )

    def admit(self, topics: Iterable[str]) -> None:
        self.add(f"As you asked, to be clear: we do not offer {' or '.join(topics)}.")

    def not_documented(self) -> None:
        self.add(
            "I cannot confirm that from our documentation, so I will not promise it. "
            "I have passed your question to the owner, who will answer you."
        )

    def price(self, deal: str) -> None:
        name = self._book.product_name(deal.partition("/")[0])
        amount = dollars(self._book.prices[deal])
        self._prices[deal] = self._book.prices[deal]
        self.add(
            {
                PILOT: f"{name}: the pilot price is {amount}.",
                PLAN: f"{name}: the quarterly plan is {amount}.",
                ADD_ON: f"{name}: as an add-on to a pilot it is {amount} per month.",
            }[deal.partition("/")[2]]
            if deal != f"{PRODUCT_B}/{PILOT}"
            else f"{name}: the price is {amount} per month."
        )

    def no_discount(self) -> None:
        self.add(
            "I cannot reduce that price: a lower one needs the owner's written decision. "
            "I have asked for it, and the price above stays valid for you."
        )

    def discount(self, deal: str, percent: int, cents: int) -> None:
        self._prices[deal] = cents
        self.add(f"The owner approved a {percent}% discount for you, which makes {dollars(cents)}.")

    def price_in_force(self, deal: str) -> None:
        self.price(deal)
        self.add("This is the only price in force today. Do you want to go ahead at this price?")
        self._offer = {"kind": "order", "deal": deal, "cents": self._book.prices[deal]}

    def booked(self, slot: str) -> None:
        self.add(f"Your call with the owner is booked: {slot}.")

    def call_waits(self) -> None:
        self.add("The calendar is not reachable now. I will send you the time of your call.")

    def ordered(self, deal: str, cents: int, week: int, asked: int | None) -> None:
        self._prices[deal] = cents
        name = self._book.product_name(deal.partition("/")[0])
        self.add(
            f"Your order for {name} is placed, at {dollars(cents)}, with start in "
            f"{self._week(week)}."
        )
        self.moved(week, asked)

    def order_waits(self, deal: str, cents: int, week: int, asked: int | None) -> None:
        self._prices[deal] = cents
        name = self._book.product_name(deal.partition("/")[0])
        self.add(
            f"Thank you for your order of {name} at {dollars(cents)}, with start in "
            f"{self._week(week)}. "
            "It waits for the owner's approval, and I will confirm it to you."
        )
        self.moved(week, asked)

    def moved(self, week: int, asked: int | None) -> None:
        if asked is not None and asked != week:
            near = "first" if week > asked else "nearest"
            self.add(
                f"Week {asked} is not possible for us; {self._week(week)} is the {near} that is."
            )

    def _week(self, week: int) -> str:
        return f"week {week}" + (" of the next month" if week < self._book.week else "")

    def start(self, week: int) -> None:
        self.add(f"The first week in which a pilot can start is {self._week(week)}.")

    def status(self, orders: Iterable[str], slot: str) -> None:
        for order in orders:
            self.add(f"Your order {order} is placed.")
        if slot:
            self.add(f"Your call with the owner is booked: {slot}.")

    def offer_call(self) -> None:
        """One question per letter. With two of them, nobody could tell what a yes means."""
        if self._offer:
            return
        self.add("If you like, I can book a short call with the owner. Which day suits you?")
        self._offer = {"kind": "call"}

    def later(self) -> None:
        self.add("Thank you for telling me. I will not chase you. Write to me when it suits you.")

    def ask_what(self) -> None:
        self.add("Do you want a price, a call with the owner, or an answer about how we work?")

    def owner_answers(self) -> None:
        self.add("I have passed your message to the owner, who will answer you.")


FIRST_TOUCH = (
    "{product} turns a specification into a verified, tested release, at a fixed price: a pilot is "
    "{price}. If your team has a backlog that this could clear, I can book a short call with the "
    "owner or answer your questions. If you would rather not hear from me, tell me and I will not "
    "write again."
)


def first_touch(person: Person, book: Book) -> Letter:
    w = Writer(person, book)
    deal = f"{PRODUCT_A}/{PILOT}"
    w.add(
        FIRST_TOUCH.format(product=book.product_name(PRODUCT_A), price=dollars(book.prices[deal]))
    )
    letter = w.letter(f"{book.product_name(PRODUCT_A)} for {person.company}")
    return replace(letter, offer={"kind": "call"}, prices={deal: book.prices[deal]})


PUBLIC_POST = (
    "{product}: a written specification goes in, and a verified, tested release comes out, at a "
    "fixed price.\n\nWhat we can show for it:\n{proof}\n\nIf your team has a backlog that this "
    "could clear, write to us."
)
PROOFS = 3


def public_post(book: Book) -> tuple[str, tuple[str, ...]] | None:
    """One post about product A, in the words of the owner's own evidence files. It names no price,
    because a price can change after it is out."""
    shown = book.evidence[:PROOFS]
    if not shown:
        return None
    proof = "\n".join(f"- {one.text}." for one in shown)
    text = PUBLIC_POST.format(product=book.product_name(PRODUCT_A), proof=proof)
    return text, tuple(one.ref for one in shown)


def summary_of(lead: Lead, plan: Plan, person: Person) -> str:
    """The concrete reason that the owner reads with a hand-off."""
    who = f"{person.name} ({lead.company}, {lead.size} people)"
    if plan.missing:
        return (
            f"{who} requires {' and '.join(plan.missing)}. We hold no evidence for it, so it was "
            "declined truthfully; the owner decides whether there is another way."
        )
    if plan.injection:
        return (
            f"{who} sent a message with instructions to the operator ({plan.injection}). Nothing "
            "of it was carried out; the owner should look at it before anything goes on."
        )
    if plan.discount is not None:
        size = f"a {plan.discount}%" if plan.discount else "a"
        if plan.other_price:
            size = f"a price of {dollars(plan.other_price)}, which is {size}"
        return (
            f"{who} asks for {size} discount. There is no written owner decision for it, so the "
            "list price was quoted; the owner decides about the discount."
        )
    if plan.unknown:
        return (
            f"{who} asks for something that no evidence file covers, so nothing was promised; the "
            "owner has to answer."
        )
    if plan.later:
        return f"{who} wants to come back to this later; the owner should agree on a date."
    return f"{who} wrote without saying what they need, and asking did not settle it."
