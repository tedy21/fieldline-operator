# Reliability

What the operator guarantees when something fails, how that was tested, and what it does not guarantee.
Everything ran on one machine, with local files or a mock world.

## Audit of 24 December 2026

Unless "found by" says otherwise, a failing test on the code as it was showed the weakness first.

| Area | Implementation then | Found by | Weakness | Action |
|---|---|---|---|---|
| Order approval | Bound to price and recipient | Changing the product after the approval | The order went out with other deliverables, or to another channel | The whole product entry is bound |
| Rules | Policy checked again at sending | Changing a rule after the approval | The old approval still counted | Bound to the rules at the decision |
| Recipient | Hash of the address | Changing the stored address | The message went to the new address | The address itself is bound |
| Decisions | Only the code kept them | SQL update | `denied` could become `granted`, `sent` could become `approved` | Six database triggers |
| Resume value | Ignored by the node | Removing that check: no test failed | Untested | 15 tests |
| Node checks | Three nodes relied on the code behind them | Reading | Untested, or missing in the node | Every node looks first; tested alone |
| Other thread's action | A node used any id in its state | Reading | Forged state could reach another prospect's approved action | Nodes accept only their own thread's rows |
| Stop | Checked before the claim | A stop between claim and request | The message still left (sandbox and order channels) | Checked again under a lock |
| Second acceptance | Returned the withdrawn order | Accept, decline, accept | Nobody was told | The owner is told |
| `graph.db` damaged | Error in every round | Garbage in the file | The operator did nothing any more | Put aside, new file |
| One bad checkpoint | Error in every round | An unreadable value | One thread could stop all prospects | That thread starts again |
| One failing prospect | Ended the round | Reading | Could hold up all others | The others go on |
| Growth | Never cleaned | Measuring | 106 KB per thread, without end | `fieldline prune-graph` |

