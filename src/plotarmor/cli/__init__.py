"""Command line entry point. The commands and exit codes are in docs/contract.md."""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from plotarmor import __version__, engine, fixtures, server
from plotarmor.contract import ContractError, Run, Verdict


class _InputError(Exception):
    """The command cannot run with this input. The message is the line for stderr."""


def main(argv: Sequence[str] | None = None) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    try:
        return _run(given)
    except Exception as exc:
        # A traceback would exit with 1, and 1 always means that something was judged and is not good.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        print(f"plotarmor: {given[0]}: internal error, nothing is decided: {detail}", file=sys.stderr)
        return 2


def _run(given: Sequence[str]) -> int:
    if given[:1] == ["bench"]:
        # The benchmark has its own commands and options. Imported here: `check` does not need it.
        from plotarmor.bench import command

        return command.main(given[1:])
    args = _parser().parse_args(given)
    try:
        if args.command == "check":
            return _check(args.file, args.sample)
        if args.command == "serve":
            return _serve(args.file, args.host, args.port)
        if args.command == "demo":
            return _demo(args.dir, args.json, args.serve, args.port)
        if args.command == "toolcert":
            return _toolcert(args)
        if args.command == "settle":
            return _settle(args)
        if args.command == "init":
            return _init(args.file)
        if args.command == "assess":
            return _assess(args)
        if args.command == "compare":
            return _compare(args)
        if args.command in ("chaosbench", "stability", "receipts"):
            return _claim(args)
        if args.command == "verify":
            return _verify(args)
        if args.command == "drift":
            return _drift(args)
        if args.command == "passport":
            return _passport(args.file, args.run)
        if args.command == "show":
            return _show(args.dir, args.port, sys.stdout)
    except _InputError as exc:
        print(f"plotarmor: {exc}", file=sys.stderr)
        return 2
    width = max(map(len, fixtures.SAMPLES), default=0)
    for name, title in fixtures.SAMPLES.items():
        print(f"{name:<{width}}  {title}")
    return 0


