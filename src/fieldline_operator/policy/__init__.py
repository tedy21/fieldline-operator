"""Deterministic policy engine: decide(action) -> tier (act / notify / approve / never)
plus the rule ids that fired. Rules are data (registry/rules); this package holds one
check per rule *kind*, never per business rule.
"""
