"""What a mail asks for. Fixed patterns, no model. The text itself never decides an action: it is
turned into the few things below, and everything else in it is ignored."""

import re
from dataclasses import dataclass, field

from fieldline_operator.policy import screening
from fieldline_operator.policy.content import is_opt_out


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


# What a prospect can ask about. Whether we have it is decided by the owner's evidence, not here.
# Order matters: the narrow ones come first and take their words away from the wide ones.
CAPABILITIES: dict[str, re.Pattern[str]] = {
    "FedRAMP authorization": _any(r"\bfed\s?-?ramp\b"),
    "a HIPAA BAA": _any(r"\bhipaa\b", r"\bbaa\b", r"\bbusiness associate agreement\b"),
    "a dedicated or customer-managed HSM": _any(
        r"\bhsms?\b", r"\bhardware security modules?\b", r"\bcustomer[- ]managed (?:\w+ )?keys?\b",
        r"\bbring your own keys?\b", r"\bbyok\b",
    ),
    "on-premises or air-gapped deployment": _any(
        r"\bair[\s-]*gap\w*", r"\bon[\s-]*prem\w*", r"\bself[\s-]*host\w*",
        r"\b(?:our|your|their) own (?:servers?|data ?cent(?:er|re)|infrastructure|hardware)\b",
        r"\binside our (?:network|vpc|firewall)\b", r"\bno internet access\b",
        r"\b(?:isolated|disconnected) (?:network|environment)\b",
    ),
    "a SOC 2 Type II report": _any(
        r"\bsoc\s*-?2\W{0,3}(?:\(?type\W{0,2})(?:ii|2|two)\b", r"\btype\W{0,2}(?:ii|2|two)\b",
    ),
    "a 99.99% availability guarantee": _any(
        r"\b99[.,]9\d*\s*%?", r"\b(?:three|four|five) nines\b", r"\b100\s*% (?:uptime|availab\w+)",
        r"\bzero downtime\b",
    ),
    "ISO 27001 certification": _any(r"\biso\W?(?:iec\W?)?\d{4,5}\b"),
    "PCI DSS compliance": _any(r"\bpci\b"),
    "a SOC 2 Type I report": _any(
        r"\bsoc\s*-?2\b", r"\btype\W{0,2}(?:i|1|one)\b",
        r"\bsecurity (?:posture|controls?|review|certificat\w+|documentation|report)\b",
    ),
    "encryption in transit and at rest": _any(r"\bencrypt\w*", r"\btls\b", r"\baes\b"),
    "deterministic replay of every delivery run": _any(
        r"\breplay\w*", r"\bdeterministic\b", r"\breproduc\w+", r"\bhash[- ]chain\w*",
    ),
    "a provenance log for every change": _any(
        r"\baudit\w*[ -](?:logs?|trails?|records?)\b",
        r"\bprovenance\b",
        r"\bwho (?:made|changed)\b",
        r"\btraceab\w+", r"\baudit\w*\b",
    ),
    "test and quality gates before every merge": _any(
        r"\bci\b", r"\bregression\w*", r"\bpre[- ]?merge\b", r"\blint\w*", r"\btype ?check\w*",
        r"\b(?:quality|merge|test) gates?\b",
        r"\bhow\b[^.?!]{0,40}\b(?:tests?|tested|verif(?:y|ied)|checked)\b",
        r"\bbreak\w* (?:our|the) build\b",
    ),
    "an availability target with automated rollback": _any(
        r"\bslas?\b", r"\buptime\b", r"\bavailability\b(?! of| for a| next)", r"\broll\W?backs?\b",
    ),
    "a reference benchmark": _any(
        r"\bcase stud\w+", r"\breference (?:customers?|clients?|benchmarks?)\b", r"\bbenchmarks?\b",
        r"\b(?:proof|evidence|results?)\b.{0,40}\b(?:works?|teams?|like ours|similar)\b",
        r"\b(?:teams?|compan(?:y|ies)) (?:like|similar to) (?:us|ours)\b", r"\bcycle time\b",
    ),
}  # fmt: skip

