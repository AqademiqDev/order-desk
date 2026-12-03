"""The catalogue: instruments the factory has already approved by ear (step 2, stop 3).

Read only, from the workshop's voices.yaml files:
- projects/<project>/voices.yaml: approved, in a promoted spec;
- drafts/<name>-demo/voices.yaml: demos, heard but not in a spec;
- drafts/<project>/voices.yaml: draft specs.

The UI says "instrument", never "voice" (the handover: the team reads "voice" as speech); the
factory's own files keep their word.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

KIND_KEYS = ("recorded", "pluck", "air", "glass", "modal", "hits", "strike", "drone")
COMMENT = re.compile(r"^([A-Za-z0-9_]+):\s*#\s*(.*)$")


@dataclass
class Instrument:
    name: str
    status: str  # approved, demo or draft
    where: str  # project or demo folder
    file: str  # voices.yaml, relative to the workshop
    kind: str
    takes: int = 0
    notes: list[str] = field(default_factory=list)
    take_files: list[str] = field(default_factory=list)
    comment: str = ""


def _status(rel: Path) -> tuple[str, str]:
    top, name = rel.parts[0], rel.parts[1]
    if top == "projects":
        return "approved", name
    return ("demo" if name.endswith("-demo") else "draft"), name


def read(workshop: Path) -> list[Instrument]:
    workshop = Path(workshop)
    files = sorted(workshop.glob("projects/*/voices.yaml")) + sorted(
        workshop.glob("drafts/*/voices.yaml"))
    out: list[Instrument] = []
    for f in files:
        rel = f.relative_to(workshop)
        status, where = _status(rel)
        text = f.read_text(encoding="utf-8")
        comments = {m.group(1): m.group(2).strip() for line in text.splitlines()
                    if (m := COMMENT.match(line))}
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            continue
        if not isinstance(data, dict):
            continue
        for name, body in data.items():
            if not isinstance(body, dict):
                continue
            kind = next((k for k in KIND_KEYS if k in body), next(iter(body), "other"))
            inst = Instrument(name=str(name), status=status, where=where, file=rel.as_posix(),
                              kind=kind, comment=comments.get(str(name), ""))
            rec = body.get("recorded") if isinstance(body.get("recorded"), dict) else None
            takes = (rec or {}).get("takes") or []
            if isinstance(takes, list):
                inst.takes = len(takes)
                inst.notes = [str(t.get("note")) for t in takes if isinstance(t, dict)
                              and t.get("note")]
                inst.take_files = [str(t.get("take")) for t in takes if isinstance(t, dict)
                                   and t.get("take")]
            out.append(inst)
    return out


def names(instruments: list[Instrument]) -> set[str]:
    return {i.name.lower() for i in instruments}


def unknown(text: str, instruments: list[Instrument]) -> list[str]:
    """Instrument names in a card's text that aren't in the catalogue (comma separated)."""
    known = names(instruments)
    return [w.strip() for w in text.split(",") if w.strip() and w.strip().lower() not in known]
