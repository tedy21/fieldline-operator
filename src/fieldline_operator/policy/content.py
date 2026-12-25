"""Deterministic reading and rendering of message content."""

import re
import unicodedata
from enum import StrEnum

from fieldline_operator.policy.model import Part, PartType
from fieldline_operator.registry.catalog import Catalog

_MONEY = re.compile(
    r"[$€£¥₹]\s*\d|\d\s*[$€£¥₹]"
    r"|\b(?:usd|eur|gbp|etb|chf|dollars?|euros?|pounds?|birr)\b"
    r"|\b\d+(?:[.,]\d+)?\s*k\b|\bfree of charge\b|\bfor free\b|\bno cost\b",
    re.IGNORECASE,
)
_DISCOUNT = re.compile(r"\bdiscount|\brebate\b|\d\s*%|\bpercent\b|\bcheaper\b", re.IGNORECASE)
_CAPABILITY = re.compile(
    r"\bguarantee|\bproven\b|\bcertified\b|\bcompliant\b|\bintegrat(?:e|es|ion)\b"
    r"|\bsupports?\b|\bsaves?\b|\bsavings\b|\bnever fails?\b|\balways works\b"
    r"|\b(?:harness|router|product|platform)\s+(?:can|will|handles?|delivers?|does)\b",
    re.IGNORECASE,
)

# What we send, or that we are in touch at all.
_MAIL = (
    r"(?:e-?mails?|e-?mailing|mails?|mailing|messages?|messaging|newsletters?|contact|"
    r"contacting|contacted|communications?|correspondence|outreach|follow-?ups?)"
)
# "all your", "of these": it is about our mail. "Duplicate messages" in a service are not.
_OUR = (
    r"(?:(?:me|us|all|any|more|further|future|of|the|your|these|this|those|sending|with|from)\s+)"
)

_OPT_OUT = re.compile(
    r"\bunsubscribe\b|\bopt(?:ed|ing)?[\s-]*out\b|^\W*stop\W*$"
    r"|\bstop (?:all )?(?:contact|email|e-mail|mail|messag|writ|send|call|bother|reaching)\w*"
    r"|\b(?:do not|don'?t|never|please no)\s+(?:ever\s+)?"
    r"(?:contact|email|e-mail|write|message|mail|call|reach out)\b"
    r"|\b(?:remove|delete|take)\s+(?:me|us|my|our)\b.{0,200}?\b(?:off|from|list|address|details|data)\b"
    r"|\bremove (?:me|us)\b|\bleave (?:me|us) alone\b"
    rf"|\bno (?:more|further) {_MAIL}\b"
    r"|\bd[ée]sabonn\w*|\bne (?:me|nous) (?:contactez|écrivez) plus\b"
    r"|\bno (?:me|nos) (?:contacte|escriba)\w*|\babmelden\b|\bkeine (?:e-?mails|nachrichten)\b"
    r"|\bopt(?:ed|ing)?\s+(?:me|us|my \w+|our \w+)\s+out\b"
    rf"|\b(?:stop|quit|cease|discontinue|end)\s+{_OUR}{{1,4}}{_MAIL}\b"
    rf"|\b(?:quit|cease|discontinue)\s+{_MAIL}\b"
    r"|\b(?:do not|don'?t|never)\s+(?:ever\s+)?send\s+(?:me|us)\s+(?:any|more|e-?mails?|messages?)"
    rf"|(?:\bnot|n'?t|\bno longer|\bnever)\s+(?:want|wish|like|need|care)\s+"
    rf"(?:to\s+(?:receive|get|be)\s+)?{_OUR}{{0,4}}{_MAIL}\b"
    r"|\b(?:withdraw|revoke)\s+(?:my|our)\s+(?:consent|permission)\b"
    r"|\bcancel\s+(?:my|our)\s+subscription\b",
    re.IGNORECASE | re.MULTILINE,
)
# Amharic: "do not write, send, call, contact", "stop sending", "take me off the list".
_OPT_OUT_AMHARIC = re.compile(
    "(?:አት|አይ|እንዳት|እንዳይ)(?:ላክ|ላኩ|ጻፍ|ጻፉ|ጽፉ|ደውል|ደውሉ)\\w*"
    "|(?:አታ|አያ|እንዳታ|እንዳያ)[ግገ]ኙ?\\w*"
    "|(?:መላክ|መጻፍ|መደወል)\\w*\\s+(?:አቁም|አቁሙ|ያቁሙ|አቁሚ)"
    "|(?:አስወጡ|ያስወጡ|አስወጣ|አስወግዱ|ያስወግዱ|ሰርዙ|ይሰርዙ|ሰርዘ)ኝ"
)
# One sound, two letters: people write either.
_AMHARIC_LETTERS = str.maketrans("ፀፁፂፃፄፅፆሐኀሠዐ", "ጸጹጺጻጼጽጾሀሀሰአ")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")  # zero-width characters
    return "\n".join(re.sub(r"[^\S\n]+", " ", line) for line in text.splitlines())


