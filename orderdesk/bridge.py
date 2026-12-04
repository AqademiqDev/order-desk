"""Listening tickets: the factory's ear checks on the Listen screen.

Follows the producer's format, LISTENING_TICKETS.md sections 3 to 5 (draft v0.1, 4 Dec 2026),
schemas r13.listening-ticket/1 and r13.listening-answers/1. It replaces Order Desk's own
orderdesk.ticket/1 from step 2 stop 2.

    <tickets>/<ticket_id>/ticket.json         written by a factory session
    <tickets>/<ticket_id>/MANIFEST.sha256     one line per audio file: sha256, two spaces, path
    <tickets>/<ticket_id>/audio/<files>.wav
    <answers>/<ticket_id>.json                written by Order Desk, once, through a temporary
                                              name and a rename

The session writes a ticket as <tickets>/.tmp-<ticket_id>/ and renames it last; any name that
starts with a dot is ignored. Order Desk only reads the tickets folder and only writes the
answers folder. It never deletes, and it never judges a sound: readings are printed, never
used to decide.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

TICKET_SCHEMA = "r13.listening-ticket/1"
ANSWERS_SCHEMA = "r13.listening-answers/1"

QUESTION_TYPES = {
    "pick_one": "Pick one",
    "pick_any": "Pick any",
    "pass_fail": "Pass or fail",
    "keep_toss": "Keep or toss",
    "pick_step": "Pick a step",
    "note": "Write a note",
}
KINDS = ("instrument_check", "source_audition", "order_picks", "general")
MODES = ("build", "make")
ROLES = ("producer", "operator")
CHANGE_TAGS = ("brighter", "darker", "softer", "louder", "slower", "less busy", "longer",
               "shorter", "warmer", "too noisy")
# Section 3: <project>-<step>-<YYYYMMDD>-<HHMM>-<n>, lower case ASCII.
TICKET_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*-\d{8}-\d{4}-\d+$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")  # a folder name, never a path
QID = re.compile(r"^q[1-9]\d*$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
TIME = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2}(?:\.\d+)?)$|^(\d+(?:\.\d+)?)$")

_write_lock = threading.Lock()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_time(value) -> float | None:
    """'1:20', '0:40.5', '1:02:03' or a number of seconds; None if it is not a time."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 else None
    m = TIME.match(str(value).strip())
    if not m:
        return None
    if m.group(4) is not None:
        return float(m.group(4))
    h, mnt, sec = int(m.group(1) or 0), int(m.group(2)), float(m.group(3))
    return h * 3600 + mnt * 60 + sec


def listen_mark(text: str) -> float | None:
    """The time a listen_at entry starts with ('1:52 join' gives 112.0), if any."""
    head = str(text).strip().split(" ", 1)[0]
    return parse_time(head)


def now_local() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class BridgeError(Exception):
    pass


def _rel_ok(rel) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel:
        return False
    p = PurePosixPath(rel)
    return (not p.is_absolute() and ".." not in p.parts and len(p.parts) >= 2
            and p.parts[0] == "audio" and p.suffix.lower() == ".wav"
            and not any(part.startswith(".") for part in p.parts))


def read_manifest(path: Path) -> tuple[dict[str, str], list[str]]:
    """MANIFEST.sha256 as {path: sha256}, and what is wrong with it in plain words."""
    if not path.is_file():
        return {}, ["MANIFEST.sha256 is missing."]
    out: dict[str, str] = {}
    errs: list[str] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        sha, sep, rel = line.partition("  ")
        rel = rel.strip()
        if rel.startswith("*"):  # sha256sum's binary mark
            rel = rel[1:]
        if rel.startswith("./"):
            rel = rel[2:]
        if not sep or not HEX64.match(sha) or not rel:
            errs.append(f"MANIFEST.sha256 line {n} is not 'sha256, two spaces, path'.")
            continue
        if rel in out:
            errs.append(f"MANIFEST.sha256 lists {rel} twice.")
        out[rel] = sha
    return out, errs


