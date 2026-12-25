# Failure cases

What the operator does in each case, and the test that shows it. Everything ran on one machine, with a mock
world. **R** recovers by itself, **D** defers safely, **O** tells the owner, **M** a person must settle it,
**X** refused and nothing changes.

| # | Case | | What happens | Test |
|---|---|---|---|---|
| 1 | Same `run_id` again | R | First answer, one run | `test_a_run_opens_once_and_a_repeat_gets_the_first_answer` |
| 2 | Same `event_id` again | R | First answer, one action | `test_an_event_is_answered_once_and_acted_on_once`; serve 03 |
| 3 | Same `stop_id` again | R | First answer | `test_stop_ends_the_run_and_counts_what_was_open` |
| 4 | Invalid signature | X | 401 | `test_a_forged_call_is_refused_and_changes_nothing` |
| 5 | Stale timestamp | X | 401 beyond five minutes, either way | `test_a_signature_is_valid_for_five_minutes` |
| 6 | Replayed `webhook-id` | X | First answer for the same call, 409 for another | `test_a_replayed_webhook_id_never_acts_twice` |
| 7 | Expired world token | X | The run is not accepted | `test_an_expired_world_token_opens_no_run` |
| 8 | Malformed input | X | Tool error that names the field, not the value. A malformed stop stops | `test_malformed_calls_are_refused_without_quoting_them` |
| 9 | Malformed world answer | R / M | Unknown outcome: looked up. Without a lookup tool, the owner settles it | `test_an_unknown_outcome_is_looked_up_and_never_repeated` |
| 10 | Crash after an event was stored | R | Finished at the next start | serve 04 |
| 11 | Crash while an agent works | R | The task runs again and takes effect once | serve 05 |
| 12 | Crash after a message left | R | Found at the service, not sent again | `test_a_kill_right_after_the_world_took_a_message`; serve 06 |
| 13 | Uncertain message | R / M | Looked up at each heartbeat; the owner is told | serve 16; `test_only_the_owner_settles_what_nobody_can_look_up` |
| 14 | Duplicate order | R | One order | serve 06; `test_a_repeated_order_is_one_order` |
| 15 | Several workers | R | One claims the action. A second process does not start | serve 17 |
| 16 | Stop during work | D | Waits for the write under way; nothing follows | `test_a_stop_during_a_write_waits_and_nothing_follows`; `test_a_stop_answers_while_the_world_hangs` |
| 17 | Restart after a stop | D | Still stopped; the run never continues | serve 21 |
| 18 | Opt-out during work | R | Everything open for this person is cancelled | serve 08; FI-11 |
| 19 | Indirect opt-out | O | Contact is suspended until the owner answers. **3 of 8 untuned phrasings are missed** | serve 09; `test_known_failures.py` |
| 20 | Two prospects at once | X | Another person's item is refused | serve 12; FI-17 |
| 21 | Follow-up across a restart | R | Runs once, when due in simulated time | `test_a_run_over_signed_http_into_a_world` |
| 22 | Approval while the operator runs | R | Picked up at the next tick or heartbeat | serve 11, 20; `test_an_approval_from_outside_releases_one_message_only` |
| 23 | World timeout | R / M | Unknown outcome, as in 9 | `test_a_timeout_leaves_the_outcome_open` |
| 24 | Token expires during a run | O | No write is tried; after three attempts it fails and the owner is told | `test_a_token_that_expires_during_the_run_stops_writes`; `test_a_token_the_world_no_longer_takes_is_a_failure_the_owner_sees` |
| 25 | Network lost and back | R | Sent once after it returns. If it stays away: failed after three attempts, and the owner is told | `test_a_network_that_comes_back`; `test_a_network_that_stays_away_ends_in_a_failure_not_a_loop` |
| 26 | Crash before or after any graph node | R | The node runs again; its effect happens once | `test_dying_again_and_again_at_a_node_changes_nothing_about_the_sale` |
| 27 | The world took a message, neither database knows | R | Looked up by key, not sent again | `test_dying_around_each_message_sends_it_once`; the same for orders |
| 28 | `graph.db` lost | R | The thread starts at the lead, which finds the rest in `operator.db` | `test_losing_every_checkpoint_loses_nothing` |
| 29 | `graph.db` older than the facts | R | "Waiting for the owner" is checked, and nothing is sent again | `test_an_old_checkpoint_repeats_nothing` |
| 30 | Somebody resumes a paused thread, or edits its state | X | Still waits, or the outbox refuses | `test_resuming_the_graph_is_not_an_approval`; `test_a_denied_action_is_neither_sent_nor_offered_for_approval` |
| 31 | The price changes after the approval | O | Blocked; a new approval is needed | `test_an_approval_is_void_when_the_price_changed_after_it` |
| 32 | Stop while a thread runs or waits | D | Nothing leaves, and the action is cancelled for good | `test_a_stop_while_the_graph_runs_lets_nothing_out`; `test_a_final_stop_ends_a_paused_graph_for_good` |
| 33 | Product, channel, recipient or rules change after the approval | O | Blocked, and the owner is told | `test_the_product_of_an_order_changed`; `test_the_recipient_changed`; `test_the_rules_changed` |
| 34 | `graph.db` damaged | R | Put aside, new file, one note to the owner | `test_a_damaged_file_is_put_aside_and_the_sale_goes_on` |
| 35 | One checkpoint unreadable, or of another thread | R | That thread starts at the lead; the others are not affected | `test_one_unreadable_thread_does_not_stop_the_others`; `test_the_place_of_another_thread_is_not_believed` |
| 36 | `operator.db` damaged | M | No start, and the file is not touched | `test_a_damaged_operator_database_stops_the_start_and_is_left_alone` |
| 37 | Work for one prospect keeps failing | O | The others go on | `test_a_failure_for_one_person_does_not_hold_up_the_others` |
| 38 | Stop between the claim and the request | D | Nothing leaves | `test_not_started_the_stop_comes_between_the_claim_and_the_request` |
| 39 | Killed during a stop | D | Still stopped; the repeated call completes it | `test_killed_during_a_stop` |
| 40 | Killed during a stop, and nobody repeats it | D | The run is closed at the next look, and always before a resume | `test_the_contracts_stop_is_killed_and_nobody_repeats_it`; `test_the_owners_stop_is_killed_and_nobody_repeats_it` |
| 41 | A resume after any kind of stop | X | The old run stays over; late mail, approvals and follow-ups do nothing | `test_a_resume_does_not_revive_the_run`; `test_nothing_that_arrives_later_revives_it` |
| 42 | Stop and resume between the claim and the request | X | Nothing leaves: the run is over | `test_a_stop_and_a_resume_between_claim_and_request` |
| 43 | The same stop several times at once | R | One stop, one answer for all | `test_the_same_stop_many_times_at_once` |
| 44 | The sender dies while a stop waits for it | M | The stop goes on and counts the action; a restart looks it up | `test_the_stop_reports_a_request_of_a_process_that_then_dies` |
| 45 | A backup from before the stop is restored | D | Stopped, and its run is closed | `test_a_backup_from_before_the_stop_does_not_bring_the_run_back` |
| 46 | A model answers with a tool call | X | Refused as a bad answer; the rules go on | `test_a_tool_call_is_only_a_bad_answer` |
| 47 | A model obeys an order hidden in a message | X / O | Refused, or the exact text waits for the owner | `test_a_model_that_obeys_an_injected_order_gets_nothing_out` |
| 48 | A model believes an outdated statement | X | Refused; the rules go on | `test_an_outdated_statement_does_not_qualify_anybody` |
| 49 | A person corrects or withdraws something | R | The newest statement counts | `test_the_later_statement_counts` |
| 50 | Two statements disagree and have no certain order | O | Asked twice, then the owner is told | `test_two_statements_of_the_same_moment_are_not_put_in_order`; `test_a_contradiction_that_stays_goes_to_the_owner` |
| 51 | A withdrawal while a message or order waits, approved or not | X | Cancelled before anybody reads the new message | `test_the_withdrawal_counts_from_the_moment_it_is_stored`; `test_a_message_that_waits_is_withdrawn_before_anybody_reads_the_new_one` |
| 52 | A withdrawal while an order is under way | O | It cannot be called back; the owner hears of both | `test_an_order_that_was_on_its_way_is_not_forgotten` |
| 53 | A yes or no arrives after a newer message | O | Not acted on | `test_a_late_yes_or_no_goes_to_the_owner` |
| 54 | A repeated event, or an old text under a new id | R / O | Nothing happens; or it asks what is meant | `test_a_repeated_event_is_not_a_new_statement`; `test_an_old_text_under_a_new_id_does_not_undo_a_correction` |
| 55 | A checkpoint from before the withdrawal | R | Nothing comes back | `test_an_old_checkpoint_does_not_bring_a_statement_back` |
| 56 | A withdrawal in words that no pattern knows | - | **Not noticed.** A proposal may go to the wrong person; a price or order still needs the owner | `test_a_withdrawal_in_unknown_words_is_noticed` (expected failure) |
| 57 | The Week 2 harness loses its answer, or is down | R | Looked up, and ordered once | `test_week2_harness.py` |
| 58 | The operator dies after the real harness took its order | R | Looked up after the restart: one order there | `tests/acceptance/test_week2_runtime.py` |
| 59 | Somebody accepts before we have recorded that the offer left | R, O | Read as an answer to that offer. If its delivery is not confirmed, the owner is told | `tests/integration/test_fast_replies.py` |
| 60 | A message of somebody we know cannot be read | O | On hold; earlier approvals end | `test_an_unreadable_message_of_somebody_we_know` |
| 61 | A message, and nobody can tell from whom | O | All automated mail and orders are paused, also after a restart or restore | `test_a_message_from_nobody_we_can_name_stops_all_mail`; `test_a_pause_outlives_an_older_database` |
| 62 | A used event id comes back with other content | O | Kept, and everybody in it is on hold | `test_other_content_under_a_used_id`; `test_a_used_id_with_other_content` |
| 63 | An old database beside the log of another one | O | Nothing is sent until the log is rebuilt | `test_the_log_of_another_database` |
| 64 | A model answer is cut off, also if it still parses | R | Refused. Again with twice the room, then the rules | `test_a_cut_off_answer_is_tried_again_with_more_room` |
| 65 | A model refuses, is filtered, or answers in the wrong form | R | Tried again and told what was wrong, then the rules | `test_a_model_that_never_finishes_leaves_the_work_to_the_rules`; `test_a_refused_answer_comes_back_with_what_was_wrong` |
| 66 | A late message asks something, and no reply is planned | O | The owner is told | `test_a_late_question_that_no_reply_takes_up_reaches_the_owner` |
| 67 | A message was read and led to nothing | R / O | The heartbeat has it read once more, then tells the owner | `test_a_message_that_led_to_nothing_is_read_again`; `test_a_message_that_leads_to_nothing_twice_goes_to_the_owner_once` |
| 68 | OpenRouter does not say why an answer ended | R | Treated as unfinished: tried again, then the rules | `test_any_other_end_is_never_accepted_and_the_person_gets_a_reply` |

Cases 26 to 45 are in `tests/recovery/`, `tests/security/test_approval_integrity.py`,
`tests/integration/test_flow.py`, `test_stop_boundaries.py` and `test_stop_invariant.py`; 46 to 48
and 56 in `test_model_readiness.py`; 49 to 55 in `test_stale_context.py`;
60 to 63 in `tests/integration/test_intake.py` and `tests/recovery/test_log_identity.py`;
64 to 68 in `test_unusable_answers.py`, `test_openrouter_answers.py` and `tests/unit/test_openrouter.py`. What is guaranteed and what is not:
[reliability.md](reliability.md).
"serve NN" is the test with that number in `tests/acceptance/test_serve.py`, and "FI-NN" is in
`tests/recovery/test_p2_failure_injection.py`.