def _parser() -> argparse.ArgumentParser:
    from plotarmor.contract import FAULT_NAMES

    parser = argparse.ArgumentParser(
        prog="plotarmor", description="Check a recorded AI agent run and show the evidence."
    )
    parser.add_argument("--version", action="version", version=f"plotarmor {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    check = commands.add_parser(
        "check",
        help="check a run and print the result as JSON",
        epilog="Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when the run cannot be checked.",
    )
    source = check.add_mutually_exclusive_group(required=True)
    source.add_argument("file", nargs="?", metavar="FILE", help="a run file, or - for stdin")
    source.add_argument("--sample", metavar="NAME", help="a built-in sample run")

    commands.add_parser("samples", help="list the built-in sample runs")

    demo = commands.add_parser(
        "demo",
        help="show three synthetic failure stories from real local runs",
        description="Run three synthetic stories: a repeated refund, a false done claim, and a retry regression. "
        "It needs no network and no key.",
        epilog="Exit codes: 0 if the proof holds, 1 if it does not, 2 when it could not be judged.",
    )
    demo.add_argument("--json", action="store_true", help="print the result as JSON")
    demo.add_argument(
        "--dir", metavar="DIR", help="keep the evidence here, in a new or empty directory; default: a new temporary one"
    )
    demo.add_argument(
        "--serve", action="store_true", help="also test the agent as before a release, and show all of it as web pages"
    )
    demo.add_argument("--port", type=_port, default=0, help="for --serve; default: a free one")

    commands.add_parser(
        "bench", help="measure harm without PlotArmor and with it, on the same tasks and broken tools", add_help=False
    )

    toolcert = commands.add_parser(
        "toolcert",
        help="call a tool on purpose and check that it does what it declares",
        description="Call a tool on purpose, in a sandbox or a test account, and check that it does what its "
        "definition says: wrong input, repeats, errors, time limits and more. docs/toolcert.md shows how to "
        "test your own tools.",
        epilog="Exit codes: 0 if every tool is certified, 1 if one is not, 2 when the test could not run.",
    )
    toolcert.add_argument(
        "target", nargs="?", metavar="MODULE:NAME", help="your tool or its ToolTest; with MODULE alone, list its tools"
    )
    toolcert.add_argument(
        "--sandbox", metavar="NAME", help="try it on a built-in fake system, such as payments or broken-refund"
    )
    toolcert.add_argument("--tool", metavar="NAME", help="only this tool")
    toolcert.add_argument(
        "--environment", choices=("sandbox", "test"), help="where a tool without a ToolTest runs; it makes real calls"
    )
    toolcert.add_argument("--plan", action="store_true", help="say which calls it would make, and stop")
    toolcert.add_argument("--json", action="store_true", help="print the result and its evidence as JSON")

    settle = commands.add_parser(
        "settle",
        help="say what became of a write that PlotArmor refuses as uncertain",
        description="List the writes in doubt, or settle one after you have looked in the target system. If it "
        "is there, the agent is told from then on that it is done. If it is not, the next call makes it.",
        epilog="Exit codes: 0 when it is done, 2 when nothing was changed.",
    )
    settle.add_argument("file", metavar="FILE", help="the file with the claims, which Armor gets as `actions`")
    settle.add_argument("write", nargs="?", metavar="WRITE", help="its name in the list; without it, print the list")
    found = settle.add_mutually_exclusive_group()
    found.add_argument("--happened", action="store_true", default=None, help="the write is in the target system")
    found.add_argument(
        "--did-not-happen", action="store_false", dest="happened", default=None, help="it is not there, for sure"
    )
    settle.add_argument("--by", metavar="NAME", help="who looked")
    settle.add_argument("--reason", metavar="TEXT", help="how you know it")
    settle.add_argument("--effect-id", metavar="ID", help="the id of the record in the target system")

    init = commands.add_parser(
        "init",
        help="write a file with an agent and tools to put your own in, for `assess`",
        description="Write one commented Python file with a made-up agent and two tools. `plotarmor assess` runs "
        "it as it is. Then put your own agent and tools in, part by part. It asks nothing, and never replaces a "
        "file.",
        epilog="Exit codes: 0 when the file is written, 2 when nothing was written.",
    )
    init.add_argument("file", nargs="?", metavar="FILE", default="plotarmor_agent.py", help="default: %(default)s")

    assess = commands.add_parser(
        "assess",
        help="test a version of an agent and say PASS, WARN or BLOCK",
        description="Test the tools of an agent, run it several times on one task, break its tools on purpose, "
        "check what it said and what it cost, and join all of it into one report. Without --agent it takes "
        "the built-in support agent, which follows a script. The systems are fake, and nothing is paid for.",
        epilog="Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not be decided.",
    )
    assess.add_argument(
        "file", nargs="?", metavar="FILE", help="your own agent with your own tools: a Python file with armor.assessment(...)"
    )
    assess.add_argument(
        "--agent", metavar="MODULE:NAME", help="your AgentAdapter, or a function without arguments that makes one"
    )
    task = assess.add_mutually_exclusive_group()
    task.add_argument("--task", choices=("refund", "email"), default="refund", help="a built-in task; default: refund")
    task.add_argument("--scenario", metavar="FILE", help="your own task, as a scenario in JSON; its faults are not used")
    assess.add_argument("--repeats", type=_repeats, default=5, metavar="N", help="default: %(default)s, at least 2")
    assess.add_argument(
        "--key", metavar="FILE", help="sign the certificate with this key; it is made if the file does not exist"
    )
    assess.add_argument(
        "--dir", metavar="DIR", help="keep all records here, in a new or empty directory; default: a new temporary one"
    )
    form = assess.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true", help="print the report as JSON")
    form.add_argument(
        "--plain", action="store_true", help="print the short report: each way to break a tool, the verdict and the numbers; default in a terminal"
    )
    form.add_argument("--details", action="store_true", help="print the long report; default in a pipe and in CI")
    mode = assess.add_mutually_exclusive_group()
    mode.add_argument("--guard", action="store_true", help="assess the agent with the guard switched on")
    mode.add_argument("--observe", action="store_true", help="assess the agent in observe mode")
    assess.add_argument("--base", metavar="SHA", help="PR review base revision for the result export")
    assess.add_argument("--head", metavar="SHA", help="PR review head revision for the result export")
    assess.add_argument("--serve", action="store_true", help="then show the report as web pages")
    assess.add_argument("--port", type=_port, default=0, help="for --serve; default: a free one")

    compare = commands.add_parser(
        "compare",
        help="compare one agent at two commits with the same injected fault",
        description="Run the same agent and one injected fault in temporary worktrees for two full commits. "
        "The fake system decides right and wrong; agent words do not decide the result.",
        epilog="Exit codes: 0 when no regression is confirmed, 1 for a confirmed regression, 2 when it could not be decided.",
    )
    compare.add_argument("file", nargs="?", metavar="FILE", help="the agent file that `plotarmor assess FILE` takes")
    compare.add_argument("--scenario", metavar="FILE", help="a compare scenario JSON file")
    compare.add_argument("--base", metavar="COMMIT", help="the full base commit, or use the scenario file")
    compare.add_argument("--head", metavar="COMMIT", help="the full head commit, or use the scenario file")
    compare.add_argument("--fault", choices=FAULT_NAMES, help="the injected fault kind")
    compare.add_argument("--tool", help="the write tool to fault; infer it when there is one write tool")
    compare.add_argument("--repeats", type=_runs, metavar="N", help="runs per side; default: 10")
    compare.add_argument("--direction", choices=("regression", "improvement", "no_change"), help="criterion direction")
    compare.add_argument("--head-wrong-at-least", type=_count, metavar="N", help="regression threshold")
    compare.add_argument("--head-right-at-least", type=_count, metavar="N", help="improvement or no-change threshold")
    compare.add_argument("--base-right-at-most", type=_count, metavar="N", help="improvement base threshold")
    compare.add_argument("--expect", action="append", metavar="TOOL=TIMES", help="expected fake-system records")
    compare.add_argument("--scenario-text", help="plain words for what this comparison tries")
    compare.add_argument("--question", help="the question for the result reader")
    compare.add_argument("--right-means", dest="right_means", help="what right means")
    compare.add_argument("--other-means", dest="other_means", help="what other means")
    compare.add_argument("--finding-id", help="the finding id")
    compare.add_argument("--include-wrong-answer", action="store_true", help="include the agent's wrong answer in the public result file")
    compare.add_argument("--id", help="result id; default: the agent file stem")
    compare.add_argument("--output-dir", "--dir", dest="output_dir", metavar="DIR", help="directory for <id>.run_result.json")

    for name, help_text in (
        ("chaosbench", "break the built-in agent's tools and show the fault report"),
        ("stability", "repeat the built-in task and show the stability report"),
        ("receipts", "check the built-in agent's final claims and show the receipts report"),
    ):
        claim = commands.add_parser(
            name,
            help=help_text,
            description=f"Run the built-in synthetic assessment and show only its {name} report. No network or real system is used.",
            epilog="Exit codes: 0 for PASS, 1 for BLOCK, 2 when the assessment could not run.",
        )
        claim.add_argument("--task", choices=("refund", "email"), default="refund", help="a built-in task; default: %(default)s")
        claim.add_argument("--guard", action="store_true", help="run the built-in agent with PlotArmor's guard switched on")
        claim.add_argument("--repeats", type=_repeats, default=5, metavar="N", help="default: %(default)s, at least 2")
        claim.add_argument(
            "--dir", metavar="DIR", help="keep all records here, in a new or empty directory; default: a new temporary one"
        )
        claim.add_argument("--json", action="store_true", help="print the selected claim report as JSON")
    verify = commands.add_parser(
        "verify",
        help="verify a signed certificate in a directory that you own",
        description="Check one signed certificate with the keys and records in one directory. It is for the "
        "owner of that directory: whoever can change the certificate can also change its keys.json. For a "
        "certificate from somebody else, get their keys from them and use verify in the certificate API.",
        epilog="Exit codes: 0 for valid and not_certified, 1 for another answer, 2 when the certificate was "
        "not found or could not be checked.",
    )
    verify.add_argument("dir", metavar="DIR", help="the directory that `plotarmor assess` filled")
    verify.add_argument("certificate_id", metavar="CERTIFICATE_ID", help="the id of the certificate to verify")

    drift = commands.add_parser(
        "drift",
        help="compare what runs in production with its certificate",
        description="Compare the production runs in an event file with the signed certificate in a directory: "
        "version, model, prompt, configuration, tools, side effects, and each behavior with a limit. "
        "It stores each report in the directory.",
        epilog="Exit codes: 0 if everything is as it was tested, 1 if something drifted, is not known, or has no "
        "usable certificate, 2 when nothing could be compared.",
    )
    drift.add_argument("dir", metavar="DIR", help="the directory that `plotarmor assess --key FILE` filled")
    drift.add_argument("events", metavar="EVENTS", help="the file that Armor gets as `events` in production")
    drift.add_argument("--days", type=_days, default=7, metavar="N", help="runs of the last N days; default: %(default)s")
    drift.add_argument("--json", action="store_true", help="print the full reports as JSON")

    passport = commands.add_parser(
        "passport", help="say what one recorded run shows in plain words"
    )
    passport.add_argument("file", metavar="FILE", help="the event file that Armor gets")
    passport.add_argument("run", nargs="?", metavar="RUN", help="the run id; default: the newest run")

    show = commands.add_parser("show", help="show the records of an assessment or a demo as web pages")
    show.add_argument("dir", metavar="DIR", help="the directory that `plotarmor assess` or `plotarmor demo` filled")
    show.add_argument("--port", type=_port, default=0, help="default: a free one")

    serve = commands.add_parser("serve", help="open the local UI")
    serve.add_argument("file", nargs="?", metavar="FILE", help="a run file to show with the samples")
    serve.add_argument("--host", default="127.0.0.1", help="default: %(default)s")
    serve.add_argument(
        "--port", type=_port, default=8765, help="default: %(default)s; 0 picks a free port"
    )
    return parser


