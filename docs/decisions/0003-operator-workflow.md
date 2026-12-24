# 0003: Operator workflow

- Status: accepted
- Date: 2026-12-24

## Context

P2 adds agents to P1. They may be wrong, slow, manipulated, or cut off by a crash.

## Decision

1. **Four roles, one loop.** The orchestrator is code, not a model. Agents never talk directly.
2. **An answer is a proposal.** It is checked against its sources and the registry, stored, and only
   then applied.
3. **Messages are made of registered parts.** Agents choose parts; they do not write free text.
4. **Rules stand in for a model.** They run when the gateway is off, out of budget or failing.
5. **Prospect memory follows the person** across sessions, until a deletion request.
6. **Call requests go to the owner.** Nothing is booked.

## Consequences

Messages are safe but stiff. A model can later improve reading and choosing without gaining any
power to send. P1's rules for opt-outs, holds and approvals are unchanged.
