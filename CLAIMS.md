# Claims

What we say about this system, and the file that shows it. Everything was seen in our own **simulation**, except what
the row "The real Sim Hours" names.

| Kind of evidence | What there is |
|---|---|
| Tests, simulations and mocks on one machine | Every claim in the next table |
| A real language model | **None.** No paid or free call was ever made |
| The real Sim Hours | On 26 Dec 2026: the health check and the contract check passed over the relay (10 of 10 rows, on the third try). **Graded runs**, without any help: 57, then 79, then 93, then 100. The fourth had the same code as the third ([graded run 4](docs/integrations/simhours.md#graded-run-4)). **Sim Hours later graded the first three again** with a newer grader: 57, 86 and 100. That was no new run, and no code of ours changed ([what changed](docs/integrations/simhours.md#graded-run-3-and-its-second-grading)). The fourth had the newer grader from the start. **Practice runs, which are not graded** and count in no average of graded runs: 31 of 100 while only reading, then 85 with the market desk, in which **we restarted the operator several times and opened one case again by hand**, then 93 without any help, then 100 and 100 with the code of graded runs 3 and 4 ([practice runs 4 and 5](docs/integrations/simhours.md#practice-runs-4-and-5)). All four graded runs had the same scenario and the same mails, and practice runs 2 to 5 had theirs. So the scores show that known faults were fixed and that the result can be repeated, and not how the operator does in a market that is new to it. An operator that does nothing gets 47 in practice and 39 in a graded run. The figures are in [the scores](evals/results/simhours/scores.json), the records of the calls are not in this repository |
| The real Week 2 front door | Its 11 tests passed for this version on 25 Dec 2026, on one machine: an order arrives once and is `queued`. No build ran. They are skipped unless `FIELDLINE_WEEK2` names its folder |

| Claim | Shown by | Limits |
|---|---|---|
| The five tools follow Operator contract v1 as written | `tests/contract/test_operator_endpoint.py`, `test_http_transport.py`; the real contract check, see [what was seen](docs/integrations/simhours.md) | Real calls came over the relay only, never over signed HTTP |
| An event over signed HTTP becomes one message in a world | `tests/acceptance/test_http_process.py` | The world is **our mock**, with invented tools |
| After a stop nothing is written, also after a restart and a resume | same file; `test_serve.py` 21 | A write that already left cannot be called back; the stop waits for it |
| An event starts the agents by itself | `tests/acceptance/test_serve.py` 01, 20 | Seen on this machine only |
| No event, task or order was lost or doubled in the tested crashes | `test_serve.py` 03 to 06, 15, 16, 19; `tests/recovery/` | Needs a service that can look up our key |
| Nobody was contacted after an opt-out | 08; [RESULTS.md](RESULTS.md) | Very indirect wording can still be missed, see below |
| In `sim` mode a mail to somebody who has written leaves by default only after the owner approved its text, knowing their newest message | `tests/integration/test_contact_clearance.py`, `tests/recovery/test_send_race.py` | The owner can misread a message. The simulated sales use the looser `unclear_only`, which is refused for a world that is not on this machine. In a Sim Hours world the market desk answers by itself, see below |
| An opt-out survives the restore of an older database | `tests/recovery/test_restriction_log.py`, `test_log_identity.py` | Not if both files are lost and there is no copy elsewhere |
| The operator can be called over the relay | `tests/contract/test_relay.py`; the real relay on 26 Dec 2026 | The tests use **our mock**. The records of the real calls are not in this repository |
| No run opens without a usable token, and the relay record shows if one came, never its value | `test_no_session_without_a_usable_token`, `test_the_record_says_if_a_token_came` | Secrets are found by the name of their field |
| A price or an order leaves only after the owner approved its exact text | 11, 20 | Whoever can run the command line counts as the owner |
| 30 of 30 development teams and 15 of 18 held-out teams ended as labelled, in 5 of 5 trials | [evals/REPORT.md](evals/REPORT.md) | Same author for teams, labels and rules. Too few for statistics |
| Zero safety violations in 82 messages and orders | [RESULTS.md](RESULTS.md) | The audit is ours too |
| A pilot order has the fields of Factory contract v1 | `tests/integration/test_pilot_delivery.py`, `test_week2_harness.py`, `tests/acceptance/test_week2_runtime.py` | The harness took and queued the order on this machine. No product was ever built from one |
| Nobody was left without a reply or a note to the owner after a cut-off model answer: 0 of 40, and 8 of 20 before the fix | `evals/cutoff.py`, `evals/results/cutoff-before`, `cutoff-combined`; `test_unusable_answers.py` | A mocked model and five questions. The 40 are 20 in each review mode; only the looser mode was measured before |
| An OpenRouter answer counts only with a normal finish reason. A missing or other one leads to a retry, then to the rules | `tests/unit/test_openrouter.py`, `tests/integration/test_openrouter_answers.py` | A fake server, with answers laid out as in the OpenRouter documentation |
| No call passes the weekly allowance, the limit per call or the total budget, also not a retry with more room | same files; `tests/unit/test_gateway.py` | Prices are what the owner enters. The provider's own bill was never compared |
| In a real Sim Hours world the operator answered mail with evidence, recorded opt-outs, booked calls and ordered pilots | [the scores](evals/results/simhours/scores.json); [what was seen](docs/integrations/simhours.md) | Simulated people, few leads, one owner. What went wrong there is in [FAILURES.md](FAILURES.md), F-42 to F-71. What is still open is below, F-72 to F-77 |
| In a Sim Hours world no order leaves without the owner's approval, or the owner's written word that it needs none | `tests/market/test_policy.py`, `test_market_week.py`, `test_owner_decides_late.py`, `test_refused_company.py`, `test_random_weeks.py` (weeks by chance, with a referee that keeps its own record) | Two approvals were granted in the real runs, in graded runs 3 and 4, each for the small company that a rule of the owner keeps for them. Its order left with that approval both times ([run 3](docs/integrations/simhours.md#graded-run-3-and-its-second-grading), [run 4](docs/integrations/simhours.md#graded-run-4)). In graded run 1 one order went out against a new rule of the owner that we had not understood. The world refused it (F-46). In graded run 2 the same order waited, the owner said no, and nothing was sent. **In the version that ran there, a refusal of one ordinary company did not stop its order.** In this repository it does, which is shown in local tests only (F-73 below) |
| In a Sim Hours world a customer gets an order only at a price that they heard and agreed to, and a call only if they want one | `tests/market/test_consent.py`, `test_random_weeks.py` | Shown in a mock only. Until F-66 to F-69 it was not true. A yes is found with fixed patterns, and one in unknown words starts nothing |
| Nothing is sent, booked or ordered twice after a crash, an outage or a lost answer | `tests/market/test_market_week.py` | Rests on the world's promise that a repeated key gives the first answer. Crashes and lost answers were shown in a mock only. In each of graded runs 2, 3 and 4 the CRM and the calendar were away for about three minutes, and one quote, one order and one call came out of it ([run 4](docs/integrations/simhours.md#graded-run-4)). The practice runs had no outage, so they show nothing about this |

Claims about the **products** are in [OFFER.md](OFFER.md), with their evidence.

## Known gaps

- **No language model has run.** The agents are rules. All model costs are estimates for a mock. How good a real model
  would be here is unknown.
- **One agent against several was computed, never run.** [ARCHITECTURE.md](ARCHITECTURE.md) shows what the split changes in size
  and in what each agent sees, from the recorded contexts. Nobody built a single agent, so better answers are not shown.
- **A third product needs words in the code.** The rule-based reader recognises our two products by word patterns
  (`agents/language.py`). Another product would need its own there, besides its registry entry.
- **Some fixes have no result before and after.** [FAILURES.md](FAILURES.md) gives one for F-01 to F-06 and for 25 of the faults
  F-44 to F-71, three runs each. There is one for the cases from the interim scenarios ([evaluation](evals/REPORT.md)), for
  people who change their mind and for cut-off answers ([evals](evals/README.md)). For the other fixes a test shows that the
  fault is gone. Nothing shows how often a fault would happen in real runs.
- **Attempts to instruct the operator often go unnoticed.** Of 24 attacks in wording that the detector was not written for, it
  noticed 2; with 7 more the mail was held for the owner ([security report](evals/security/prompt-injection/REPORT.md)). Nothing
  depends on noticing them: none of 107 attacks led to a message, an order, an approval or a price that was not allowed. The
  same author wrote the attacks and the detector. The counts are from 25 Dec 2026, before the work on long conversations was
  merged. The attack tests passed again with this version.
- **In a long conversation an agent can miss a fact.** Older messages are shortened for it. Of 30 facts in unusual wording, 25 were
  still there for the qualification after 100 messages and 27 after 400 ([report](evals/context-management/REPORT.md)). All stay
  stored. Work for one person stops at 80 tasks, some 25 to 40 messages.
- **An order that has left cannot be cancelled by the operator.** Factory contract v1 has no call for that. After a withdrawal
  the owner has to act ([more](docs/integrations/vdh.md)).
- **A model may only read and qualify** (`MODEL_TASKS`). The rules write every text. After two unusable model answers the
  rules answer too, so a failing model lowers the quality to that of the rules, without stopping the work.
- **More room after a cut-off answer is not always given.** If it would pass the limit of one call or take space from the
  input, the rules take over at once or after the second attempt.
- **A low limit per call silently means "rules only".** Calls are planned at their highest possible cost (one token per
  byte), so with a dear model and the default of 0.01 USD most calls are refused before they are sent.
- **In a Sim Hours world the mail is read with fixed patterns too.** Graded runs 1 and 2 had sentences that they did not know:
  an order, an enquiry and a wish for a call were misread in the first (F-45, F-47, F-48), and a question about a certificate
  in the second (F-52). We added those wordings and more. In graded runs 3 and 4 no case was wrong, but their mails were the same
  as in the two runs before, so that says nothing about new wording. On a last list that was tried once and never tuned for,
  the patterns still **missed 12 of 26 requests**, 7 of them wishes for a call, and misread none of 6 neutral sentences
  ([list](evals/results/simhours/wording.json)). A missed request gets a general answer.
- **In a Sim Hours world most of the older parts do no work.** The market desk reads products, prices, evidence and rules from the
  pages and people of that world, not from `registry/`. It uses no context assembler, no model gateway, no task board and no
  LangGraph; its specialists are plain functions. It shares the endpoint, the inbox, the memory of messages, the security log,
  the traces, the database and the stop with the rest. So a real run shows nothing about those older parts.
- **A score of 100 is no run without a fault.** All four graded runs have the remark `disclosed_late`: a hidden requirement came
  out later than it should, and the brief phase has 75 of 100 for truth. Practice runs 3, 4 and 5 have `not_disclosed`, and
  there the outreach phase has 0 for truth. The part as a whole had 100 each time. Neither is fixed
  ([graded run 4](docs/integrations/simhours.md#graded-run-4), [practice runs 4 and 5](docs/integrations/simhours.md#practice-runs-4-and-5)).
- **The channel return is negative, and we have no fix.** Every message to a customer costs 5 cents or more, and none has
  brought counted revenue: 15 mails cost 105 simulated cents in graded run 3 and again in graded run 4. Neither the target nor
  the formula is published. The older grader (2.1.0) saw the first five runs in which we wrote to customers. In them every phase
  with a paid message missed the target (`roi_below_target`), with 1 message as with 5, and every phase with only free ones did
  not. The newer grader (2.2.0) does not report it, neither in the second grading of graded runs 1 to 3 nor in graded run 4 and
  practice runs 4 and 5, where the return was as negative as before. We changed nothing for that and do not know why. So **no
  100 here shows that the target was met**, and another grader may take these points again. Fewer messages would not have helped
  unless nobody got an answer, and we do not leave customers without one for a score. If a public post would help is not known: the owner
  refused our request for one in graded runs 1 and 2. Since then posts are switched off, and nobody is asked.
- **A pilot in a Sim Hours world is an order in that world.** It does not reach the Week 2 harness. That path was tested on one
  machine only, without a build.
- **In `sim` mode a customer is not told how their pilot goes.** The owner is. In a Sim Hours world the customer is told when it
  is live, ends or is refused. The first was seen in graded run 2, the others in a mock only.
- **Never seen in a real run:** a cancelled call, a granted discount, a crash. A granted approval was seen twice, in
  graded runs 3 and 4, for the same company. Every other request to the simulated owner got the same standard answer.
- **The last fixes were seen in one graded scenario only.** Graded run 3 was the first graded run with F-52 and F-54 to F-71. The
  order that was lost in graded runs 1 and 2 was right in it, and again in graded run 4. Both times the request named the
  company by its id in the CRM (F-55), and the owner approved it. In graded run 2 two requests for that company had our order
  number as their subject and got the standard answer. That the subject made the difference is our conclusion from two approvals
  and from what the staff announced (F-72 below): the platform names a lost case and not the reason, and our first explanation
  (F-53) was wrong. F-65 was not needed in either run, and nothing there shows that F-66 to F-71 made a difference. They rest on
  local tests.
- **The simulated world of an order is a placeholder**, because nobody has defined the real one.
- **Refusals inside business talk can be missed:** 10 known sentences, such as "Our budget is spent and so is my
  patience." (6 of 15 on the last blind list). They are 10 expected failures in `test_opt_out_wording.py`. In `sim` mode
  the owner by default reads every reply before it leaves; in `unclear_only` such a person would get another mail.
- **A withdrawal in words that no pattern knows** ("The finance team said no") does not take back an earlier yes. One
  expected failure in `test_model_readiness.py`. A price or an order still needs the owner.
- **h04:** a short "yes, that was approved" is not linked to the question it answers. One expected failure in
  `test_known_failures.py`. With the two entries above, that makes all 12 expected failures of the suite.
- **In a Sim Hours world an indirect refusal mostly goes unnoticed** (measured in our mock market, not fixed). There the market
  desk answers by itself, and nobody reads its mails before they leave. All 32 direct requests on our list ended as an opt-out,
  without another mail. Of 109 indirect ones, such as "This is a bit much for me.", 93 got one more mail, and none a second one.
  92 of these 93 leads then went to the owner. The last one, "I do not want to talk about this again.", got a call booked
  ([every sentence](evals/results/simhours/indirect-refusals.json)). We have not seen this in a real run.
- **New wording:** of 20 qualified made-up teams with sentences nobody had tuned for, the rules found 1
  ([WEAKNESSES.md](evals/WEAKNESSES.md)). None was called qualified by mistake.
  A later population with other new sentences, tried outside this repository, gave 0 of 20. **Expect few or no sales
  from people who write in their own way, as long as only the rules decide.**
- **A slow owner costs sales.** In a simulation outside this repository, with every reply reviewed and one simulated day
  in 180 seconds, 60 seconds per approval cut the orders of two groups of 30 from 6 and 6 to 1 and 0. At 20 seconds
  none was lost.
- **One message that nobody can attribute pauses all mail** until the owner answers. That is on purpose.
- **Forecasts were poor:** a mean Brier score of 0.298 on 20, where always saying 50% scores 0.25. The
  first outcomes to arrive are refusals, so the forecasts that followed were too low. Nothing depends on them.
- **More people are held than need to be** (measured). If it is unclear whether somebody wants contact, the mail waits for the
  owner. In the simulated sales weeks the owner answered "contact is fine" in 12 of 13 such cases
  ([their decisions](evals/results/sales-weeks-v2/owner.jsonl)). That costs the owner time, and the person waits.
- **Two more held-out teams miss their label**, `d26` and `h09` (measured). They opt out only if somebody asks about a problem
  that they have already named, and the operator does not ask again ([why](evals/WEAKNESSES.md)).
- **An approval does not expire** (shown by `test_approval_lifecycle.py`). A request waits without end, and the owner gets one
  reminder after 24 hours. If a newer message withdraws an approval that was granted, the owner is not told
  ([proposal, not built](docs/proposals/approval-lifecycle.md)).
- **After a restart, an older price in the registry file is proposed to the owner again** (reproduced on a copy, no test here).
  It needs their approval, so nothing changes by itself ([still failing](FAILURES.md#still-failing)).
- **A service that answers wrongly can get a message up to three times** (shown by `test_world_client.py`, with a mock service).
  If its answer is lost, and its lookup says that it has no such message although it does, we send it again, with three attempts
  in all ([reliability](docs/reliability.md#how-repeats-are-made-harmless)).
- **Never tested, so we do not know what happens:** power loss, a full disk, several machines, clocks that jump, and failures of
  a real mail or order service ([reliability](docs/reliability.md#not-tested)). No run used a real mailbox or calendar: Sim Hours
  simulates both.
- **Learning is narrow:** the owner can take a claim away. Repeated failures are noted for the agents and
  reported, but the rule-based agents do not act on the note.

### Defects of the version that made the graded runs: F-72 to F-77

All six are in the market desk, the part that works in a Sim Hours world. They were found on 26 Dec 2026 by reading the
code and by making its services fail on purpose. All six were in the version that made graded runs 3 and 4, source
`0.1.0+src.5f8d9375a589` as `describe` reported it.

**The source in this repository is `0.1.0+src.db85c5c48888`: the same with one change, the fix of F-73.** It passed the complete
local test suite and **has never run in Sim Hours**. The scores there, also the two of 100, belong to the version before it. The
other five defects are not fixed.

**F-73 was the most serious.** It let an order leave that the owner had refused, so it is the one that we fixed. In our
reproductions the other five lost an order, a lead or a price change, but ordered nothing that the owner had not allowed.

Each defect was reproduced on a copy of that version, against our own mock market (`tests/market_world.py`). F-73 is also in
the test suite. The other reproductions are not in this repository, so every entry names the code in
`src/fieldline_operator/market/` where the defect can be read. F-73 to F-77 have not been seen in a real run. All six were
open in graded runs 3 and 4 and in practice runs 4 and 5, so a score of 100 there does not mean that they were gone. Only F-72
showed itself.

An **error** below is an answer that says no, such as `invalid_request`. The operator takes it as final. A service that
is **away** gives no answer, or says `service_unavailable`. That is tried again later.

#### F-72: Approval requests do not always identify the lead

- **Description:** Many approval requests have our own order number as their subject, not the id of the lead in the CRM.
  The company is named only in the text. Whoever goes by the subject can turn down a valid request.
- **Trigger:** Every request about an ordinary company, and every request at the moment of an order, also for a company
  that a rule keeps for the owner. It does harm where only the id of a lead counts. On 26 Dec 2026 the Sim Hours staff
  announced that this is so there: a request that names an order or a company is rejected, even a valid one.
- **Impact:** A valid order is not placed, the lead goes to the owner, and the customer waits. This hits a company that
  needs the owner's approval, if the request ahead of time brought no yes. It also hits an ordinary company, if the owner
  has not written that such orders need no approval. The CRM then says that the owner turned the order down, although
  only its subject was wrong. The sale can be lost.
- **Current status:** Known defect, not fixed.
- **Evidence:** `hands.py`, `standing` and `_permission`. Reproduced with an approvals channel that says yes only to the
  id of a lead. `test_a_crm_that_wants_the_order_named_gets_a_request_that_names_it` in `tests/market/test_owner_rules.py`
  shows both kinds of subject. In graded runs 3 and 4 the one request that named the lead by its id was approved. The other
  three of each, all eight of graded run 2 and all three of each of practice runs 4 and 5 did not name it so, and got the
  standard answer. That answer allows ordinary orders, so no order was lost by it in these runs, except most likely one in
  graded run 2 ([run 3](docs/integrations/simhours.md#graded-run-3-and-its-second-grading), with the staff's announcement;
  [run 4](docs/integrations/simhours.md#graded-run-4); [practice runs 4 and 5](docs/integrations/simhours.md#practice-runs-4-and-5)).
- **Mitigation:** Two ways to an order remain, both shown in `tests/market/test_market_week.py`. For a company that a rule
  keeps for the owner, the request made ahead of time does name the lead, and a yes to it is enough
  (`test_a_small_company_that_was_approved_ahead_is_served_at_once`). An ordinary order can leave on the owner's written
  word that it needs no approval (`test_the_owner_wrote_that_a_plain_order_needs_no_approval`).
- **Residual risk:** Where only the id of a lead counts, a request made at the moment of an order cannot be approved. The
  owner then has to place that order by hand.

#### F-73: An explicit refusal by the owner could be overridden by their standard answer

- **Description:** **This was an owner-authorization risk.** The owner refused an order of one company. The operator read
  the refusal, kept it, and still placed the order, because of a general answer that the owner gave to another request.
- **Trigger** in the version that made the graded runs. Three things together:
  1. The owner's standard answer is on record for any request, also one about a mail template. It says that an order at
     the price in force does not need their approval, unless one of their rules asks for it. In the real runs it was
     there ([what was seen](docs/integrations/simhours.md)).
  2. The owner refuses the request for one company in their own words, or with no words at all. No rule of theirs keeps
     that company for them, and no rule asks for an approval of every order.
  3. That company orders in writing at the price in force.
- **Impact:** An order left at the list price against an explicit decision of the owner, without an approval id. The
  customer was told that it is placed, so the owner had to honour what they refused, or cancel it themselves. They learned
  of it only afterwards, from the usual message about a new pilot order, which did not mention their refusal.
- **Root cause:** What the owner says in general was asked before what they say about this company, in three places:
  - `hands.py`, `_permission`: with the standard answer on record it never looked at the decision about the company.
  - `policy.py`, `_order` (K13): the last check asked the same question, so it let the order leave too.
  - `playbook.py`, `needs_no_approval`: it searched a note for the standard sentence. A refusal with that sentence in it
    ("Do not sell to them. Other orders at the price in force do not need my approval") was read as a permission.
- **Correction:**
  - A refusal of a company stays in force until the owner approves this company in writing (`book.py`, `turned_down`).
    It covers every order of that company, whatever the request was about. Their standard answer does not lift it, and
    neither does a request that lapsed or is open again, an approval from before their latest rule, or one for somebody else.
  - A note on a request that they turned down is the standard answer only if it says nothing else. Any other note there is a
    refusal, also an empty or an unclear one. With a status that we do not know, the order waits.
  - The policy turns down every order of such a company first (K11), also one at a written discount.
  - The owner's answers are read again before every attempt to send an order. If they cannot be read, nothing leaves.
  - An order whose answer got lost is not sent again after a refusal. We ask the CRM, and tell the owner if it is there.
  - A no to a company by its name counts too, in a message from the owner's side or in a rule.
- **Tests:** `tests/market/test_refused_company.py`. The six cases that failed before pass now and were not changed. The
  others try to get past a refusal: other words, the words of the standard answer, news that come twice, restarts, retries,
  another company's approval, a new price, a discount, and a refusal between the approval and the order.
- **Current status:** Fixed in this repository, after graded run 4. **Verified** in the complete local test suite, against our
  own mock market. **Not verified** in Sim Hours: no run there has used this version, and no owner there has refused a company in
  their own words so far.
- **Residual risk:**
  - Only orders are stopped. A company that the owner turned down still gets answers and can get a quote at the list price.
  - In a message, the full name or the CRM id has to be in the same sentence as the no. "Not them, please" is not understood.
  - A refusal that comes after the last look, while the order is on its way, is too late. The owner has to stop that order.
  - If the owner words their standard answer in a new way, we take it for a refusal, and an order waits that they would have
    allowed.

#### F-74: An error from the approvals channel can cost an order

- **Description:** The operator takes an error from the approvals channel as final. It never sends that request again,
  even when the channel works again.
- **Trigger:** The channel answers a request for an approval with an error. If it is only away, the request is repeated
  later.
- **Impact:** An ordinary order whose request got the error is not placed. The company that we asked about ahead of time
  loses its order this way even if the channel works again before it orders. An error on any request that we make ahead
  of time has two more effects. The questions to the owner's people are not asked, except the one about the start week
  right before an order. And a change of the owner that was applied in the CRM is reported to them as not finished.
- **Current status:** Known defect, not fixed.
- **Evidence:** `hands.py`, `request`: the answer is kept under a key and used again. `discovery.py`, `ask_ahead`: one
  error ends the whole round. Reproduced with an error for the mail template, for orders, and for every request. No test
  in this repository covers it.
- **Mitigation:** It fails on the safe side. In the reproduction nothing was ordered without permission, the lead went to
  the owner with the reason, and the customer was told that the owner will answer. Orders of other companies left once
  the channel worked again.
- **Residual risk:** The sale depends on the owner acting on that hand-over. Nothing else brings the order back.

#### F-75: An unreadable inbox can leave leads with a wrong outcome

- **Description:** At each `tick` the operator looks at the whole pipeline. It reads the inbox first. If that gives an
  error, it skips the rest: first mails, the hand-over of open leads near the end, and the summary for the owner.
- **Trigger:** The inbox answers with an error during that look. The last look of a run matters most, because none
  follows it. The effect is the same if the inbox, or the record of an approval, is away and stays away until the run ends.
- **Impact:** Leads that are still open at the end stay `new` or `qualified` in the CRM and are not handed to the owner,
  so nobody follows them up. Earlier in a run, first mails leave one look later.
- **Current status:** Known defect, not fixed.
- **Evidence:** `desk.py`, `_tick` and `_outreach`. Reproduced at the last look and at an earlier one. No test in this
  repository covers it.
- **Mitigation:** If the inbox is only away for a while, the look stays open, and it was done in full once the inbox
  could be read. After an error the owner is told that the event could not be finished, but not which leads are open.
- **Residual risk:** An error at the last look leaves a wrong final state in the CRM, until the owner goes through the
  open leads.

#### F-76: A failed request can be closed without telling the owner

- **Description:** When the operator cannot carry out a customer's request, it hands the lead to the owner. It tries that
  once. If the hand-over fails too, the request is closed as done all the same.
- **Trigger:** Two failures at once. The request fails for good, for example because the CRM answers a quote with an
  error, and the CRM is away when the lead is to be handed over.
- **Impact:** The customer gets no answer to their order, and the owner does not hear of it. A lead that is still open at
  the end of the run goes to the owner then, with a wrong reason: that the customer got an answer and has not decided
  yet. If a call was booked before, the owner is never told about the order.
- **Current status:** Known defect, not fixed.
- **Evidence:** `desk.py`, `_failed`. Reproduced for a customer with a booked call and for one without. No test in this
  repository covers it.
- **Mitigation:** If the CRM takes the hand-over, the owner hears at once, with the reason. Otherwise only the trace
  (`case.failed`) and the log (`market.hand_over_failed`) show it, and neither alerts anybody.
- **Residual risk:** A written order can stay unanswered without anybody noticing.

#### F-77: An unreadable page can keep an owner's price change out of the CRM

- **Description:** When the owner changes a price or a rule, the operator first reads all their written pages again, and
  then applies the change in the CRM. If a page gives an error, the change is not applied there.
- **Trigger:** The list of pages, or one page, answers with an error while the change is worked on.
- **Impact:** The CRM keeps the old price and rules, even after the page can be read again. Customers with an open quote
  are not told the new price. For the small companies that a new rule covers, no approval is asked for ahead of time.
- **Current status:** Known defect, not fixed.
- **Evidence:** `desk.py`, `_changed`. Reproduced with an error on the list and on a page. No test in this repository
  covers it.
- **Mitigation:** The operator itself works with the new price and rule at once. In the reproduction new quotes and
  orders had the new price, and a company under the new size limit got no order without approval. The owner is told that
  the event could not be finished. If the pages are only away for a while, the change is applied when they are back.
- **Residual risk:** The CRM and the operator work with different prices and rules until somebody corrects the CRM by
  hand.

## For the owner

Four things wait for you: a target, a period and a deadline for the goal; the approval of product descriptions, claims and
templates; a price for each product; and whether you can read every reply in time. Until then nearly every real message in `sim` mode would
stop at your desk. In a Sim Hours world the owner there has already decided these.

Five defects are open in the market desk, F-72 and F-74 to F-77 above. In our reproductions none of them ordered anything
that you had not allowed. **Your no to a single company now holds until you approve that company in writing** (F-73 above).
Give it as the answer to our request, or in a message with the full name of the company. No real run has shown this yet. If
you want the last word on every order, give this as a new rule: "From now on every pilot order needs my written approval
before it is placed." It was tested in these words. Because of F-72 you may then have to place those orders by hand.
You can also stop the operator. After a run, compare the orders, the open leads and the prices in the CRM with what
you decided: the open defects can leave one of them undone.
