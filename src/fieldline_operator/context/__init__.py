"""What an agent may see. `retrieval` is the only reader; `assembler` is the only builder.

The orchestrator calls the assembler before every agent attempt, and stores a record of what
was supplied in the same transaction.
"""
