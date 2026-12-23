# Integration: Sim Hours

> **Not connected and not verified.** The tool names and direction are documented by Sim Hours.
> Most fields are not, so the contract in this repository is provisional.

- **Direction:** Sim Hours calls `describe`, `start_session`, `deliver`, `status` and `stop`.
- **Contract:** `adapters/simhours/contract.py` is the only place with schemas. Each field is
  marked `documented` or `TBD`. Still unknown: most field names, event types and payloads, answers,
  deadlines, the scope of `stop`, and the mail and calendar tool names.
- **Built:** the tools (`endpoint.py`) and local stdio transport (`mcp_server.py`).
- **Not built:** the network transport, request signatures, the relay, and any registration.
- **World token:** `start_session` drops it. P3 must decide how it survives a restart.
- **One home per run:** opt-outs, contacts and the budget are global to `FIELDLINE_HOME`. Use a
  fresh one for each graded or practice run, or an opt-out in one will carry into the next.
- **Code:** `fieldline_operator.adapters.simhours` implements the same ports as the sandbox
  adapters (mail, pipeline, calendar, approvals, delivery), so the agents do not change between
  the local simulation and market week.
- **World configuration is data, not code.** Exported world and scenario definitions go in
  `market/world/`. The application never imports them as Python modules.
- **Mode guard:** only `FIELDLINE_MODE=sim` is accepted; any other value refuses to start.
