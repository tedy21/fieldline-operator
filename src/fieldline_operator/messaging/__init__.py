"""Durable message flow: inbox (dedup by event id), outbox (intent -> approved ->
sending -> sent, with idempotency keys and reconciliation), virtual clock, scheduler
and heartbeat.
"""
