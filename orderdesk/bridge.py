"""The ticket bridge: the factory's listening checks on the Listen screen (step 2, stop 2).

A factory session (Claude Code in the workshop, sandboxed to it) drops a ticket and its audio
in an inbox, and later reads the person's answers back from a file. This replaces the copy
command, the pasted checklist and the pasted answers.

    <workshop>/renders/_desk/
      inbox/<ticket_id>/audio/...        written by the session first
      inbox/<ticket_id>/ticket.json      written by the session last (its presence = ready)
      answers/<ticket_id>.json           written by Order Desk, once, all at once
      done/<ticket_id>/                  the session moves its ticket here after reading

Order Desk only reads inbox/ and only writes answers/. Every audio file is checked against
the SHA-256 the ticket gives before it is played; a ticket whose audio changed is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

TICKET_SCHEMA = "orderdesk.ticket/1"
ANSWERS_SCHEMA = "orderdesk.answers/1"

# One format for every listening question. Each names its audio by path and SHA-256, may give
# a default, and always takes a note.
QUESTION_TYPES = {
    "keep_toss_change": "Keep, toss or change one sound",
    "pick_one": "Pick one of several",
    "tick_any": "Tick any of several",
    "pass_fail": "Pass or fail, with a note",
    "pick_level": "Pick a level from stepped versions",
    "tick_lines": "Tick the listening lines (LISTEN FOR)",
}
KINDS = ("instrument_check", "source_audition", "order_picks", "finals", "check_mix", "other")
CHANGE_TAGS = ("brighter", "darker", "softer", "louder", "slower", "less busy", "longer",
               "shorter", "warmer", "too noisy")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class BridgeError(Exception):
    pass


@dataclass
class FactoryTicket:
    id: str
    folder: Path
    data: dict
    errors: list[str] = field(default_factory=list)  # why it can't be shown, in plain words

    @property
    def ok(self) -> bool:
        return not self.errors

    def audio_refs(self) -> list[tuple[str, str]]:
        """Every (relative path, sha256) the ticket names."""
        refs = []
        for q in self.data.get("questions", []):
            if "audio" in q:
                refs.append((q["audio"], q.get("sha256", "")))
            for o in q.get("options", []) or []:
                if "audio" in o:
                    refs.append((o["audio"], o.get("sha256", "")))
        return refs


def _audio_path_ok(rel: str) -> bool:
    p = Path(rel)
    return (not p.is_absolute() and ".." not in p.parts and len(p.parts) >= 2
            and p.parts[0] == "audio" and p.suffix.lower() in (".wav", ".flac"))


def validate(data: dict, ticket_id: str) -> list[str]:
    """Everything wrong with a ticket's shape, in plain words. Audio is checked separately."""
    errs: list[str] = []
    if data.get("schema") != TICKET_SCHEMA:
        errs.append(f"schema must be {TICKET_SCHEMA!r}")
    if data.get("id") != ticket_id:
        errs.append("the ticket's id must equal its folder name")
    if data.get("kind") not in KINDS:
        errs.append(f"kind must be one of {', '.join(KINDS)}")
    if not str(data.get("title", "")).strip():
        errs.append("give the ticket a title")
    qs = data.get("questions")
    if not isinstance(qs, list) or not qs:
        errs.append("a ticket needs at least one question")
        return errs
    seen: set[str] = set()
    for n, q in enumerate(qs, 1):
        where = f"question {n}"
        qid = q.get("id")
        if not isinstance(qid, str) or not SAFE_ID.match(qid) or qid in seen:
            errs.append(f"{where}: needs a unique id of letters, digits, dot, dash, underscore")
        seen.add(qid if isinstance(qid, str) else "")
        qtype = q.get("type")
        if qtype not in QUESTION_TYPES:
            errs.append(f"{where}: type must be one of {', '.join(QUESTION_TYPES)}")
            continue
        if not str(q.get("text", "")).strip():
            errs.append(f"{where}: give the question's text")
        audio_refs = []
        if qtype in ("pick_one", "tick_any", "pick_level"):
            opts = q.get("options")
            if not isinstance(opts, list) or len(opts) < 2:
                errs.append(f"{where}: give at least two options")
                opts = []
            oids = [o.get("id") for o in opts]
            if len(set(oids)) != len(oids) or not all(isinstance(o, str) and SAFE_ID.match(o)
                                                     for o in oids):
                errs.append(f"{where}: options need unique ids")
            for o in opts:
                if "audio" in o:
                    audio_refs.append((o.get("audio"), o.get("sha256")))
                if not str(o.get("label", o.get("id", ""))).strip():
                    errs.append(f"{where}: every option needs a label or id")
            d = q.get("default")
            if d is not None:
                valid = set(oids)
                if qtype == "tick_any":
                    if not isinstance(d, list) or not set(d) <= valid:
                        errs.append(f"{where}: the default must be a list of option ids")
                elif d not in valid:
                    errs.append(f"{where}: the default must be an option id")
        else:
            if "audio" not in q:
                errs.append(f"{where}: name the audio to judge")
            else:
                audio_refs.append((q.get("audio"), q.get("sha256")))
            if qtype == "tick_lines":
                lines = q.get("lines")
                if not isinstance(lines, list) or not lines or not all(
                        isinstance(x, str) and x.strip() for x in lines):
                    errs.append(f"{where}: give the listening lines")
            d = q.get("default")
            allowed = {"keep_toss_change": ("keep", "toss", "change"),
                       "pass_fail": ("pass", "fail")}.get(qtype)
            if d is not None and allowed and d not in allowed:
                errs.append(f"{where}: the default must be one of {', '.join(allowed)}")
        for rel, sha in audio_refs:
            if not isinstance(rel, str) or not _audio_path_ok(rel):
                errs.append(f"{where}: audio must be a .wav or .flac under audio/ in the ticket "
                            f"folder ({rel!r})")
            if not isinstance(sha, str) or not HEX64.match(sha):
                errs.append(f"{where}: every audio file needs its SHA-256 (64 hex digits)")
        marks = q.get("listen_at_s")
        if marks is not None and not (isinstance(marks, list) and all(
                isinstance(m, (int, float)) and m >= 0 for m in marks)):
            errs.append(f"{where}: listen_at_s is a list of seconds")
    return errs


