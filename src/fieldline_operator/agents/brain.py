"""Who answers a job: a model behind the gateway, or the rules when no model may be used."""

import json

from fieldline_operator.agents.model import Answer, Brain, BrainError, BrainStoppedError, Job
from fieldline_operator.agents.model import envelope as answer_schema
from fieldline_operator.common import canonical_json
from fieldline_operator.gateway.gateway import (
    BudgetExceededError,
    GatewayDisabledError,
    GatewayStoppedError,
    ModelGateway,
    ProviderFailedError,
)
from fieldline_operator.observability.tracing import TraceContext

# On the last attempt a task gives up on the model and lets the rules decide.
MODEL_ATTEMPTS = 2


class ModelUnavailableError(BrainError):
    """The gateway is off, out of budget, or the provider failed."""


def prompt_for(job: Job) -> str:
    """Data only. The instructions travel separately, as the system text."""
    return canonical_json(
        {
            "task": job.kind,
            "input": job.input,
            "context": [
                {
                    "id": supplied.id,
                    "recipe": supplied.recipe,
                    "source": supplied.item.source,
                    "at": supplied.item.at,
                    "trusted": supplied.item.trusted,
                    "approval": supplied.item.approval,
                    "content": supplied.content,
                }
                for supplied in job.context.items
                if supplied.recipe not in ("instructions", "request")
            ],
            "left_out": [{"recipe": i.recipe, "id": i.id} for i in job.context.dropped],
        }
    )


def system_for(job: Job) -> str:
    return (
        f"{job.instructions}\nAnswer with one JSON object that matches this schema, and nothing "
        f"else:\n{canonical_json(answer_schema(job.kind))}"
    )


class GatewayBrain:
    def __init__(self, gateway: ModelGateway) -> None:
        self._gateway = gateway

    def run(self, job: Job) -> Answer:
        try:
            response = self._gateway.complete(
                job.agent,
                system_for(job),
                prompt_for(job),
                max_output_tokens=job.context.max_output_tokens,
                ctx=TraceContext(job.trace_id, job.session_id, job.event_id),
                task_id=job.task_id,
            )
        except GatewayStoppedError as exc:
            raise BrainStoppedError("the operator is stopped") from exc
        except (GatewayDisabledError, BudgetExceededError, ProviderFailedError) as exc:
            raise ModelUnavailableError(type(exc).__name__) from exc
        try:
            value = json.loads(response.text)
        except ValueError as exc:
            raise BrainError("the model did not answer with JSON") from exc
        return Answer(value, f"model:{self._gateway.model_for(job.agent)}")


class FallbackBrain:
    """The model first, the rules whenever the model cannot be used."""

    def __init__(self, model: Brain, rules: Brain) -> None:
        self._model = model
        self._rules = rules

    def run(self, job: Job) -> Answer:
        if job.attempt > MODEL_ATTEMPTS:
            return self._rules.run(job)
        try:
            return self._model.run(job)
        except ModelUnavailableError:
            return self._rules.run(job)
