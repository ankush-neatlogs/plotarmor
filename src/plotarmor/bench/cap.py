"""A hard limit on what the runs with a real model may spend, over all of their steps.

Before each request, the most that the request can cost is taken from the money that is left. If
that is not there, the request is not sent and the run ends. After the answer, the real cost takes
the place of the estimate. A cost that is not known is counted at its most, and so is every attempt
that failed before an answer came, because a provider may bill it.

The most that a request can cost: every byte of the request as one input token, which no tokenizer
exceeds, plus the output limit that the request sets, for every attempt that the client may make.
A server that keeps to no output limit is counted at the most that its model may ever write.

The money is counted by the price table, which holds list prices. Where the provider says itself
what an answer cost, that figure is kept beside ours, the larger of the two is counted, and a run
stops if the two are far apart: then the price table or the unit is wrong, and so is the cap.

The count is kept in a file, so that a second step of a run cannot spend what the first has spent.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.models import ModelClient, ModelError, ModelResponse
from plotarmor.schema import ModelUsage, PriceTable

# The provider's own figure may be this many times ours, or this small a share of it, before a run stops.
TOO_HIGH, TOO_LOW = 1.25, 0.2
# Before this much is counted by our prices, a few answers say little about the ratio.
COMPARED_FROM_MICROUSD = 20_000


class BudgetReached(Exception):
    """The next request could pass the cap, or the count cannot be trusted, so it was not sent. Not
    an error of the model."""


class Budget:
    """The money of the runs with one model, shared by all trials. Safe to use from many threads.

    With `path`, what is spent is read from that file and written to it after every request. Money
    that was set aside for a request when an earlier step broke off is counted as spent.
    """

    def __init__(self, cap_microusd: int, prices: PriceTable, path: Path | None = None) -> None:
        if cap_microusd <= 0:
            raise ValueError("The cap must be more than zero.")
        self.cap_microusd, self.prices, self.path = cap_microusd, prices, path
        self._lock = threading.Lock()
        self._spent = self._held = 0
        self._by_provider = self._compared = 0
        self._halted: str | None = None
        self.requests = self.refused = self.failed_attempts = 0
        self.output_tokens = self.reasoning_tokens = 0
        self.answered_as: set[str] = set()
        self.before_microusd = 0
        if path is not None and path.is_file():
            kept = json.loads(path.read_text(encoding="utf-8"))
            # What was in flight when the last step ended may have been billed.
            self._spent = self.before_microusd = int(kept["spent_microusd"]) + int(kept.get("held_microusd", 0))
            self._by_provider, self._compared = int(kept.get("by_provider_microusd", 0)), int(kept.get("compared_microusd", 0))
            self.output_tokens, self.reasoning_tokens = int(kept.get("output_tokens", 0)), int(kept.get("reasoning_tokens", 0))
            self.answered_as = set(kept.get("answered_as", ()))
        self._save()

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

    def halt(self, why: str) -> None:
        """Send no further request: the run is being stopped."""
        with self._lock:
            self._halted = self._halted or why

    def take(self, most: int) -> None:
        """Set `most` aside, or raise BudgetReached and leave everything as it is."""
        with self._lock:
            if self._halted:
                raise BudgetReached(self._halted)
            if self._spent + self._held + most > self.cap_microusd:
                self.refused += 1
                raise BudgetReached(
                    f"The cap of {_usd(self.cap_microusd)} is reached: {_usd(self._spent)} is spent, and the next "
                    f"request could cost up to {_usd(most)}."
                )
            self._held += most
            self.requests += 1
            self._save()

    def settle(
        self,
        most: int,
        cost: int | None,
        *,
        by_prices: int | None = None,
        by_provider: int | None = None,
        failed: int = 0,
        output_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        answered_as: str | None = None,
    ) -> None:
        """Count `cost` for a request that `most` was set aside for, or `most` if the cost is not known.

        `by_prices` and `by_provider` are the two figures for an answer that has both. They only
        feed the comparison.
        """
        with self._lock:
            self._held -= most
            self._spent += most if cost is None else cost
            self.failed_attempts += failed
            self.output_tokens += output_tokens or 0
            self.reasoning_tokens += reasoning_tokens or 0
            if answered_as:
                self.answered_as.add(answered_as)
            if by_prices is not None and by_provider is not None:
                self._compared += by_prices
                self._by_provider += by_provider
            self._save()
            if self._compared >= COMPARED_FROM_MICROUSD and not self._halted:
                ratio = self._by_provider / self._compared
                if not TOO_LOW <= ratio <= TOO_HIGH:
                    self._halted = (
                        f"The provider's own cost figures add up to {_usd(self._by_provider)}, and the price table "
                        f"{self.prices.version} gives {_usd(self._compared)} for the same answers: {ratio:.2f} times. "
                        "The prices or their unit are wrong, so the cap cannot be trusted. Correct the price file."
                    )

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cap_microusd": self.cap_microusd,
                "spent_microusd": self._spent,
                "spent_before_this_step_microusd": self.before_microusd,
                "requests": self.requests,
                "requests_not_sent": self.refused,
                "failed_attempts": self.failed_attempts,
                "by_provider_microusd": self._by_provider,
                "by_prices_for_the_same_answers_microusd": self._compared,
                "output_tokens": self.output_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "answered_as": sorted(self.answered_as),
                "prices": self.prices.version,
                "stopped": self._halted,
            }

    def _save(self) -> None:
        if self.path is None:
            return
        kept = {
            "spent_microusd": self._spent,
            "held_microusd": self._held,
            "by_provider_microusd": self._by_provider,
            "compared_microusd": self._compared,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "answered_as": sorted(self.answered_as),
            "prices": self.prices.version,
        }
        part = self.path.with_name(self.path.name + ".part")
        part.write_text(json.dumps(kept, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(part, self.path)


class CappedModel:
    """A model client that asks the budget before every request. `max_output_tokens` is the limit
    that the requests really set, or the most that the model may ever write if the server keeps to
    no limit. `attempts` is how often the client below may send one request."""

    def __init__(self, client: ModelClient, budget: Budget, *, max_output_tokens: int, attempts: int = 1) -> None:
        self._client, self._budget = client, budget
        self._max_output_tokens, self._attempts = max_output_tokens, attempts

    @property
    def about(self) -> Mapping[str, Any]:
        return self._client.about

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] = ()) -> ModelResponse:
        model = str(self.about["model"])
        size = len(json.dumps({"messages": list(messages), "tools": list(tools)}).encode())
        each = self._budget.most(model, size, self._max_output_tokens, 1)
        most = each * self._attempts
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
        by_prices, by_provider = self._budget.prices.cost_of(usage), response.usage.cost_microusd
        known = [cost for cost in (by_prices, by_provider) if cost is not None]
        # The attempts that failed before this answer are not in its usage, and may be billed.
        failed = min(response.failed_attempts, self._attempts - 1)
        cost = (max(known) if known else each) + failed * each
        self._budget.settle(
            most,
            cost,
            by_prices=by_prices,
            by_provider=by_provider,
            failed=response.failed_attempts,
            output_tokens=response.usage.output_tokens,
            reasoning_tokens=response.usage.reasoning_tokens,
            answered_as=response.model_id,
        )
        return response


def _usd(microusd: int) -> str:
    return f"${microusd / 1_000_000:.4f}"
