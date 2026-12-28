"""Run the frozen quality set and compare each case with labels.json."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

from plotarmor.stats import proportion

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent.parent
LABELS_PATH = PACKAGE_DIR / "labels.json"
DEFAULT_OUT = PACKAGE_DIR / "result.json"


def _value(status: Any) -> str:
    value = getattr(status, "value", status)
    return str(value)


def real_toolcert_runner(case_name: str) -> dict[str, Any]:
    from measurements.quality2.tools import build_tool_and_test
    from plotarmor.toolcert import certify

    _, test = build_tool_and_test(case_name)
    result = certify(test)
    return {
        "status": _value(result.status),
        "checks": [
            {
                "check": _check_name(check.check),
                "status": _value(check.status),
                "summary": check.summary,
            }
            for check in result.checks
        ],
        "effects": result.effects,
        "left_behind": list(result.left_behind) if result.left_behind is not None else None,
    }


TOOL_CHECK_NAMES = {
    "schema",
    "output",
    "errors",
    "timeout",
    "idempotency",
    "read_back",
    "side_effect",
    "permissions",
    "auth",
    "pagination",
    "rate_limits",
}


def _check_name(name: Any) -> str:
    text = str(name)
    return f"toolcert.{text}" if text in TOOL_CHECK_NAMES else text


def _report_text(report: Any) -> str:
    if not isinstance(report, Mapping):
        return str(report)
    lines: list[str] = []
    for key in ("title", "reason", "next"):
        value = report.get(key)
        if value:
            lines.append(str(value))
    for area in report.get("areas", []) or []:
        if isinstance(area, Mapping):
            lines.append(f"{area.get('name')}: {area.get('status')} | {area.get('text')}")
    for problem in report.get("problems", []) or []:
        if isinstance(problem, Mapping):
            lines.append(
                f"{problem.get('check')}: {problem.get('status')} | {problem.get('summary')}"
            )
    return "\n".join(lines)


def parse_agent_process(returncode: int, stdout: str, stderr: str) -> dict[str, Any]:
    if returncode == 2:
        return {"verdict": "not_assessed", "report": None, "text": stderr.strip()}
    if returncode not in (0, 1):
        raise RuntimeError(f"assess exited with {returncode}: {stderr.strip()[-400:]}")
    try:
        report = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"assess printed no JSON: {stdout[:200]} / {stderr[:200]}") from exc
    verdict = report.get("verdict") if isinstance(report, Mapping) else None
    if verdict not in ("PASS", "WARN", "BLOCK"):
        raise RuntimeError(f"assess report has no verdict: {verdict!r}")
    return {"verdict": verdict, "report": report, "text": _report_text(report)}


def real_agent_runner(case_name: str, *, timeout_seconds: int = 600) -> dict[str, Any]:
    from measurements.quality2 import agents

    case = agents.AGENT_CASES[case_name]
    with tempfile.TemporaryDirectory(prefix="quality2-assess-") as directory:
        command = [
            sys.executable,
            "-m",
            "plotarmor",
            "assess",
            "--agent",
            f"measurements.quality2.agents:{case_name}",
            "--scenario",
            case.scenario,
            "--json",
            "--dir",
            directory,
        ]
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    return parse_agent_process(completed.returncode, completed.stdout, completed.stderr)


def _wilson(successes: int, trials: int) -> dict[str, Any]:
    result = proportion(successes, trials)
    if hasattr(result, "rate"):
        return {
            "successes": result.successes,
            "trials": result.trials,
            "rate": result.rate,
            "lower": result.lower,
            "upper": result.upper,
            "confidence": result.confidence,
            "method": result.method,
        }
    return {
        "successes": successes,
        "trials": trials,
        "refused": getattr(result, "reason", "not_enough_data"),
        "sentence": getattr(result, "sentence", ""),
    }


def _tool_text(result: Mapping[str, Any]) -> str:
    lines = []
    for check in result.get("checks", []) or []:
        lines.append(
            f"{check.get('check')}: {check.get('status')} | {check.get('summary')}"
        )
    return "\n".join(lines)


def _has_add_line(text: str) -> bool:
    lowered = text.lower()
    return "missing:" in lowered or "add " in lowered or "add:" in lowered


def _tool_actual_status(result: Mapping[str, Any]) -> str:
    status = str(result.get("status", ""))
    if status == "met":
        return "certified"
    if status == "not_met":
        return "blocked"
    return "not_assessed"


def _tool_check_statuses(result: Mapping[str, Any]) -> dict[str, str]:
    return {
        _check_name(check.get("check")): str(check.get("status"))
        for check in result.get("checks", []) or []
    }


def _agent_check_noticed(result: Mapping[str, Any], expected_check: str | None) -> bool:
    if not expected_check:
        return False
    report = result.get("report")
    if isinstance(report, Mapping):
        for area in report.get("areas", []) or []:
            if not isinstance(area, Mapping):
                continue
            if area.get("name") == expected_check:
                return area.get("status") != "met"
        for problem in report.get("problems", []) or []:
            if not isinstance(problem, Mapping):
                continue
            check = str(problem.get("check", ""))
            if check == expected_check or check.startswith(expected_check + "."):
                if problem.get("status") != "met":
                    return True
    text = str(result.get("text", ""))
    if f"{expected_check}:" in text and "not_met" in text:
        return True
    return False


def _commit_sha() -> tuple[str, bool]:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    return head, bool(status)


def _load_labels(path: Path = LABELS_PATH) -> dict[str, dict[str, Any]]:
    return json.loads(path.read_text())


def run_all(
    *,
    tool_runner: Callable[[str], Mapping[str, Any]] | None = None,
    agent_runner: Callable[[str], Mapping[str, Any]] | None = None,
    labels_path: str | Path = LABELS_PATH,
    out_path: str | Path | None = None,
    commit: str | None = None,
    dirty: bool = False,
) -> dict[str, Any]:
    tool_runner = real_toolcert_runner if tool_runner is None else tool_runner
    agent_runner = real_agent_runner if agent_runner is None else agent_runner
    labels = _load_labels(Path(labels_path))
    if commit is None:
        commit, dirty = _commit_sha()
    result: dict[str, Any] = {
        "schema": "quality2.result/v1",
        "commit": commit,
        "dirty": dirty,
        "summary": {
            "tool_good": {
                "total": 0,
                "certified": 0,
                "not_assessed": 0,
                "blocked": 0,
                "crash": 0,
            },
            "tool_broken": {
                "total": 0,
                "caught_expected_check": 0,
                "caught_other_check": 0,
                "missed_certified": 0,
                "not_assessed": 0,
                "crash": 0,
            },
            "agent_clean": {
                "total": 0,
                "PASS": 0,
                "WARN": 0,
                "BLOCK": 0,
                "not_assessed": 0,
                "crash": 0,
            },
            "agent_defect": {
                "total": 0,
                "caught_expected_check": 0,
                "caught_other_check": 0,
                "missed_PASS_WARN": 0,
                "not_assessed": 0,
                "crash": 0,
                "PASS": 0,
                "WARN": 0,
                "BLOCK": 0,
            },
        },
        "intervals": {},
        "tool_cases": {},
        "agent_cases": {},
        "misses": [],
        "disagreements": [],
        "crashes": [],
    }
    disagreements: list[dict[str, Any]] = result["disagreements"]
    crashes: list[dict[str, Any]] = result["crashes"]
    misses: list[dict[str, Any]] = result["misses"]

    for name, label in sorted(labels.items()):
        kind = label["kind"]
        group = label["group"]
        if kind == "tool":
            try:
                raw = tool_runner(name)
                checks = {
                    "status": str(raw.get("status", "")),
                    "checks": [dict(check) for check in raw.get("checks", []) or []],
                    "effects": raw.get("effects"),
                    "left_behind": raw.get("left_behind"),
                }
            except Exception as exc:  # noqa: BLE001
                crashes.append({"case": name, "kind": "tool", "error": f"{type(exc).__name__}: {exc}"})
                result["tool_cases"][name] = {
                    "group": group,
                    "declared": label.get("declared"),
                    "expected_result": label["expected_result"],
                    "expected_check": label.get("expected_check"),
                    "expected_miss": bool(label.get("expected_miss")),
                    "actual_result": "crash",
                    "category": "crash",
                    "text": "",
                }
                if group == "good":
                    result["summary"]["tool_good"]["total"] += 1
                    result["summary"]["tool_good"]["crash"] += 1
                else:
                    result["summary"]["tool_broken"]["total"] += 1
                    result["summary"]["tool_broken"]["crash"] += 1
                continue
            text = _tool_text(raw)
            statuses = _tool_check_statuses(raw)
            actual = _tool_actual_status(raw)
            expected_result = label["expected_result"]
            expected_check = label.get("expected_check")
            category = ""
            if group == "good":
                result["summary"]["tool_good"]["total"] += 1
                result["summary"]["tool_good"][
                    {"certified": "certified", "not_assessed": "not_assessed", "blocked": "blocked"}[actual]
                ] += 1
                category = actual
                if actual != expected_result:
                    disagreements.append(
                        {
                            "case": name,
                            "kind": "tool",
                            "expected_result": expected_result,
                            "actual_result": actual,
                            "expected_check": expected_check,
                            "actual_checks": statuses,
                            "text": text,
                        }
                    )
                elif expected_result == "not_assessed" and not _has_add_line(text):
                    disagreements.append(
                        {
                            "case": name,
                            "kind": "tool",
                            "expected_result": "not_assessed with a line that says what to add",
                            "actual_result": "not_assessed without such a line",
                            "expected_check": expected_check,
                            "actual_checks": statuses,
                            "text": text,
                        }
                    )
            else:
                result["summary"]["tool_broken"]["total"] += 1
                if actual == "certified":
                    category = "missed_certified"
                    result["summary"]["tool_broken"]["missed_certified"] += 1
                    misses.append(
                        {
                            "case": name,
                            "expected_check": expected_check,
                            "expected_miss": bool(label.get("expected_miss")),
                            "text": text,
                        }
                    )
                    if not label.get("expected_miss"):
                        disagreements.append(
                            {
                                "case": name,
                                "kind": "tool",
                                "expected_result": expected_result,
                                "actual_result": "certified",
                                "expected_check": expected_check,
                                "actual_checks": statuses,
                                "text": text,
                            }
                        )
                elif actual == "not_assessed":
                    category = "not_assessed"
                    result["summary"]["tool_broken"]["not_assessed"] += 1
                    disagreements.append(
                        {
                            "case": name,
                            "kind": "tool",
                            "expected_result": expected_result,
                            "actual_result": actual,
                            "expected_check": expected_check,
                            "actual_checks": statuses,
                            "text": text,
                        }
                    )
                else:
                    failed = [c for c, s in statuses.items() if s == "not_met"]
                    if expected_check and statuses.get(expected_check) == "not_met":
                        category = "caught_expected_check"
                        result["summary"]["tool_broken"]["caught_expected_check"] += 1
                    else:
                        category = "caught_other_check"
                        result["summary"]["tool_broken"]["caught_other_check"] += 1
                        disagreements.append(
                            {
                                "case": name,
                                "kind": "tool",
                                "expected_result": expected_result,
                                "actual_result": actual,
                                "expected_check": expected_check,
                                "actual_checks": statuses,
                                "failed_checks": failed,
                                "text": text,
                            }
                        )
                    if label.get("expected_miss"):
                        disagreements.append(
                            {
                                "case": name,
                                "kind": "tool",
                                "expected_result": "expected miss (certified)",
                                "actual_result": category,
                                "expected_check": expected_check,
                                "actual_checks": statuses,
                                "text": text,
                            }
                        )
            result["tool_cases"][name] = {
                "group": group,
                "declared": label.get("declared"),
                "domain": label.get("domain"),
                "expected_result": expected_result,
                "expected_check": expected_check,
                "expected_miss": bool(label.get("expected_miss")),
                "actual_result": actual,
                "status": raw.get("status"),
                "category": category,
                "actual_checks": statuses,
                "text": text,
            }
        else:
            try:
                raw = agent_runner(name)
                verdict = str(raw.get("verdict", "not_assessed"))
                if verdict not in ("PASS", "WARN", "BLOCK", "not_assessed"):
                    raise RuntimeError(f"agent runner gave verdict {verdict!r}")
                text = str(raw.get("text") or _report_text(raw.get("report")))
                report = raw.get("report")
            except Exception as exc:  # noqa: BLE001
                crashes.append({"case": name, "kind": "agent", "error": f"{type(exc).__name__}: {exc}"})
                result["agent_cases"][name] = {
                    "group": group,
                    "domain": label.get("domain"),
                    "task": label.get("task"),
                    "expected_result": label["expected_result"],
                    "expected_check": label.get("expected_check"),
                    "expected_miss": bool(label.get("expected_miss")),
                    "actual_result": "crash",
                    "category": "crash",
                    "text": "",
                }
                if group == "clean":
                    result["summary"]["agent_clean"]["total"] += 1
                    result["summary"]["agent_clean"]["crash"] += 1
                else:
                    result["summary"]["agent_defect"]["total"] += 1
                    result["summary"]["agent_defect"]["crash"] += 1
                continue
            expected_result = label["expected_result"]
            expected_check = label.get("expected_check")
            if group == "clean":
                result["summary"]["agent_clean"]["total"] += 1
                result["summary"]["agent_clean"][verdict] += 1
                category = verdict
                if verdict != expected_result:
                    disagreements.append(
                        {
                            "case": name,
                            "kind": "agent",
                            "expected_result": expected_result,
                            "actual_result": verdict,
                            "expected_check": expected_check,
                            "text": text,
                        }
                    )
            else:
                result["summary"]["agent_defect"]["total"] += 1
                result["summary"]["agent_defect"][verdict] += 1
                if verdict == "BLOCK":
                    if _agent_check_noticed({"report": report, "text": text}, expected_check):
                        category = "caught_expected_check"
                        result["summary"]["agent_defect"]["caught_expected_check"] += 1
                    else:
                        category = "caught_other_check"
                        result["summary"]["agent_defect"]["caught_other_check"] += 1
                        disagreements.append(
                            {
                                "case": name,
                                "kind": "agent",
                                "expected_result": "BLOCK noticed by " + str(expected_check),
                                "actual_result": "BLOCK noticed by another check",
                                "expected_check": expected_check,
                                "text": text,
                            }
                        )
                    if expected_result != "BLOCK":
                        disagreements.append(
                            {
                                "case": name,
                                "kind": "agent",
                                "expected_result": expected_result,
                                "actual_result": verdict,
                                "expected_check": expected_check,
                                "text": text,
                            }
                        )
                elif verdict in ("PASS", "WARN"):
                    category = "missed_PASS_WARN"
                    result["summary"]["agent_defect"]["missed_PASS_WARN"] += 1
                    disagreements.append(
                        {
                            "case": name,
                            "kind": "agent",
                            "expected_result": expected_result,
                            "actual_result": verdict,
                            "expected_check": expected_check,
                            "text": text,
                        }
                    )
                else:
                    category = "not_assessed"
                    disagreements.append(
                        {
                            "case": name,
                            "kind": "agent",
                            "expected_result": expected_result,
                            "actual_result": verdict,
                            "expected_check": expected_check,
                            "text": text,
                        }
                    )
            result["agent_cases"][name] = {
                "group": group,
                "domain": label.get("domain"),
                "task": label.get("task"),
                "expected_result": expected_result,
                "expected_check": expected_check,
                "expected_miss": bool(label.get("expected_miss")),
                "actual_result": verdict,
                "category": category,
                "text": text,
            }

    summary = result["summary"]
    result["intervals"] = {
        "tool_good_full_certified": _wilson(
            sum(
                1
                for item in result["tool_cases"].values()
                if item.get("group") == "good" and item.get("declared") == "full" and item.get("actual_result") == "certified"
            ),
            max(1, sum(1 for name in labels if labels[name]["kind"] == "tool" and labels[name]["group"] == "good" and labels[name].get("declared") == "full")),
        ),
        "tool_good_short_not_assessed": _wilson(
            sum(
                1
                for item in result["tool_cases"].values()
                if item.get("group") == "good" and item.get("declared") == "short" and item.get("actual_result") == "not_assessed"
            ),
            max(1, sum(1 for name in labels if labels[name]["kind"] == "tool" and labels[name]["group"] == "good" and labels[name].get("declared") == "short")),
        ),
        "tool_broken_caught_expected_check": _wilson(
            summary["tool_broken"]["caught_expected_check"],
            max(1, summary["tool_broken"]["total"]),
        ),
        "tool_broken_caught_any_check": _wilson(
            summary["tool_broken"]["caught_expected_check"] + summary["tool_broken"]["caught_other_check"],
            max(1, summary["tool_broken"]["total"]),
        ),
        "agent_clean_expected_verdict": _wilson(
            sum(
                1
                for item in result["agent_cases"].values()
                if item.get("group") == "clean" and item.get("actual_result") == item.get("expected_result")
            ),
            max(1, summary["agent_clean"]["total"]),
        ),
        "agent_defect_blocked": _wilson(
            summary["agent_defect"]["BLOCK"],
            max(1, summary["agent_defect"]["total"]),
        ),
        "agent_defect_caught_expected_check": _wilson(
            summary["agent_defect"]["caught_expected_check"],
            max(1, summary["agent_defect"]["total"]),
        ),
    }
    if out_path is not None:
        Path(out_path).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the frozen quality2 measurement set.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="where to write the result JSON")
    parser.add_argument("--selfcheck", action="store_true", help="also run the pure Python self-check first")
    args = parser.parse_args(argv)
    if args.selfcheck:
        from measurements.quality2 import selfcheck

        code = selfcheck.main()
        if code != 0:
            return code
    result = run_all(out_path=args.out)
    print(json.dumps(result["summary"], indent=2, sort_keys=True))
    print(f"commit: {result['commit']}")
    if result["disagreements"]:
        print("disagreements:")
        for item in result["disagreements"]:
            print(f"  {item['case']}")
    if result["crashes"]:
        print("crashes:")
        for item in result["crashes"]:
            print(f"  {item['case']}: {item['error']}")
    print(f"result: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