def _port(text: str) -> int:
    if not (text.isascii() and text.isdigit() and len(text) <= 5 and int(text) <= 65535):
        raise argparse.ArgumentTypeError("must be a whole number from 0 to 65535")
    return int(text)


def _repeats(text: str) -> int:
    if not (text.isascii() and text.isdigit() and 2 <= int(text) <= 1000):
        raise argparse.ArgumentTypeError("must be a whole number from 2 to 1000")
    return int(text)


def _runs(text: str) -> int:
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 1000):
        raise argparse.ArgumentTypeError("must be a whole number from 1 to 1000")
    return int(text)


def _count(text: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise argparse.ArgumentTypeError("must be a whole number from 0")
    return int(text)


def _days(text: str) -> int:
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 3650):
        raise argparse.ArgumentTypeError("must be a whole number from 1 to 3650")
    return int(text)


def _check(file: str | None, sample: str | None) -> int:
    name = f"sample {sample!r}" if file is None else file
    run = None if file is None else _read_file(file)
    if run is None and sample not in fixtures.SAMPLES:
        raise _InputError(f"{name}: no such sample; choose from {', '.join(fixtures.SAMPLES)}")
    try:
        if run is None:
            run = fixtures.load_sample(str(sample))
        result = engine.check_run(run)
        # ASCII output is valid JSON and prints the same in every locale.
        text = json.dumps(result.to_dict(), indent=2, allow_nan=False)
    except Exception as exc:
        # A traceback would exit with 1, which a CI job would read as BLOCK.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"{name}: internal error, the run was not checked: {detail}") from exc
    print(text)
    return 1 if result.verdict is Verdict.BLOCK else 0


