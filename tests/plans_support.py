"""The committed plans, as they are once the commit of the second Shield is filled in."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from measurements import plans

SHIELD = "7" * 40
TREES = {"src/plotarmor/shield": SHIELD, "src/plotarmor/runtime": "8" * 40, "src/plotarmor": "9" * 40}
STARTED = {"trees": TREES, "plan_sha256": plans.content_sha256(plans.FILE.read_bytes())}  # what a run notes beside its commit and its side


@contextmanager
def pinned(commit: str | None, stop_at: str | None = None) -> Iterator[None]:
    data = json.loads(plans.FILE.read_text(encoding="utf-8"))
    data["shields"]["second"]["commit"] = commit
    data["shields"]["second"]["shield_tree"] = None if commit is None else SHIELD
    if stop_at:
        data["shields"]["second"]["stop_at"] = stop_at
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "plans.json")
        file.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.object(plans, "FILE", file):
            yield