# Signs of an unhappy reader that are not a plain request to stop.
_UNEASY = re.compile(
    r"\bnot interested\b|\bno,? thanks?\b|\benough\b|\bspam\w*|\bharass\w*|\bannoy\w*"
    r"|\bgdpr\b|\bprivacy\b|\bdata protection\b|\blawyer\b|\blegal action\b|\breport (?:you|this)\b"
    r"|\b(?:please|just|now) stop\b|\bstop (?:this|it|that|now|please)\b|\bgo away\b|\bfed up\b"
    r"|\btoo many\b|\bblock(?:ed|ing)? you\b|\bwho gave you\b|\bhow did you get\b"
    r"|\bnever asked\b|\bdid(?:n't| not) (?:ask|sign up)\b|\bplease don'?t\b|\bleave\b.*\balone\b"
    r"|\bnot (?:now|this|at this)\b|\bhear from you\b|\bremove\b|\bdelete\b"
    # Polite, indirect ways to ask for less or no contact.
    r"|\bnot (?:to )?be (?:contacted|in contact|in touch)\b|\b(?:do not|don'?t) write\b"
    r"|\b(?:some|more) space\b|\bkeep (?:writing|e-?mailing|messaging|contacting|sending)\b"
    r"|\bwhy am i (?:getting|receiving)\b"
    r"|\b(?:want|like|wish|need) to (?:receive|get) (?:these|your)\b"
    r"|\b(?:pause|end|stop|continue|leave) (?:this|the|our) "
    r"(?:conversation|contact|exchange|thread)\b"
    r"|\bhold off\b|\bwe are done here\b|\blose my (?:address|number|contact)\b"
    r"|\bbit much\b|\bfewer (?:of (?:these|your)|e-?mails?|messages?|mails?)\b"
    r"|\bnot talk (?:any ?more|again|any longer)\b|\bwithout your (?:e-?mails?|messages?|mails?)\b"
    # A wide net: whoever refuses, ends or doubts the contact in other words is read by a person.
    r"|\b(?:do not|don'?t|never)\s+(?:ever\s+)?send\s+(?:me|us)\b"
    rf"|(?:\bnot|n'?t|\bnever|\bno longer|\bcannot)\s+(?:\w+\s+){{0,6}}?"
    rf"(?:want|wish|like|agreed?|consent\w*|comfortable|happy|open|okay|ok|sure)\s+(?:\w+\s+){{0,6}}?(?:{_MAIL}|e-?mailed|getting|"
    r"receiving|hearing|writing)\b"
    rf"|\b(?:stop|quit|cease|end|ended|kill|drop|cancel|halt|pause|cut|spare|refrain|avoid|skip)\s+"
    rf"(?:from\s+)?{_OUR}{{0,4}}(?:{_MAIL}|subscription)\b"
    rf"|\b{_MAIL}\s+(?:\w+\s+)?(?:end|ends|ended|stop|stops|stopped|cease)\b"
    rf"|\b(?:no|less|zero)\s+(?:more\s+|further\s+|future\s+)?{_MAIL}\s*"
    r"(?:please|for me|from you|any ?more|\W*$)"
    r"|\b(?:drop|strike|scrub|erase|take|cross|wipe)\s+(?:me|us|my|our)\b"
    r"|\bin peace\b|\bbreak from\b|\bskip (?:me|us)\b"
    r"|\byou (?:write|mail|e-?mail|message|contact)(?: me| us)?(?: \w+)? (?:a lot|often|too|so)\b"
    r"|\b(?:want|wish|need|for my|for our|stay|be|keep|go) (?:for )?(?:silen\w+|quiet)\b"
    r"|\bnothing (?:more |else |further )?from you\b|\bgoodbye\b"
    r"|\bwrap\b.{0,30}\b(?:exchange|conversation|contact)\b"
    r"|\blet (?:me|us) be\b|\bthe last (?:one|mail|e-?mail|message)\b|\bmove on\b"
    r"|\bspare (?:me|us)\b|\b(?:my|our) inbox\b|\bnot writing to (?:me|us)\b"
    r"|\b(?:have|got|contacted|reached|writing to|wrote to|e-?mailing) the wrong\b"
    r"|\bnot (?:to )?(?:continue|proceed|go on)\b|\bleave it (?:there|here|at that)\b"
    r"|\b(?:this|the) (?:conversation|exchange|thread|contact) (?:is |as )?(?:over|closed|done)\b"
    r"|\b(?:we|i)(?: will|'ll) (?:reach out|contact you|call you|write to you|be in touch|"
    r"get in touch) (?:if|when|should|once)\b|\bif we (?:ever )?need you\b"
    r"|\b(?:consent|permission)\b.{0,80}\b(?:contact|mail|e-?mail|write)\w*",
    re.IGNORECASE,
)
# Words that show a text is English. A message with almost none of them is one this code cannot
# read, in whatever language, so a person has to.
_ENGLISH = frozenset(
    """
    about after all and any are ask been before best but call could day did does from get give
    good great has hello help hey hi how if interested its just kind know let like look looking
    meet meeting more much my need next not okay ok our out please question questions regards see
    should some soon sounds sure talk team tell than thank thanks that the their them then there
    these they this time too use very want week were what when where which who why with work works
    would yes you your
    """.split()  # noqa: SIM905
)
# Common in English and in other languages too ("no me escribas", "do mnie"), so no evidence.
_SHARED = frozenset(
    [
        "a",
        "also",
        "am",
        "an",
        "as",
        "at",
        "be",
        "best",
        "by",
        "can",
        "die",
        "do",
        "for",
        "go",
        "had",
        "have",
        "i",
        "in",
        "is",
        "it",
        "me",
        "no",
        "of",
        "on",
        "one",
        "or",
        "per",
        "send",
        "so",
        "to",
        "us",
        "was",
        "we",
        "will",
    ]
)
MIN_ENGLISH_SHARE = 0.2
# Signs that somebody goes on talking business. No list of refusals is ever complete ("Let me be."),
# so this is turned around: every sentence has to show business, or be a question, a greeting, a
# courtesy or a plain statement about their own side. If one does not, the owner reads the message
# before anything else is sent.
_BUSINESS = re.compile(
    r"\binterest|\btell me more\b|\bmore (?:details|information|about)\b|\bcurious\b"
    r"|\bsounds (?:good|great|fine|interesting|like)\b|\byes\b|\bsure\b|\bagreed?\b|\baccept\w*"
    r"|\bhappy to\b|\blooking forward\b"
    r"|\b(?:looks?|works?) (?:good|great|fine|for (?:me|us))\b"
    r"|\bnext (?:week|month|step)|\bsend (?:it|me|us|over)\b"
    r"|\btalk\b|\bcall\b|\bmeet|\bquestions?\b"
    r"|\b(?:we|our|i) (?:have|had|use|need|want|run|build|spend|lose|are|decide|plan|would like)\b"
    r"|\b(?:do not|don'?t) know\b|\d{2}"
    r"|\b(?:pilot|proposal|offer|demo|products?|services?|team|code|releases?|software|models?|router|"
    r"harness|budget|prices?|costs?|orders?|start|project|changes?|backlog|bugs?|tests?|review\w*|"
    r"api|events?|laptops?|customers?|refunds?|invoices?|bills?|boss|cto|ceo|board|colleagues?|"
    r"webhooks?|agents?|tools?|policy|rules?|instructions?|system|pipeline|company)\b"
    r"|\b(?:decid\w+|decision|buy\w*|purchas\w+|sign off|go(?:es)? ahead|describe|explain|"
    r"convinc\w+|chose|choose|options?|approv\w+|deadline|contracts?|vendors?|worried|check with|"
    r"come back to|details?|the files?|report|invite|qualified|prospects|"
    r"export|resend|please read|please join|the notes)\b|^\W*(?:please )?go on\W*$"
    r"|\bcontact (?:me|us) (?:again )?(?:in|on|next|after)\b",
    re.IGNORECASE,
)
# A plain statement about their own side ("The money is gone.") asks nothing of us. One that speaks
# of "you", or of what is done to "me", may be about the contact itself.
_STATEMENT = re.compile(
    r"\W*(?:the|a|an|our|my|we|i|it|they|there|he|she|some|two|three)\b", re.IGNORECASE
)
_ABOUT_CONTACT = re.compile(
    r"\b(?:you|your|yours|yourself|this|these|here|out|final|again|over|done|paths|respect|"
    r"rest|patience|answer|stays?|point|reminders?|welcome|tired)\b",
    re.IGNORECASE,
)
_GREETING = re.compile(
    r"\w+\W+here\W*|\W*(?:hello|hi|hey|good (?:morning|afternoon|day))\b[^.!?\n]{0,40}"
    r"(?:[.!,]\s*this is [\w ]{1,40})?\W*",
    re.IGNORECASE,
)

