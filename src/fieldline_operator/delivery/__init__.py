"""Pilot delivery domain: building pilot orders from confirmed needs and tracking
their status. Talks to delivery providers only through ports.DeliveryChannel; it must
never import an adapter (for example adapters.vdh_factory_v1) directly.
"""
