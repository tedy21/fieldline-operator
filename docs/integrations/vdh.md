# Integration: Week 2 Verified Delivery Harness (VDH)

> **Not implemented.** This page records the boundary in advance.

- **Interface:** a `Delivery` port in `fieldline_operator.ports`. The `delivery` domain package
  depends only on this port.
- **Implementation:** `fieldline_operator.adapters.vdh_factory_v1`, a client for VDH's Factory
  contract v1 (`describe`, `submit_order`, `order_status`, `deliver`) over MCP Streamable HTTP,
  signing each request with Standard Webhooks.
- **Isolation:** the Week 2 repository is *run* as a separate process (`vdh serve`) and called
  over the network. It is never imported, vendored or modified. Configuration is
  `VDH_FRONTDOOR_URL` and `VDH_WEBHOOK_SECRET` (see `.env.example`).
- **Idempotency:** two guards. VDH's own `order_id` idempotency, plus our outbox key derived
  from the order intent.
- **Planned tests:** IT-VDH-1 to IT-VDH-5 under `tests/integration/`, marked `integration`.