def _demo(directory: str | None, as_json: bool, serve: bool, port: int) -> int:
    # Imported here: `check` does not need the agent, the sandbox and the stores.
    from plotarmor.cli import demo

    if serve:
        from plotarmor.cli import show

        if not show.built():
            raise _InputError(_NO_PAGES)  # before the work, and not after it
    directory = directory or tempfile.mkdtemp(prefix="plotarmor-demo-")
    try:
        code, text = demo.main(directory, as_json, _tell if serve else None)
    except (demo.ProofError, demo.DifferentInputs) as exc:
        raise _InputError(f"demo: nothing is proven. {exc}") from exc
    except OSError as exc:
        raise _InputError(f"demo: {exc.filename or directory}: {exc.strerror or exc}") from exc
    except Exception as exc:
        # A traceback would exit with 1, which says that the proof was judged and does not hold.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"demo: internal error, nothing is proven: {detail}") from exc
    print(text, flush=True)
    if serve:
        # With --json, stdout holds the result and nothing else.
        _show(directory, port, sys.stderr if as_json else sys.stdout, "demo")
    return code


def _tell(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _toolcert(args: argparse.Namespace) -> int:
    from plotarmor.cli import toolcert

    try:
        return toolcert.main(
            args.target,
            args.sandbox,
            environment=args.environment,
            only=args.tool,
            plan=args.plan,
            as_json=args.json,
        )
    except (toolcert.TargetError, ValueError, TypeError) as exc:
        raise _InputError(f"toolcert: {exc}") from exc
    except Exception as exc:
        # A traceback would exit with 1, which says that a tool was tested and is not certified.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"toolcert: internal error, nothing is certified: {detail}") from exc


def _settle(args: argparse.Namespace) -> int:
    from plotarmor.cli import settle
    from plotarmor.shield import ActionStoreError, CannotSettle

    try:
        return settle.main(
            args.file,
            args.write,
            happened=args.happened,
            person=args.by,
            reason=args.reason,
            effect_id=args.effect_id,
        )
    except (ActionStoreError, CannotSettle) as exc:
        raise _InputError(f"settle: {exc}") from exc
    except OSError as exc:
        raise _InputError(f"settle: {args.file}: {exc.strerror or exc}") from exc


def _init(file: str) -> int:
    from plotarmor.cli import init

    try:
        return init.main(file)
    except init.CannotInit as exc:
        raise _InputError(f"init: {exc}") from exc
    except OSError as exc:
        raise _InputError(f"init: {file}: {exc.strerror or exc}") from exc


def _assess(args: argparse.Namespace) -> int:
    from plotarmor.certificate import LocalKey, SigningKeyError
    from plotarmor.cli import assess, plain, show, target
    from plotarmor.cli.tasks import TASKS

    # Scripts read the long report, so only a person at a terminal gets the short one without asking.
    person = sys.stdout.isatty() and "CI" not in os.environ
    story = plain.Plain() if args.plain or (person and not args.details and not args.json) else None
    if args.serve and not show.built():
        raise _InputError(_NO_PAGES)  # before the work, and not after it
    if (args.base is None) != (args.head is None):
        raise _InputError("assess: --base and --head must be given together")
    if args.file is not None and (args.agent or args.scenario or args.task != "refund"):
        raise _InputError("assess: FILE brings its own agent and task. Leave out --agent, --task and --scenario")
    if story is not None:
        story.opens()

    def tell(line: str) -> None:
        if story is None:
            print(line, file=sys.stderr, flush=True)
        else:
            story.tells(line)

    try:
        key = None
        forced_mode = "guard" if args.guard else "observe" if args.observe else None
        if args.key is not None:
            key = LocalKey.load(args.key) if Path(args.key).expanduser().exists() else LocalKey.create(args.key)
        own = None
        if args.file is not None:
            from plotarmor.cli.own import OwnJob

            own = OwnJob(args.file, forced_mode, args.repeats, tell)
        effective_guard = own.mode.value == "guard" if own is not None else args.guard
        if story is not None:
            story.full = not effective_guard
        mode_source = (
            own.mode_source
            if own is not None
            else "--guard" if args.guard else "--observe" if args.observe else "default"
        )
        done = assess.assess(
            args.dir or tempfile.mkdtemp(prefix="plotarmor-assess-"),
            agent=TASKS[args.task].agent if args.agent is None else target.agent(args.agent),
            scenario=TASKS[args.task].scenario() if args.scenario is None else target.scenario(args.scenario),
            own=own,
            guard=effective_guard,
            repeats=args.repeats,
            key=key,
            tell=tell,
            base=args.base,
            head=args.head,
            mode_source=mode_source,
            watch=story,
        )
        said = assess.to_text(done, args.json) if story is None else story.closing(done)
    except OSError as exc:
        raise _InputError(f"assess: {exc.filename or args.dir}: {exc.strerror or exc}") from exc
    except (ContractError, SigningKeyError, target.TargetError, ValueError, TypeError) as exc:
        raise _InputError(f"assess: {exc}") from exc
    except Exception as exc:
        # A traceback would exit with 1, which says that the agent was assessed and is blocked.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"assess: internal error, nothing is decided: {detail}") from exc
    finally:
        if story is not None:
            story.stop()
    print(said, flush=True)
    if args.serve:
        # With --json, stdout holds the report and nothing else.
        _show(str(done.directory), args.port, sys.stderr, f"results/{done.assessment.assessment_id}")
    return assess.exit_code(done)


def _compare(args: argparse.Namespace) -> int:
    from plotarmor.cli import compare, compare_result

    try:
        record, path = compare.run(
            args.file,
            base=args.base,
            head=args.head,
            fault=args.fault,
            tool=args.tool,
            repeats=args.repeats,
            identifier=args.id,
            output_dir=args.output_dir,
            direction=args.direction,
            head_wrong_at_least=args.head_wrong_at_least,
            head_right_at_least=args.head_right_at_least,
            base_right_at_most=args.base_right_at_most,
            scenario=args.scenario,
            scenario_text=args.scenario_text,
            question=args.question,
            right_means=args.right_means,
            other_means=args.other_means,
            finding_id=args.finding_id,
            include_wrong_answer=args.include_wrong_answer,
            expect=args.expect,
        )
    except KeyboardInterrupt:
        raise _InputError("compare: stopped. Temporary worktrees were removed; no result was written") from None
    except (compare.CompareError, OSError, ValueError, TypeError) as exc:
        raise _InputError(f"compare: {exc}") from exc
    print(compare_result.text(record, path), flush=True)
    if record["outcome"] in ("inconclusive", "not_assessed"):
        return 2
    return 1 if record["outcome"] == "confirmed" and record["direction"] == "regression" else 0


def _claim(args: argparse.Namespace) -> int:
    from plotarmor.cli import claims

    try:
        return claims.main(
            args.command,
            directory=args.dir,
            task=args.task,
            guard=args.guard,
            repeats=args.repeats,
            as_json=args.json,
            tell=lambda line: print(line, file=sys.stderr, flush=True),
        )
    except OSError as exc:
        raise _InputError(f"{args.command}: {exc.filename or args.dir}: {exc.strerror or exc}") from exc
    except (claims.ClaimCommandError, ContractError, ValueError, TypeError) as exc:
        raise _InputError(f"{args.command}: {exc}") from exc
    except Exception as exc:
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"{args.command}: internal error, nothing is decided: {detail}") from exc


