"""Agent definitions are registry records (registry/agents/*.yaml), not classes.
This package will hold only the thin glue that maps a registry record to what the
executor needs. Agents produce structured proposals; they never perform side effects.
"""
