"""File moves. The app never deletes: unused files are set aside for a person to remove.

(Plan v0.5 section 08.) tests/test_rules.py checks that no module calls a delete function.
"""

from __future__ import annotations

import shutil
from pathlib import Path


def set_aside(path: Path, data_dir: Path, set_aside_dir: Path) -> Path | None:
    """Move a file (or folder) into set-aside, keeping its path under the data folder."""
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
        dst = dst.with_name(f"{dst.stem}.{i}{dst.suffix}")
        i += 1
    shutil.move(str(path), str(dst))
    return dst
