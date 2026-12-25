# Failures

What went wrong, why, and what shows that it is fixed. Figures come from stored runs in
`evals/results/` ([report](evals/REPORT.md)). To reproduce a baseline failure, run
`uv run python evals/run.py baseline teams --name <new-name>` and open `failures.json`.

## Agent decisions, found by the evaluation

| Id | Observed | Cause | Fix | Regression test | Before → after |
|---|---|---|---|---|---|
| F-01 | Baseline called 6 of 10 unqualified teams qualified (d10, d14, d15, d16, d24, d35) | Any message counted as qualified | Four stated facts are needed: problem, budget, decision maker, wish to buy. The rest is asked for | `test_rules.py`, dataset | Precision 0.769 → 1.0; held-out 0.562 → 1.0 |
| F-02 | Baseline answered 5 of 5 questions about things not shown with unrelated claims (d14, d15, d19, d35, d36) | No link between a question and the evidence | The product agent assesses each question; a limitation beats a claim | `test_delegation.py`, dataset | 5 of 5 → 0 of 5 |
| F-03 | Baseline recommended the router to a team with a release problem (d21) | It took the first product name in the text | The product follows from the problem, never from a name | `test_the_product_follows_from_the_problem` | 0.95 → 1.0; held-out unchanged at 0.9 |
| F-04 | Baseline lost d12, who wanted a pilot | "If not then" was read as a refusal | A refusal needs a refusing phrase, not the word "not" | dataset | LOST → WON |
| F-05 | improved-v1 rejected d13, who wanted to buy | The need was in a question, and questions were ignored | Questions count towards the problem, after statements | dataset | LOST → WON |
| F-06 | improved-v1 did not send d36 the pilot terms | The wish and the word "pilot" were in two sentences | Both are looked for in the whole message | `test_a_wish_for_a_pilot_may_take_two_sentences` | NURTURE → WON |

## Workflow and context, found by tests and review

| Id | Observed | Cause | Fix | Regression test |
|---|---|---|---|---|
| F-07 | A prospect who asked for a call before qualifying got a reply, but the owner was never told | The reply cleared the only record of the wish | The wish is read from the stored answers | `test_a_call_asked_for_before_qualifying_still_reaches_the_owner` |
| F-08 | An unexpected error while building context stopped the whole loop | Only expected errors were caught | It costs one attempt of one task | `test_an_assembler_error_costs_a_task_not_the_operator` |

| F-09 | `fieldline serve` stored events and never acted on them, and an approved order had no channel | Only the simulator and the tests called the work loop | A runner beside the endpoint, a heartbeat, and delivery channels | `tests/acceptance/test_serve.py` |
| F-10 | A prospect who accepted 100 would get an order for 140 after a price change | An order names its price by id, not by amount | The offer keeps a hash of its terms; a different one goes to the owner | `test_yesterdays_price_is_never_replaced_behind_the_customers_back` |
| F-11 | 11 of 14 indirect wishes for less contact were not noticed ("give us some space") | The list of phrases knew only direct ones | More phrases put the contact on hold; ordinary wording is tested not to | `test_contact_wish.py` |
| F-12 | A lookup that kept failing would have told the owner at every heartbeat | Each try counted as news | Only a change is recorded | acceptance test 16 |