def validate(data: dict, folder_name: str) -> list[str]:
    """Everything wrong with a ticket.json against r13.listening-ticket/1, in plain words.

    Audio is checked separately, against MANIFEST.sha256 and the files themselves.
    """
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["ticket.json must be one JSON object."]
    if data.get("schema") != TICKET_SCHEMA:
        errs.append(f"schema must be {TICKET_SCHEMA}.")
    tid = data.get("ticket_id")
    if tid != folder_name:
        errs.append("ticket_id must equal the ticket's folder name.")
    if not isinstance(tid, str) or not TICKET_ID.match(tid):
        errs.append("ticket_id must be <project>-<step>-<YYYYMMDD>-<HHMM>-<n>, lower case.")
    try:
        created = datetime.fromisoformat(str(data.get("created")))
        if created.tzinfo is None:
            errs.append("created needs its time offset, for example +04:00.")
    except ValueError:
        errs.append("created must be an ISO 8601 time with its offset.")
    src = data.get("source")
    if not isinstance(src, dict):
        errs.append("source must give lane, project, step, plan_section, workshop_head and "
                    "mode.")
    else:
        if src.get("lane") != "factory":
            errs.append("source.lane must be factory.")
        for k in ("project", "step", "plan_section"):
            if not isinstance(src.get(k), str) or not src.get(k).strip():
                errs.append(f"source.{k} is missing.")
        if not isinstance(src.get("workshop_head"), str) or not HEX40.match(src["workshop_head"]):
            errs.append("source.workshop_head must be the full commit (40 hex digits).")
        if src.get("mode") not in MODES:
            errs.append("source.mode must be build or make.")
    if not isinstance(data.get("title"), str) or not data["title"].strip():
        errs.append("give the ticket a title.")
    if data.get("kind") not in KINDS:
        errs.append(f"kind must be one of {', '.join(KINDS)}.")
    w = data.get("waiting")
    if not isinstance(w, list) or not all(isinstance(x, str) and x.strip() for x in w):
        errs.append("waiting must be a list of the stems that wait on this ticket.")
    if not isinstance(data.get("notes", ""), str):
        errs.append("notes must be plain text.")
    qs = data.get("questions")
    if not isinstance(qs, list) or not qs:
        errs.append("a ticket needs at least one question.")
        return errs
    seen: set[str] = set()
    for n, q in enumerate(qs, 1):
        errs += [f"question {q.get('id') if isinstance(q, dict) and q.get('id') else n}: {e}"
                 for e in _validate_question(q, seen)]
    return errs


