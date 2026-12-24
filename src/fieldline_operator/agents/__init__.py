"""The specialist agents: what each may be asked, what it must answer, and who answers.

An agent is a registry record (registry/agents/*.yaml) plus a brain: a model behind the gateway,
or deterministic rules. Agents return proposals as data. They never write to the database,
send anything, or talk to each other: the orchestrator in executor/ does all of that.
"""
