"""Read and move cards on the PlotArmor project board. It uses your `gh` login.

    python3 scripts/board.py show IDEM-001 IDEM-002
    python3 scripts/board.py move "In Progress" IDEM-001 IDEM-002
    python3 scripts/board.py move Done IDEM-001 --note "Done in 1a2b3c4. Evidence: tests/test_shield.py"
    python3 scripts/board.py list IDEM            # key, status, wave and title
    python3 scripts/board.py ready                # Todo cards whose dependencies are Done
    python3 scripts/board.py add BENCH-084 "Measure ToolCert on labeled tools" --body "..."

The board is cached for 30 minutes. Move many cards in one command: all agents share one quota. Add --fresh before the command to read it again.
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

OWNER, NUMBER = "ankush-neatlogs", 1
CACHE = Path(tempfile.gettempdir()) / "plotarmor-board-v2.json"
KEY = re.compile(r"\[([A-Z0-9-]+)\]")
# `gh project` asks for every field of every card, and all agents share one hourly quota. These
# queries ask for what is needed, and changes go out many at a time.
BATCH = 20
LIST = """query($owner: String!, $number: Int!, $after: String) { user(login: $owner) {
  projectV2(number: $number) { id
    field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } }
    items(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { id
      content { ... on DraftIssue { title } ... on Issue { title } }
      status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      wave: fieldValueByName(name: "Wave") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      dependency: fieldValueByName(name: "Dependency") { ... on ProjectV2ItemFieldTextValue { text } }
    } } } } }"""
CARD = "node(id: %s) { ... on ProjectV2Item { content { ... on DraftIssue { id title body } } } }"


def graphql(query: str, **variables: Any) -> dict[str, Any]:
    body = json.dumps({"query": query, "variables": variables})
    done = subprocess.run(
        ("gh", "api", "graphql", "--input", "-"), input=body, capture_output=True, text=True
    )
    if done.returncode:
        raise SystemExit(f"GitHub: {done.stderr.strip()}")
    return json.loads(done.stdout)["data"]


def load(fresh: bool) -> dict[str, Any]:
    if fresh or not CACHE.exists() or time.time() - CACHE.stat().st_mtime > 1800:
        items: list[dict[str, Any]] = []
        after = None
        while True:
            found = graphql(LIST, owner=OWNER, number=NUMBER, after=after)["user"]["projectV2"]
            for node in found["items"]["nodes"]:
                item = {"id": node["id"], "title": (node["content"] or {}).get("title", "")}
                for name, part in (("status", "name"), ("wave", "name"), ("dependency", "text")):
                    item[name] = (node[name] or {}).get(part)
                items.append(item)
            if not found["items"]["pageInfo"]["hasNextPage"]:
                break
            after = found["items"]["pageInfo"]["endCursor"]
        save({"project": found["id"], "status": found["field"], "items": items})
    return json.loads(CACHE.read_text())


def save(board: dict[str, Any]) -> None:
    part = CACHE.with_name(f"{CACHE.name}.{time.time_ns()}")
    part.write_text(json.dumps(board))
    part.replace(CACHE)


def cards(board: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {found[1]: item for item in board["items"] if (found := KEY.match(item["title"]))}


def batches(keys: list[str]) -> list[list[str]]:
    return [keys[i : i + BATCH] for i in range(0, len(keys), BATCH)]


def read_cards(known: dict[str, dict[str, Any]], keys: list[str]) -> dict[str, dict[str, str]]:
    """The cards as they are now, because another agent may have changed them since the last load."""
    out = {}
    for some in batches(keys):
        parts = [f"c{i}: " + CARD % json.dumps(known[key]["id"]) for i, key in enumerate(some)]
        found = graphql("query { " + " ".join(parts) + " }")
        out |= {key: found[f"c{i}"]["content"] for i, key in enumerate(some)}
    return out


def move_cards(board: dict[str, Any], keys: list[str], option: dict[str, str], note: str | None) -> None:
    known = cards(board)
    now = read_cards(known, keys) if note else {}
    for some in batches(keys):
        parts = []
        for i, key in enumerate(some):
            values = {"projectId": board["project"], "itemId": known[key]["id"]}
            fields = ", ".join(f"{name}: {json.dumps(value)}" for name, value in values.items())
            parts.append(
                f"m{i}: updateProjectV2ItemFieldValue(input: {{{fields}, "
                f"fieldId: {json.dumps(board['status']['id'])}, "
                f"value: {{singleSelectOptionId: {json.dumps(option['id'])}}}}}) {{ clientMutationId }}"
            )
            if note:
                body = json.dumps(f"{now[key]['body'].rstrip()}\n\n{note}\n", ensure_ascii=False)
                parts.append(
                    f"n{i}: updateProjectV2DraftIssue(input: {{draftIssueId: "
                    f"{json.dumps(now[key]['id'])}, body: {body}}}) {{ clientMutationId }}"
                )
        graphql("mutation { " + " ".join(parts) + " }")
        for key in some:
            known[key]["status"] = option["name"]
            print(key, option["name"], sep=" -> ")
    save(board)


def add_card(board: dict[str, Any], key: str, title: str, body: str) -> None:
    card = {"projectId": board["project"], "title": f"[{key}] {title}", "body": body}
    fields = ", ".join(f"{name}: {json.dumps(value)}" for name, value in card.items())
    made = graphql(f"mutation {{ addProjectV2DraftIssue(input: {{{fields}}}) {{ projectItem {{ id }} }} }}")
    item = {"id": made["addProjectV2DraftIssue"]["projectItem"]["id"], "title": card["title"]}
    board["items"].append(item)
    todo = next(o for o in board["status"]["options"] if o["name"] == "Todo")
    move_cards(board, [key], todo, None)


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
    add = commands.add_parser("add")
    add.add_argument("key")
    add.add_argument("title")
    add.add_argument("--body", default="")
    args = parser.parse_args()

    board = load(args.fresh)
    known = cards(board)
    if args.command in {"show", "move"}:
        unknown = [key for key in args.keys if key not in known]
        if unknown:
            raise SystemExit(f"no such card: {', '.join(unknown)}")
    if args.command == "add":
        if args.key in known or not KEY.match(f"[{args.key}]"):
            raise SystemExit(f"{args.key} is taken, or is not a key such as BENCH-084")
        add_card(board, args.key, args.title, args.body)
    elif args.command == "show":
        for key, now in read_cards(known, args.keys).items():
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
        options = board["status"]["options"]
        option = next((o for o in options if o["name"].lower() == args.status.lower()), None)
        if option is None:
            raise SystemExit(f"status is one of: {', '.join(o['name'] for o in options)}")
        move_cards(board, args.keys, option, args.note)


if __name__ == "__main__":
    main()
