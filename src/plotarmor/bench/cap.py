"""A hard limit on what a run with a real model may spend.

Before each request, the most that the request can cost is taken from the money that is left. If
that is not there, the request is not sent and the run ends. After the answer, the real cost takes
the place of the estimate. A cost that is not known is counted at its most.

The most that a request can cost: every byte of the request as one input token, which no tokenizer
exceeds, plus the output limit that the request sets, for every attempt that the client may make.
A provider that ignores the output limit can pass this bound, so the limit must be one it honors.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from plotarmor.models import ModelClient, ModelError, ModelResponse
from plotarmor.schema import ModelUsage, PriceTable


class BudgetReached(Exception):
    """The next request could pass the cap, so it was not sent. Not an error of the model."""


class Budget:
    """The money of one run, shared by all its trials. Safe to use from many threads."""

    def __init__(self, cap_microusd: int, prices: PriceTable) -> None:
        if cap_microusd <= 0:
            raise ValueError("The cap must be more than zero.")
        self.cap_microusd, self.prices = cap_microusd, prices
        self._lock = threading.Lock()
        self._spent = self._held = 0
        self.requests = self.refused = 0

    @property
    def spent_microusd(self) -> int:
        with self._lock:
            return self._spent

    def most(self, model: str, request_bytes: int, max_output_tokens: int, attempts: int) -> int:
        usage = ModelUsage("estimate", model, request_bytes, max_output_tokens)
        cost = self.prices.cost_of(usage)
        if cost is None:
            raise BudgetReached(f"The price table {self.prices.version} has no price for the model {model}, so nothing may be spent on it.")
        return cost * attempts

    def take(self, most: int) -> None:
        """Set `most` aside, or raise BudgetReached and leave everything as it is."""
        with self._lock:
            if self._spent + self._held + most > self.cap_microusd:
                self.refused += 1
                raise BudgetReached(
                    f"The cap of {_usd(self.cap_microusd)} is reached: {_usd(self._spent)} is spent, and the next "
                    f"request could cost up to {_usd(most)}."
                )
            self._held += most
            self.requests += 1

    def settle(self, most: int, cost: int | None) -> None:
        with self._lock:
            self._held -= most
            self._spent += most if cost is None else cost

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cap_microusd": self.cap_microusd,
                "spent_microusd": self._spent,
                "requests": self.requests,
                "requests_not_sent": self.refused,
                "prices": self.prices.version,
            }


class CappedModel:
    """A model client that asks the budget before every request. `max_output_tokens` must be the
    limit that the requests really set, and `attempts` how often the client below may send one."""

    def __init__(self, client: ModelClient, budget: Budget, *, max_output_tokens: int, attempts: int = 1) -> None:
        self._client, self._budget = client, budget
        self._max_output_tokens, self._attempts = max_output_tokens, attempts

    @property
    def about(self) -> Mapping[str, Any]:
        return self._client.about

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] = ()) -> ModelResponse:
        model = str(self.about["model"])
        size = len(json.dumps({"messages": list(messages), "tools": list(tools)}).encode())
        most = self._budget.most(model, size, self._max_output_tokens, self._attempts)
        self._budget.take(most)
        try:
            response = self._client.complete(messages, tools)
        except ModelError as error:
            # Nothing was sent without a key. Any other failure may have been billed, and for how
            # much is not known.
            self._budget.settle(most, 0 if error.kind == "no_key" else None)
            raise
        except BaseException:
            self._budget.settle(most, None)
            raise
        usage = ModelUsage("turn", model, response.usage.input_tokens, response.usage.output_tokens, response.usage.cached_input_tokens)
        self._budget.settle(most, self._budget.prices.cost_of(usage))
        return response


def _usd(microusd: int) -> str:
    return f"${microusd / 1_000_000:.4f}"