class Bridge:
    def __init__(self, desk_dir: Path):
        self.root = Path(desk_dir)

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def answers_dir(self) -> Path:
        return self.root / "answers"

    def reachable(self) -> bool:
        try:
            return self.inbox.is_dir()
        except OSError:
            return False

    def answers_path(self, ticket_id: str) -> Path:
        return self.answers_dir / f"{ticket_id}.json"

    def answered(self, ticket_id: str) -> bool:
        return self.answers_path(ticket_id).exists()

    def load(self, ticket_id: str, check_audio: bool = True) -> FactoryTicket:
        if not SAFE_ID.match(ticket_id):
            raise BridgeError("No such ticket.")
        folder = self.inbox / ticket_id
        path = folder / "ticket.json"
        if not path.is_file():
            raise BridgeError("No such ticket (or it is still being written).")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            return FactoryTicket(ticket_id, folder, {}, [f"ticket.json can't be read: {e}"])
        t = FactoryTicket(ticket_id, folder, data, validate(data, ticket_id))
        if t.ok and check_audio:
            for rel, sha in t.audio_refs():
                f = folder / rel
                if not f.is_file():
                    t.errors.append(f"{rel} is missing")
                elif sha256_file(f) != sha:
                    t.errors.append(f"{rel} changed since the ticket was written (its SHA-256 "
                                    "differs); the session must write a new ticket")
        return t

    def open_tickets(self) -> list[FactoryTicket]:
        """Tickets waiting for a person: ticket.json present, no answers yet.

        Audio is checked when a ticket is opened, not when listing, so the list stays quick.
        """
        if not self.reachable():
            return []
        out = []
        for folder in sorted(p for p in self.inbox.iterdir() if p.is_dir()):
            if not (folder / "ticket.json").is_file():
                continue  # Half written: the session writes ticket.json last.
            if not SAFE_ID.match(folder.name) or self.answered(folder.name):
                continue
            out.append(self.load(folder.name, check_audio=False))
        return out

    def audio_file(self, ticket_id: str, rel: str) -> Path:
        """A ticket's audio, only if the ticket names it and its SHA-256 still matches."""
        t = self.load(ticket_id, check_audio=False)
        shas = dict(t.audio_refs())
        if rel not in shas or not _audio_path_ok(rel):
            raise BridgeError("That file is not part of the ticket.")
        f = t.folder / rel
        if not f.is_file() or sha256_file(f) != shas[rel]:
            raise BridgeError(f"{rel} changed since the ticket was written; not played.")
        return f

    def answer(self, ticket_id: str, by: str, role: str, answers: list[dict]) -> Path:
        """Check the answers against the ticket and write them, once, all at once."""
        t = self.load(ticket_id, check_audio=True)
        if not t.ok:
            raise BridgeError("This ticket can't be answered: " + "; ".join(t.errors))
        if self.answered(ticket_id):
            raise BridgeError("This ticket is already answered.")
        by_q = {a.get("question"): a for a in answers}
        clean = []
        for q in t.data["questions"]:
            a = by_q.get(q["id"], {})
            value = a.get("value")
            if value in (None, "", []) and q.get("default") is not None:
                value = q["default"]
            clean.append(_check_answer(q, value, a))
        record = {
            "schema": ANSWERS_SCHEMA,
            "ticket": ticket_id,
            "ticket_sha256": sha256_file(t.folder / "ticket.json"),
            "by": by,
            "role": role,
            "at": now(),
            "answers": clean,
        }
        self.answers_dir.mkdir(parents=True, exist_ok=True)
        final = self.answers_path(ticket_id)
        part = final.with_name(final.name + ".part")
        with open(part, "w", encoding="utf-8", newline="\n") as f:
            json.dump(record, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if final.exists():  # Someone answered while this one was writing.
            raise BridgeError("This ticket is already answered.")
        os.replace(part, final)
        return final


def _check_answer(q: dict, value, a: dict) -> dict:
    qid, qtype = q["id"], q["type"]
    note = str(a.get("note") or "").strip()
    out = {"question": qid, "type": qtype, "value": value, "note": note}
    opts = [o["id"] for o in q.get("options", []) or []]
    if qtype == "keep_toss_change":
        if value not in ("keep", "toss", "change"):
            raise BridgeError(f"Question {qid}: keep, toss or change.")
        if value == "change":
            ch = a.get("change") or {}
            tags = [x for x in ch.get("tags", []) if x in CHANGE_TAGS]
            text = str(ch.get("text") or "").strip()
            time_s = ch.get("time_s")
            if not tags and not text and time_s is None:
                raise BridgeError(f"Question {qid}: say what to change (a tag, a note or a "
                                  "time mark).")
            out["change"] = {"tags": tags, "text": text, "time_s": time_s}
    elif qtype in ("pick_one", "pick_level"):
        if value not in opts:
            raise BridgeError(f"Question {qid}: pick one.")
    elif qtype == "tick_any":
        if not isinstance(value, list) or not set(value) <= set(opts):
            raise BridgeError(f"Question {qid}: tick from the options only.")
        out["value"] = [o for o in opts if o in value]
    elif qtype == "pass_fail":
        if value not in ("pass", "fail"):
            raise BridgeError(f"Question {qid}: pass or fail.")
        if value == "fail" and not note:
            raise BridgeError(f"Question {qid}: say why it fails in the note.")
    elif qtype == "tick_lines":
        lines = q["lines"]
        ticked = value if isinstance(value, list) else []
        if not set(ticked) <= set(range(len(lines))):
            raise BridgeError(f"Question {qid}: tick from the lines only.")
        # Each line word for word, with whether it was ticked.
        out["value"] = [{"line": line, "ticked": i in ticked} for i, line in enumerate(lines)]
        if not all(i in ticked for i in range(len(lines))) and not note:
            raise BridgeError(f"Question {qid}: a line left unticked needs a note saying why.")
    return out