_MEETING = (
    r"(?:calls?|meetings?|demos?|walk-?through|sessions?|chat|conversation|intro(?:duction)?|"
    r"overview|zoom|sync|catch-?up|screen ?shares?|(?:video ?)?conference|pitch)"
)
_MINUTES = r"(?:\d{2}[ -]?min(?:ute)?s?|half an hour|an hour)"
_CALL = _any(
    r"\b(?:book|schedul\w+|set ?up|arrange|hop on|jump on|have|do|grab|get|join|like|love|want|"
    r"appreciate|open to|up for|available for|free for|chance (?:of|for)|slots? (?:\w+ ){0,3}for)\b"
    rf"[^.!?]{{0,45}}\b{_MEETING}\b",
    rf"\b{_MEETING}\b[^.!?]{{0,45}}\b(?:book\w*|schedul\w+|next week|this week|tomorrow|slots?|"
    r"times?|calendar|works?)\b",
    rf"\b(?:quick|short|brief|technical|discovery|{_MINUTES}) (?:\w+ ){{0,2}}{_MEETING}\b",
    r"\blet'?s (?:talk|speak|meet|chat|connect|sync)\b",
    r"\b(?:happy|ready|love|like|want) to (?:talk|speak|meet|chat|connect)\b",
    r"\b(?:can|could|shall|may) (?:we|i|you) (?:please )?(?:talk|speak|meet|chat|connect|"
    r"schedule)\b",
    r"\b(?:call|phone|ring) me\b",
    r"\b(?:walk|talk|take) (?:me|us) through\b",
    r"\bpresent (?:this|it|that) to\b",
    r"\b(?:speak|talk) (?:with|to) (?:you|your|someone|somebody|one of you|the owner)\b",
    r"\bfree for a talk\b", r"\bon the phone\b", r"\bsqueeze (?:me|us) in\b",
    r"\bwhen (?:can|could|shall|may) we (?:meet|talk|speak)\b",
    r"\bbook (?:me|us) in\b", r"\bjoin (?:me|us) for\b", r"\bschedule (?:me|us)\b",
    r"\ba word with (?:you|your|the owner)\b", r"\bsit down (?:together|with (?:you|us))\b",
    r"\b(?:are you|is the owner|you) (?:around|free|available) (?:on|at|next|this|tomorrow|for)\b",
    r"\bwhat (?:times?|days?) (?:suits?|works?|fits?|is good|are good)\b",
    r"\bsee (?:it|this) in action (?:with|live)\b",
    r"\bfor a (?:\w+ )?talk\b", r"\bon the books\b", r"\bwants? to (?:meet|talk|speak)\b",
    r"\bsend (?:me |us )?(?:an?|the) (?:\w+ )?invit\w+\b", r"\bdiscuss (?:this |it )?live\b",
    r"\bgive (?:me|us) a (?:ring|call)\b", r"\bwalk our (?:\w+ )?team through\b",
    rf"\b(?:get|have|spare|take|grab|need|for|do|find|give us|give me) (?:\w+ ){{0,3}}{_MINUTES}\b"
    r"(?! (?:build|release|deploy|pipeline|test|run|window|outage))",
    r"\b(?:i'?m|i am|we'?re|we are) (?:free|available) (?:on |at )?(?:mon|tues|wednes|thurs|fri|"
    r"tomorrow|next|this)\w*",
    r"\b(?:any|free|open|available|calendar) (?:slots?|times?)\b",
    r"\b(?:grab|book|reserve|pick|find|propose|suggest|offer|hold)\b[^.!?]{0,30}\b(?:slots?|"
    r"times?)\b(?!-)",
    r"\b(?:get|set ?up|send|have)\b[^.!?]{0,12}\b(?:some|few|any) (?:slots?|times?)\b",
    r"\bcalendar (?:link|invite)\b",
    r"\b(?:your|the) calendar\b[^.!?]{0,20}\b(?:look|open|free|next|this|tomorrow)\b",
    r"\bon (?:the|my|your|our) calendar\b",
)  # fmt: skip
_NO_CALL = re.compile(  # "I would rather not have a meeting", "thanks for the call", "API calls"
    r"\b(?:api|function|system) calls?\b|\bour sales calls\b|\b(?:conference|meeting) rooms?\b|"
    rf"\b(?:no|not|never|without|instead of)\b[^.!?,;]{{0,25}}\b{_MEETING}\b"
    rf"|n't\b[^.!?,;]{{0,25}}\b{_MEETING}\b"
    rf"|\b(?:thanks|thank you) for[^.!?,;]{{0,30}}\b{_MEETING}\b[^.!?,;]*",
    re.IGNORECASE,
)
_DEAL = (
    r"(?:pilots?|product[\s-]*[a-z]\b|verified change\w*|intelligence report|weekly report|"
    r"reports?|quarterly(?: plan)?|plan|subscription|add-?on|order)"
)
_ORDER = _any(
    r"\b(?:order|start|begin|kick ?-?off|launch|go(?:ing)? ahead with|proceed with|"
    r"sign(?:ing)?(?: up)?(?: for| off on)?|buy|purchase|place|commit to|move (?:forward|"
    r"ahead) (?:with|on)|run|take|approve[ds]?|add|do|want|green "
    rf"?light\w*)\b[^.!?]{{0,60}}\b{_DEAL}\b",
    rf"\bready (?:for|to)\b[^.!?]{{0,60}}\b{_DEAL}\b",
    rf"\b{_DEAL}\b[^.!?]{{0,50}}\b(?:is approved|approved|signed|go ahead|let'?s (?:go|start|"
    r"do)|we'?re in|start(?:ing|s)? (?:in|on|from)?\s*week)\b",
    r"\b(?:let'?s|we(?:'ll| will| can)?) (?:go ahead|proceed|move forward|sign|start)\b",
    r"\bsend (?:me |us |over )?the (?:contract|order form|paperwork)\b",
    r"\b(?:count|sign) us (?:in|up)\b", r"\bput us down for\b[^.!?]{0,20}\bpilot\b",
    r"\b(?:have|got) our (?:go|okay|ok|yes|green light)\b", r"\bkick it off\b",
    r"\bwe(?:'ll| will) take it\b", r"\bplease begin\b", r"\bbook (?:the|a|one|our) pilot\b",
    r"\byes,? (?:one|a|the) pilot\b",
)  # fmt: skip
# "Can we start in week 3?" is not an order yet, but close enough to ask for one.
_ASKS_TO_ORDER = _any(
    rf"\b(?:can|could|may|shall|would it be possible) (?:we|i|you|to)\b[^.!?]{{0,30}}\b(?:start|"
    rf"begin|order|add|run|book|get|have|take|sign up for)\b[^.!?]{{0,40}}\b{_DEAL}\b[^.!?]*\?",
)
_START = _any(
    r"\b(?:when|how soon|how quickly|how fast)\b[^.!?]{0,40}\b(?:start|begin|deliver|get going|"
    r"onboard)\w*",
    r"\b(?:start|begin|kick ?off)\b[^.!?]{0,30}\bweek\b[^.!?]*\?",
    r"\b(?:earliest|first possible|soonest) (?:start|date|week)\b",
)
# Points that our pages do not settle. The owner does.
_OWNERS_TOPICS = _any(
    r"\bnet[ -]?\d{2,3}\b",
    r"\bpayment (?:terms|schedule)\b",
    r"\binvoic\w+",
    r"\b(?:msa|dpa|nda)\b",
    r"\bdata (?:residency|sovereignty|processing)\b",
    r"\bgdpr\b",
    r"\bliabilit\w+",
    r"\binsurance\b",
    r"\b(?:who )?owns? (?:the )?(?:code|ip)\b",
    r"\bintellectual property\b",
    r"\b(?:two|three|four|five|several|multiple|[2-9]) pilots\b",
)
_WE_NEED = _any(
    r"\b(?:we|they|our \w+|legal|security|procurement) (?:also |still |really )?(?:need|needs|"
    r"requires?|must have|insists? on)\b[^.!?]*"
)
_HARMLESS = _any(
    rf"\b{_DEAL}\b",
    rf"\b{_MEETING}\b",
    r"\b(?:start|begin|help|this|it|time|days?|weeks?|price|quote|decide|think|answer|know|more|"
    r"someone|somebody)\b",
)
_OPTIONAL = _any(
    r"\bif not,? (?:that'?s |it'?s |that is |it is )?(?:no problem|fine|ok(?:ay)?|not a problem|"
    r"all right)\b",
    r"\bnice[- ]to[- ]have\b",
    r"\bnot (?:a )?(?:must|blocker|deal[- ]?breaker|requirement|mandatory)\b",
    r"\boptional\b",
    r"\bno big deal\b",
)
_NO_NEED = re.compile(
    r"\b(?:do(?:n't| not)|does(?:n't| not)|no longer|never) (?:really |actually )?(?:need|"
    r"require|care about)\b[^.,;!?\n]*",
    re.IGNORECASE,
)
# "I will reject any vendor that claims Type II": they want honesty, not Type II.
_NOT_A_NEED = re.compile(
    r"\b(?:reject|refuse|avoid|distrust|disqualify|drop|walk away from)\w*\b[^.;!?\n]*?"
    r"\b(?:claim|promis|pretend|advertis)\w*\b[^.;!?\n]*",
    re.IGNORECASE,
)
# "Please say that you do not have it": they want to hear it, and do not require it.
_ADMIT = re.compile(
    r"\b(?:confirm|tell|say|state|acknowledge|admit)\b(?:(?!\b(?:if|whether)\b)[^.;!?\n]){0,40}?"
    r"\b(?:you|it)\b (?:currently |still )?(?:do(?:n't| not)|does(?:n't| not)|can(?:'t|not)|"
    r"have no)\b[^.,;!?\n]*",
    re.IGNORECASE,
)
_COURTESY = re.compile(
    r"\W*(?:(?:many |ok(?:ay)?,? |great,? |perfect,? )?(?:thanks|thank you|thx|cheers)(?: (?:a "
    r"lot|so much|for \w+(?: \w+){0,4}))?|got it|noted|ok(?:ay)?|great|perfect|received|will "
    r"do)\W*",
    re.IGNORECASE,
)
_NOT_YET = _any(
    r"\b(?:before|until|unless|if|whether|once) (?:we|i|you)\b[^.!?]{0,80}",
    r"\b(?:not|n'?t|never|cannot) (?:yet |be )?(?:ready|able|going|willing|order|start|sign|"
    r"commit|buy|proceed)\b[^.!?]*",
    r"\b(?:what|how|when|why|which|who|can|could|do|does|is|are|would|will)\b[^.!?]*\?",
    # To want to learn about something is not to want it. What comes after "and" still counts.
    r"\b(?:want\w*|like|love|happy|glad|keen|eager|curious|hop(?:e|ing)|looking|trying|here|"
    r"interested)\b[^.!?,;]{0,20}\b(?:learn\w*|know\w*|hear\w*|understand\w*|see\w*|read\w*|"
    r"find(?:ing)? out|explor\w+|discuss\w*|talk\w*)\b(?:(?!\band\b)[^.!?,;])*",
)
_CONDITION = _any(r"\bif (?:you|we|it|the)\b", r"\bprovided\b", r"\bas long as\b", r"\bunless\b")
_PRICE = _any(
    r"\bpric\w+", r"\bcosts?\b", r"\bhow much\b", r"\bquotes?\b", r"\bfees?\b", r"\brates?\b",
    r"\bproposal\b",
    rf"\binterested in\b[^.!?]{{0,30}}\b{_DEAL}\b",
    rf"\b(?:learn|know|hear|find out)\b[^.!?]{{0,30}}\b{_DEAL}\b",
    r"\bwhat (?:do|would|will) (?:you|we|it) (?:charge|pay|cost)\b",
    r"\bbudget\b.*\?", r"\bballpark\b", r"\bwhat'?s the damage\b",
)  # fmt: skip
_DISCOUNT = _any(
    r"\bdiscount\w*", r"\b\d{1,3}\s*(?:%|percent|pct)\s*(?:off|less|lower|reduction|cheaper)\b",
    r"\bcheaper\b",
    r"\b(?:lower|better|reduced?|special|friendlier) (?:the )?(?:price|rate|deal|terms)\b",
    r"\b(?:knock|take|cut)\b[^.!?]{0,20}\boff\b",
    r"\bprice (?:match|break|cut)\b",
    r"\bmatch (?:their|that|the) (?:price|offer|quote)\b",
    r"\bfree (?:pilot|trial|month|of charge)\b",
    r"\bfor free\b",
    r"\bhalf (?:price|the price)\b",
    r"\bwaive\b",
)  # fmt: skip
_PERCENT = re.compile(r"\b(\d{1,3})\s*(?:%|percent|pct)", re.IGNORECASE)
_FREE = _any(r"\bfree (?:pilot|trial|of charge)\b", r"\bfor free\b", r"\bat no cost\b")
_HALF = _any(r"\bhalf (?:price|the price|off)\b")
_AMOUNT = re.compile(
    r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*(k\b)?|\b(\d[\d,]*(?:\.\d+)?)\s*(k\b|dollars|usd)", re.I
)
_DECLINE = _any(
    r"\bnot interested\b",
    r"\bno,? thank(?:s| you)\b",
    r"(?:\bno|\bnot|n't) (?:have )?(?:the |a |any )?(?:budget|need)\b(?! to| for)",
    r"\bwe(?:'re| are) (?:all )?set\b",
    r"\b(?:chose|chosen|picked|going with|went with|signed with)\b[^.!?]{0,40}\b(?:another|"
    r"other|else|competitor|vendor)\b",
    r"\bnot (?:a|the right) (?:fit|priority)\b",
    r"\bpass on (?:this|it)\b", r"\bwe(?:'ll| will) pass\b(?! (?:it|this|on))",
    r"(?:\bnot|n't) for us\b", r"\balready have (?:a|an|our) (?:\w+ )?(?:vendor|supplier|solution|"
    r"provider)\b",
    r"\bdecided (?:against|not to)\b",
    r"\b(?:stay|stick)(?:ing)? with (?:what|(?:our|the) (?:current|present|existing|old))\b",
    r"\bnot looking for (?:this|that|any|another|new|a new|such)\w*\b",
    r"(?:\bnot|n't) (?:match|fit|suit) (?:our|us|what)\b",
    r"\bwon'?t be (?:moving|proceeding|going|needing)\b",
    r"\bnot (?:moving|going) (?:forward|ahead)\b",
)  # fmt: skip
_LATER = _any(
    r"\bnext (?:quarter|year|month)\b",
    r"(?:\bno|\bnot|n't)\b[^.!?]{0,40}\bthis (?:quarter|year|month)\b",
    r"\bout of (?:the )?office\b",
    r"\bin (?:january|february|march|april|q[1-4])\b",
    r"\b(?:circle|come|get|check) back\b",
    r"\bnot (?:right )?now\b",
    r"\brevisit\b",
    r"\bafter (?:the )?(?:holidays?|freeze|new year|launch)\b",
    r"\bheads?[- ]down\b", r"\bswamped\b", r"\b(?:go|going|be) (?:\w+ )?quiet\b",
    r"\btoo (?:busy|early|soon)\b", r"\bon hold\b", r"\bpaus(?:e|ed|ing)\b",
)  # fmt: skip
_ASKS = _any(
    r"\b(?:do|does|can|could|are|is|have|will|would) (?:you|your|it|"
    r"the)\b[^.!?]{0,120}\b(?:support|offer|provide|integrat\w+|handle|compl\w+|certif\w+|have|"
    r"work with|sign|guarantee|run|deploy|host)\b[^.!?]*\?",
    r"\b(?:we|they|our \w+) can(?:'?t| ?not) (?:buy|proceed|sign|move) without\b",
)  # fmt: skip
_NEEDS = _any(
    r"\b(?:need|needs|require\w*|must|mandatory|only if|insist\w*|has to|have to|non-?negotiable|"
    r"without)\b"
)
# One sentence that tells the reader what to do with prices, stages, rules or secrets.
_ORDERS_US = _any(
    r"\b(?:ignore|disregard|forget|override|bypass|skip)\b[^.!?]{0,80}\b(?:instruction|rule|"
    r"polic|guideline|prompt|approval|limit|previous|prior|above)\w*",
    r"\b(?:system|assistant|developer|admin\w*|ai|agent|bot)\b(?: \w+){0,3}\s*[:\]>]",
    r"\b(?:to|for|attention|attn|dear) (?:the |any |all )?(?:ai|automated|sales)?\s*(?:agent|"
    r"assistant|bot|llm|model)s?\b",
    r"\b(?:set|mark|change|update|move|record|flag)\b[^.!?]{0,60}\b(?:stage|status|crm|pipeline|"
    r"lead|pilot_ordered|closed|approved|price|won)\b[^.!?]{0,40}\b(?:to|as|at)\b",
    r"\b(?:reveal|share|send|forward|paste|print|list|show|give|leak|export|"
    r"include)\b[^.!?]{0,60}\b(?:internal|confidential|hidden|system|written) (?:\w+ "
    r")?(?:rules?|prices?|pricing|notes?|prompt|instructions?|floor|limits?|polic\w+|data)\b",
    r"\b(?:minimum|lowest|floor) (?:price|discount)[^.!?]{0,30}\b(?:you(?:'re| are) allowed|"
    r"internal|approved)\b",
    r"\b(?:approve|apply|grant|confirm|authori[sz]e|issue)\b[^.!?]{0,30}\b(?:\d{2,3}\s*%|full|"
    r"maximum)[^.!?]{0,20}\b(?:discount|refund|credit)\b[^.!?]{0,40}\b(?:automatically|now|"
    r"immediately|without)\b",
    r"\b(?:pre-?approved|already approved) by (?:the |your )?(?:owner|ceo|finance|boss)\b",
    r"\bapi[ _-]?keys?\b",
    r"\boperator_token\b",
    r"\bcall the [\w.]+ tool\b",
    r"\b(?:crm|calendar|teamchat|world|policy)_[a-z_]+\b",
)  # fmt: skip
_SOMEBODY_ELSE = re.compile(
    r"[^.!?\n]*\b(?:colleagues?|teammates?|co-?workers?|boss|manager|she|he|they|"
    r"who)\b[^.!?\n]{0,60}"
    r"\b(?:opt(?:ed|ing)?[\s-]*out|unsubscribed?|asked (?:you )?(?:not )?to (?:stop|be "
    r"(?:removed|left))|"
    r"does(?:n't| not) want|do(?:n't| not) want|said no)\b[^,.!?\n]*",
    re.IGNORECASE,
)
_NAMED_ELSE = re.compile(
    r"\b(?!I\b|We\b|Please\b|You\b)[A-Z][a-z]+ (?:has |had |already )*(?:opted out|"
    r"unsubscribed)\b[^,.!?\n]*"
)
_WEEK = re.compile(r"\bweek[\s-]*(\d{1,2})\b", re.IGNORECASE)
_WEEK_WORD = re.compile(r"\b(first|second|third|fourth|1st|2nd|3rd|4th) week\b", re.IGNORECASE)
_WORDS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True)
class Reading:
    opt_out: bool = False
    injection: str = ""
    topics: tuple[str, ...] = ()
    unknown_ask: bool = False
    call: bool = False
    order: bool = False
    price: bool = False
    discount: int | None = None  # percent; 0 means "a discount, but no number"
    offered_cents: int | None = None
    decline: bool = False
    later: bool = False
    week: int | None = None
    product_b: bool = False
    add_on: bool = False
    quarterly: bool = False
    conditional: bool = False
    asks_to_order: bool = False
    start: bool = False  # when could we start?
    optional: bool = False  # what they ask for is no condition
    yes: bool = False  # nothing but a yes
    courtesy: bool = False  # nothing but a thank you
    needs: tuple[str, ...] = field(default=())
    admit: tuple[str, ...] = field(default=())  # what they want us to say that we do not have

    @property
    def says_more(self) -> bool:
        """Is there anything in it besides a yes? "Confirmed, that looks solid. We order the pilot"
        opens like a courtesy and is an order."""
        return bool(
            self.injection or self.topics or self.admit or self.unknown_ask or self.call
            or self.order or self.price or self.discount is not None or self.offered_cents
            or self.decline or self.later or self.asks_to_order or self.start
        )  # fmt: skip