def _validate_question(q, seen: set[str]) -> list[str]:
    if not isinstance(q, dict):
        return ["must be an object."]
    errs: list[str] = []
    qid = q.get("id")
    if not isinstance(qid, str) or not QID.match(qid):
        errs.append("id must be q1, q2 and so on.")
    elif qid in seen:
        errs.append("its id is used twice.")
    seen.add(qid if isinstance(qid, str) else "")
    qtype = q.get("type")
    if qtype not in QUESTION_TYPES:
        errs.append(f"type must be one of {', '.join(QUESTION_TYPES)}.")
        return errs
    if not isinstance(q.get("prompt"), str) or not q["prompt"].strip():
        errs.append("give the prompt.")
    files = q.get("files", [])
    if not isinstance(files, list):
        errs.append("files must be a list.")
        files = []
    if qtype != "note" and not files:
        errs.append("name at least one file to hear.")
    labels = []
    for f in files:
        if not isinstance(f, dict):
            errs.append("each file must be an object.")
            continue
        rel = f.get("file")
        if not _rel_ok(rel):
            errs.append(f"file {rel!r} must be a .wav under audio/ in the ticket folder.")
        if not isinstance(f.get("label"), str) or not f["label"].strip():
            errs.append(f"file {rel}: give it a label.")
        else:
            labels.append(f["label"])
        if not isinstance(f.get("sha256"), str) or not HEX64.match(f["sha256"]):
            errs.append(f"file {rel}: sha256 must be 64 hex digits.")
        if not isinstance(f.get("source_path"), str) or not f["source_path"].strip():
            errs.append(f"file {rel}: give its source_path in the workshop.")
        la = f.get("listen_at", [])
        if not isinstance(la, list) or not all(isinstance(x, str) for x in la):
            errs.append(f"file {rel}: listen_at must be a list of plain words (may be empty).")
        pw = f.get("play_with", "")
        if pw not in ("", None) and not _rel_ok(pw):
            errs.append(f"file {rel}: play_with must be a .wav under audio/ in this ticket.")
        if pw and pw == rel:
            errs.append(f"file {rel}: play_with must be another file.")
    if len(set(labels)) != len(labels):
        errs.append("file labels must differ.")
    opts = q.get("options", [])
    step_labels: list[str] = []
    if qtype in ("pick_one", "pick_any"):
        if not isinstance(opts, list) or len(opts) < 2 or not all(
                isinstance(o, str) and o.strip() for o in opts):
            errs.append("options must be at least two labels.")
            opts = []
        elif len(set(opts)) != len(opts):
            errs.append("options must differ.")
    elif qtype == "pick_step":
        if len(files) != 1:
            errs.append("a pick_step question has exactly one stepped file.")
        if not isinstance(opts, list) or len(opts) < 2:
            errs.append("give at least two steps, each with label, start and end.")
            opts = []
        last_end = 0.0
        for o in opts:
            if not isinstance(o, dict) or not str(o.get("label", "")).strip():
                errs.append("each step needs a label, a start and an end.")
                continue
            a, b = parse_time(o.get("start")), parse_time(o.get("end"))
            if a is None or b is None or b <= a:
                errs.append(f"step {o.get('label')!r}: start and end must be times like 0:40, "
                            "with end after start.")
            elif a < last_end - 1e-9:
                errs.append(f"step {o.get('label')!r} starts before the step before it ends.")
            else:
                last_end = b
            step_labels.append(str(o["label"]))
        if len(set(step_labels)) != len(step_labels):
            errs.append("step labels must differ.")
    d = q.get("default")
    if d is not None and d != "":
        valid = {"pick_one": list(opts), "pick_step": step_labels, "pass_fail": ["pass", "fail"],
                 "keep_toss": ["keep", "toss"]}.get(qtype)
        if qtype == "pick_any":
            if not isinstance(d, list) or not set(d) <= set(opts):
                errs.append("default must be a list of its options.")
        elif qtype == "note":
            if not isinstance(d, str):
                errs.append("default must be text.")
        elif d not in valid:
            errs.append(f"default must be one of: {', '.join(map(str, valid))}.")
    if "allow_change" in q and not isinstance(q["allow_change"], bool):
        errs.append("allow_change must be true or false.")
    if not isinstance(q.get("readings", {}), dict):
        errs.append("readings must map a label to its readings.")
    return errs


@dataclass
class Ticket:
    id: str
    folder: Path
    data: dict
    sha256: str = ""  # of ticket.json as read
    manifest: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)  # why it is refused, in plain words

    @property
    def ok(self) -> bool:
        return not self.errors

    def questions(self) -> list[dict]:
        return self.data.get("questions", []) if isinstance(self.data, dict) else []

    def question_files(self, q: dict) -> list[str]:
        """Every file a question can play: its own and their play_with files."""
        out: list[str] = []
        for f in q.get("files", []) or []:
            for rel in (f.get("file"), f.get("play_with")):
                if rel and rel not in out:
                    out.append(rel)
        return out

    def named_files(self) -> dict[str, str | None]:
        """Every file the ticket names, with the sha256 ticket.json gives (None for a
        play_with file, which ticket.json names without one)."""
        out: dict[str, str | None] = {}
        for q in self.questions():
            for f in q.get("files", []) or []:
                out[f.get("file")] = f.get("sha256")
            for f in q.get("files", []) or []:
                pw = f.get("play_with")
                if pw and pw not in out:
                    out[pw] = None
        return out


