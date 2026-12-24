# Decisions only the owner can make

As of 24 December 2026. Nothing below was changed or assumed. **Recommendations are only that.**

Files are in `registry/`. On the first start of a fresh home they apply as they are. After that an edited file
is a proposal: `fieldline approvals`, then `fieldline approve <id>`. Even `fieldline status` counts as a start;
`fieldline preflight` does not, and shows what is still open. All steps of the day: [runbook.md](runbook.md).

## What blocks every pilot

Measured with the committed registry, a synthetic buyer and an owner who approves everything that waits:

| Set by the owner | Pilot ordered? | Approvals by hand |
|---|---|---|
| Nothing | No: "no pilot price is approved" | 2 |
| Products, claims and templates, but no price | No: the same | 0 |
| **Only a price for `dh-pilot`** | **Yes** | 3 |
| All of them | Yes | 2 |
| All of them, but the buyer's address does not end in `.sim.test` | No: nothing is sent at all | 0 |

So **5 (a price) blocks every pilot**, and **6 (domains) does too unless all addresses end in `.sim.test`**. The
others cost time, proof or control. Apart from your decisions, `simhours` mode refuses every order until a factory is
connected ([how](integrations/vdh.md)), which needs tokens that nobody has named a source for.

| # | Decision | Needed for a real run? |
|---|---|---|
| 6 | Allowed recipient domains | **Yes.** Without it possibly no message leaves at all |
| 2, 3, 4 | Products, claims, templates | **Yes**, or nearly every message waits for you |
| 5 | Prices | **Yes**, or no pilot can be offered |
| 1 | Goal | To report success, not to operate |
| 7 | "We accept." | No, but it costs you a step at the best moment |
| 8 | Approval expiry | No, but decide before leaving the operator alone |

## 1. Goal, target and deadline

- **Now:** `owners/`: the measure is `pilots_ordered`. Target, period and deadline are empty, status `unconfirmed`.
- **If undecided:** pilots are counted, and `fieldline progress` shows `target_met: null`.
- **Consequence:** nobody can say whether a week was a success.
- **Careful:** `simhours` mode refuses orders until a factory is connected. Without one, `pilots_ordered` stays at 0.
  The other measure that exists, `qualified_calls_requested`, can move without orders.
- **Risk:** a target taken from the simulation would measure nothing. The simulated win rate says nothing about real buyers.
- **Recommendation:** a small target that one market week can show, for example one or two accepted pilots, with
  the run's own deadline.

## 2. Products

- **Now:** both, `delivery-harness` and `copperline-router-setup`, are `pending`.
- **If undecided:** each message that shows a product waits for your approval of its exact text.
- **Consequence:** no proposal goes out while you are away.
- **Risk:** an approved description goes out without you reading it again. A limitation that is missing there becomes a promise.
- **Recommendation:** read both descriptions and their limitations. Approve `delivery-harness` first: only it has the
  factory as its channel. The router setup is work that you would do yourself.

## 3. Claims

- **Now:** eight claims, all `pending`. Seven have verified evidence; `dh-c5` (an order released in under 3
  minutes) has only partial evidence.
- **If undecided:** no claim can be used, not even with your approval of the message (rule R08).
- **Consequence:** the operator answers questions about proof with "not shown".
- **Risk:** a claim that is wrong or too broad is repeated to everybody. All evidence comes from simulations and our own tests, none from a customer.
- **Recommendation:** approve the exact wording of those seven that you would say yourself. Do not approve `dh-c5`.
  Most say "simulated" or "in our tests": keep those words.

## 4. Templates

- **Now:** all 17 are `pending`.
- **If undecided:** every message waits for you (rule R09), also a plain follow-up question.
- **Consequence:** this one alone decides whether the operator can work by itself.
- **Risk:** once approved, a template goes out without asking you, at any hour of the run.
- **Recommendation:** approve the questions, the refusals and the follow-up first; they promise nothing. Read
  `pilot-terms` and `proposal-close` with care.

## 5. Prices

- **Now:** `dh-pilot`, `dh-per-change` and `cr-setup` have no amount.
- **If undecided:** no price is ever named. Someone who wants a pilot is passed on to you.
- **Consequence:** no pilot can be offered, accepted or ordered, so the goal stays at zero. Blocks every pilot.
- **Risk:** a price is a commitment. An order that is under way cannot be cancelled, because Factory contract v1 has no such call.
- **Recommendation:** set `dh-pilot` only. The sales weeks used fictional prices; do not copy them. Each
  message with a price still waits for you (R06).
- **Careful:** a price counts from its `effective_date` in **simulated** time. If the market week plays on an
  earlier date, the operator says that no price is approved.

## 6. Allowed recipient domains

- **Now:** rule R01 allows only addresses that end in `.sim.test`. The schema allows no ending but `.test`, so
  another one needs **two** edits: the pattern in `schemas/rule.schema.json` and the list in `rules/rules.yaml`.
- **If undecided:** any other address is refused. You cannot approve such a message one by one.
- **Consequence:** if the people in Sim Hours have other addresses, **nothing at all is sent**.
- **Risk:** too narrow, and nothing is sent; too wide, and the operator can write to real people.
- **Recommendation:** look at the addresses in the first events or in the documentation, then add exactly that
  domain. Never a general ending such as `.com`.

## 7. Short acceptances such as "We accept."

- **Now:** "We accept." and "Accepted." are too short for the language check, so they count as unclear. Contact is
  suspended until you answer with `fieldline review`. "We accept the terms." and "Yes, please go ahead." pass.
- **If undecided:** it stays this way. 9 of 10 holds in our 30 test teams were for people who were glad to talk.
- **Consequence:** you act twice for one order: once for the hold, once for the order.
- **Risk:** a word such as "Accepted." could answer something else. The order would still wait for you, so the damage is small.
- **Recommendation:** let a short list of plain acceptances through. The order itself still waits for you (R14).

## 8. Expiry of approvals

- **Now:** none. An approval waits, or stays granted, without end. You are reminded once, after 24 hours.
- **If undecided:** an old yes can still send a message, as long as price, product, recipient and rules are the same.
- **Consequence:** after days, the text may no longer fit the conversation. A newer message from that person does
  withdraw it.
- **Risk:** no expiry lets an old yes act late. A very short one wastes your approvals, and then nothing goes out.
- **Recommendation:** 72 hours to decide and 24 hours from grant to send. See
  [the proposal](proposals/approval-lifecycle.md), which has two more yes-or-no questions.
