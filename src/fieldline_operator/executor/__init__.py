"""The single loop that runs every agent step:
load record -> assemble context -> call model gateway -> validate output ->
policy decision -> act through the outbox -> write trace. Nothing else runs agents.
"""
