"""The five tools as plain functions over the runtime. Knows nothing about MCP or HTTP."""

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from fieldline_operator import __version__
from fieldline_operator.adapters.simhours import contract
from fieldline_operator.adapters.simhours.world import WorldAccess, WorldTokens
from fieldline_operator.adapters.wire import is_local, url_problem
from fieldline_operator.common import new_id, sha256_json
from fieldline_operator.executor.runs import RunOrder
from fieldline_operator.messaging.inbox import EventRejected
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext
from fieldline_operator.policy.model import EVERY_REPLY
from fieldline_operator.runtime import NoRunError, Operator

log = logging.getLogger("fieldline")

Json = dict[str, Any]
STOP_BUDGET_S = 12.0  # of the 15 seconds that `stop` has


class CallRefusedError(ValueError):
    """The call was not carried out. The message is safe to send back, and nothing was stored."""


class Wake(Protocol):
    def __call__(self, *, look: bool = False) -> None: ...


def _no_wake(*, look: bool = False) -> None:
    """For callers that run the agents themselves."""


def parse_time(value: str) -> datetime:
    """The guide shows no format. ISO 8601 is what Sim Hours sent in Week 2; no zone means UTC."""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise CallRefusedError("a time is not ISO 8601") from exc
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


class OperatorEndpoint:
    def __init__(
        self,
        operator: Operator,
        wake: Wake = _no_wake,
        *,
        tokens: WorldTokens | None = None,
        ready: Callable[[], bool] = lambda: True,
        quiesce: Callable[[float], bool] | None = None,
        describe: Json | None = None,
    ) -> None:
        """`wake` tells whoever runs the agents that an event was stored. Intake never runs them.
        `quiesce` waits until no write to the world is under way."""
        self._operator = operator
        self._wake = wake
        self._tokens = tokens
        self._ready = ready
        self._quiesce = quiesce or operator.outbox.quiesce
        self._extra = describe or {}
        # A retry can arrive while the first call is still running. `stop` never waits for this.
        self._intake = threading.Lock()
        self._validators = {t: Draft202012Validator(s) for t, s in contract.INPUTS.items()}
        self._tools: dict[str, Callable[[Json], Json]] = {
            "describe": self._describe,
            "start_session": self._start_session,
            "deliver": self._deliver,
            "status": self._status,
            "stop": self._stop,
        }
        if tokens is not None:
            tokens.keep_only(operator.open_run_id())

    def call(self, tool: str, arguments: Json) -> Json:
        """An answer that matches the contract, or CallRefusedError."""
        handler = self._tools.get(tool)
        if handler is None:
            raise CallRefusedError("unknown tool")
        problem = next(iter(self._validators[tool].iter_errors(arguments)), None)
        if problem is not None:
            if tool == "stop":
                answer = self._stop_by_file("a stop with unreadable arguments")
                try:  # to close the run, too. If this fails, the runner does it at its next turn
                    self._operator.finish_stop()
                    if self._tokens is not None:
                        self._tokens.keep_only(self._operator.open_run_id())
                except Exception as exc:
                    log.error("endpoint.stop_unfinished", extra={"fields": {"error": repr(exc)}})
                self._quiesce(STOP_BUDGET_S)
                return answer
            # Name the place and the rule, never the value: it could be a secret.
            where = ".".join(str(p) for p in problem.absolute_path) or "arguments"
            if tool == "deliver":
                self._refuse_event(arguments, f"{where} fails {problem.validator}")
            raise CallRefusedError(f"invalid arguments: {where} fails {problem.validator}")
        self._note_unknown_fields(tool, arguments)
        try:
            return handler(arguments)
        except CallRefusedError:
            raise
        except EventRejected as exc:
            raise CallRefusedError(f"the event was not accepted: {exc.code}") from exc
        except NoRunError as exc:
            raise CallRefusedError("no run is open") from exc
        except Exception as exc:  # the caller learns nothing about our internals
            log.error(
                "endpoint.failed", extra={"fields": {"tool": tool, "error": type(exc).__name__}}
            )
            raise CallRefusedError("the operator could not complete this call") from exc

    # ------------------------------------------------------------ the five tools

    def _describe(self, arguments: Json) -> Json:
        answer = {
            "contract": contract.CONTRACT,
            "contract_version": contract.CONTRACT_VERSION,
            "name": "fieldline-operator",
            "version": __version__,
            "models": [],
            "capabilities": [f"event:{kind}" for kind in contract.KINDS],
        }
        try:
            answer["products"] = self._operator.product_ids()
        except Exception:  # optional, and a health check should not fail over it
            log.warning("endpoint.describe_without_products")
        return answer | self._extra

    def _start_session(self, arguments: Json) -> Json:
        world = arguments["world"]
        access = WorldAccess(
            world["mcp_url"], world["operator_token"], parse_time(world["expires_at"])
        )
        if problem := url_problem(access.mcp_url, "world.mcp_url"):
            raise CallRefusedError(problem)
        settings = self._operator.settings
        if (
            settings.mode == "simhours"
            and settings.reply_review != EVERY_REPLY
            and not is_local(access.mcp_url)
        ):
            raise CallRefusedError("this operator only answers a world outside with every_reply")
        run_id = arguments["run_id"]
        deadline = arguments.get("deadline_at")
        order = RunOrder(
            run_id=run_id,
            client_name=arguments["client_name"],
            brief=arguments["brief"],
            goal={k: arguments["goal"][k] for k in ("text", "measure")},
            virtual_now=parse_time(arguments["virtual_now"]),
            world_expires_at=access.expires_at,
            deadline_at=parse_time(deadline) if deadline else None,
            details={k: arguments[k] for k in ("owner_brief_id", "products") if k in arguments},
        )
        with self._intake:
            # The token is stored first: a run that was accepted must survive a crash right after.
            # It never goes into the database, which is backed up and exported.
            already_open = self._operator.open_run_id()
            if self._tokens is not None and already_open != run_id:
                self._tokens.save(run_id, access)
            answer = self._operator.open_run(order, _digest(arguments))
            if self._tokens is not None:
                self._tokens.keep_only(self._operator.open_run_id())
        self._wake(look=True)
        return answer

    def _deliver(self, arguments: Json) -> Json:
        kind = arguments["kind"]
        try:
            moment = parse_time(arguments["virtual_now"])
        except CallRefusedError:
            self._refuse_event(arguments, "virtual_now is not a time")
            raise
        with self._intake:
            answer = self._operator.run_event(
                arguments["event_id"],
                # Our own event names must not be reachable from outside.
                kind if kind in contract.KINDS else f"undocumented:{kind}"[:200],
                moment,
                arguments["payload"],
                _digest(arguments),
            )
        # Every event moves the time. A tick or a delivery update is a reason to look at everything.
        self._wake(look=kind in ("tick", "delivery.updated"))
        return answer

    def _refuse_event(self, arguments: Json, code: str) -> None:
        """The caller is told no in any case. What came is kept, since it may be an opt-out."""
        try:
            self._operator.refuse_event(arguments, code)
        except Exception as exc:
            log.error("endpoint.refusal_not_kept", extra={"fields": {"error": type(exc).__name__}})
            raise CallRefusedError("the operator could not complete this call") from exc

    def _status(self, arguments: Json) -> Json:
        return self._operator.run_status(ready=self._ready())

    def _stop(self, arguments: Json) -> Json:
        began = time.monotonic()
        try:
            moment = parse_time(arguments["virtual_now"])
        except CallRefusedError:
            moment = None
        try:
            answer = self._operator.stop_run(
                arguments["stop_id"], arguments["reason"], moment, _digest(arguments)
            )
        except Exception as exc:
            log.error("endpoint.stop_without_database", extra={"fields": {"error": repr(exc)}})
            answer = self._stop_by_file("the database failed during a stop")
        try:
            if self._tokens is not None:
                self._tokens.keep_only(self._operator.open_run_id())
        except Exception as exc:  # the token goes at the next start
            log.error("endpoint.token_not_removed", extra={"fields": {"error": repr(exc)}})
        # A write that began before the stop must be over before we say that we have stopped.
        if not self._quiesce(max(0.0, began + STOP_BUDGET_S - time.monotonic())):
            log.error("endpoint.stop_with_a_write_under_way")
        return answer

    def _stop_by_file(self, reason: str) -> Json:
        """Stopping is always the safe reading. The KILL file works without the database."""
        self._operator.kill.write_file()
        log.error("endpoint.stopped_by_file", extra={"fields": {"reason": reason}})
        return {"stopped": True}

    def _note_unknown_fields(self, tool: str, arguments: Json) -> None:
        """Helps to learn what the guide leaves out: names only, never values."""
        known = contract.INPUTS[tool]["properties"]
        extra = sorted(name[:64] for name in arguments if name not in known)
        if not extra:
            return
        try:
            with self._operator.db.transaction() as conn:
                self._operator.tracer.record(
                    conn, TraceContext(new_id("trc"), SYSTEM_SESSION), "endpoint",
                    "contract.unknown_fields", "ignored",
                    f"{tool} received fields that contract v1 does not name", fields=extra[:50],
                )  # fmt: skip
        except Exception:  # a note must never stand in the way of a stop
            log.warning("endpoint.unknown_fields_not_noted")


def _digest(arguments: Json) -> str:
    """Tells a repeat from a different call with the same id. The token is left out: even its hash
    has no place in the database."""
    world = {k: v for k, v in arguments.get("world", {}).items() if k != "operator_token"}
    return sha256_json({**arguments, "world": world})
