"""Read and move cards on the PlotArmor project board. It uses your `gh` login.

    python3 scripts/board.py show IDEM-001 IDEM-002
    python3 scripts/board.py move "In Progress" IDEM-001 IDEM-002
    python3 scripts/board.py move Done IDEM-001 --note "Done in 1a2b3c4. Evidence: tests/test_shield.py"
    python3 scripts/board.py list IDEM            # key, status, wave and title
    python3 scripts/board.py ready                # Todo cards whose dependencies are Done

The board is cached for ten minutes. Add --fresh before the command to read it again.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

OWNER, NUMBER = "ankush-neatlogs", "1"
CACHE = Path(tempfile.gettempdir()) / "plotarmor-board.json"
KEY = re.compile(r"\[([A-Z0-9-]+)\]")


def gh(*args: str) -> str:
    done = subprocess.run(("gh", *args), capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"gh {args[0]} {args[1]}: {done.stderr.strip()}")
    return done.stdout


def project(command: str, *args: str) -> Any:
    return json.loads(gh("project", command, NUMBER, "--owner", OWNER, "--format", "json", *args))


def load(fresh: bool) -> dict[str, Any]:
    if fresh or not CACHE.exists() or time.time() - CACHE.stat().st_mtime > 600:
        items = project("item-list", "--limit", "2000")["items"]
        status = next(f for f in project("field-list", "--limit", "50")["fields"] if f["name"] == "Status")
        board = {"project": project("view")["id"], "status": status, "items": items}
        part = CACHE.with_name(f"{CACHE.name}.{time.time_ns()}")
        part.write_text(json.dumps(board))
        part.replace(CACHE)
    return json.loads(CACHE.read_text())


def cards(board: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {found[1]: item for item in board["items"] if (found := KEY.match(item["title"]))}


def read_item(item_id: str) -> dict[str, str]:
    """The card as it is now, because another agent may have changed it since the cache was made."""
    query = """query($id: ID!) { node(id: $id) { ... on ProjectV2Item { content {
        ... on DraftIssue { id title body } } } } }"""
    answer = json.loads(gh("api", "graphql", "-f", f"query={query}", "-f", f"id={item_id}"))
    return answer["data"]["node"]["content"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--fresh", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show").add_argument("keys", nargs="+")
    commands.add_parser("list").add_argument("prefix", nargs="?", default="")
    commands.add_parser("ready").add_argument("prefix", nargs="?", default="")
    move = commands.add_parser("move")
    move.add_argument("status")
    move.add_argument("keys", nargs="+")
    move.add_argument("--note", help="a line to add at the end of the card")
    args = parser.parse_args()

    board = load(args.fresh)
    known = cards(board)
    if args.command in {"show", "move"}:
        unknown = [key for key in args.keys if key not in known]
        if unknown:
            raise SystemExit(f"no such card: {', '.join(unknown)}")
    if args.command == "show":
        for key in args.keys:
            now = read_item(known[key]["id"])
            print(f"{now['title']}  ({known[key].get('status')})\n{now['body']}\n{'-' * 60}")
    elif args.command == "list":
        for key, card in sorted(known.items()):
            if key.startswith(args.prefix):
                title = KEY.sub("", card["title"]).strip()
                print(key, card.get("status"), card.get("wave"), title, sep=" | ")
    elif args.command == "ready":
        # A card that is not on the board any more was archived, so it blocks nothing.
        waiting = {key for key, card in known.items() if card.get("status") != "Done"}
        for key, card in sorted(known.items()):
            needs = set(re.findall(r"[A-Z0-9]+-\d+", card.get("dependency") or ""))
            if card.get("status") != "Todo" or key.startswith("EPIC-") or not key.startswith(args.prefix):
                continue
            if not needs & waiting:
                print(key, card.get("wave"), KEY.sub("", card["title"]).strip(), sep=" | ")
    else:
        status = board["status"]
        option = next((o["id"] for o in status["options"] if o["name"].lower() == args.status.lower()), None)
        if option is None:
            raise SystemExit(f"status is one of: {', '.join(o['name'] for o in status['options'])}")
        for key in args.keys:
            if args.note:
                now = read_item(known[key]["id"])
                body = f"{now['body'].rstrip()}\n\n{args.note}\n"
                gh("project", "item-edit", "--id", now["id"], "--title", now["title"], "--body", body)
            gh("project", "item-edit", "--id", known[key]["id"], "--project-id", board["project"],
               "--field-id", status["id"], "--single-select-option-id", option)
            print(key, args.status, sep=" -> ")


if __name__ == "__main__":
    main()
