"""The only path to a model. Off by default, capped by one total budget, stopped by the
kill switch. The reserve-before-call design follows the Week 2 VDH gateway (credited)."""

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal

from fieldline_operator.common import Clock, iso, new_id
from fieldline_operator.context.tokens import ModelLimits
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.model import ActionKind
from fieldline_operator.ports.model import (
    CUT_OFF_FINISH,
    NORMAL_FINISH,
    NOT_REPORTED,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderRejectedError,
)

MICRO = Decimal(1_000_000)
DEFAULT_BUDGET_USD = Decimal(15)


class GatewayError(Exception):
    """No answer from a model. The caller must carry on without one."""


class GatewayDisabledError(GatewayError):
    pass


class GatewayStoppedError(GatewayError):
    pass


class BudgetExceededError(GatewayError):
    pass


class ContextTooLargeError(GatewayError):
    """This request would not fit. Nothing was sent, and nothing was reserved."""


class ProviderFailedError(GatewayError):
    pass


class UnfinishedAnswerError(GatewayError):
    """The call succeeded and was charged, but the provider did not finish the answer."""


class AnswerCutOffError(UnfinishedAnswerError):
    """It reached the output limit. A higher limit can help."""


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens."""

    input_usd: Decimal
    output_usd: Decimal

    def __post_init__(self) -> None:
        if min(self.input_usd, self.output_usd) < 0:
            raise ValueError("a model price cannot be negative")

    def cost(self, input_tokens: int, output_tokens: int) -> int:
        """Whole micro-dollars, rounded up."""
        total = self.input_usd * input_tokens + self.output_usd * output_tokens
        return int(total.to_integral_value(ROUND_CEILING))


@dataclass(frozen=True)
class GatewayConfig:
    enabled: bool = False
    budget_usd: Decimal = DEFAULT_BUDGET_USD
    timeout_s: float = 60.0
    # Agent role -> model id. There is no default model.
    models: Mapping[str, str] = field(default_factory=dict)
    prices: Mapping[str, ModelPrice] = field(default_factory=dict)
    # Model id -> its window and tokenizer. Without an entry, a small window and an estimate count.
    limits: Mapping[str, ModelLimits] = field(default_factory=dict)
    # Settings from the environment always demand it. Only the scripted models of tests and evals
    # may leave it out.
    finish_reason_required: bool = False

    @property
    def budget_microusd(self) -> int:
        return int(self.budget_usd * MICRO)


class ModelGateway:
    def __init__(
        self,
        db: Database,
        policy: PolicyEngine,
        config: GatewayConfig,
        provider: ModelProvider | None,
        tracer: Tracer,
        clock: Clock,
    ) -> None:
        self._db = db
        self._policy = policy
        self._config = config
        self._provider = provider
        self._tracer = tracer
        self._clock = clock

    @property
    def enabled(self) -> bool:
        return self._config.enabled and self._provider is not None

    def model_for(self, agent: str) -> str | None:
        return self._config.models.get(agent)

    def limits_for(self, agent: str) -> tuple[str | None, ModelLimits]:
        model = self.model_for(agent)
        return model, self._config.limits.get(model or "", ModelLimits())

    def complete(
        self,
        agent: str,
        system: str,
        prompt: str,
        *,
        max_output_tokens: int,
        ctx: TraceContext | None = None,
        task_id: str | None = None,
        context_id: str | None = None,
        max_input_tokens: int | None = None,
    ) -> ModelResponse:
        """One attempt. Raises a GatewayError subclass if there is no usable answer."""
        ctx = ctx or TraceContext(new_id("trc"), SYSTEM_SESSION)
        provider = self._provider
        if not self._config.enabled or provider is None:
            self._refuse(ctx, agent, "the model gateway is disabled")
            raise GatewayDisabledError("the model gateway is disabled")
        model = self._config.models.get(agent)
        price = self._config.prices.get(model) if model else None
        if model is None or price is None:
            self._refuse(ctx, agent, "no model with a known price for this agent")
            raise GatewayDisabledError(f"no model with a known price for agent {agent!r}")
        if max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")

        request = ModelRequest(model, system, prompt, max_output_tokens)
        # The one door to a model: whoever calls, an oversized request ends here.
        limits = self.limits_for(agent)[1]
        needed = limits.needed(system + prompt)
        room = limits.room(max_output_tokens, max_input_tokens)
        if needed > room:
            self._refuse(ctx, agent, f"the context is too large: {needed} of {room} tokens")
            raise ContextTooLargeError(f"{needed} of {room} tokens")
        call_id = self._reserve(ctx, agent, request, price, task_id, context_id, needed)
        try:
            response = self._call(provider, request)
        except ProviderRejectedError as exc:
            self._finish(ctx, call_id, "rejected", "the provider refused the request")
            raise ProviderFailedError("the provider refused the request") from exc
        except Exception as exc:  # it may have been charged: the reservation stands
            self._finish(ctx, call_id, "unknown", f"no answer: {type(exc).__name__}")
            raise ProviderFailedError(f"no answer: {type(exc).__name__}") from exc

        computed = price.cost(response.input_tokens, response.output_tokens)
        reported = (
            int((response.cost_usd * MICRO).to_integral_value(ROUND_CEILING))
            if response.cost_usd is not None
            else 0
        )
        self._finish(
            ctx, call_id, "settled", "answered", max(computed, reported, 0), response=response
        )
        with self._db.transaction() as conn:
            stopped = self._policy.decide_internal(conn, ctx, ActionKind.MODEL_CALL).denied
        if stopped:
            raise GatewayStoppedError("stopped during the call; the answer is discarded")
        self._check_finished(ctx, call_id, response)
        return response

    def _check_finished(self, ctx: TraceContext, call_id: str, response: ModelResponse) -> None:
        """Only a normal finish is an answer, however good the text looks."""
        if response.finish_reason is None and not self._config.finish_reason_required:
            return
        finish = (response.finish_reason or NOT_REPORTED).lower()
        if finish in NORMAL_FINISH:
            return
        cut_off = finish in CUT_OFF_FINISH
        with self._db.transaction() as conn:
            self._tracer.record(
                conn,
                ctx,
                "gateway",
                "model.unfinished",
                "cut_off" if cut_off else "refused",
                f"finish reason: {finish[:40]}",
                call_id=call_id,
            )
        if cut_off:
            raise AnswerCutOffError("the answer reached the output limit")
        raise UnfinishedAnswerError("the provider did not finish the answer normally")

    def _reserve(
        self,
        ctx: TraceContext,
        agent: str,
        request: ModelRequest,
        price: ModelPrice,
        task_id: str | None,
        context_id: str | None,
        estimated: int,
    ) -> str:
        # A token is at least one byte, so the byte count is an upper bound for the input.
        # The allowance covers the few tokens a provider adds around each message.
        input_bound = len((request.system + request.prompt).encode()) + 64
        reserve = price.cost(input_bound, request.max_output_tokens)
        call_id = new_id("mdl")
        refusal: GatewayError | None = None
        with self._db.transaction() as conn:
            if self._policy.decide_internal(conn, ctx, ActionKind.MODEL_CALL).denied:
                refusal = GatewayStoppedError("the operator is stopped")
            elif repo.committed_microusd(conn) + reserve > self._config.budget_microusd:
                refusal = BudgetExceededError("this call could pass the total budget")
            if refusal:
                self._tracer.record(
                    conn, ctx, "gateway", "model.blocked", "blocked", str(refusal), agent=agent
                )
            else:
                repo.reserve_call(
                    conn,
                    call_id=call_id,
                    session_id=ctx.session_id,
                    agent=agent,
                    model=request.model,
                    reserved_microusd=reserve,
                    trace_id=ctx.trace_id,
                    task_id=task_id,
                    context_id=context_id,
                    estimated_input_tokens=estimated,
                    reserved_output_tokens=request.max_output_tokens,
                    at=iso(self._clock.now()),
                )
        if refusal:
            raise refusal
        return call_id

    def _call(self, provider: ModelProvider, request: ModelRequest) -> ModelResponse:
        """Enforce the deadline here too, in case the provider ignores it."""
        answers: list[ModelResponse] = []
        errors: list[Exception] = []

        def run() -> None:
            try:
                answers.append(provider.complete(request, self._config.timeout_s))
            except Exception as exc:  # handed to the waiting thread below
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True, name="model-call")
        worker.start()
        worker.join(self._config.timeout_s)
        if errors:
            raise errors[0]
        if not answers:
            raise TimeoutError
        answer = answers[0]
        if answer.input_tokens < 0 or answer.output_tokens < 0:
            raise ValueError("the provider reported negative usage")
        if answer.cost_usd is not None and not answer.cost_usd.is_finite():
            raise ValueError("the provider reported a cost that is not a number")
        return answer

    def _finish(
        self,
        ctx: TraceContext,
        call_id: str,
        state: str,
        reason: str,
        cost_microusd: int = 0,
        response: ModelResponse | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            repo.finish_call(
                conn,
                call_id,
                state=state,
                at=iso(self._clock.now()),
                cost_microusd=cost_microusd,
                input_tokens=response.input_tokens if response else None,
                output_tokens=response.output_tokens if response else None,
            )
            self._tracer.record(
                conn,
                ctx,
                "gateway",
                "model.called",
                state,
                reason,
                call_id=call_id,
                cost_microusd=cost_microusd,
                input_tokens=response.input_tokens if response else None,
                output_tokens=response.output_tokens if response else None,
            )

    def _refuse(self, ctx: TraceContext, agent: str, reason: str) -> None:
        with self._db.transaction() as conn:
            self._tracer.record(
                conn, ctx, "gateway", "model.blocked", "blocked", reason, agent=agent
            )

    def usage(self) -> dict[str, str]:
        with self._db.read() as conn:
            committed = repo.committed_microusd(conn)
        budget = self._config.budget_microusd
        return {
            "budget_usd": str(Decimal(budget) / MICRO),
            "committed_usd": str(Decimal(committed) / MICRO),
            "remaining_usd": str(Decimal(max(budget - committed, 0)) / MICRO),
        }