class Bridge:
    def __init__(self, tickets_dir: Path, answers_dir: Path):
        self.tickets = Path(tickets_dir)
        self.answers = Path(answers_dir)

    def reachable(self) -> bool:
        try:
            return self.tickets.is_dir()
        except OSError:
            return False

    def answers_path(self, ticket_id: str) -> Path:
        if not SAFE_NAME.match(ticket_id):
            raise BridgeError("No such ticket.")
        return self.answers / f"{ticket_id}.json"

    def answered(self, ticket_id: str) -> bool:
        try:
            return self.answers_path(ticket_id).exists()
        except OSError:
            return False

    def read_answers(self, ticket_id: str) -> dict | None:
        """The answers file as written, or None if there is none (or it can't be read)."""
        try:
            return json.loads(self.answers_path(ticket_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def answered_tickets(self, limit: int = 10) -> list[dict]:
        """The latest answers files, newest first, each with the questions answered without
        listening. Read only; old answers stay until a person moves them."""
        try:
            files = [p for p in self.answers.glob("*.json") if not p.name.startswith(".")]
        except OSError:
            return []
        out = []
        for p in files:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict):
                continue
            tid = p.stem
            data = self._ticket_data(tid)
            title = data.get("title", "") if isinstance(data, dict) else ""
            out.append({"id": tid, "title": title, "record": rec,
                        "unheard": unheard(rec, data)})
        out.sort(key=lambda x: str(x["record"].get("answered_at", "")), reverse=True)
        return out[:limit]

    def _ticket_data(self, ticket_id: str) -> dict | None:
        try:
            return json.loads((self.tickets / ticket_id / "ticket.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def load(self, ticket_id: str, check_audio: bool = True) -> Ticket:
        if not SAFE_NAME.match(ticket_id):
            raise BridgeError("No such ticket.")
        folder = self.tickets / ticket_id
        path = folder / "ticket.json"
        if not path.is_file():
            raise BridgeError("No such ticket.")
        raw = path.read_bytes()
        t = Ticket(ticket_id, folder, {}, hashlib.sha256(raw).hexdigest())
        try:
            t.data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            t.errors.append(f"ticket.json can't be read as JSON ({e}).")
            return t
        t.errors += validate(t.data, ticket_id)
        t.manifest, merrs = read_manifest(folder / "MANIFEST.sha256")
        t.errors += merrs
        if t.ok and check_audio:
            t.errors += self._check_audio(t)
        return t

    def _check_audio(self, t: Ticket) -> list[str]:
        errs: list[str] = []
        for rel, sha in t.named_files().items():
            if rel not in t.manifest:
                errs.append(f"{rel} is not listed in MANIFEST.sha256.")
            elif sha is not None and sha != t.manifest[rel]:
                errs.append(f"{rel} has one SHA-256 in ticket.json and another in "
                            "MANIFEST.sha256.")
        for rel, sha in t.manifest.items():
            f = t.folder / rel
            if not _rel_ok(rel):
                errs.append(f"MANIFEST.sha256 names {rel}, which is not a .wav under audio/.")
            elif not f.is_file():
                errs.append(f"{rel} is missing from the ticket folder.")
            elif sha256_file(f) != sha:
                errs.append(f"{rel} changed since the ticket was written: its SHA-256 no "
                            "longer matches MANIFEST.sha256.")
        audio = t.folder / "audio"
        if audio.is_dir():
            for f in sorted(audio.rglob("*")):
                rel = f.relative_to(t.folder).as_posix()
                if f.is_file() and rel not in t.manifest and not f.name.startswith("."):
                    errs.append(f"{rel} is in the ticket folder but not in MANIFEST.sha256.")
        return errs

    def open_tickets(self) -> list[Ticket]:
        """Tickets waiting for a person, newest last. Names starting with a dot are being
        written and are ignored. Audio is checked when a ticket is opened, not here, so the
        scan every few seconds stays quick."""
        if not self.reachable():
            return []
        out = []
        for folder in sorted(p for p in self.tickets.iterdir() if p.is_dir()):
            if folder.name.startswith(".") or not SAFE_NAME.match(folder.name):
                continue
            if not (folder / "ticket.json").is_file() or self.answered(folder.name):
                continue
            out.append(self.load(folder.name, check_audio=False))
        return out

    def audio_file(self, ticket_id: str, rel: str) -> Path:
        """A ticket's audio, byte for byte, only if the ticket names it and it still matches
        both MANIFEST.sha256 and ticket.json."""
        t = self.load(ticket_id, check_audio=False)
        named = t.named_files()
        if rel not in named or not _rel_ok(rel):
            raise BridgeError("That file is not part of the ticket.")
        f = t.folder / rel
        if rel not in t.manifest or (named[rel] is not None and named[rel] != t.manifest[rel]):
            raise BridgeError(f"{rel} does not match MANIFEST.sha256; not played.")
        if not f.is_file() or sha256_file(f) != t.manifest[rel]:
            raise BridgeError(f"{rel} changed since the ticket was written; not played.")
        return f

    def answer(self, ticket_id: str, shown_sha256: str, by: str, role: str,
               answers: dict[str, dict], device: str = "") -> Path:
        """Check the answers against the ticket that was shown and write them, once."""
        t = self.load(ticket_id, check_audio=True)
        if not t.ok:
            raise BridgeError("This ticket is refused: " + " ".join(t.errors))
        if t.sha256 != shown_sha256:
            raise BridgeError("ticket.json changed since this page was opened. Open the "
                              "ticket again before answering.")
        if role not in ROLES:
            raise BridgeError("Only a producer or an operator can answer a ticket.")
        if self.answered(ticket_id):
            raise BridgeError("This ticket is already answered. A second round is a new "
                              "ticket.")
        clean = [_check_answer(t, q, answers.get(q["id"]) or {}) for q in t.questions()]
        record: dict = {
            "schema": ANSWERS_SCHEMA,
            "ticket_id": ticket_id,
            "ticket_sha256": t.sha256,
            "answered_by": by,
            "role": role,
            "answered_at": now_local(),
        }
        if device.strip():
            record["device"] = device.strip()
        record["answers"] = clean
        return self._write_once(ticket_id, record)

    def _write_once(self, ticket_id: str, record: dict) -> Path:
        final = self.answers_path(ticket_id)
        tmp = final.with_name(f".tmp-{ticket_id}.json")  # a dot name: sessions ignore it
        with _write_lock:
            if final.exists():
                raise BridgeError("This ticket is already answered. A second round is a new "
                                  "ticket.")
            self.answers.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(record, f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, final)
        return final


def unheard(record: dict, ticket: dict | None = None) -> list[str]:
    """The questions answered without listening: heard is empty although the question had
    files to play. heard: [] in the answers file is the signal; nothing is added to it."""
    no_files = set()
    if isinstance(ticket, dict):
        no_files = {q.get("id") for q in ticket.get("questions", []) or []
                    if isinstance(q, dict) and not q.get("files")}
    return [a.get("id") for a in record.get("answers", []) or []
            if isinstance(a, dict) and not a.get("heard") and a.get("id") not in no_files]


def _check_answer(t: Ticket, q: dict, a: dict) -> dict:
    qid, qtype = q["id"], q["type"]
    value = a.get("answer")
    note = str(a.get("note") or "").strip()
    can_change = qtype != "note" and q.get("allow_change", True)
    if qtype in ("pick_one", "pick_any"):
        labels = list(q.get("options", []))
    elif qtype == "pick_step":
        labels = [str(o["label"]) for o in q.get("options", [])]
    else:
        labels = {"pass_fail": ["pass", "fail"], "keep_toss": ["keep", "toss"]}.get(qtype, [])
    if value == "change":
        if not can_change:
            raise BridgeError(f"{qid}: Change is not offered for this question.")
    elif qtype == "pick_any":
        if not isinstance(value, list) or not set(value) <= set(labels):
            raise BridgeError(f"{qid}: tick from its options only.")
        value = [x for x in labels if x in value]
    elif qtype == "note":
        value = str(value or "").strip()
        if not value:
            raise BridgeError(f"{qid}: write your answer.")
    elif value not in labels:
        raise BridgeError(f"{qid}: give an answer ({', '.join(labels)}"
                          f"{' or change' if can_change else ''}).")
    playable = t.question_files(q)
    heard = []
    for rel in a.get("heard") or []:
        if rel not in playable:
            raise BridgeError(f"{qid}: {rel} is not part of this question.")
        if rel not in [h["file"] for h in heard]:
            heard.append({"file": rel, "sha256": t.manifest[rel]})
    out = {"id": qid, "answer": value, "note": note, "heard": heard}
    if value == "change":
        ch = a.get("change") or {}
        tags = list(ch.get("tags") or [])
        bad = [x for x in tags if x not in CHANGE_TAGS]
        if bad:
            raise BridgeError(f"{qid}: {', '.join(bad)} is not a change tag.")
        text = str(ch.get("text") or "").strip()
        marks = [str(m).strip() for m in ch.get("time_marks") or [] if str(m).strip()]
        if any(parse_time(m) is None for m in marks):
            raise BridgeError(f"{qid}: time marks are times like 0:42.")
        if not tags and not text and not marks:
            raise BridgeError(f"{qid}: say what to change (a tag, words or a time mark).")
        out["change"] = {"tags": list(dict.fromkeys(tags)), "text": text,
                         "time_marks": marks}
    return out
