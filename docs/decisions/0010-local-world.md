# 0010: A local, synthetic world around the unchanged operator

**Status:** accepted. **Date:** 24 Dec 2026.

## Context

The Sim Hours reference server cannot be reached and contract v1 names no world tools. We still want to
rehearse whole sales runs: with time that passes, prospects who answer, an owner, a factory and trouble.

Most parts existed. `evals/fieldline_evals/market.py` has prospects that read their mail, a virtual clock, a
mocked model and fictional approvals, but it calls the operator directly, runs only from start to end, and is
frozen. `adapters/sandbox/` has a mailbox and a factory in local files. `OperatorEndpoint` answers the five
contract tools without a transport.

## Decision

A separate package, `evals/fieldline_world/`, plays the **caller's** side.

```
 you: browser (127.0.0.1) or `fieldline world ...`
        |
 +------v------------------ fieldline_world (SYNTHETIC) -----------------------+
 | LocalWorld: virtual clock, queue of events, simulated owner, journal        |
 |   people.py   prospects and seeded populations                              |
 |   desks.py    mailbox and factory with planned faults (local files)         |
 |   state.py    world.json, written atomically; separate from operator.db     |
 +------+--------------------------------------------------------^-------------+
        | describe, start_session, deliver, status, stop          | mail, orders
 +------v--------------------------------------------------------+-------------+
 | fieldline_operator, unchanged: endpoint > inbox > LangGraph > policy >      |
 | approvals > outbox > the ports MailTransport and OrderChannel               |
 +-----------------------------------------------------------------------------+
```

- **The operator does not know where it runs.** The world uses the contract tools and the two ports that the
  real adapters use. It decides nothing about a sale: no simulator code qualifies, writes, prices or orders.
- **An owner's approval goes in as an `approval.decided` event**, so policy checks it like any other. Holds and
  registry changes use the owner's own commands, because the contract has no call for them.
- **Every payload carries `synthetic: true`.** Contract v1 fixes the event kinds, not the payloads. Our names
  for the fields are not evidence of the real ones.
- **State is written before an event is delivered**, and event ids are derived, not random. A world that dies
  delivers the same event again, which the contract allows, and the operator returns its first answer.
- **Two factories.** The simulated one is the default. The real Week 2 front door uses the existing client, only
  with `--factory vdh`, only on this machine, and only when its settings are present.
- **It cannot reach Sim Hours.** It builds its own settings, reads no Sim Hours variable, refuses to start with
  `FIELDLINE_MODE=simhours` or with models enabled, and has no client for any world.
- **It is not in the installed wheel.** `fieldline world` works from a checkout only.
- **Its own folder**, `var/local-world`, with a marker file. Reset deletes only a folder with that marker.
- **New data, three uses, kept apart:** scenarios with a fixed expectation (reliability), development
  populations (seeds below 1000), and an evaluation population (its own seed and its own wording).

## Consequences

- A good result here says that the operator behaves as we specified, in a world that we wrote. It says nothing
  about Sim Hours. Every report says so at the top.
- The same person wrote the rules and both wordings, so the evaluation population is separate, not independent.
- When real documentation arrives, the work is in `adapters/simhours/` and its map file. Nothing here changes.
