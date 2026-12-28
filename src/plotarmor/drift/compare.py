"""The running agent against its certificate or baseline: identity, tools, side effects and behavior.

A difference is drift. A part that one side did not report is `not_assessed`, never "no drift".
"""

from __future__ import annotations

from collections.abc import Sequence

from plotarmor.contract import Status
from plotarmor.drift.behavior import SHOWN, ObservedRun, behavior_checks
from plotarmor.schema import (
    AgentVersion,
    Certificate,
    Check,
    ContractError,
    DriftReport,
    EffectsRead,
    EvidenceRef,
    Plane,
    RunStarted,
    ToolAdded,
    ToolDef,
    Window,
)
from plotarmor.schema.results import named

# Check, subject, field of AgentVersion, words.
_IDENTITY = (
    ("drift.version", None, "version", "agent version"),
    ("drift.model", None, "model", "model"),
    ("drift.model", "provider", "provider", "model provider"),
    ("drift.prompt", None, "prompt_sha256", "prompt"),
    ("drift.config", None, "config_sha256", "configuration"),
)


def compare(
    certificate: Certificate,
    running: AgentVersion,
    runs: Sequence[ObservedRun],
    window: Window,
) -> DriftReport:
    """`runs` are those of the window that nobody else started, for one version of the agent.
    `certificate` is one that `certificate.resolve` found and opened."""
    about = certificate.assessment
    if running.name != about.agent.name:
        raise ContractError("certificate", "is for another agent")
    for run in runs:
        if not run.events or not isinstance(run.events[0].body, RunStarted):
            raise ContractError("runs", "need the start of each run")
        context = run.start.context
        if (context.org_id, context.project_id) != (about.org_id, about.project_id):
            raise ContractError("runs", "are not from the project of the certificate")
        if (context.agent.name, context.agent.version) != (running.name, running.version):
            raise ContractError("runs", f"{context.run_id} is from another agent version")
        if context.plane is not Plane.PRODUCTION:
            raise ContractError("runs", f"{context.run_id} is not a production run")
        at_ms = run.events[0].at_ms
        if at_ms is None or not window.from_ms <= at_ms < window.to_ms:
            raise ContractError("runs", f"{context.run_id} did not start in the window")
        if any((event.org_id, event.project_id) != (about.org_id, about.project_id) for event in run.events):
            raise ContractError("runs", "are not from the project of the certificate")
        if run.result is not None and run.result.run_id != context.run_id:
            raise ContractError("runs", f"have a result of another run for {context.run_id}")
    if len({run.run_id for run in runs}) != len(runs):
        raise ContractError("runs", "repeat a run")
    checks = [
        _identity(check, subject, words, getattr(about.agent, name), name, runs)
        for check, subject, name, words in _IDENTITY
    ]
    checks += [_tools(certificate, runs), _side_effects(certificate, runs)]
    checks += behavior_checks(certificate.behaviors, runs)
    draft = DriftReport(
        "none", about.org_id, about.project_id, certificate.certificate_id, running, window, tuple(checks),
        tuple(run.run_id for run in runs),
    )  # fmt: skip
    return named(draft, "report_id", "drift")


# --- Checks ------------------------------------------------------------------------------------------


def _identity(
    check: str, subject: str | None, words: str, tested: str | None, name: str, runs: Sequence[ObservedRun]
) -> Check:
    """Every run must have the tested value. One run with another is drift, whatever the rest say."""

    def unknown(text: str, missing: str) -> Check:
        return Check(check, subject, Status.NOT_ASSESSED, text, (), (missing,), None, tested)

    if tested is None:
        return unknown(f"The certificate does not say which {words} was tested.", f"the tested {words}")
    if not runs:
        return unknown("There was no run in the window.", "a run")
    values = [(run, getattr(run.start.context.agent, name)) for run in runs]
    others = [(run, value) for run, value in values if value not in (None, tested)]
    silent = [run for run, value in values if value is None]
    path = f"body.context.agent.{name}"
    if others:
        text = f"The {words} is not the tested one in {len(others)} of {len(runs)} runs."
        refs = tuple(run.cite(run.events[0], path) for run, _ in others[:SHOWN])
        return Check(check, subject, Status.NOT_MET, text, refs, (), others[0][1], tested)
    if silent:
        text = f"The {words} was not reported in {len(silent)} of {len(runs)} runs."
        return unknown(text, f"the running {words}, first in {silent[0].run_id}")
    refs = tuple(run.cite(run.events[0], path) for run in runs[:SHOWN])
    text = f"The {words} is the tested one in all {len(runs)} runs."
    return Check(check, subject, Status.MET, text, refs, (), tested, tested)


