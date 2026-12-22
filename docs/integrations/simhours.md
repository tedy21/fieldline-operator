# Integration: Sim Hours

> **Not connected.** The operator contract has not been confirmed yet.

- **Code:** `fieldline_operator.adapters.simhours` implements the same ports as the sandbox
  adapters (mail, pipeline, calendar, approvals, delivery), so the agents do not change between
  the local simulation and market week.
- **World configuration is data, not code.** Exported world and scenario definitions go in
  `market/world/`. The application never imports them as Python modules.
- **Mode guard (planned):** `FIELDLINE_MODE=sim` refuses to start if a non-sandbox adapter is
  configured.