A second review the same day looked at stops, and found F-20 to F-23 in [FAILURES.md](../FAILURES.md). They are
fixed; what holds now is under [Stop](#stop).

## How repeats are made harmless

| Operation | Protection |
|---|---|
| Lead, context, `status` | Naturally repeatable: they only read, or only add a record |
| Event, task, follow-up, approval request | A unique key in the database |
| Applying an answer, settling an action, firing a follow-up | A mark in the same transaction as the effect, and a check in the graph node |
| Message, order | A unique key for the intent, one claim, and a lookup at the service before any retry |
| Owner's decision | Can be written once, and only while it is open |

**This is not exactly-once delivery.** It depends on a service that can find a message or order by our key:

- **The service answers wrongly.** If it accepted a message and the lookup says "not there", for example
  because its index is late, the message is sent again. Only a service that refuses a known key prevents this.
- **The service cannot tell.** The action stays `uncertain` until it can, or until the owner decides with
  `fieldline resolve`. Nothing is sent on a guess, so a message may be missing.

## Killed at any point

`tests/recovery/test_flow_kill.py` ends a real process with SIGKILL, starts it again, and compares its
business records with those of an undisturbed sale.

| Killed | Then |
|---|---|
| Before a specialist, or before its answer is stored | The specialist runs again |
| After a checkpoint (4 places) | The next node runs |
| While an approval waits | It still waits, with one request |
| Right after the approval | The action leaves once |
| Before the outbox | The action leaves once |
| After the service took a message or an order | Found at the service, not sent again |
| After the delivery was recorded | The sale moves on |
| During a stop, by any way and at any point | Still stopped. The next look at it closes the run, also if nobody repeats the call |
| During a resume | Stopped, or running without the old run |
| During a restore | The next start is stopped |

The last three are in `tests/recovery/test_stop_kill.py`.

## Stop

The contract's `stop`, `fieldline stop` and the `KILL` file follow one rule: **the open run is closed for good.**
`resume` allows new work, and only a new `start_session` opens a run. Why: [decision
0008](decisions/0008-one-stop.md).

| The action | After any stop |
|---|---|
| Not started | Cancelled for good |
| In progress | The stop waits up to 12 seconds, also for another process. The result is recorded: sent, failed or uncertain |
| Uncertain | Counted in every later stop. Never repeated. A restart looks it up; the owner can settle it with `resolve` |
| Finished | Unchanged |

| Way to stop | Closes the run | Waits for a request under way | Says what is open |
|---|---|---|---|
| Contract's `stop` | At once | Yes | `open_actions` |
| Contract's `stop`, unreadable or without a database | At once, or at the runner's next tick (1 s) | Yes | No |
| `fieldline stop` | At once | Yes | Prints it; exit code 1 if a request is still out |
| `KILL` file made by hand | At the runner's next tick, the next command or start | No | No |
| Ending the process (Ctrl-C, SIGTERM, a crash) | **No, this is not a stop.** The run goes on at the next start | Up to 10 s | No |

What a stop cannot do:

- **Call a request back.** After the service has it, it may take effect.
- **Outlast 12 seconds.** Then it answers although one request is out. That request is counted as open.
- **Learn an outcome in the world after a stop.** The token is gone, so the action stays uncertain until the owner
  settles it.
- **Survive its own removal.** A `KILL` file that is made and deleted by hand while no operator process runs leaves
  no trace.

## Two databases

`operator.db` holds every fact, `graph.db` only the place of each thread. If they disagree, `operator.db` wins.

| Problem | What to do |
|---|---|
| `graph.db` missing, old or damaged | Nothing. A damaged file is kept as `graph.db.damaged`, and the owner gets a note |
| `graph.db` ahead of a restored `operator.db` | Nothing. Use `fieldline restore`, which starts stopped |
| `operator.db` damaged | The operator refuses to start and does not touch the file. Move it away, run `fieldline restore <backup>`, check recent opt-outs and mail, then `fieldline resume` |
| The disk is full, or a file is locked | The runner tries again, and waits longer each time (not tested with a full disk) |

Back up `operator.db` with `fieldline backup`. `graph.db` needs no backup.

## The restriction log

`restrictions.db` remembers opt-outs, holds and messages that a restored `operator.db` has forgotten. See
[decision 0014](decisions/0014-the-owner-clears-every-reply.md) and `tests/recovery/test_restriction_log.py`.

| Problem | What happens |
|---|---|
| An older `operator.db` is restored, or copied by hand | What it forgot is added from the log |
| `operator.db` is copied without the log | Nothing is sent until `fieldline rebuild-restrictions`, then everybody is on hold |
| The log is missing, damaged, edited, older or of another database | The same. With a good copy, nothing is lost |
| `operator.db` from before version 11, with a log that does not name all its contacts, opt-outs and holds | Nothing is sent until `fieldline rebuild-restrictions` |
| All mail was paused, and an older `operator.db` is restored | Still paused. The pause is in the log |
| The log cannot be written | The opt-out is in `operator.db`, and nothing is sent |
| Crash at any write of an opt-out or a send | No opt-out lost, no mail twice (process killed in simulation, not power loss) |

**Do not restore an old `restrictions.db`.** Together with an old `operator.db`, only the copy elsewhere shows it.

## Throughput

`uv run python evals/bench_flow.py 10 50 100`. Two messages per prospect: the first needs all three
specialists, the second ends in a pause for the owner. One run each, on one machine.

| | 10 prospects | 50 | 100 | 10, each answer 0.5 s later |
|---|---:|---:|---:|---:|
| Total | 5.4 s | 28.0 s | 60.5 s | 46.6 s |
| Per prospect | 0.54 s | 0.56 s | 0.60 s | 4.66 s |
| Wait in the queue, median | 0.9 s | 4.8 s | 9.8 s | 8.1 s |
| Wait in the queue, longest | 3.3 s | 18.7 s | 40.7 s | 31.0 s |
| In the graph, per event | 0.27 s | 0.27 s | 0.30 s | 2.32 s |
| Share spent on checkpoints | 20% | 18% | 18% | 3% |
| Longest wait for the database lock | 54 ms | 79 ms | 179 ms | 4 ms |
| Storing an event, longest | 77 ms | 78 ms | 116 ms | 43 ms |
| Peak memory | 86 MB | 88 MB | 89 MB | 86 MB |
| `graph.db` | 2.2 MB | 10.9 MB | 21.7 MB | 2.2 MB |
| `operator.db` | 1.1 MB | 4.4 MB | 8.5 MB | 1.1 MB |

Time grows in line with the number of prospects, and storing events does not suffer. One thread is enough while
rules decide. With a slow model it would not be: see
[the proposal](proposals/parallel-specialists.md).

## Checkpoints

A thread takes about 106 KB, two and a half times what `operator.db` needs for the same event. To clean up,
stop the process, then:

```bash
uv run fieldline prune-graph --dry-run        # finished threads that have not moved for 7 days
uv run fieldline prune-graph --keep-days 30   # delete those older than 30 days
```

A thread stays while `operator.db` has anything open for it: a task, an approval, an action that is waiting,
uncertain or not settled, or an unprocessed event. No row of `operator.db` is deleted. What is lost is the path
that `fieldline graph <trace id>` shows; the full trace stays in `operator.db`.

## Not tested

Power loss, a full disk, several machines, clocks that jump, and a real mail or order service. The runs in Sim Hours used the market
desk and not the graph, and no crash happened in them ([what was seen](integrations/simhours.md)).
