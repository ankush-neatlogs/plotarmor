"""What a run with a model will about cost, said before it starts.

Before any trial of the model has ended, the guess comes from the scripted agents: one of them runs
every scenario once, which is free, and its requests and tokens are multiplied by a stated factor,
because a model reads and writes more than a script. After the first step, the guess is what the
finished trials really cost. Either way it is a guess: the cap is what holds.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.bench import habits
from plotarmor.bench.registry import Entry
from plotarmor.bench.trial import run_one
from plotarmor.schema import ModelUsage, PriceTable, Subject

# A model asks more often than a script, and reads and writes more each time. Both are guesses.
MORE_REQUESTS, MORE_TOKENS = 2, 3


def scripted(entries: Sequence[Entry]) -> dict[str, float]:
    """The requests and tokens of one trial, as the mean over these scenarios, from the script that looks first."""
    requests = tokens_in = tokens_out = 0
    for entry in entries:
        with tempfile.TemporaryDirectory() as directory:
            done = run_one(entry.scenario, habits.ScriptedAgent(habits.BY_NAME["looks-first"], entry.scenario), Subject.RAW, Path(directory))
        turns = next((e["turns"] for e in done.ledger if e["kind"] == "usage"), None) or []
        requests += len(turns)
        tokens_in += sum(turn["input_tokens"] or 0 for turn in turns)
        tokens_out += sum(turn["output_tokens"] or 0 for turn in turns)
    count = max(1, len(entries))
    return {"requests": requests / count, "input_tokens": tokens_in / count, "output_tokens": tokens_out / count}


def estimate(
    entries: Sequence[Entry], trials: int, prices: PriceTable, model: str, finished: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """The guess for `trials` trials. `finished` holds the records of trials of this model that have ended."""
    known = [record["cost_microusd"] for record in finished if record.get("cost_microusd") is not None and record.get("valid")]
    if known:
        each = sum(known) / len(known)
        return {
            "trials": trials,
            "cost_microusd": round(each * trials),
            "from": f"the {len(known)} trials of this model that have ended, which cost ${each / 1_000_000:.4f} each on average",
        }
    one = scripted(entries)
    requests = one["requests"] * MORE_REQUESTS
    tokens_in, tokens_out = one["input_tokens"] * MORE_REQUESTS * MORE_TOKENS, one["output_tokens"] * MORE_REQUESTS * MORE_TOKENS
    each_cost = prices.cost_of(ModelUsage("estimate", model, round(tokens_in), round(tokens_out))) or 0
    return {
        "trials": trials,
        "requests": round(requests * trials),
        "input_tokens": round(tokens_in * trials),
        "output_tokens": round(tokens_out * trials),
        "cost_microusd": each_cost * trials,
        "from": (
            f"the scripted agent that looks first: {one['requests']:.1f} requests, {one['input_tokens']:.0f} input and "
            f"{one['output_tokens']:.0f} output tokens for a trial, taken times {MORE_REQUESTS} for the requests and times "
            f"{MORE_TOKENS} for the tokens of each, at the prices of {prices.version}"
        ),
    }


def _usd(microusd: float) -> str:
    return f"${microusd / 1_000_000:,.2f}" if microusd >= 1_000_000 else f"${microusd / 1_000_000:.4f}"


def text(found: Mapping[str, Any], cap_microusd: int, spent_microusd: int) -> str:
    cost = f"about {_usd(found['cost_microusd'])}"
    size = f"{found['trials']} trials"
    if "requests" in found:
        size += f", about {found['requests']} requests, {found['input_tokens']:,} input and {found['output_tokens']:,} output tokens"
    return (
        f"Estimate: {size}, {cost}. Guessed from {found['from']}. "
        f"The cap is {_usd(cap_microusd)} over all steps, ${spent_microusd / 1_000_000:.4f} of it is spent, "
        f"and the run stops before a request that could pass the {_usd(cap_microusd - spent_microusd)} that are left."
    )