def _verify(args: argparse.Namespace) -> int:
    from plotarmor.cli import assess
    from plotarmor.schema import VerificationState

    if not Path(args.dir).is_dir():
        raise _InputError(
            f"verify: {args.dir}: no such directory. Give the directory that `plotarmor assess --dir DIR` filled"
        )
    try:
        answer = assess.verify(args.dir, args.certificate_id)
    except OSError as exc:
        raise _InputError(f"verify: {exc.filename or args.dir}: {exc.strerror or exc}") from exc
    except ContractError as exc:
        raise _InputError(f"verify: {exc}") from exc
    except Exception as exc:
        # A traceback would exit with 1, which says that the certificate was checked and is not valid.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"verify: internal error, the certificate was not checked: {detail}") from exc
    if answer is None:
        raise _InputError(
            f"verify: {args.dir}: there is no certificate {args.certificate_id}. Check the directory and the id"
        )
    if answer.state is VerificationState.NOT_CHECKED:
        raise _InputError(f"verify: {answer.state.value}: {answer.reason}")
    print(f"{answer.state.value}: {answer.reason}")
    return 0 if answer.usable else 1


def _drift(args: argparse.Namespace) -> int:
    import sqlite3

    from plotarmor.cli import drift
    from plotarmor.cli.records import Unreadable

    try:
        now_ms = time.time_ns() // 1_000_000
        return drift.main(args.dir, args.events, days=args.days, as_json=args.json, now_ms=now_ms)
    except (drift.CannotCompare, Unreadable, ContractError) as exc:
        raise _InputError(f"drift: {exc}") from exc
    except OSError as exc:
        raise _InputError(f"drift: {exc.filename or args.events}: {exc.strerror or exc}") from exc
    except sqlite3.Error as exc:
        raise _InputError(f"drift: {args.events} cannot be read as an event file of PlotArmor: {exc}") from exc
    except Exception as exc:
        # A traceback would exit with 1, which says that something drifted.
        detail = " ".join(f"{type(exc).__name__}: {exc}".split())
        raise _InputError(f"drift: internal error, nothing was compared: {detail}") from exc


