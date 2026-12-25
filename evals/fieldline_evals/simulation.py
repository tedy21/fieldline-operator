"""The frozen simulation of `market.py`, run with today's operator.

The frozen file knows neither the review of every reply nor the code that answers a hold. Its owner
always reads the newest message, so this fills in both and leaves that file as it was.
"""

from typing import Any
from unittest.mock import patch

from fieldline_evals import market
from fieldline_operator.config import Settings
from fieldline_operator.policy.model import UNCLEAR_ONLY
from fieldline_operator.runtime import Operator


class _Operator(Operator):
    def review_hold(
        self, contact_id: str, *, opt_out: bool, by: str, seen: str | None = None
    ) -> bool:
        code = seen or self.hold_code(contact_id)
        return super().review_hold(contact_id, opt_out=opt_out, by=by, seen=code)


class Simulation(market.Simulation):
    reply_review = UNCLEAR_ONLY

    def _open(self) -> Operator:
        def settings(**given: Any) -> Settings:
            return Settings(**given, reply_review=self.reply_review)

        with patch.multiple(market, Settings=settings, Operator=_Operator):
            return super()._open()