def _tools(certificate: Certificate, runs: Sequence[ObservedRun]) -> Check:
    """The definitions decide, because a tool can change without a new version. A tool is gone if no
    run of the window had it: a sub-agent that was not needed in one run still belongs to the agent."""
    name = "drift.tools"
    tested = {pin.name: pin.definition_sha256 for pin in certificate.assessment.tools}
    if not runs:
        return _no_runs(name)
    seen: set[tuple[str, str]] = set()
    changes: dict[str, EvidenceRef] = {}
    refs: list[EvidenceRef] = []
    for run in runs:
        for event in run.events:
            tools: tuple[tuple[str, ToolDef], ...] = ()
            if isinstance(event.body, RunStarted):
                refs.append(run.cite(event, "body.tools"))
                tools = tuple((f"body.tools.{i}", tool) for i, tool in enumerate(event.body.tools))
            elif isinstance(event.body, ToolAdded):
                tools = (("body.tool", event.body.tool),)
            for path, tool in tools:
                seen.add((tool.name, tool.digest()))
                if tested.get(tool.name) != tool.digest():
                    what = "changed" if tool.name in tested else "is new"
                    changes.setdefault(f"{tool.name} {what}", run.cite(event, path))
    for gone in sorted(tested.keys() - {tool for tool, _ in seen}):
        changes[f"{gone} is gone"] = refs[0]
    measured = {tool: digest for tool, digest in sorted(seen)}
    if changes:
        text = f"The tools are not the tested ones: {', '.join(changes)}."
        found = tuple(dict.fromkeys(changes.values()))[:SHOWN]
        return Check(name, None, Status.NOT_MET, text, found, (), measured, tested)
    text = f"The tools are the tested ones in all {len(runs)} runs."
    return Check(name, None, Status.MET, text, tuple(refs[:SHOWN]), (), measured, tested)


def _side_effects(certificate: Certificate, runs: Sequence[ObservedRun]) -> Check:
    """Every effect must come from a tested tool that is declared to write. How many writes there may
    be is a behavior with a limit, and repeats are judged by the claim `idempotency`."""
    name = "drift.side_effects"
    if not runs:
        return _no_runs(name)
    pins = {f"{pin.name}@{pin.definition_sha256}" for pin in certificate.assessment.tools}
    strange: list[tuple[str, EvidenceRef]] = []
    refs: list[EvidenceRef] = []
    missing: list[str] = []
    total = 0
    for run in runs:
        tested = {tool.name for key, tool in run.tools.items() if tool.writes and key in pins}
        read: set[str] = set()
        for event in run.events:
            if not isinstance(event.body, EffectsRead):
                continue
            read |= set(event.body.tools)
            refs.append(run.cite(event, "body.effects"))
            total += len(event.body.effects)
            for i, effect in enumerate(event.body.effects):
                if effect.tool not in tested:
                    strange.append((effect.tool, run.cite(event, f"body.effects.{i}.tool")))
        missing += [f"the effects of {tool} in {run.run_id}" for tool in sorted(run.writers - read)]
        if run.gap is not None:
            missing.append(run.gap)
        elif not run.writers and run.end is not None:
            refs.append(run.cite(run.end, "body.lost_events"))
    if strange:
        tools = ", ".join(sorted({tool for tool, _ in strange}))
        text = f"{len(strange)} effects are from a tool that was not tested as one that writes: {tools}."
        found = tuple(ref for _, ref in strange[:SHOWN])
        return Check(name, None, Status.NOT_MET, text, found, (), len(strange), 0)
    if missing:
        text = "Not every write of the window was read back."
        rest = len(missing) - SHOWN
        shown = tuple(missing[:SHOWN]) + ((f"and {rest} more",) if rest > 0 else ())
        return Check(name, None, Status.NOT_ASSESSED, text, (), shown, None, 0)
    text = "Every effect is from a tested tool that writes." if total else "There were no effects."
    return Check(name, None, Status.MET, text, tuple(refs[:SHOWN]), (), 0, 0)


def _no_runs(name: str) -> Check:
    return Check(name, None, Status.NOT_ASSESSED, "There was no run in the window.", (), ("a run",))
