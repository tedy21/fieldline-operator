"""The five tools as plain functions over the runtime. Knows nothing about MCP transport."""

import logging
from collections.abc import Callable
from typing import Any

from jsonschema import Draft202012Validator

from fieldline_operator import __version__
from fieldline_operator.adapters.simhours import contract
from fieldline_operator.common import new_id
from fieldline_operator.messaging.handlers import CONTACT_OPT_OUT, MESSAGE_RECEIVED
from fieldline_operator.messaging.inbox import EventRejected, IncomingEvent
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext
from fieldline_operator.runtime import Operator

log = logging.getLogger("fieldline")

Json = dict[str, Any]


def _error(code: str, message: str) -> Json:
    return {"ok": False, "error": {"code": code, "message": message}}


class OperatorEndpoint:
    def __init__(self, operator: Operator) -> None:
        self._operator = operator
        self._validators = {t: Draft202012Validator(s) for t, s in contract.INPUTS.items()}
        self._tools: dict[str, Callable[[Json], Json]] = {
            "describe": self._describe,
            "start_session": self._start_session,
            "deliver": self._deliver,
            "status": self._status,
            "stop": self._stop,
        }

    def call(self, tool: str, arguments: Json) -> Json:
        """Always answers with an object that matches the tool's output schema."""
        handler = self._tools.get(tool)
        if handler is None:
            return _error("unknown_tool", "this operator has no such tool")
        problem = next(iter(self._validators[tool].iter_errors(arguments)), None)
        if problem is not None:
            # Name the place and the rule, never the value: it could be a secret.
            where = ".".join(str(p) for p in problem.absolute_path) or "arguments"
            return _error("invalid_arguments", f"{where}: fails {problem.validator}")
        try:
            return handler(arguments)
        except EventRejected as exc:
            return _error(exc.code, "the event was not accepted")
        except Exception as exc:  # the caller learns nothing about our internals
            log.error("endpoint.failed", extra={"fields": {"tool": tool, "error": repr(exc)}})
            return _error("internal", "the operator could not complete this call")

    def _describe(self, arguments: Json) -> Json:
        return {
            "ok": True,
            "name": "fieldline-operator",
            "version": __version__,
            "contract_status": contract.CONTRACT_STATUS,
            "tools": list(contract.TOOLS),
            "event_types": [MESSAGE_RECEIVED, CONTACT_OPT_OUT],
        }

    def _start_session(self, arguments: Json) -> Json:
        run_id = arguments["run_id"]
        self._note_unknown_fields("start_session", arguments)
        if self._operator.status()["state"] == "stopped":
            return {"ok": True, "accepted": False, "session_id": run_id, "duplicate": False}
        brief: dict[str, str] = {
            name: arguments[name] for name in ("brief", "goal") if name in arguments
        }
        is_new = self._operator.start_session(run_id, brief)
        return {"ok": True, "accepted": True, "session_id": run_id, "duplicate": not is_new}

    def _deliver(self, arguments: Json) -> Json:
        event = arguments["event"]
        self._note_unknown_fields("deliver", arguments)
        receipt = self._operator.deliver(
            IncomingEvent(
                session_id=arguments["session_id"],
                event_id=event["event_id"],
                type=event["type"],
                payload=event["payload"],
                occurred_at=event.get("occurred_at"),
            )
        )
        return {
            "ok": True,
            "event_id": receipt.event_id,
            "status": receipt.status,
            "duplicate": receipt.duplicate,
            "trace_id": receipt.trace_id,
        }

    def _status(self, arguments: Json) -> Json:
        return {"ok": True, **self._operator.status()}

    def _stop(self, arguments: Json) -> Json:
        self._operator.stop(by="endpoint", reason="stop tool called")
        return {"ok": True, "state": "stopped"}

    def _note_unknown_fields(self, tool: str, arguments: Json) -> None:
        """Helps to learn the real contract: names only, never values."""
        known = contract.INPUTS[tool]["properties"]
        extra = sorted(name[:64] for name in arguments if name not in known)
        if extra:
            with self._operator.db.transaction() as conn:
                self._operator.tracer.record(
                    conn,
                    TraceContext(new_id("trc"), SYSTEM_SESSION),
                    "endpoint",
                    "contract.unknown_fields",
                    "dropped",
                    f"{tool} received fields the provisional contract does not know",
                    fields=extra[:50],
                )
