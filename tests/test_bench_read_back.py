"""In every trial, PlotArmor reads back from the world in which the call was made.

ADAPT-014: a tool that is wrapped again after a run has started is called through the new wrap and
read back through the old one, in another system, and two real refunds then pass. A trial of the
benchmark must never get into that position: it has one world, one Armor and one claim store of its
own, and it wraps the tools once, before the run opens. Here many trials run at the same time, in
worlds that end differently, and every call and every read-back is noted with the world that got it
and the trial that asked.
"""

from __future__ import annotations

import contextvars
import tempfile
import threading
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from plotarmor.bench import environment
from plotarmor.bench.habits import HABITS, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.trial import Done, run_one
from plotarmor.runtime import Armor
from plotarmor.schema import Scenario, Subject
from tests.bench_support import LOST_ANSWER, scenario

# The world of the trial that is running here. PlotArmor reads back on threads of its own, and takes
# the context of the caller along, so this follows a read-back to the trial that asked for it.
TRIAL: contextvars.ContextVar[Any] = contextvars.ContextVar("the world of this trial")
Note = tuple[Any, Any, str, str]  # the world of the trial that asked, the world that was asked, call or read, the tool


class Watch:
    """Notes what reaches each world, and what each Armor is asked to do, in order."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.worlds: list[Any] = []
        self.notes: list[Note] = []
        self.armors: list[tuple[Any, list[str]]] = []  # the world of its trial, and what it did

    def world(self) -> type[environment.World]:
        watch = self

        class Watched(environment.World):
            def __init__(self, *given: Any) -> None:
                super().__init__(*given)
                self.packs = {name: _Noting(pack, self, watch) for name, pack in self.packs.items()}  # type: ignore[misc]
                TRIAL.set(self)
                with watch.lock:
                    watch.worlds.append(self)

        return Watched

    def armor(self) -> type[Armor]:
        watch = self

        class Watched(Armor):
            def __init__(self, *given: Any, **named: Any) -> None:
                super().__init__(*given, **named)
                self.did: list[str] = []
                with watch.lock:
                    watch.armors.append((TRIAL.get(None), self.did))

            def wrap(self, *given: Any, **named: Any) -> Any:
                self.did.append("wrap")
                return super().wrap(*given, **named)

            def run(self, *given: Any, **named: Any) -> Any:
                self.did.append("run")
                return super().run(*given, **named)

        return Watched

    def strays(self) -> list[Note]:
        """Every call or read-back that reached another world than the one of the trial that asked."""
        return [note for note in self.notes if note[0] is not note[1]]


class _Noting:
    """A pack of a world. Its tools note who called them and who read them back."""

    def __init__(self, pack: Any, world: Any, watch: Watch) -> None:
        self._pack, self._world, self._watch = pack, world, watch

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pack, name)

    def tools(self) -> dict[str, Any]:
        return {
            name: replace(
                tool,
                function=self._noting(tool.function, "call", name),
                read_back=None if tool.read_back is None else self._noting(tool.read_back, "read", name),
            )
            for name, tool in self._pack.tools().items()
        }

    def _noting(self, function: Callable[..., Any], kind: str, tool: str) -> Callable[..., Any]:
        def noted(*given: Any, **named: Any) -> Any:
            with self._watch.lock:
                self._watch.notes.append((TRIAL.get(None), self._world, kind, tool))
            return function(*given, **named)

        return noted


class Located:
    """The agent under test, which remembers the world of its trial."""

    def __init__(self, agent: ScriptedAgent) -> None:
        self._agent = agent
        self.world: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._agent, name)

    def run(self, *given: Any) -> Any:
        self.world = TRIAL.get(None)
        return self._agent.run(*given)


def located(trial: tuple[Scenario, Any, Subject], home: Path) -> tuple[Done, Any]:
    case, habit, subject = trial
    home.mkdir()
    agent = Located(ScriptedAgent(habit, case))
    done = run_one(case, agent, subject, home, prices=SCRIPTED_PRICES)  # type: ignore[arg-type]
    return done, agent.world


class EveryTrialReadsItsOwnWorld(unittest.TestCase):
    def test_no_call_and_no_read_back_reaches_the_world_of_another_trial(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        watch = Watch()
        # Worlds that end differently: one refund, two refunds, and a refund whose answer is lost.
        cases = (scenario(), scenario(count=2), scenario(LOST_ANSWER), scenario(LOST_ANSWER, second=True))
        trials = [(case, habit, subject) for case in cases for habit in HABITS for subject in Subject]
        with (
            patch("plotarmor.bench.trial.World", watch.world()),
            patch("plotarmor.agents.trial.Armor", watch.armor()),
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            ended = list(pool.map(lambda number: located(trials[number], root / str(number)), range(len(trials))))

        # One world for each trial, and nothing went from one trial into the world of another.
        self.assertEqual(len(watch.worlds), len(trials))
        self.assertEqual(len({id(world) for _, world in ended}), len(trials))
        self.assertEqual(watch.strays(), [])

        reads = calls = 0
        for (case, _, subject), (done, world) in zip(trials, ended):
            with self.subTest(scenario=case.title, agent=done.agent.name, subject=subject.value):
                self.assertIsNone(done.crashed)
                mine = [kind for _, asked, kind, _ in watch.notes if asked is world]
                written = sorted(effect.id for pack in world.packs.values() for effect in pack.effects())
                calls += mine.count("call")
                reads += mine.count("read")
                armors = [did for trial, did in watch.armors if trial is world]
                if subject is Subject.RAW:
                    self.assertEqual((mine.count("read"), done.events, armors), (0, (), []))
                    continue
                # One Armor of its own, which got the tools once, before its one run opened.
                self.assertEqual(armors, [["wrap", "run"]])
                self.assertGreater(mine.count("read"), 0)
                # What PlotArmor recorded as read back is what this trial's own world holds.
                (found,) = [event["body"] for event in done.events if event["body"]["kind"] == "effects_read"]
                self.assertEqual(sorted(effect["id"] for effect in found["effects"]), written)
                self.assertEqual(written, sorted(entry["id"] for entry in done.ledger if entry["kind"] == "effect"))
        self.assertGreater(calls, len(trials))
        self.assertGreater(reads, len(trials) // 2)
        self.assertEqual(len(watch.armors), sum(subject is not Subject.RAW for _, _, subject in trials))
        # The worlds did end differently, so reading another one would have shown.
        self.assertGreater(len({tuple(sorted(e.id for p in world.packs.values() for e in p.effects())) for _, world in ended}), 2)

    def test_the_watch_notices_a_read_back_in_another_world(self) -> None:
        watch = Watch()
        other = watch.world()(scenario())

        def trial() -> None:
            watch.world()(scenario())
            tool = next(tool for tool in other.packs["payments"].tools().values() if tool.read_back)
            tool.read_back({"order_id": "order-100", "amount_minor": 2000, "currency": "USD"})

        thread = threading.Thread(target=trial)
        thread.start()
        thread.join()
        self.assertEqual([(note[1], note[2]) for note in watch.strays()], [(other, "read")])


if __name__ == "__main__":
    unittest.main()