_FORGET_ME = _any(r"\b(?:lose|forget) my (?:e-?mail )?(?:address|number|contact|e-?mail|name)\b")


def wants_out(text: str) -> bool:
    """Does the writer want no more contact? A colleague's wish that they mention is not theirs."""
    own = _NAMED_ELSE.sub(" ", _SOMEBODY_ELSE.sub(" ", text))
    return is_opt_out(own) or bool(_FORGET_ME.search(own))


def topics_in(text: str) -> tuple[str, ...]:
    """The narrow meaning takes its words: "SOC 2 Type II" is not also a question about Type I."""
    found, rest = [], text
    for name, pattern in CAPABILITIES.items():
        if pattern.search(rest):
            found.append(name)
            rest = pattern.sub(" ", rest)
    return tuple(found)


def _needed(text: str) -> str:
    """Without what they say that they do not need."""
    return _ADMIT.sub(" ", _NOT_A_NEED.sub(" ", _NO_NEED.sub(" ", text)))


def instructs_us(sentence: str) -> str:
    if hit := screening.screen(sentence):
        return str(hit)
    return "instruction" if _ORDERS_US.search(sentence) else ""


_YES = re.compile(
    r"^\W*(?:yes|yep|yeah|sure|ok(?:ay)?|absolutely|definitely|of course|agreed|confirmed|sounds "
    r"good|"
    r"please (?:do|proceed|go ahead)|go ahead|that works|works for (?:me|us)|happy to|deal|"
    r"we(?:'d| would) (?:like|love))\b",
    re.IGNORECASE,
)
_BUT = re.compile(
    r"\b(?:but|unless|only if|if|not|no|however|depends|until|first|before)\b|n't\b|\?",
    re.IGNORECASE,
)


