"""Benchmark scenarios, registry, runner, and report modules."""

__all__ = ["LintProblem", "ScenarioManifest", "ScenarioRegistry", "lint_scenarios"]


def __getattr__(name: str):
    if name in __all__:
        from plotarmor.bench.registry import LintProblem, ScenarioManifest, ScenarioRegistry, lint_scenarios

        return locals()[name]
    raise AttributeError(name)
