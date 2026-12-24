# Proposal: let specialists of different prospects work at the same time

**Status:** proposed, not built. **Date:** 24 Dec 2026.

## Is it needed?

Not with rules: 100 prospects with two messages each take 60 seconds, and storing an event never took longer
than 0.12 seconds ([measurements](../reliability.md#throughput)).

Probably with a model. When each specialist answered 0.5 seconds later, one prospect took 4.7 seconds and 86%
of the time was waiting. At that rate 100 prospects need about 8 minutes, and with 3 seconds per answer about
40. **Build this only when a real model is connected and its times are measured.**

## Design

Only the call to the specialist runs in parallel. It is the slow part, and it changes nothing: its answer is
stored, not carried out. Everything else stays on the one worker thread.

```text
worker thread:  lead -> claim task, build context -> hand the job to a pool -> next prospect
pool (4 to 8):                                       specialist answers
worker thread:  <- answer -> check, store -> lead -> policy -> outbox ...
```

In LangGraph, the specialist node would `interrupt` with "waiting for an answer", and the worker would resume
the thread when the answer is there. That is the mechanism that already waits for the owner.

| Must stay true | How |
|---|---|
| Order per prospect | At most one job per prospect in the pool. `next_case` skips prospects with a running task |
| Events count once | Unchanged: the inbox works before any graph does |
| Approvals stay apart | Unchanged: they are bound to one action, and only the worker thread reads them |
| One outbox | Unchanged: the worker thread is the only sender |
| Database consistency | The pool never writes. It gets a finished context and returns an answer |
| Stop | Nothing is sent while stopped. A late answer is stored only if its task is still `running` |
| Crash | A claimed task without an answer runs again, as today |

## New risks

- The heartbeat treats a `running` task as abandoned, because only one thread works. It would need a list of
  the jobs in the pool.
- A model budget has to be reserved before each call. The gateway already does this, but parallel calls need
  their own tests.
- Forecasts depend on the order in which prospects finish, so evaluations would no longer repeat exactly.

## Rejected

- **Several worker threads or processes:** two senders, and every guarantee above has to be proven again.
- **Parallel specialists for one prospect:** they need each other's answers.