_NO_PAGES = "the web pages are not built yet. Run once: cd web && npm ci && npm run build"


def _passport(file: str, run_id: str | None) -> int:
    from plotarmor.cli import passport

    try:
        return passport.main(file, run_id)
    except (passport.CannotShow, ContractError) as exc:
        raise _InputError(f"passport: {exc}") from exc
    except OSError as exc:
        raise _InputError(f"passport: {file}: {exc.strerror or exc}") from exc


def _show(directory: str, port: int, out: TextIO, page: str = "") -> int:
    from plotarmor.cli import show

    if not (Path(directory) / "records").is_dir():
        raise _InputError(f"show: {directory} holds no records. `plotarmor assess --dir DIR` makes them")
    if not show.built():
        raise _InputError(_NO_PAGES)
    if not page:  # `assess --serve` has just printed the whole report
        try:
            page = show.newest_page(directory)
            print(show.newest_text(directory), end="", file=out)
        except Exception:  # noqa: BLE001 - the pages open all the same, and say what is wrong
            page = ""
            print("The newest report cannot be read. The page says why.", file=out)
    try:
        httpd = show.create_server(directory, port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise _InputError(f"show: port {port} is in use. Leave out --port for a free one, or give another") from exc
        raise _InputError(f"show: {exc.strerror or exc}") from exc
    except ContractError as exc:
        raise _InputError(f"show: {exc}") from exc
    with httpd:
        try:
            print(f"Open http://127.0.0.1:{httpd.server_address[1]}/{page} (Ctrl-C to stop)", file=out, flush=True)
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.", file=out)
    return 0


def _read_file(file: str) -> Run:
    name = "stdin" if file == "-" else file
    try:
        raw = sys.stdin.buffer.read() if file == "-" else Path(file).read_bytes()
        return server.parse_run(raw)
    except OSError as exc:
        raise _InputError(f"{name}: {exc.strerror or exc}") from exc
    except ContractError as exc:
        raise _InputError(f"{name}: {exc}") from exc


def _serve(file: str | None, host: str, port: int) -> int:
    run = None if file is None else _read_file(file)
    try:
        httpd = server.create_server(host, port, run)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            reason = f"port {port} on {host} is already in use; choose another with --port"
        else:
            reason = f"cannot listen on {host} port {port}: {exc.strerror or exc}"
        raise _InputError(reason) from exc
    with httpd:
        address, bound_port = str(httpd.server_address[0]), httpd.server_address[1]
        if not server.is_loopback(address):
            print(
                f"plotarmor: warning: {address} is not a loopback address and the UI has no login. "
                "Anyone who can reach it, and any web page open on this computer, may read these runs.",
                file=sys.stderr,
            )
        shown = f"[{address}]" if ":" in address else address
        try:
            print(f"PlotArmor is running at http://{shown}:{bound_port}/ (Ctrl-C to stop)", flush=True)
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")
    return 0
