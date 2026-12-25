"""A model provider over OpenRouter. Only the gateway calls it, and only if models are enabled.

Before every call it asks OpenRouter what this key has used, and compares that with its own book.
The larger figure counts. If the provider does not answer, or a call could pass what is left of the
week, nothing is sent.

Why an answer ended is passed on, and "not reported" if OpenRouter does not say. The gateway takes
only a normal end, after the cost is booked. An answer with an error is no answer. A
status that says the request was refused costs nothing; after anything else the gateway assumes
that it was charged.
"""

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from fieldline_operator.adapters.wire import NoAnswerError, Transport, request_json, url_problem
from fieldline_operator.gateway.gateway import ModelPrice
from fieldline_operator.persistence.spend import WeeklyAllowance, micro
from fieldline_operator.ports.model import (
    NORMAL_FINISH,
    NOT_REPORTED,
    ModelRequest,
    ModelResponse,
    ProviderRejectedError,
)

# Refused before a model ran. 408 and 5xx are not here: nobody can tell.
_REFUSED = {400, 401, 402, 403, 404, 413, 422, 429}
_FENCE = re.compile(r"\A\s*```(?:json)?\s*\n(.*)\n\s*```\s*\Z", re.DOTALL)
_KEY_TIMEOUT_S = 10.0


class OpenRouterModel:
    def __init__(
        self,
        base_url: str,
        key: str,
        *,
        prices: Mapping[str, ModelPrice],
        allowance: WeeklyAllowance,
        call_max_usd: Decimal,
        transport: Transport | None = None,
    ) -> None:
        if problem := url_problem(base_url, "OPENROUTER_BASE_URL"):
            raise ValueError(problem)
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("OPENROUTER_API_KEY is missing or not readable")
        self._base = base_url.rstrip("/")
        self._key = key
        self._prices = prices
        self._allowance = allowance
        self._call_max = micro(call_max_usd)
        self._transport = transport

    def _ask(self, path: str, timeout_s: float, body: Any = None) -> tuple[int, Any]:
        return request_json(
            f"{self._base}/{path}",
            body,
            headers={"Authorization": f"Bearer {self._key}"},
            timeout_s=timeout_s,
            transport=self._transport,
        )

    def used_this_week(self, *, for_a_call_of: int = 0) -> int:
        """Micro-dollars, as OpenRouter counts them. Raises if it does not say, or says no."""
        try:
            status, answer = self._ask("key", _KEY_TIMEOUT_S)
            if status != 200:
                raise ValueError
            found = answer["data"]
            used, left = Decimal(str(found["usage_weekly"])), found["limit_remaining"]
            if not used.is_finite() or used < 0:
                raise ValueError
            budgets = [b["remaining_usd"] for b in found.get("budgets") or []]
            known = [Decimal(str(x)) for x in (left, *budgets) if x is not None]
        except (NoAnswerError, ArithmeticError, KeyError, TypeError, ValueError):
            raise ProviderRejectedError("what is left of the allowance is not known") from None
        if any(micro(x) < for_a_call_of for x in known):
            raise ProviderRejectedError("the key's own limit is used up")
        return micro(used)

    def complete(self, request: ModelRequest, timeout_s: float) -> ModelResponse:
        price = self._prices.get(request.model)
        if price is None:
            raise ProviderRejectedError("this model was not approved")
        # A token is at least one byte, so this is the most that the call can cost.
        most = price.cost(
            len((request.system + request.prompt).encode()) + 64, request.max_output_tokens
        )
        if most > self._call_max:
            raise ProviderRejectedError("one call may not cost that much")
        entry = self._allowance.reserve(
            request.model, most, self.used_this_week(for_a_call_of=most)
        )
        body = {
            "model": request.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.prompt},
            ],
            "max_tokens": request.max_output_tokens,
        }
        status, found = self._ask("chat/completions", timeout_s, body)
        if status in _REFUSED:
            self._allowance.settle(entry, 0)
            raise ProviderRejectedError(f"HTTP {status}")
        if status != 200:
            raise RuntimeError(f"HTTP {status}")
        answer = _read(found)
        tokens = (answer.input_tokens, answer.output_tokens)
        computed = price.cost(*tokens)
        cost = micro(answer.cost_usd) if answer.cost_usd is not None else computed
        self._allowance.settle(entry, max(cost, 0), tokens)
        return answer


def _read(answer: Any) -> ModelResponse:
    try:
        choice, usage = answer["choices"][0], answer["usage"]
        finish = choice.get("finish_reason")
        text = choice["message"]["content"]
        tokens = (usage["prompt_tokens"], usage["completion_tokens"])
        cost = usage.get("cost")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError("the provider's answer has another layout") from None
    finish = finish if isinstance(finish, str) and finish else NOT_REPORTED
    if text is None and finish != NOT_REPORTED and finish.lower() not in NORMAL_FINISH:
        text = ""  # it ended before any text. The gateway refuses it for its reason
    if choice.get("error") or not isinstance(text, str) or not all(type(n) is int for n in tokens):
        raise RuntimeError("the provider's answer is not usable")
    fenced = _FENCE.match(text)
    return ModelResponse(
        fenced.group(1) if fenced else text,
        *tokens,
        cost_usd=Decimal(str(cost)) if isinstance(cost, int | float) else None,
        finish_reason=finish,
    )
