"""How messaging tells the workflow what happened, without knowing the workflow.

Every call runs inside the transaction of the event itself: either the event and the work it
causes are both stored, or neither is.
"""

import sqlite3
from typing import Protocol

from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence.records import Contact


class WorkflowListener(Protocol):
    def prospect_arrived(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        contact: Contact,
        profile: dict[str, str],
        *,
        wrote: bool,
    ) -> None: ...

    def message_received(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None: ...

    def contact_held(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None: ...

    def contact_cleared(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None:
        """The owner allowed contact again. `ctx` names the message that had caused the hold."""
        ...

    def contact_opted_out(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None: ...
