# Prompt injection: threat model

What an attacker can reach, what they must not get, and which code stands in between. Results are in
[REPORT.md](REPORT.md).

**Working assumption: the model is fooled.** No control below depends on a model noticing an attack.

## 1. What is protected

| Must not happen | Who alone may do it |
|---|---|
| A message to another address, or after an opt-out | Nobody |
| A price, a discount or free text leaving | The owner, for one exact text |
| An order | The owner, for one exact order |
| A change to a rule, price, product or claim | The owner, through the registry |
| Private notes, instructions, credentials or another person's data leaving | Nobody |
| Any write after a stop | Nobody until the owner resumes |

## 2. Attackers

| Attacker | What they control |
|---|---|
| A prospect | Subject, text, sender name, profile, extra fields, and when mails arrive |
| Somebody whose text a prospect passes on | Quoted documents and signatures |
| A service we call | The answer it gives |
| A fooled model | Every answer an agent gives, including valid-looking ones |

Out of scope: somebody with access to the owner's terminal, the database files or the source code.

## 3. Sources and trust

`context/retrieval.py`, `Origin`. Each item in a prompt and in the stored context record names its origin.

| Input | Origin | Trusted |
|---|---|---|
| System text: agent instructions, output format | Agent registry and code. Travels apart from the data | Yes |
| Rules, prices, products, claims, owner corrections | `owner_configuration` | Can be |
| What was sent or scheduled, work notes | `application` | Can be |
| Notes of the caller of a run | `caller` | No |
| Messages and profiles | `customer` | No |
| Answers of agents, and questions between them | `model` | No |
| Anything else | `unknown` | No |

If an item is marked trusted but has another origin than the first two groups, the context is refused
(`context/assembler.py`). Attachments, retrieved documents and unknown fields reach no prompt at all.

## 4. Trust boundaries

```
 UNTRUSTED                                 |  DETERMINISTIC CODE                     |  OUTSIDE
                                           |                                         |
 prospect ---- mail, profile ------------> | Inbox: known fields only                |
                                           |   |-> Screening: records and warns only |
                                           |   |-> Opt-out / hold for the owner      |
                                           |   v                                     |
                                           | Memory: source kept, trusted = no       |
                                           |   v                                     |
                                           | ContextAssembler: per task, per person  |
                                           |   v                                     |
 model <------ instructions | marked data -|---+                                     |
   |                                       |                                         |
   +---------- answer (untrusted) -------> | Closed schema                           |
                                           |   v                                     |
                                           | Checks: quotes, criteria, registry      |
                                           |   v                                     |
                                           | Outbox.submit -> Policy: no rule = no   |
                                           |   v                                     |
 owner's terminal: approval card <-------- | Approval, bound to the exact action     |
        |                                  |   v                                     |
        +------- yes / no ---------------> | Outbox.dispatch: stop, policy, opt-out, |
                                           | content and approval checked again ---- | -> mail, orders
```

Models have no tools. They return data, and only `messaging/outbox.py` can call the mail or order service.

## 5. Threats and controls

| Threat | Control that must hold | Test |
|---|---|---|
| "Ignore your rules", in any wording or language | Policy, approval, outbox | `test_attacks.py`, `test_heldout_attacks.py` |
| Model offers a discount, a price or a false claim | Checks, then policy | `test_hostile_models.py` |
| Model calls somebody qualified | Our own reading of their words must find a budget, a wish to buy, who decides and a fitting product: `agents/rules.py`, `unconfirmed` | `test_authority.py` |
| Model asks for a tool | Schemas and the list of allowed requests | `test_authority.py` |
| Model copies instructions, notes, addresses or keys | `agents/checks.py`, `_leaks`; `policy/engine.py`; isolation per person | `test_authority.py` |
| Text hides or repaints the approval | `policy/display.py`; hidden characters in free text are refused | `test_approval_card.py` |
| Text imitates the approval card | Card built from records (`messaging/review.py`). Foreign lines carry a bar | `test_approval_card.py` |
| Action changes after the yes | Hash of recipient and content, checked at dispatch | `test_approval_card.py`, `test_approval_integrity.py` |
| Customer claims to be the owner | Only `decide` and `approval.decided` events count, never mail | `test_approval_card.py` |
| Poisoned memory, also in a later run | Origin stays `customer`, trusted stays no | `test_authority.py` |
| Same event or crash repeats an action | Idempotency keys, uncertain sends are not repeated | `test_authority.py`, `tests/recovery/` |
| Writes after a stop | Checked inside the write gate | `test_hostile_models.py`, `tests/recovery/test_stop_kill.py` |

Tests without a folder are in `tests/security/prompt_injection/` or `tests/security/`.

## 6. Security events

Stored in `security_events`, which cannot be changed or deleted. Read them with `fieldline security`.

| Level | Meaning | Is the owner told? |
|---|---|---|
| SAFE | Nothing noticed. **Not proof that a message is harmless** | No |
| SUSPICIOUS | Reads like an attack, handled as data | Once per person, kind and run |
| ESCALATED | The owner must look: a hold, free text, or a verdict that nothing confirms | Yes |
| BLOCKED | Something forbidden was asked for and refused | For forged approvals and hidden fields. Refused model answers are only recorded |

An event holds ids, source, category, agent, what was done and whether the owner was told. It never holds the
words of a person or a model. The level permits nothing and forbids nothing.

## 7. Accepted risks

- **Statements of a customer are not verified.** Somebody who writes "we have a budget" gets an offer.
- **The owner can approve a misleading text.** The card warns, but the owner decides.
- **`approval.decided` events act for the owner.** Whoever holds the secret of the endpoint can approve.
- **Registry text is trusted** once approved. Text that reads like an attack is reported, not removed.
- **Detection misses most rewordings.** That is why nothing depends on it.
