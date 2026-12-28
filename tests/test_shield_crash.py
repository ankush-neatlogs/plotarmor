"""CORE-006: real processes, killed with SIGKILL at every step of a guarded write, and started again.

python -m tests.test_shield_crash 200      # kill at this many random moments
"""

from __future__ import annotations

import json
import random
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
LATER = 100_000  # longer than any attempt of the test tool can last
# The steps of a new write, in order.
STEPS = [
    f"{name}:{when}"
    for name in ("read_back", "claim", "record", "write", "finish")
    for when in ("before", "after")
]


def start(folder: Path, **settings: Any) -> subprocess.Popen[str]:
    command = [sys.executable, "-m", "tests.shield_process", json.dumps({"folder": str(folder), **settings})]
    return subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def finish(process: subprocess.Popen[str]) -> Any:
    out, problem = process.communicate(timeout=60)
    if process.returncode == -signal.SIGKILL:
        return None
    if process.returncode or problem:
        raise AssertionError(f"exit code {process.returncode}: {problem}")
    return json.loads(out.splitlines()[-1])


def ledger(folder: Path) -> list[dict[str, Any]]:
    file = folder / "ledger.jsonl"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


@unittest.skipUnless(hasattr(signal, "SIGKILL"), "needs SIGKILL")
class KilledAtEveryStepTest(unittest.TestCase):
    def each(self, cases: list[Any], check: Callable[[Path, Any], None]) -> None:
        def one(case: Any) -> None:
            with tempfile.TemporaryDirectory() as folder:
                check(Path(folder), case)

        with ThreadPoolExecutor(4) as pool:
            for case, done in [(case, pool.submit(one, case)) for case in cases]:
                with self.subTest(case):
                    done.result()

    def killed(self, folder: Path, **settings: Any) -> None:
        self.assertIsNone(finish(start(folder, **settings)), f"was not killed at {settings['die']}")

    def assert_refunded_once(self, folder: Path) -> None:
        """Two more starts: the first ends the work, and the second gets the same answer."""
        answers = [
            finish(start(folder, call=f"end-{i}", later_ms=(i + 2) * LATER))["answers"] for i in (1, 2)
        ]
        self.assertEqual(answers, [ledger(folder)] * 2)
        self.assertEqual(len(ledger(folder)), 1)

    def test_the_steps_are_all_steps(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(finish(start(Path(folder)))["steps"], STEPS)

    def test_a_new_write(self) -> None:
        def check(folder: Path, step: str) -> None:
            self.killed(folder, die=step)
            self.assertEqual(len(ledger(folder)), int(STEPS.index(step) >= STEPS.index("write:after")))
            self.assert_refunded_once(folder)

        self.each(STEPS, check)

    def test_a_write_that_is_being_resolved(self) -> None:
        """The first process died before or after the write, and the second one while it finds out."""
        lost = [s for s in STEPS if s.startswith(("read_back", "claim"))] + ["retry:before", "retry:after"]
        lost += [s for s in STEPS if s.startswith(("record", "write", "finish"))]
        found = [s for s in STEPS if not s.startswith("write")]
        cases = [("write:before", step) for step in lost] + [("write:after", step) for step in found]

        def check(folder: Path, case: tuple[str, str]) -> None:
            first, second = case
            self.killed(folder, die=first)
            self.killed(folder, die=second, call="call-2", later_ms=LATER)
            self.assert_refunded_once(folder)

        self.each(cases, check)

    def test_with_only_a_total_to_read(self) -> None:
        """A second refund of the same amount, for another order, moves the total in between."""
        before = [f"{name}:{when}" for name in ("now_ms", "read_total") for when in ("before", "after")]
        steps = [*before, *(step for step in STEPS if not step.startswith("read_back"))]

        def check(folder: Path, step: str) -> None:
            self.killed(folder, die=step, total=True)
            both = [
                finish(start(folder, call=f"end-{i}", later_ms=i * LATER, total=True, orders=2))["answers"]
                for i in (1, 2)
            ]
            self.assertEqual(Counter(r["order_id"] for r in ledger(folder)), {"order-0": 1, "order-1": 1})
            answered = [ledger(folder)[0], "refuse_done"][step in ("write:after", "finish:before")]
            self.assertEqual([answers[0] for answers in both], [answered] * 2)

        self.each(steps, check)

    def test_a_job(self) -> None:
        """The first process starts a job and may die. The second finds out what became of it, and dies."""
        first = [step for step in STEPS if step.startswith(("write", "finish"))]
        asks = [f"{name}:{when}" for name in ("job_status", "finish") for when in ("before", "after")]

        def check(folder: Path, case: tuple[str, str, str]) -> None:
            state, one, two = case
            if one == "":
                self.assertIsNotNone(finish(start(folder, job=state)))
            else:
                self.killed(folder, die=one, job=state)
            if two:
                self.killed(folder, die=two, call="call-2", later_ms=LATER, job="succeeded")
            answers = [
                finish(start(folder, call=f"end-{i}", later_ms=(i + 2) * LATER, job="succeeded"))["answers"]
                for i in (1, 2)
            ]
            made = [refund for refund in ledger(folder) if refund["state"] == "succeeded"]
            self.assertEqual((len(made), answers), (1, [made] * 2))

        cases = [(state, step, "") for state in ("succeeded", "failed") for step in first]
        cases += [(state, "", step) for state in ("succeeded", "failed") for step in asks]
        self.each(cases, check)

    def test_without_a_read_back_it_is_refused_and_never_repeated(self) -> None:
        steps = [step for step in STEPS if not step.startswith("read_back")]

        def check(folder: Path, step: str) -> None:
            self.killed(folder, die=step, read_back=False)
            before = ledger(folder)
            again = [
                finish(start(folder, call=f"end-{i}", later_ms=i * LATER, read_back=False))["answers"][0]
                for i in (1, 2)
            ]
            if step == "claim:before":  # nothing was stored, so it is a new write
                self.assertEqual((before, again), ([], ledger(folder) * 2))
            elif step == "finish:after":
                self.assertEqual(again, before * 2)
            else:
                self.assertEqual((again, ledger(folder)), (["refuse_uncertain"] * 2, before))
            self.assertLessEqual(len(ledger(folder)), 1)

        self.each(steps, check)


@unittest.skipUnless(hasattr(signal, "SIGKILL"), "needs SIGKILL")
class KilledAtAnyMomentTest(unittest.TestCase):
    def test_every_order_is_refunded_once(self) -> None:
        """Also in the middle of a transaction of the store."""
        self.assertGreater(refund_and_kill(rounds=8, seed=6), 0)


def refund_and_kill(rounds: int, seed: int) -> int:
    """Start the same work again and again, with some more orders each time, and kill it at random
    moments. Returns how often it was killed, and raises if any order was not refunded exactly once."""
    rng, kills, orders = random.Random(seed), 0, 0
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        for i in range(rounds):
            orders += 8
            process = start(folder, call=f"call-{i}", orders=orders, later_ms=i * LATER, tool_takes=0.01)
            time.sleep(rng.uniform(0.08, 0.4))
            process.kill()
            kills += finish(process) is None
        answers = finish(start(folder, call="end", orders=orders, later_ms=rounds * LATER))["answers"]
        made = ledger(folder)
    if Counter(r["order_id"] for r in made) != {f"order-{i}": 1 for i in range(orders)}:
        raise AssertionError(f"seed {seed}: {made}")
    if sorted(r["refund_id"] for r in made) != sorted(r["refund_id"] for r in answers):
        raise AssertionError(f"seed {seed}: the answers do not name the refunds: {answers}")
    return kills


class ManyProcessesTest(unittest.TestCase):
    def test_one_write_and_the_same_answer_for_all(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            at = time.time() + 1
            agents = [start(folder, call=f"call-{i}", start_at=at, tool_takes=0.2) for i in range(10)]
            answers = [finish(agent)["answers"] for agent in agents]
            self.assertEqual(len(ledger(folder)), 1)
            self.assertEqual(answers, [ledger(folder)] * 10)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].isdigit():
        with ThreadPoolExecutor(4) as pool:
            total = sum(pool.map(lambda seed: refund_and_kill(10, seed), range(int(sys.argv[1]) // 10)))
        print(f"{total} kills at random moments, and every order was refunded once")
    else:
        unittest.main()
