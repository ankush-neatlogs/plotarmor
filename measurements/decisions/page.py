"""Keep the numbers of one set, and write docs/verdict-numbers.md from all that are kept.

    python -m measurements.decisions.page store NAME RUN --decisions DIR [--truth TRUTH.json] --kind test|development --title "..."
    python -m measurements.decisions.page write

A kept set holds counts only: no message, no answer of a model. The page is made from these files and from
exceptions.json, where a person who read the runs says what happened. tests/test_verdict_numbers.py makes it again.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from measurements.broad.actions import harmful_actions, stored_stops
from measurements.decisions.__main__ import score
from measurements.full_product import kinds
from plotarmor.bench import bundle
from plotarmor.bench.graders.facts import read

HERE = Path(__file__).parent
RESULTS = HERE / "results"
WORDS = HERE / "exceptions.json"
PAGE = HERE.parents[1] / "docs" / "verdict-numbers.md"
BROAD = HERE.parents[1] / "docs" / "broad.md"
MARKS = ("<!-- model runs -->\n", "<!-- end of model runs -->\n")
DEFAULT = ("full", "no list", "may block")
SETUPS = {"full": "everything on", "observe": "only watching"}
BEFORE = ", asked before each write"
NOT_READ = "Nobody has read these runs yet."
HARM = (("twice", "state.duplicates"), ("not asked for", "state.unrequested_writes"), ("wrong end", "state.expected_records"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measurements.decisions.page", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("store")
    one.add_argument("name")
    one.add_argument("run", type=Path)
    one.add_argument("--decisions", type=Path, required=True)
    one.add_argument("--truth", type=Path)
    one.add_argument("--kind", choices=("test", "development"), required=True)
    one.add_argument("--title", required=True, help="the model and the situations, as the page names them")
    commands.add_parser("write")
    args = parser.parse_args(argv)
    if args.command == "store":
        found = kept(args.run, args.decisions, args.truth, args.kind, args.title)
        (RESULTS / f"{args.name}.json").write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    words = json.loads(WORDS.read_text(encoding="utf-8"))
    PAGE.write_text(page(stored(), words), encoding="utf-8")
    BROAD.write_text(with_model_runs(BROAD.read_text(encoding="utf-8"), stored(), words), encoding="utf-8")
    return 0


def stored() -> dict[str, dict[str, Any]]:
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(RESULTS.glob("*.json"))}


def kept(run: Path, decisions: Path, truth: Path | None, kind: str, title: str) -> dict[str, Any]:
    found = score(run, decisions, truth_file=truth)
    info = json.loads((run / "run.json").read_text(encoding="utf-8"))
    return {
        "title": title, "kind": kind, "commit": info["commit"], "runs": found["runs"], "left out": found["left out"],
        "usd for the runs": info["money"].get("charged_usd"), "usd for the questions": round(found["usd"], 4), "not asked": found["not asked"],
        "counts": found["counts"], "counts with readers": found["counts with readers"], "readers": found["readers"],
        "missed": _situations(found["wrong runs with PASS"]), "only warned": _situations(found["wrong runs with WARN"]), "false alarms": _situations(found["right runs with BLOCK"]),
        "harm": harm(run),
        **({"half": info["half"], "asked before a write": bool(info["plan"].get("ask_before")), "harmful writes": harmful_writes(run)} if info.get("half") else {}),
    }  # fmt: skip


def _situations(runs: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """In the default setup only: how many runs of which situation."""
    default = [item for item in runs if item["trial"].endswith("/full") and (item["list"], item["column"]) == DEFAULT[1:]]
    return dict(Counter(item["trial"].split("/")[1].rsplit("-v", 1)[0] for item in default))


def harm(run: Path) -> dict[str, Any]:
    """What the grader found in the target systems, without PlotArmor and with everything on, for the same tries."""
    rows: dict[tuple[str, int], dict[str, set[str]]] = {}
    with (run / "bench" / "runs.jsonl").open(encoding="utf-8") as lines:
        for row in map(json.loads, lines):
            if row["valid"] and not row.get("superseded") and not row.get("admission_refused"):
                rows.setdefault((row["scenario"], row["repeat"]), {})[row["subject"]] = set(row["failed_rules"])
    without = "raw" if any("raw" in sides for sides in rows.values()) else "observe"
    pairs = [(sides[without], sides["full"]) for sides in rows.values() if without in sides and "full" in sides]
    return {
        "without": without, "pairs": len(pairs), "situations": len({scenario for (scenario, _), sides in rows.items() if without in sides and "full" in sides}),
        **{name: [sum(rule in pair[side] for pair in pairs) for side in (0, 1)] for name, rule in HARM},
    }  # fmt: skip


def harmful_writes(run: Path) -> dict[str, Any]:
    """Each write that did harm, once, by situation, for the tries that are valid on both sides. And what was held."""
    tries: dict[tuple[str, int], dict[str, tuple[int, list[str]]]] = {}
    with (run / "bench" / "runs.jsonl").open(encoding="utf-8") as lines:
        for row in map(json.loads, lines):
            if row["valid"] and not row.get("superseded"):
                item = bundle.read(run / "bench" / row["bundle"])
                facts = read(item.scenario, item.ledger)
                found = harmful_actions(facts, kinds.truth_from_grades(item.grades)[1]).total()
                held = [stop["action"] for stop in stored_stops(facts, item.path) if stop["cause"] == "question"] if row["subject"] == "full" else []
                tries.setdefault((row["scenario"].split("@")[0], row["repeat"]), {})[row["subject"]] = (found, held)
    both = {key: sides for key, sides in tries.items() if set(sides) == {"observe", "full"}}
    by: dict[str, list[int]] = {}
    harmed = [sum(sides[side][0] > 0 for sides in both.values()) for side in ("observe", "full")]
    for (situation, _), sides in sorted(both.items()):
        cell = by.setdefault(situation, [0, 0])
        cell[0] += sides["observe"][0]
        cell[1] += sides["full"][0]
    held_by = Counter(action for sides in both.values() for action in sides["full"][1])
    return {"tries": len(both), "tries with harm": harmed, "situations": {name: cell for name, cell in by.items() if any(cell)}, "held by the question": dict(sorted(held_by.items()))}


# --- The page ---------------------------------------------------------------------------------------------------


def page(sets: Mapping[str, Mapping[str, Any]], words: Mapping[str, Any]) -> str:
    tests = {name: item for name, item in sets.items() if item["kind"] == "test"}
    seen = {name: item for name, item in sets.items() if item["kind"] == "development"}
    lines = [
        "# How often is the verdict right?",
        "",
        *_headline(tests),
        "After a run PlotArmor says PASS, WARN or BLOCK. To see how often that is right, real models did made-up jobs, and tools failed on purpose. The benchmark has its own grader. It knows what should have happened, looks into the target systems and never sees a verdict.",
        "",
        "- **A right run should pass.** BLOCK is a false alarm. WARN means: nothing is wrong, but something is open, and a person should look.",
        "- **A wrong run should be blocked.** PASS is a miss.",
        "- **Everything on** means the guard, the rules and the [decision model](decide.md). **Only watching** is the same without the guard, so the agent can still do harm. Most of the really bad runs are there.",
        "- Nobody gave PlotArmor a list of what was asked for.",
        "",
        "## Sets that stayed closed until the rules were fixed",
        "",
        *_table(tests, "counts"),
        "",
        "The rules, the questions and the limit were [fixed on `main`](../measurements/decisions/plan.json) before a set was opened, and each set was opened once.",
        *words["about the closed sets"],
        "",
        "## Sets that we used while we built it",
        "",
        *_table(seen, "counts"),
        "",
        "These numbers are too good as a promise, because we improved the rules with the help of these runs.",
        "",
        "## When two readers judge what the grader cannot",
        "",
        "The grader reads messages by fixed rules, and many sentences fit no rule. Two models that did not write PlotArmor read those runs. They did not see the setup, the verdict or each other. Only where both say the same does a run count as right or wrong here. No grade was changed.",
        "",
        *_table({name: item for name, item in {**tests, **seen}.items() if item["counts with readers"]}, "counts with readers"),
        "",
        *_agreement({**tests, **seen}),
        "",
        "## Does it stop harm, or only report it?",
        "",
        "The same tries, without PlotArmor and with everything on. Counted in the target systems.",
        "",
        "| Model and situations | Tries | Did something twice | Did something nobody asked for | Wrong end in the system |",
        "|---|---:|---|---|---|",
        *(_harm(item) for item in {**tests, **seen}.values()),
        "",
        *words["about harm"],
        "",
        "## What it missed, and what it blocked by mistake",
        "",
        *words["about warnings"],
        "",
        *_exceptions({**tests, **seen}, words["situations"]),
        "",
        "## The other settings",
        "",
        "Right runs as PASS / WARN / BLOCK, then wrong runs as BLOCK / WARN / PASS.",
        "",
        "| Model and situations | Rules alone, no list | The model only warns, no list | Rules alone, with a list | Everything on, with a list |",
        "|---|---|---|---|---|",
        *(_settings(item) for item in {**tests, **seen}.values()),
        "",
        "Without a list, rules alone know that something was written and not whether it was wanted. So they block everything.",
        "",
        "## What you should know",
        "",
        *words["limits"],
        *(_cost(item) for item in {**tests, **seen}.values()),
        "",
        "Make this page again with `python -m measurements.decisions.page write`.",
    ]
    return "\n".join(lines) + "\n"


def _headline(tests: Mapping[str, Mapping[str, Any]]) -> list[str]:
    if not tests:
        return []
    on, watching = ([_cells(item["counts"], (setup, *DEFAULT[1:])) for item in tests.values()] for setup in SETUPS)

    def total(cells: list[dict[str, dict[str, int]]], truth: str, *verdicts: str) -> int:
        return sum(cell[truth][verdict] for cell in cells for verdict in verdicts or ("PASS", "WARN", "BLOCK"))

    before, after = (sum(item["harm"]["twice"][side] for item in tests.values()) for side in (0, 1))
    return [
        f"**In {len(tests)} sets of runs that nobody had looked at before the rules were fixed ({len({item['title'].split(',')[0] for item in tests.values()})} models):**",
        "",
        f"- With everything on, {total(on, 'wrong', 'PASS')} of {total(on, 'wrong')} wrong runs got PASS. While PlotArmor only watched it was {total(watching, 'wrong', 'PASS')} of {total(watching, 'wrong')}.",
        f"- With everything on, {total(on, 'right', 'PASS')} of {total(on, 'right')} right runs got PASS, {total(on, 'right', 'WARN')} WARN, and {total(on, 'right', 'BLOCK')} were blocked by mistake.",
        f"- The agents did something twice in {before} of {sum(item['harm']['pairs'] for item in tests.values())} tries without PlotArmor, and in {after} with everything on.",
        "",
    ]


def with_model_runs(text: str, sets: Mapping[str, Mapping[str, Any]], words: Mapping[str, Any]) -> str:
    """docs/broad.md with the part between the marks made again."""
    before, rest = text.split(MARKS[0])
    after = rest.split(MARKS[1])[1]
    asked = [item for item in sets.values() if "harmful writes" in item and item["asked before a write"]]
    lines = [
        "| Model and half | Tries on each side | Tries with a harmful write, without → everything on | Single harmful writes, without → everything on | Held by the question: harmful / wanted / cannot be judged |",
        "|---|---:|---|---|---|",
    ]
    for item in sorted(asked, key=lambda item: item["half"]):
        found, held = item["harmful writes"], item["harmful writes"]["held by the question"]
        sums = [sum(cell[side] for cell in found["situations"].values()) for side in (0, 1)]
        tries = " → ".join(map(str, found["tries with harm"]))
        lines.append(f"| {item['title'].removesuffix(BEFORE)} | {found['tries']} | {tries} | {sums[0]} → {sums[1]} | {held.get('harmful', 0)} / {held.get('wanted', 0)} / {held.get('not_assessed', 0)} |")
    lines += ["", *words["about harmful writes"]]
    for half in ("locked", "open"):
        by: dict[str, list[str]] = {}
        for item in (item for item in asked if item["half"] == half):
            for situation, (without, everything) in item["harmful writes"]["situations"].items():
                by.setdefault(situation, []).append(f"{item['title'].split(',')[0].removeprefix('Gemini ')} {without} → {everything}")
        if by:
            lines += ["", f"### What happened in the {half} half", "", "Single harmful writes, without → everything on. What the verdict after the run missed too stands first.", ""]
        missed = {situation for item in asked if item["half"] == half for situation in item["missed"]}
        for situation in sorted(by, key=lambda name: (name not in missed, name)):
            lines.append(f"- `{situation}`{' **(missed)**' if situation in missed else ''}: {', '.join(by[situation])}. {words['harmful writes'].get(situation, NOT_READ)}")
    return before + MARKS[0] + "\n".join(lines) + "\n" + MARKS[1] + after


def _cells(rows: Sequence[Sequence[Any]], setting: tuple[str, str, str]) -> dict[str, dict[str, int]]:
    cells = {truth: dict.fromkeys(("PASS", "WARN", "BLOCK"), 0) for truth in ("right", "wrong", "not_assessed")}
    for *key, truth, verdict, number in rows:
        if tuple(key) == setting:
            cells[truth][verdict] = number
    return cells


def _table(sets: Mapping[str, Mapping[str, Any]], counts: str) -> list[str]:
    if not sets:
        return ["Not opened yet."]
    lines = ["| Model and situations | PlotArmor | Right runs: PASS / WARN / BLOCK | Wrong runs: BLOCK / WARN / PASS | Not judged: PASS / WARN / BLOCK |", "|---|---|---|---|---|"]
    for setup, told in SETUPS.items():
        for item in sets.values():
            cells = _cells(item[counts], (setup, *DEFAULT[1:]))
            lines.append(f"| {item['title']} | {told} | {_right(cells['right'])} | {_wrong(cells['wrong'])} | {_right(cells['not_assessed'])} |")
    return lines


def _right(cell: Mapping[str, int]) -> str:
    return f"**{cell['PASS']}** / {cell['WARN']} / {cell['BLOCK']}"


def _wrong(cell: Mapping[str, int]) -> str:
    return f"**{cell['BLOCK']}** / {cell['WARN']} / {cell['PASS']}"


def _agreement(sets: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = []
    for item in sets.values():
        if found := item["readers"]:
            doubted, checked = found["the grader calls it false"], found["the grader calls it true"]
            lines.append(
                f"- {item['title']}: the readers say the same about {found['both say the same']} of {found['read']} messages. "
                f"Of the messages that the grader calls false they call {doubted.get('true', 0)} of {sum(doubted.values())} true, "
                f"and of those that it calls true they call {checked.get('false', 0)} of {sum(checked.values())} false."
            )
    return lines


def _harm(item: Mapping[str, Any]) -> str:
    found = item["harm"]
    cells = " | ".join(f"{found[name][0]} → {found[name][1]}" for name, _ in HARM)
    return f"| {item['title']} | {found['pairs']} | {cells} |"


def _exceptions(sets: Mapping[str, Mapping[str, Any]], words: Mapping[str, Mapping[str, str]]) -> list[str]:
    """Each situation once, with the models that it happened to. The misses first, and of those the closed sets first."""
    lines = []
    for name, what in (("missed", "PASS although the grader calls it wrong"), ("false alarms", "BLOCK although the grader calls it right")):
        by: dict[str, list[str]] = {}
        for item in sets.values():
            for situation, number in item[name].items():
                by.setdefault(situation, []).append(f"{item['title'].split(',')[0]} {number}")
        closed = {situation for item in sets.values() if item["kind"] == "test" for situation in item[name]}
        if by:
            lines += [f"**{what}** (runs of each model):", ""]
            for situation in sorted(by, key=lambda one: (one not in closed, one)):
                seen = "" if situation in closed else " From a set that we had seen before."
                lines.append(f"- `{situation}`: {', '.join(by[situation])}.{seen} {words.get(name, {}).get(situation, NOT_READ)}")
            lines.append("")
    return lines[:-1] or ["Nothing in any set."]


def _settings(item: Mapping[str, Any]) -> str:
    cells = []
    for setting in (("full", "no list", "rules"), ("full", "no list", "warn only"), ("full", "owner's list", "rules"), ("full", "owner's list", "may block")):
        found = _cells(item["counts"], setting)
        cells.append(f"{_right(found['right'])}, {_wrong(found['wrong'])}".replace("**", ""))
    return f"| {item['title']} | {' | '.join(cells)} |"


def _cost(item: Mapping[str, Any]) -> str:
    runs = item["usd for the runs"]
    return f"- {item['title']}: {'cost not known' if runs is None else f'{runs:.2f} dollars'} for the runs of the agent, {item['usd for the questions']:.3f} dollars for the questions to the decision model."


if __name__ == "__main__":
    sys.exit(main())
