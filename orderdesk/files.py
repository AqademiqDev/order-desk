"""File moves. The app never deletes: unused files are set aside for a person to remove.

(Plan v0.5 section 08.) tests/test_rules.py checks that no module calls a delete function.

A move is a rename only, never copy-then-remove. On Windows a file that is open elsewhere
(for example a stem the browser is still streaming) can't be renamed; a copy fallback would
then leave the file in two places. So a busy file raises SetAsideBusy and stays where it
is, and the desk tries again later.
"""

from __future__ import annotations

import os
from pathlib import Path


class SetAsideBusy(Exception):
    pass


def set_aside(path: Path, data_dir: Path, set_aside_dir: Path) -> Path | None:
    """Move a file (or folder) into set-aside, keeping its path under the data folder.

    Returns the new path, or None if there was nothing to move.
    """
    if not path.exists():
        return None
    try:
        rel = path.resolve().relative_to(data_dir.resolve())
    except ValueError:
        rel = Path(path.name)
    dst = set_aside_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    i = 1
    while dst.exists():
        dst = dst.with_name(f"{path.stem}.{i}{path.suffix}")
        i += 1
    try:
        os.rename(path, dst)  # Same volume: set-aside lives inside the data folder.
    except PermissionError as e:
        raise SetAsideBusy(str(path)) from e
    return dst