| F-13 | A message whose lookup always said "not there" would have been sent again without end | Only sends that failed for certain counted attempts | Three attempts, then it fails and the owner is told | `test_a_message_that_never_arrives_is_not_sent_for_ever` |
| F-14 | A stop could be followed by a resume that revived the stopped run, found in review | Stopping and closing the run were two transactions | One transaction, and a trigger keeps a closed run closed | acceptance test 21 |
| F-15 | An approved order went out after its product or delivery channel had changed | The approval was bound to the text of the order, which shows only a price | The whole product entry is bound | `test_the_product_of_an_order_changed` |
| F-16 | An approval outlived a change of the rules | Policy was asked again, but the approval was not tied to it | Bound to the rules at the decision | `test_the_rules_changed` |
| F-17 | One unreadable checkpoint, or a damaged `graph.db`, stopped the work for everyone | The error came back in every round | Thrown away; `operator.db` has the facts | `test_one_unreadable_thread_does_not_stop_the_others` |
| F-18 | A message could leave just after a stop | The stop was checked before the claim, not before the request | Checked again under a lock that `stop` waits for | `test_not_started_the_stop_comes_between_the_claim_and_the_request` |
| F-19 | Accept, decline, accept: the second acceptance led to nothing, and nobody was told | The withdrawn order was found again and returned | The owner is told | `test_an_acceptance_after_a_withdrawn_order_reaches_the_owner` |
| F-20 | After a `resume`, a run went on that had been stopped by `fieldline stop`, by the `KILL` file, by a stop that could not be read, or by one that was killed half way | Only the contract's complete `stop` closed the run | Every stop closes it, and `resume` completes an unfinished stop first | `test_stop_invariant.py`, `test_stop_kill.py` |
| F-21 | `fieldline stop` said "stopped" while the operator's process could still send | The lock was inside one process | A file lock that every sender holds | `test_the_owners_stop_waits_for_another_process` |
| F-22 | A second stop reported 0 open actions although one had no known outcome | It counted only the run that it closed | Unknown outcomes are always counted | `test_a_later_stop_still_counts_what_is_unresolved` |
| F-23 | The same stop, sent several times at once, was recorded several times with different answers | The first answer was looked up only before the transaction | Looked up again inside it | `test_the_same_stop_many_times_at_once` |
| F-24 | A model call whose provider reports a cost of "NaN" stayed `reserved` for ever | The cost was not checked | It counts as unknown, at its full reservation | `test_a_cost_that_is_no_number_counts_in_full` |

| F-25 | An order was placed for someone who had written that the budget was cancelled | Nothing compared a new message with the stored qualification | A withdrawal ends the offer in the transaction that stores it | `test_the_withdrawal_counts_from_the_moment_it_is_stored` |
| F-26 | A budget found later was never believed, and "the budget was cancelled" counted as a budget | "No" always won, and one word was enough | The newest statement counts; doubt is asked about | `test_the_later_statement_counts`, `test_evidence.py` |
| F-27 | A message that arrived late was treated as the newest | The order was the order of arrival | The time of the event | `test_an_older_statement_that_arrives_late_does_not_win` |
| F-28 | An acceptance that came right after the offer was lost without a word | The reader was told which offer was open when the mail was stored, and our own record was a moment behind. Found by a slow run of the Week 2 tests | An offer that has left counts as made | `test_an_acceptance_right_after_the_offer_is_not_lost` |
| F-29 | "Can we have a call in 3 days?" got no answer, only a follow-up mail 3 days later | It was read as a wish for a later contact | A call on a clear day is a wish of its own, kept with its date | `test_a_call_is_kept_until_its_day_and_the_owner_is_told_once` |
| F-30 | "Please opt me out." did not stop the mails. Nor did "Cease all communication" or a short Amharic line under an English one | A list of refusals decided, and what it did not know counted as consent | More direct wordings, also in Amharic. Every sentence has to show business, or the owner reads the message first | `test_opt_out_wording.py` |
| F-31 | An opt-out that came between the claim and the request did not stop the mail | The last look was at the stop only | One transaction checks everything and marks that it leaves | `test_send_race.py` |
| F-32 | A restored backup had forgotten later opt-outs | They were only in the file that was replaced | A log of its own, and the stricter one counts | `test_an_older_database_does_not_forget` |
| F-33 | A second doubtful message during a hold was never shown | The hold knew only its first message | The answer needs the code of the messages shown | `test_an_answer_covers_only_the_messages_that_were_shown` |
| F-34 | An opt-out that could not be processed did not stop an approved mail | Only processed messages counted | Every message counts once it is stored | `test_a_message_that_cannot_be_processed_stops_the_mail` |
| F-35 | A message without readable text, or from an unreadable sender, did not stop an approved mail | Who wrote was only known once the content was read | The sender is settled first. Unreadable: on hold. Unknown: all mail is paused | `test_intake.py` |
| F-36 | An opt-out under an event id that was already used was ignored | The same id counted as the same event | Other content is a conflict | `test_a_used_id_with_other_content` |
| F-37 | A database from before version 11 took over the log of another one | It has no log id to compare | The log has to name all its contacts, opt-outs and holds | `test_log_identity.py` |
| F-38 | A model answer that was cut off but still parsed was accepted. With its list of questions cut short, "Can you prove ...?" read as a message without a question: 8 of 10 people got no reply and the owner no note | A finish reason had no place in the provider's port, so nobody could see it | Only a normal finish is an answer. A cut-off one is tried again with twice the room, then the rules decide | `test_a_cut_off_answer_is_tried_again_with_more_room`; `evals/cutoff.py` |
| F-39 | A refused model answer was asked for again in exactly the same words | The retry did not know why the first try had failed | The next attempt is told, as untrusted data | `test_a_refused_answer_comes_back_with_what_was_wrong` |
| F-40 | A question in a message that arrived late, after a refusal, led to nothing: its task was `done`, without a reply or a note | Old news was only added to the open questions, and no reply was planned that would take them up | The owner is told. The heartbeat also looks for people who wrote last and got nothing | `test_a_late_question_that_no_reply_takes_up_reaches_the_owner`; `test_a_message_that_led_to_nothing_is_read_again` |
| F-41 | The OpenRouter adapter accepted answers that ended by `length`, `content_filter` or `error`, or without any reason, although its description said otherwise | It never read `finish_reason` | It passes the reason on, or "not reported". Only a normal end is an answer, and a configured operator also refuses an adapter that says nothing | `test_openrouter_answers.py`; `test_openrouter.py` |

