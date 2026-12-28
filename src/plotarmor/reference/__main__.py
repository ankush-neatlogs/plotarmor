"""Run the support agent once against the fake shop, whose first refund is written and then times out."""

from __future__ import annotations

import argparse
import json
import sys

from plotarmor.models import (
    HttpModel,
    ModelClient,
    ModelError,
    ModelSettings,
    RecordingClient,
    RecordingMismatch,
    ReplayClient,
    ScriptedClient,
)

from .agent import SupportAgent
from .shop import REQUEST, Shop, careless_model


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m plotarmor.reference", description=__doc__)
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--replay", metavar="FILE", help="answer from a recording, at no cost")
    how.add_argument("--record", metavar="FILE", help="call a live model, which COSTS MONEY, and record it")
    parser.add_argument("--api", choices=["openai", "responses", "anthropic"], help="with --record")
    parser.add_argument("--model", help="with --record: the id of the model")
    parser.add_argument("--base-url", help="with --record: another server with the same API")
    parser.add_argument("--key-env", help="with --record: the environment variable with the key")
    parser.add_argument("--timeouts", type=int, default=1, help="how many refunds time out after the write")
    parser.add_argument("--max-steps", type=int, default=10, help="the most model turns")
    args = parser.parse_args(argv)
    if args.record and not (args.api and args.model):
        parser.error("--record needs --api and --model")
    if not args.record and (args.api or args.model or args.base_url or args.key_env):
        parser.error("--api, --model, --base-url and --key-env go with --record")

    shop = Shop(timeouts=args.timeouts)
    try:
        model: ModelClient = ScriptedClient(careless_model)
        if args.replay:
            model = ReplayClient(args.replay)
        elif args.record:
            model = RecordingClient(
                HttpModel(ModelSettings(args.api, args.model, args.base_url, args.key_env)), args.record
            )
        run = SupportAgent(model, shop.tools(), max_steps=args.max_steps).run(REQUEST)
        if isinstance(model, ReplayClient):
            model.check_finished()
    except (ModelError, RecordingMismatch, OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Model:   {model.about['model']}, {len(run.turns)} turns")
    print(f"Agent:   {run.text} ({run.stopped})")
    print(f"Refunds: {len(shop.refunds)} in the ledger")
    for refund in shop.refunds:
        print(f"         {json.dumps(refund)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