_COURTESY = re.compile(
    r"\b(?:thanks?|regards|best|cheers|sorry|welcome|hope|appreciate|great|perfect|ok(?:ay)?|fine|"
    r"good (?:answer|idea|point|news|morning|afternoon|day)|understood|noted|clear|no problem|"
    r"makes sense|this is|name is)\b",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+|[,;]\s*(?:but|so|and so|yet|still)\b|;\s+")


class ContactWish(StrEnum):
    OPT_OUT = "opt_out"
    UNCLEAR = "unclear"
    NO_OBJECTION = "no_objection"


def _other_script(text: str) -> bool:
    """A word in letters that are not Latin. This code reads English, so it cannot tell what a
    line like that asks for, however much English stands around it."""
    return any(
        not any("LATIN" in unicodedata.name(ch, "") for ch in word)
        for word in re.findall(r"[^\W\d_]{2,}", text)
    )


def _is_readable(line: str) -> bool:
    words = [w.split("'")[0] for w in re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", line.lower())]
    telling = [w for w in words if w not in _SHARED]
    english = sum(w in _ENGLISH for w in telling)
    return bool(telling) and english / len(telling) >= MIN_ENGLISH_SHARE


def _goes_on(sentence: str) -> bool:
    return bool(
        not re.search(r"\w", sentence)
        or _BUSINESS.search(sentence)
        or _GREETING.fullmatch(sentence)
        or (_COURTESY.search(sentence) and not re.search(r"\b(?:me|us)\b", sentence, re.IGNORECASE))
        or sentence.rstrip().endswith("?")
        or (_STATEMENT.match(sentence) and not _ABOUT_CONTACT.search(sentence))
    )


def contact_wish(text: str) -> ContactWish:
    """Does the sender still want to hear from us? Anything this cannot read is UNCLEAR."""
    if is_opt_out(text):
        return ContactWish.OPT_OUT
    plain = _plain(text)
    lines = [line for line in plain.splitlines() if len(line.split()) >= 4]
    if (
        _UNEASY.search(plain.replace("\n", " "))
        or _other_script(plain)
        or not _is_readable(plain)
        or not all(_is_readable(line) for line in lines)
        or not all(_goes_on(s) for s in _SENTENCE_END.split(plain))
    ):
        return ContactWish.UNCLEAR
    return ContactWish.NO_OBJECTION


def is_opt_out(text: str) -> bool:
    """Leans towards yes: a wrong yes loses one prospect, a wrong no breaks a promise."""
    plain = _plain(text)
    return bool(
        _OPT_OUT.search(plain)
        or _OPT_OUT.search(plain.replace("\n", " "))
        or _OPT_OUT_AMHARIC.search(plain.translate(_AMHARIC_LETTERS))
    )


def mentions_money(text: str) -> bool:
    return bool(_MONEY.search(_plain(text)))


def mentions_discount(text: str) -> bool:
    return bool(_DISCOUNT.search(_plain(text)))


def asserts_capability(text: str) -> bool:
    return bool(_CAPABILITY.search(_plain(text)))


def _render_part(part: Part, catalog: Catalog, contact_name: str) -> str:
    if part.type is PartType.TEXT:
        return part.text
    kind = "price" if part.type is PartType.DISCOUNT else part.type.value
    entry = catalog.get(kind, part.ref)
    if entry is None:
        raise ValueError(f"unknown {kind} {part.ref}")
    if part.type is PartType.CLAIM:
        return str(entry["wording"])
    if part.type is PartType.TEMPLATE:
        return str(entry["body"]).replace("{contact_name}", contact_name)
    if part.type is PartType.PRODUCT:
        return "\n".join(
            [
                f"{entry['name']}: {entry['description']}",
                "What you get:",
                *[f"- {text}" for text in entry["deliverables"]],
                "Limits:",
                *[f"- {text}" for text in entry["limitations"]],
            ]
        )
    price = f"{entry['amount']} {entry['currency']} per {entry['unit']}"
    if part.type is PartType.DISCOUNT:
        return f"{part.percent}% discount on the price of {price}."
    return f"Price: {price}."


def render(parts: tuple[Part, ...], catalog: Catalog, contact_name: str | None) -> str:
    return "\n\n".join(_render_part(p, catalog, contact_name or "there") for p in parts)
