<!-- GENERATED from registry/ by `uv run fieldline render-docs`. Do not edit by hand. -->

# Offer

Evidence levels: **L0** unit test, **L1** test against our own mocks, **L4** scored Sim Hours simulation. No result here comes from a real customer.

## Copperline Router setup (`copperline-router-setup`)

> **Draft: the owner has not approved this description yet.**

Setup and review of policy-based model routing for a team that uses the Pi coding agent, with a written routing policy and a receipt for routing decisions.

**For:** Teams that already use the Pi coding agent and want to see and control which model each call uses.

### Deliverables

- A working router setup in the team's Pi installation
- A written routing policy
- A review session with the owner

### Verified capabilities

- Explains routing decisions with a receipt (`cr-c1`)
- Keeps a policy floor for sensitive paths (`cr-c2`)

### Approved claims

- None yet. Nothing may be claimed to a prospect until the owner approves its wording.

### Proven, waiting for the owner to approve the wording (not usable)

- **cr-c1**: “The router gives the engineer a receipt that explains its routing decision.”
  - Limit: Tried in a container and in our own runs, not at a customer.
  - Evidence (L1): `week1-copperline/docs/experiments/2026-12-11-t21-route-command.md` (sha256 `9b265c7b3f19`)
- **cr-c2**: “Text in a task cannot lower the routing policy's floor for sensitive paths.”
  - Limit: Shown in tests. No floor fired in a held-out run.
  - Evidence (L0): `week1-copperline/src/policy/decide.ts` (sha256 `95c700bc3a04`)
  - Evidence (L0): `week1-copperline/test/rules-engine.test.ts` (sha256 `a75499ab8614`)

### Price

- `cr-setup` (per setup): **not set by the owner**. It cannot be quoted.

### What it does not do

- Not shown to save money.
- Not shown to keep or improve task success: it passed 1 of 5 held-out tasks.
- Only used with the Pi coding agent.

### Needs owner approval

- Any price quote
- Any discount
- Any pilot order, or a change to one
- Any change to this entry or its prices

## Verified Delivery Harness pilot (`delivery-harness`)

> **Draft: the owner has not approved this description yet.**

A pilot in which well-specified changes to a small service are delivered through a harness that checks each change before release and records which version served each request. The developer operates the harness.

**For:** Small teams with a backlog of well-specified changes to a small backend service, such as request, approval or payment handling.

### Deliverables

- The agreed changes to one small service, each released only after its checks pass
- A record that links each release to its order, commit and checks

### Verified capabilities

- Blocks a release when its checks refuse it (`dh-c4`)
- Records the version and commit behind each answered delivery (`dh-c3`)
- Handles repeated events and approvals once (`dh-c1`, `dh-c6`)

### Approved claims

- None yet. Nothing may be claimed to a prospect until the owner approves its wording.

### Proven, waiting for the owner to approve the wording (not usable)

- **dh-c1**: “In a scored simulation, 312 of 312 cases were handled exactly once.”
  - Limit: Simulated run, not a real customer.
  - Limit: In the same run 298 of 312 deliveries were answered in time and 38 of 42 graded cases were correct.
  - Limit: The app was written by the developer with an AI coding assistant.
  - Evidence (L4): `week2-vdh/evidence/larkspur-attempt6-grade.json` (sha256 `910eb5d1a0cf`)
- **dh-c2**: “A reference run scored 98 out of 100 in a scored simulation of a returns desk.”
  - Limit: Simulated run, not a real customer.
  - Limit: That app was hand-written, and no release gate ran for it.
  - Limit: Other scored runs, on another simulated client, got 61 to 96.
  - Evidence (L4): `week2-vdh/evidence/halden-run5-grade.json` (sha256 `02b3e80b9475`)
  - Evidence (L4): `week2-vdh/CLAIMS.md` (sha256 `2d3575a6d3a5`)
- **dh-c3**: “Every answered delivery in our scored simulations names the version and commit that served it.”
  - Limit: Shown on two simulated clients only.
  - Evidence (L4): `week2-vdh/CLAIMS.md` (sha256 `2d3575a6d3a5`)
  - Evidence (L4): `week2-vdh/tests/unit/test_trace_real_build.py` (sha256 `95ab67d802ae`)
- **dh-c4**: “When the release gate refuses a change, nothing is released.”
  - Limit: Shown in tests against our own mocks.
  - Limit: Six of the ten Larkspur releases ran before the full gate existed.
  - Evidence (L1): `week2-vdh/src/vdh/release/gate.py` (sha256 `fae872f96718`)
  - Evidence (L1): `week2-vdh/tests/integration/test_generic_unknown_client.py` (sha256 `7fbef5c8e36a`)
- **dh-c6**: “In our tests, an approval that arrives twice leads to one payment.”
  - Limit: Shown in tests against our own mocks.
  - Evidence (L1): `week2-vdh/tests/integration/test_300_euro_rule.py` (sha256 `2d14492d1dde`)

### Not usable (evidence incomplete or usage not permitted)

- **dh-c5**: “A change order went from order to release in under 3 minutes in scored simulations.”
  - Limit: Misleading alone: in two of the three runs the app was prepared before the order arrived, and writing it is not in the time.
  - Limit: Not permitted for any use until it can be stated fairly.
  - Evidence (L4): `week2-vdh/RESULTS.md` (sha256 `eeaa173c620a`)

### Price

- `dh-per-change` (per accepted change): **not set by the owner**. It cannot be quoted.
- `dh-pilot` (per pilot): **not set by the owner**. It cannot be quoted.

### What it does not do

- The apps in scored runs were written by the developer with an AI coding assistant, not autonomously by the harness.
- Building for an unfamiliar client with a real model is not shown.
- Shown only on simulated clients: a returns desk and a meal-kit helpdesk. Not shown on a real customer codebase.
- Other languages, stacks, user interfaces and frontend work are not shown.
- Scores on one simulated client ranged from 61 to 96, and were lower when outside services were slow.

### Needs owner approval

- Any price quote
- Any discount
- Any pilot order, or a change to one
- Any change to this entry or its prices