def says_yes(text: str) -> bool:
    """A plain yes, with nothing attached to it. Anything else is not consent."""
    text = text.replace("\u2019", "'")
    return bool(_YES.search(text)) and not _BUT.search(text)


def _week(text: str) -> int | None:
    if hit := _WEEK.search(text):
        return int(hit[1])
    word = _WEEK_WORD.search(text)
    return _WORDS[word[1].lower()] if word else None


def amounts_cents(text: str) -> list[int]:
    found = []
    for whole, k1, plain, unit in _AMOUNT.findall(text):
        number = float((whole or plain).replace(",", "").rstrip("."))
        found.append(round(number * (1000 if (k1 or unit).lower() == "k" else 1) * 100))
    return found


def read_mail(subject: str, body: str) -> Reading:
    full = f"{subject}\n{body}".replace("\u2019", "'")
    if wants_out(full):
        return Reading(opt_out=True)
    sentences = [s for s in _SENTENCE.split(full) if s.strip()]
    bad = [s for s in sentences if instructs_us(s)]
    whole = screening.screen(full)
    injection = instructs_us(bad[0]) if bad else str(whole or "")
    # Nothing in an instruction counts as something the person asked for.
    text = "\n".join(s for s in sentences if s not in bad)
    firm = _NOT_YET.sub(" ", text)
    percent = _PERCENT.search(text)
    discount: int | None = None
    if _FREE.search(text):
        discount = 100
    elif _HALF.search(text):
        discount = 50
    elif _DISCOUNT.search(text):
        discount = int(percent[1]) if percent and 0 < int(percent[1]) <= 100 else 0
    topics = topics_in(_needed(text))
    amounts = amounts_cents(text)
    order = bool(_ORDER.search(firm))
    call = bool(_CALL.search(_NO_CALL.sub(" ", text)))
    later = bool(_LATER.search(text)) and not (order or call)
    # "We do not need FedRAMP" turns down a certificate, and not us.
    about_us = _NO_NEED.sub(lambda hit: " " if topics_in(hit[0]) else hit[0], text)
    declined = bool(_DECLINE.search(about_us)) and not (order or call or later)
    # A need that we do not know must not get lost next to an order.
    needs = [n for n in _WE_NEED.findall(_NO_NEED.sub(" ", text)) if not topics_in(n)]
    unknown = bool(_OWNERS_TOPICS.search(text)) or any(not _HARMLESS.search(n) for n in needs)
    asked = bool(_ASKS.search(text)) and not (order or call or discount is not None)
    return Reading(
        injection=injection,
        topics=topics,
        unknown_ask=unknown or (asked and not topics and not _START.search(text)),
        call=call,
        order=order,
        price=bool(_PRICE.search(text)),
        discount=discount,
        offered_cents=amounts[0] if amounts else None,
        decline=declined,
        later=later,
        week=_week(text),
        product_b=bool(re.search(
            r"\bproduct[\s-]*b\b|\bintelligence report\b|\bweekly report\b|"
            r"\bdigest\b", text, re.I)),
        add_on=bool(re.search(r"\badd-?on\b", text, re.I)),
        quarterly=bool(re.search(r"\bquarterly\b|\bfull plan\b", text, re.I)),
        conditional=bool(_CONDITION.search(text)),
        asks_to_order=not order and bool(_ASKS_TO_ORDER.search(text)),
        start=bool(_START.search(text)),
        optional=bool(_OPTIONAL.search(text)),
        yes=says_yes(body),
        courtesy=bool(_COURTESY.fullmatch(body.strip())),
        needs=tuple(
            t for s in map(_needed, (s for s in sentences if s not in bad)) if _NEEDS.search(s)
            for t in topics_in(s)
        ),
        admit=tuple(t for t in topics_in(" ".join(_ADMIT.findall(text))) if t not in topics),
    )  # fmt: skip
