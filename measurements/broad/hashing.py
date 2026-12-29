"""Hash the sorted relative names and bytes of one benchmark half."""

from __future__ import annotations

import hashlib
from pathlib import Path


def folder_hash(folder: str | Path) -> str:
    root = Path(folder)
    if not root.is_dir():
        raise ValueError(f"{root} is not a folder")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("The scenario folder must contain only regular files and directories.")
        if path.is_dir():
            continue
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(path.stat().st_size.to_bytes(8, "big"))
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
    return digest.hexdigest()