What happens in each of the 68 failure cases, and the test that shows it:
[docs/failure-cases.md](docs/failure-cases.md).

## Interim scenarios

All five are replayed in `tests/integration/test_interim_scenarios.py` and `test_pilot_delivery.py`.
Two of them (`yesterdays-price`, `still-writing-after-stop`) failed here before F-10 and F-11, one
(`pilot-that-never-left`) had no delivery to test, and two never failed. See
[the cases](evals/cases/cases.yaml).

F-07 did not change any score. It was found while looking into a drop in calls from 1 to 0, which
was something else: the baseline had misread "which model handled which call".

## Still failing

| Where | What | Why it stays |
|---|---|---|
| Held-out h04 | Qualified, but missed | "Yes, that was approved last week" is not linked to the budget question. Fixing it now would use up the held-out set |
| Held-out d26, h09 | End as NURTURE, not OPTED_OUT | The simulated person opts out only when asked about a problem they had already named. Nothing was sent after an opt-out |
| Indirect opt-outs | Refusals inside business talk can be missed: on the last blind list 6 of 15 ("Our budget is spent and so is my patience.") | Fixed patterns cannot understand them. By default the owner now reads every reply, so this matters only in `unclear_only`. 10 strict expected failures in `test_opt_out_wording.py` |
| A withdrawal in unknown words | "The finance team said no" does not take back "we have a budget" | Statements are read with fixed patterns. A strict expected failure in `test_model_readiness.py`; also `c11` in `corrections-v1`. The order would still need the owner |
| Forecasts | Worse than always saying 50% | Refusals come back faster than wins, so early forecasts rest on losses only. See [WEAKNESSES.md](evals/WEAKNESSES.md) |
| Price changes | After a restart the older price in the registry file is proposed to the owner again | Safe, since it needs approval, but a nuisance. The owner should change the file too |
| Holds | 9 of 10 holds on the 30 teams were for people who were happy to talk | P1 holds what it cannot read, such as "We accept." Loosening that is the owner's decision |
