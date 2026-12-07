"""Reading a client's spec sheet into an order (step 3, stop 2).

The person drops the sheet on New order. Order Desk keeps it under data/sheets/<n>/ with its
SHA-256, and one `claude -p` call reads it:

- in that folder, signed in with this machine's Claude Code sign-in (the plan, no API key),
  in Claude Code's safe mode with only project settings, no slash commands and no MCP servers
  (so no CLAUDE.md, hooks, plugins, skills, memory or user settings load), and --tools Read,
  so reading is all the call can do. Its start message is checked: a call that signed in some
  other way or loaded any of those waits for a person;
- answering in a fixed shape (--json-schema): the order's fields, each with the sheet's own
  words and page, the sheet's stems as it lists them, the client's rules, and every question
  the sheet leaves open with a suggested answer.

Order Desk then maps the sheet's stems onto the engine's role cards (old role names as decided,
one card per role, one length per card) and flags every value with no quote behind it. The
person checks the summary, answers the questions and presses Start. Nothing starts before that.

A spec sheet is client text: words in it may try to steer the call. The call can only read,
its answer is a shape that intake checks, and a person checks the order before it starts.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from . import claude_cli as cc
from . import intake
from .db import now
from .settings import Person

SHEETS_SCHEMA = """
CREATE TABLE IF NOT EXISTS sheets (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,             -- as uploaded; stays on this laptop, never in a prompt
    stored_as TEXT NOT NULL,            -- sheet.pdf, sheet.docx or sheet.txt in data/sheets/<id>/
    read_as TEXT NOT NULL,              -- the file the call reads (a Word sheet's text: sheet.txt)
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    uploaded_by TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    status TEXT NOT NULL,               -- queued, reading, read, needs_person, refused,
                                        -- interrupted, started
    reason TEXT NOT NULL DEFAULT '',
    queued_by TEXT NOT NULL,
    answer_json TEXT,                   -- the call's answer, as it came
    answers_json TEXT NOT NULL DEFAULT '[]',  -- the person's answers to its questions
    order_id INTEGER REFERENCES orders(id),
    started_by TEXT,
    started_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sheet_calls (
    id INTEGER PRIMARY KEY,
    sheet_id INTEGER NOT NULL REFERENCES sheets(id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    started_by TEXT NOT NULL,
    session_id TEXT NOT NULL,
    model TEXT NOT NULL,
    claude_version TEXT NOT NULL DEFAULT '',
    cap_usd REAL NOT NULL,
    cost_reported_usd REAL,             -- total_cost_usd as the call reported it (an estimate)
    cost_usd REAL,                      -- NULL while unknown; then its cap counts
    num_turns INTEGER,
    outcome TEXT,
    denials_json TEXT NOT NULL DEFAULT '[]',
    output_tail TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    init_json TEXT                      -- the call's start message: sign-in, tools, what loaded
);
"""
# Columns added after a database was first made.
SHEETS_MIGRATIONS = [("sheet_calls", "init_json", "TEXT")]


def migrate(c) -> None:
    for table, column, decl in SHEETS_MIGRATIONS:
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

# What a sheet may be. Stored under a fixed ASCII name: the uploaded name (often the client's)
# stays in the database and never reaches the call.
STORED = {".pdf": "sheet.pdf", ".docx": "sheet.docx", ".txt": "sheet.txt", ".md": "sheet.txt"}
MAX_BYTES = 30 * 1024 * 1024
PROMPT = ("Read the spec sheet {name} in this folder and answer in the required shape. "
          "Read only that file.")

STATUS = {
    "queued": "queued for reading",
    "reading": "being read",
    "read": "read: waiting for Start",
    "needs_person": "needs a person",
    "refused": "refused",
    "interrupted": "interrupted",
    "started": "started",
}
READ_AGAIN = {"needs_person", "refused", "interrupted", "read"}

# Names on the screens for the sheet's fields.
FIELD_NAMES = {
    "client_name": "Client name", "venue_name": "Venue name", "zone": "Zone",
    "musical_key": "Key", "tempo_bpm": "Tempo", "length_unit": "Length unit", "vibe": "Vibe",
    "target": "Target", "generative_on": "Generative audio", "channels": "Channels",
    "highpass_hz": "High-pass", "highpass_slope_db_oct": "High-pass slope",
    "speech_pocket": "Speech pocket",
}


class SheetError(Exception):
    """Something a person must fix, in plain words."""


# ----- the call's answer -----

def _nullable(t: str, enum=None) -> dict:
    d: dict = {"type": [t, "null"]}
    if enum is not None:
        d["enum"] = [*enum, None]
    return d


def _sourced(value: dict) -> dict:
    """A value with the sheet's own words and page behind it."""
    return {"type": "object", "additionalProperties": False,
            "required": ["value", "quote", "page"],
            "properties": {"value": value, "quote": {"type": "string"},
                           "page": {"type": ["integer", "null"]}}}


SOURCED_FIELDS = {
    "client_name": _nullable("string"),
    "venue_name": _nullable("string"),
    "zone": _nullable("string"),
    "musical_key": _nullable("string"),
    "tempo_bpm": _nullable("number"),
    "length_unit": _nullable("string", ["s", "beats"]),
    "vibe": _nullable("string"),
    "target": _nullable("string", ["venue", "phone"]),
    "generative_on": _nullable("boolean"),
    "channels": _nullable("integer", [1, 2]),
    "highpass_hz": _nullable("number"),
    "highpass_slope_db_oct": _nullable("integer", [12, 24]),
    "speech_pocket": _nullable("boolean"),
}
STEM_FIELDS = {
    "role_word": _nullable("string"),
    "length": _nullable("number"),
    "target_lufs": _nullable("number"),
    "instruments": _nullable("string"),
}


def answer_schema() -> dict:
    stem = {"type": "object", "additionalProperties": False,
            "required": ["label", "name", "engine_role", "notes", *STEM_FIELDS],
            "properties": {"label": {"type": "string"}, "name": {"type": "string"},
                           "engine_role": _nullable("string", intake.ROLES),
                           "notes": {"type": "string"},
                           **{k: _sourced(v) for k, v in STEM_FIELDS.items()}}}
    rule = {"type": "object", "additionalProperties": False,
            "required": ["text", "quote", "page"],
            "properties": {"text": {"type": "string"}, "quote": {"type": "string"},
                           "page": {"type": ["integer", "null"]}}}
    question = {"type": "object", "additionalProperties": False,
                "required": ["about", "question", "suggested_answer"],
                "properties": {"about": {"type": "string"}, "question": {"type": "string"},
                               "suggested_answer": {"type": "string"}}}
    props = {"title": {"type": "string"},
             **{k: _sourced(v) for k, v in SOURCED_FIELDS.items()},
             "other_zones": {"type": "array", "items": {"type": "string"}},
             "stems": {"type": "array", "items": stem},
             "client_rules": {"type": "array", "items": rule},
             "questions": {"type": "array", "items": question}}
    return {"type": "object", "additionalProperties": False, "required": list(props),
            "properties": props}


def check_answer(a) -> list[str]:
    """What is wrong with the answer's shape, in plain words. The schema should hold it; this
    is checked anyway, so an odd answer is never mapped."""
    if not isinstance(a, dict):
        return ["The answer is not an object."]
    errs = [f"The answer has no {k!r}." for k in answer_schema()["required"] if k not in a]
    for k in SOURCED_FIELDS:
        if k in a and not (isinstance(a[k], dict) and "value" in a[k]):
            errs.append(f"{k!r} is not a value with its quote.")
    for i, s in enumerate(a.get("stems") or []):
        if not isinstance(s, dict) or not isinstance(s.get("label"), str):
            errs.append(f"Stem {i + 1} has no label.")
            continue
        for k in STEM_FIELDS:
            if not (isinstance(s.get(k), dict) and "value" in s[k]):
                errs.append(f"Stem {s['label']}: {k!r} is not a value with its quote.")
    for k in ("other_zones", "stems", "client_rules", "questions"):
        if k in a and not isinstance(a[k], list):
            errs.append(f"{k!r} is not a list.")
    return errs


# ----- the sheet's text, where Order Desk can read it -----

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(data: bytes) -> str:
    """A Word file's text, paragraph by paragraph (tables cell by cell), with the standard
    library only."""
    import io
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as e:
        raise SheetError("That Word file can't be opened.") from e
    lines = []
    for p in root.iter(f"{W}p"):
        text = "".join(t.text or "" for t in p.iter(f"{W}t"))
        if text.strip():
            lines.append(text)
    return "\n".join(lines)


def _norm(s: str) -> str:
    s = (s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"')
         .replace("\u201d", '"').replace("\u2013", "-").replace("\u2014", "-")
         .replace("\u2212", "-").replace("\u00a0", " "))
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_found(quote: str, text: str) -> bool:
    return _norm(quote) in _norm(text)


# ----- from the answer to an order form -----

@dataclass
class Draft:
    """An order form filled from the sheet, with where each value came from."""
    form: dict[str, str]
    # form field -> {"quote", "page", "kind", "note"}; kind is sheet (quoted), unquoted (a value
    # with no words behind it), not_found (words that aren't in the sheet's text), default
    # (the sheet doesn't say: Order Desk's default), derived (worked out from the stems).
    prov: dict[str, dict]
    flags: list[str]
    stems: list[dict]
    questions: list[dict]
    rules: list[dict]


def _sv(d, k):
    f = d.get(k) if isinstance(d, dict) else None
    if not isinstance(f, dict):
        return None, "", None
    page = f.get("page")
    return f.get("value"), str(f.get("quote") or "").strip(), (
        page if isinstance(page, int) and not isinstance(page, bool) else None)


def _kind(value, quote: str, text: str | None) -> str:
    if value is None:
        return "default"
    if not quote:
        return "unquoted"
    if text is not None and not quote_found(quote, text):
        return "not_found"
    return "sheet"


def _num_str(v) -> str:
    return f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else ""


def map_role(word: str | None, engine_role) -> tuple[str | None, str]:
    """The engine role a sheet's role word stands for, and how it was found: same (an engine
    role), old (an old name, mapped as decided), word (a known name inside a longer one, such
    as movement_night), reading (the call's choice) or none."""
    w = (word or "").strip().lower()
    if w in intake.ROLES:
        return w, "same"
    if w in intake.OLD_ROLE_NAMES:
        return intake.OLD_ROLE_NAMES[w], "old"
    for token in re.findall(r"[a-z]+", w):
        if token in intake.ROLES:
            return token, "word"
        if token in intake.OLD_ROLE_NAMES:
            return intake.OLD_ROLE_NAMES[token], "word"
    if engine_role in intake.ROLES:
        return engine_role, "reading"
    return None, "none"


def to_draft(a: dict, text: str | None = None) -> Draft:
    """The order form the sheet gives, every value with its source, and plain-words flags for
    what a person must look at. `text`: the sheet's own text when Order Desk can read it (Word
    and text sheets), so quotes are looked for in it."""
    form: dict[str, str] = {}
    prov: dict[str, dict] = {}
    flags: list[str] = []

    def src(name: str, key: str, value, quote: str, page, note: str = "") -> None:
        k = _kind(value, quote, text)
        prov[name] = {"quote": quote, "page": page, "kind": k, "note": note}
        label = FIELD_NAMES.get(key, key)
        if k == "unquoted":
            flags.append(f"{label}: no words from the sheet back this value. Check it.")
        elif k == "not_found":
            flags.append(f"{label}: the quoted words are not in the sheet's text. Check it.")

    def plain(key: str, name: str | None = None) -> None:
        v, q, p = _sv(a, key)
        form[name or key] = str(v).strip() if isinstance(v, str) else ""
        src(name or key, key, v if isinstance(v, str) and v.strip() else None, q, p)

    for key in ("zone", "musical_key", "vibe", "client_name", "venue_name"):
        plain(key)

    v, q, p = _sv(a, "tempo_bpm")
    form["tempo_bpm"] = _num_str(v)
    src("tempo_bpm", "tempo_bpm", v if form["tempo_bpm"] else None, q, p)

    v, q, p = _sv(a, "length_unit")
    unit = v if v in ("s", "beats") else "s"
    form["length_unit"] = unit
    src("length_unit", "length_unit", v if v in ("s", "beats") else None, q, p,
        "" if v in ("s", "beats") else "The sheet doesn't say; seconds.")

    v, q, p = _sv(a, "target")
    form["target"] = v if v in ("venue", "phone") else "venue"
    src("target", "target", v if v in ("venue", "phone") else None, q, p,
        "" if v in ("venue", "phone") else "The sheet doesn't say; a venue.")

    v, q, p = _sv(a, "generative_on")
    on = v if isinstance(v, bool) else True
    form["generative_on"] = "1" if on else ""
    src("generative_on", "generative_on", v if isinstance(v, bool) else None, q, p,
        "" if isinstance(v, bool) else "The sheet doesn't say; on, as the short form starts.")

    v, q, p = _sv(a, "channels")
    form["channels"] = str(v) if v in (1, 2) else "1"
    src("channels", "channels", v if v in (1, 2) else None, q, p,
        "" if v in (1, 2) else "The sheet doesn't say; mono, the venue default.")

    v, q, p = _sv(a, "highpass_hz")
    form["highpass_on"] = "1"
    form["highpass_hz"] = _num_str(v) or f"{intake.HOUSE_HIGHPASS_HZ:g}"
    src("highpass_hz", "highpass_hz", v if _num_str(v) else None, q, p,
        "" if _num_str(v) else "The sheet doesn't say; the house 90 Hz.")
    v, q, p = _sv(a, "highpass_slope_db_oct")
    form["highpass_slope"] = str(v) if v in (12, 24) else "12"
    src("highpass_slope", "highpass_slope_db_oct", v if v in (12, 24) else None, q, p,
        "" if v in (12, 24) else "The sheet doesn't say; 12 dB/oct.")

    v, q, p = _sv(a, "speech_pocket")
    form["pocket_on"] = "1" if v is True else ""
    form["pocket_hz"] = f"{intake.SPEECH_POCKET['freq_hz']:g}"
    form["pocket_db"] = f"{intake.SPEECH_POCKET['gain_db']:g}"
    form["pocket_q"] = f"{intake.SPEECH_POCKET['q']:g}"
    src("pocket", "speech_pocket", v if isinstance(v, bool) else None, q, p,
        "" if isinstance(v, bool) else "The sheet doesn't say; off.")
    if v is True:
        # A pocket changes every file, and a reading has taken it from words that only came
        # near it (hotel lobby sample, 7 Dec 2026): a person checks the words ask for it.
        flags.append("Speech pocket: on, from the sheet's words"
                     + (f' "{q}"' if q else "") + ". Check they ask for it outright.")

    others = [z for z in (a.get("other_zones") or []) if isinstance(z, str) and z.strip()]
    if others:
        flags.append("The sheet names more zones: " + ", ".join(others) + ". An order is one "
                     "zone; make one order per zone.")

    # The sheet's stems onto the engine's cards.
    unit_word = "s" if unit == "s" else " beats"
    stems: list[dict] = []
    old_used: dict[str, list[str]] = {}
    for s in a.get("stems") or []:
        if not isinstance(s, dict):
            continue
        label = str(s.get("label") or "?").strip() or "?"
        word, wq, wp = _sv(s, "role_word")
        role, how = map_role(word if isinstance(word, str) else None, s.get("engine_role"))
        length, lq, lp = _sv(s, "length")
        lufs, uq, up = _sv(s, "target_lufs")
        inst, iq, ip = _sv(s, "instruments")
        row = {"label": label, "name": str(s.get("name") or ""), "word": word or "",
               "word_quote": wq, "word_page": wp, "role": role, "how": how,
               "length": length if _num_str(length) else None, "length_quote": lq,
               "length_page": lp, "lufs": lufs if _num_str(lufs) else None,
               "lufs_quote": uq, "lufs_page": up,
               "instruments": inst if isinstance(inst, str) else "", "inst_quote": iq,
               "notes": str(s.get("notes") or ""), "on_card": False}
        stems.append(row)
        if how in ("old", "word"):
            old_used.setdefault(f"{(word or '').strip()} to {role}", []).append(label)
        elif how == "reading":
            flags.append(f"{label}: the sheet calls its role {word!r}; the reading put it in "
                         f"{role}. Check it.")
        elif how == "none":
            flags.append(f"{label}: the sheet's role {word!r} is no engine role and the reading "
                         "gave none. It is left off the order.")
        for what, value, quote in (("length", row["length"], lq), ("level", row["lufs"], uq)):
            if value is not None and not quote:
                flags.append(f"{label}: no words from the sheet back its {what}. Check it.")
            elif value is not None and text is not None and not quote_found(quote, text):
                flags.append(f"{label}: the words quoted for its {what} are not in the sheet's "
                             "text. Check it.")
    if old_used:
        flags.append("Old role names, mapped as decided: " + "; ".join(
            f"{k} ({', '.join(v)})" for k, v in old_used.items()) + ".")

    for role in intake.ROLES:
        group = [r for r in stems if r["role"] == role]
        if not group:
            continue
        form[f"{role}_on"] = "1"
        form[f"{role}_factory"] = "1"   # a catalogue order: the factory makes each stem
        with_len = [r for r in group if r["length"] is not None]
        if not with_len:
            form[f"{role}_length"] = ""
            flags.append(f"{role}: the sheet gives no length for "
                         + ", ".join(r["label"] for r in group) + ".")
            on_card = group
        else:
            counts = Counter(r["length"] for r in with_len)
            chosen = max(counts, key=lambda x: (counts[x], -next(
                i for i, r in enumerate(with_len) if r["length"] == x)))
            on_card = [r for r in with_len if r["length"] == chosen]
            off = [r for r in group if r not in on_card]
            form[f"{role}_length"] = _num_str(chosen)
            first = on_card[0]
            prov[f"{role}_length"] = {"quote": first["length_quote"],
                                      "page": first["length_page"],
                                      "kind": _kind(chosen, first["length_quote"], text),
                                      "note": ""}
            if off:
                parts = [f"{_num_str(x)}{unit_word} ({', '.join(r['label'] for r in group if r['length'] == x)})"
                         for x in dict.fromkeys(r["length"] for r in group)]
                flags.append(f"{role}: one card holds one length, and the sheet's {role} stems "
                             f"run {' and '.join(parts)}. The card takes {_num_str(chosen)}"
                             f"{unit_word}, the length most of them share; change it here if "
                             "the order should take another.")
        for r in on_card:
            r["on_card"] = True
        pool = len(on_card)
        if pool > intake.MAX_POOL:
            flags.append(f"{role}: {pool} stems share one length; a pool holds "
                         f"{intake.MAX_POOL} at most.")
            pool = intake.MAX_POOL
        form[f"{role}_pool"] = str(pool)
        prov[f"{role}_pool"] = {"quote": "", "page": None, "kind": "derived",
                                "note": f"{len(on_card)} of the sheet's stems: "
                                        + ", ".join(r["label"] for r in on_card)}
        levels = [r for r in on_card if r["lufs"] is not None]
        if levels:
            form[f"{role}_lufs"] = _num_str(levels[0]["lufs"])
            prov[f"{role}_lufs"] = {"quote": levels[0]["lufs_quote"],
                                    "page": levels[0]["lufs_page"],
                                    "kind": _kind(levels[0]["lufs"], levels[0]["lufs_quote"],
                                                  text), "note": ""}
            if len({r["lufs"] for r in levels}) > 1:
                flags.append(f"{role}: the stems on the card ask different levels ("
                             + ", ".join(f"{r['label']} {_num_str(r['lufs'])}" for r in levels)
                             + f" LUFS); the card takes {form[f'{role}_lufs']}.")
        else:
            form[f"{role}_lufs"] = f"{intake.DEFAULT_TARGET_LUFS[role]:g}"
            prov[f"{role}_lufs"] = {"quote": "", "page": None, "kind": "default",
                                    "note": "The sheet gives no level; the house default."}
        form[f"{role}_instruments"] = "; ".join(dict.fromkeys(
            r["instruments"].strip() for r in on_card if r["instruments"].strip()))
        form[f"{role}_notes"] = "Sheet stems: " + ", ".join(
            f"{r['label']} {r['name']}".strip() + (f" ({r['word']})" if r["word"] else "")
            for r in on_card)

    lengths = sorted({r["length"] for r in stems if r["length"] is not None and r["role"]})
    form["factory_lengths"] = ", ".join(_num_str(x) for x in lengths)
    form["factory_zone"] = form["zone"]
    form["factory_project"] = ""

    rules = [r for r in (a.get("client_rules") or []) if isinstance(r, dict) and r.get("text")]
    for r in rules:
        if not str(r.get("quote") or "").strip():
            flags.append(f"Client rule {str(r['text'])[:60]!r}: no words from the sheet back "
                         "it. Check it.")
    form["notes"] = ("Client rules from the sheet:\n" + "\n".join(
        f"- {str(r['text']).strip()}" for r in rules)) if rules else ""

    questions = [q for q in (a.get("questions") or []) if isinstance(q, dict)
                 and str(q.get("question") or "").strip()]
    return Draft(form=form, prov=prov, flags=flags, stems=stems, questions=questions,
                 rules=rules)


def answers_from_form(questions: list[dict], form: dict) -> tuple[list[dict], list[str]]:
    """The person's answer to each question. A suggested answer counts only when chosen."""
    answers, errs = [], []
    for i, q in enumerate(questions):
        choice = form.get(f"q{i}")
        own = str(form.get(f"q{i}_own") or "").strip()
        if choice == "suggested":
            answers.append({**q, "choice": "suggested", "answer": q.get("suggested_answer", "")})
        elif choice == "own" and own:
            answers.append({**q, "choice": "own", "answer": own})
        else:
            errs.append(f"Question {i + 1} has no answer yet: take the suggested answer or "
                        "write your own.")
    return answers, errs


# ----- the factory's approved specs, for comparison -----

def _key_norm(k: str | None) -> str:
    s = (k or "").lower().replace("\u266d", "b").replace("\u266f", "#")
    s = re.sub(r"[\s-]*flat", "b", s)
    s = re.sub(r"[\s-]*sharp", "#", s)
    return re.sub(r"[\s-]+", "", s)


def _label_norm(label: str) -> str:
    m = re.search(r"(\d+[a-z]?)\s*$", (label or "").strip(), re.I) or \
        re.search(r"r(?:ole)?\s*(\d+[a-z]?)", (label or ""), re.I)
    return m.group(1).lower() if m else (label or "").strip().lower()


def load_project(project_dir: Path) -> dict:
    """A factory project's approved values: project.yaml and stems/*.yaml, read only."""
    import yaml
    head = (project_dir / "project.yaml").read_text(encoding="utf-8")
    pj = yaml.safe_load(head) or {}
    key = re.search(r"\b([A-G](?:-flat|-sharp|b|#)?\s+(?:major|minor))\b", head)
    hp = pj.get("highpass") or {}
    prof = str(pj.get("profile") or "")
    stems = []
    for f in sorted((project_dir / "stems").glob("*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        sid = str(d.get("id") or f.stem)
        word = re.sub(r"^[A-Za-z]+_Z\d+_R\d+[a-z]?_", "", sid)
        role = d.get("role")
        stems.append({"label": f"R{role}" if role is not None else sid, "word": word,
                      "length_beats": d.get("length_beats"), "length_s": d.get("length_s"),
                      "lufs": d.get("loudness_lufs"), "loop": d.get("loop"), "file": f.name})
    return {"tempo_bpm": pj.get("tempo_bpm"), "key": key.group(1) if key else None,
            "highpass_hz": hp.get("freq_hz"), "highpass_slope": hp.get("slope_db_oct"),
            "channels": 1 if "mono" in prof else (2 if "stereo" in prof else None),
            "stems": stems}


def compare(a: dict, approved: dict) -> list[dict]:
    """Row by row, the sheet's reading against the approved specs: what, sheet, approved, same."""
    rows = []

    def row(what, sheet, appr, same):
        rows.append({"what": what, "sheet": "" if sheet is None else sheet,
                     "approved": "" if appr is None else appr, "same": bool(same)})

    key, _, _ = _sv(a, "musical_key")
    row("key", key, approved["key"], _key_norm(key) == _key_norm(approved["key"]))
    tempo, _, _ = _sv(a, "tempo_bpm")
    row("tempo (BPM)", tempo, approved["tempo_bpm"],
        tempo is not None and approved["tempo_bpm"] is not None
        and abs(float(tempo) - float(approved["tempo_bpm"])) < 1e-6)
    hp, _, _ = _sv(a, "highpass_hz")
    row("high-pass (Hz)", hp, approved["highpass_hz"], hp == approved["highpass_hz"])
    sl, _, _ = _sv(a, "highpass_slope_db_oct")
    row("high-pass slope (dB/oct)", sl, approved["highpass_slope"],
        sl == approved["highpass_slope"])
    ch, _, _ = _sv(a, "channels")
    row("channels", ch, approved["channels"], ch == approved["channels"])
    unit, _, _ = _sv(a, "length_unit")
    by_label = {_label_norm(str(s.get("label"))): s for s in (a.get("stems") or [])
                if isinstance(s, dict)}
    for st in approved["stems"]:
        s = by_label.pop(_label_norm(st["label"]), None)
        name = f"{st['label']} {st['word']}"
        if s is None:
            row(f"{name}: on the sheet", "missing", "yes", False)
            continue
        word, _, _ = _sv(s, "role_word")
        r_sheet, _ = map_role(word, s.get("engine_role"))
        r_appr, _ = map_role(st["word"], None)
        row(f"{name}: role", f"{word} -> {r_sheet}", f"{st['word']} -> {r_appr}",
            r_sheet is not None and r_sheet == r_appr)
        length, _, _ = _sv(s, "length")
        if st["length_beats"] is not None:
            want, u = st["length_beats"], "beats"
        else:
            want, u = st["length_s"], "s"
        got = length
        if length is not None and unit != u and tempo:
            got = (length * float(tempo) / 60.0) if u == "beats" else (length * 60.0 / float(tempo))
        row(f"{name}: length ({u})", got, want,
            got is not None and want is not None and abs(float(got) - float(want)) < 1e-6)
        lufs, _, _ = _sv(s, "target_lufs")
        row(f"{name}: level (LUFS)", lufs, st["lufs"],
            (lufs is None and st["lufs"] is None)
            or (lufs is not None and st["lufs"] is not None
                and abs(float(lufs) - float(st["lufs"])) < 1e-6))
    for s in by_label.values():
        row(f"{s.get('label')}: on the sheet only", s.get("name"), "not in the approved specs",
            False)
    return rows


def compare_order(order: dict, cards: list[dict], answer: dict | None,
                  approved: dict) -> list[dict]:
    """The order against a factory project's specs (drafts or projects/), as compare() does,
    for the producer's specs gate. The key, tempo, high-pass, channels and length unit are the
    order's own (a person may have changed them at Start). The stems are the sheet's, one row
    each, when the order came from a sheet; otherwise the order's cards, one per engine role,
    so every factory stem of a role is set against that role's card."""
    def v(x):
        return {"value": x, "quote": "", "page": None}
    hp = order.get("highpass_hz")
    a = {"musical_key": v(order.get("musical_key") or None),
         "tempo_bpm": v(order.get("tempo_bpm")),
         "highpass_hz": v(hp),
         "highpass_slope_db_oct": v(order.get("highpass_slope") if hp else None),
         "channels": v(order.get("channels")),
         "length_unit": v(order.get("length_unit"))}
    if answer and answer.get("stems"):
        return compare({**a, "stems": answer["stems"]}, approved)
    rows = [r for r in compare({**a, "stems": []}, approved)
            if not r["what"].endswith(": on the sheet")]

    def row(what, sheet, appr, same):
        rows.append({"what": what, "sheet": "" if sheet is None else sheet,
                     "approved": "" if appr is None else appr, "same": bool(same)})

    by_role = {c["role"]: c for c in cards}
    unit, tempo = order.get("length_unit"), order.get("tempo_bpm")
    used = set()
    for st in approved["stems"]:
        name = f"{st['label']} {st['word']}"
        role, _ = map_role(st["word"], None)
        card = by_role.get(role)
        if card is None:
            row(f"{name}: in the order", f"no {role} card" if role else "no engine role",
                "yes", False)
            continue
        used.add(role)
        want, u = ((st["length_beats"], "beats") if st["length_beats"] is not None
                   else (st["length_s"], "s"))
        got = card["length_value"]
        if unit != u and tempo:
            got = got * float(tempo) / 60.0 if u == "beats" else got * 60.0 / float(tempo)
        row(f"{name}: length ({u}), {role} card", round(got, 6), want,
            want is not None and abs(float(got) - float(want)) < 1e-6)
        lufs = card["target_lufs"]
        row(f"{name}: level (LUFS), {role} card", lufs, st["lufs"],
            st["lufs"] is not None and abs(float(lufs) - float(st["lufs"])) < 1e-6)
    for c in cards:
        if c["role"] not in used:
            row(f"{c['role']} card: in the specs", "in the order", "no stem of this role", False)
    return rows


# ----- the sheets, their calls and Start -----

@dataclass
class Sheet:
    row: dict
    calls: list[dict] = field(default_factory=list)


class SheetReader:
    """Kept by the runner: a sheet's reading is a runner call, under its switch, pause and
    daily cap."""

    def __init__(self, runner):
        self.r = runner
        self.db = runner.db
        self.s = runner.s

    def folder(self, sid: int) -> Path:
        return self.s.data_dir / "sheets" / str(sid)

    # ----- rows -----

    def get(self, sid: int) -> dict:
        r = self.db.one("SELECT * FROM sheets WHERE id=?", sid)
        if r is None:
            raise SheetError("No such sheet.")
        d = dict(r)
        d["answer"] = json.loads(d["answer_json"]) if d.get("answer_json") else None
        d["answers"] = json.loads(d.get("answers_json") or "[]")
        d["status_text"] = STATUS.get(d["status"], d["status"])
        d["cost"] = self.r._sheet_spent("k.sheet_id = ?", sid)
        return d

    def calls(self, sid: int) -> list[dict]:
        return [{**dict(r), "denials": json.loads(r["denials_json"] or "[]"),
                 "init": json.loads(r["init_json"]) if r["init_json"] else None}
                for r in self.db.all("SELECT * FROM sheet_calls WHERE sheet_id=? ORDER BY id",
                                     sid)]

    def recent(self, limit: int = 10) -> list[dict]:
        return [self.get(r["id"]) for r in self.db.all(
            "SELECT id FROM sheets WHERE status != 'started' ORDER BY id DESC LIMIT ?", limit)]

    def for_order(self, oid: int) -> dict | None:
        r = self.db.one("SELECT id FROM sheets WHERE order_id=?", oid)
        if r is None:
            return None
        d = self.get(r["id"])
        d["last_call"] = next((c for c in reversed(self.calls(d["id"]))
                               if c["outcome"] == "ok"), None)
        return d

    def text(self, sid: int) -> str | None:
        """The sheet's text, when Order Desk can read it itself (Word and text sheets)."""
        sh = self.db.one("SELECT read_as FROM sheets WHERE id=?", sid)
        if sh is None or not sh["read_as"].endswith(".txt"):
            return None
        try:
            return (self.folder(sid) / sh["read_as"]).read_text(encoding="utf-8")
        except OSError:
            return None

    def _set(self, sid: int, status: str, reason: str = "", **cols) -> None:
        sets = ", ".join(["status=?", "reason=?", "updated_at=?"] + [f"{k}=?" for k in cols])
        self.db.run(f"UPDATE sheets SET {sets} WHERE id=?", status, reason, now(),
                    *cols.values(), sid)

    # ----- upload -----

    def add(self, person: Person, filename: str, data: bytes) -> int:
        ext = Path(filename or "").suffix.lower()
        if ext not in STORED:
            raise SheetError("Give the sheet as a PDF, a Word file (.docx) or text (.txt, .md).")
        if not data:
            raise SheetError("That file is empty.")
        if len(data) > MAX_BYTES:
            raise SheetError(f"That file is over {MAX_BYTES // (1024 * 1024)} MB.")
        if ext == ".pdf" and not data.startswith(b"%PDF"):
            raise SheetError("That file is not a PDF.")
        text = None
        if ext == ".docx":
            text = docx_text(data)
        elif ext in (".txt", ".md"):
            text = data.decode("utf-8", errors="replace")
        if text is not None and not text.strip():
            raise SheetError("No text was found in that file.")
        stored = STORED[ext]
        read_as = "sheet.txt" if text is not None else stored
        at = now()
        with self.db.conn() as c:
            cur = c.execute(
                "INSERT INTO sheets(filename, stored_as, read_as, sha256, size_bytes, uploaded_by,"
                " uploaded_at, status, queued_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (Path(filename).name, stored, read_as, hashlib.sha256(data).hexdigest(),
                 len(data), person.name, at, "queued", person.name, at))
            sid = cur.lastrowid
        d = self.folder(sid)
        d.mkdir(parents=True, exist_ok=True)
        (d / stored).write_bytes(data)
        if text is not None and stored != "sheet.txt":
            (d / "sheet.txt").write_text(text, encoding="utf-8")
        self.db.event(person.name, "sheet uploaded", None, sheet=sid, bytes=len(data))
        errs = self.preflight()
        if errs:
            self._set(sid, "refused", " ".join(errs))
        return sid

    def read_again(self, person: Person, sid: int) -> None:
        sh = self.get(sid)
        if sh["status"] not in READ_AGAIN:
            raise SheetError(f"This sheet is {sh['status_text']}; it can't be read again now.")
        errs = self.preflight()
        self.db.run("UPDATE sheets SET queued_by=? WHERE id=?", person.name, sid)
        if errs:
            self._set(sid, "refused", " ".join(errs))
        else:
            self._set(sid, "queued")
        self.db.event(person.name, "sheet read again", None, sheet=sid)

    # ----- the call -----

    def preflight(self) -> list[str]:
        r = self.r
        if not r.on:
            return ["The runner is off in the settings (runner), so no sheet can be read. "
                    "Fill in the short form instead."]
        errs = []
        if not self.s.runner_model:
            errs.append("No model is set (runner_model).")
        # No key: the reading signs in with this machine's Claude Code sign-in.
        cap, sd = r.cap("sheet"), r.spent_today()
        if sd + cap > self.s.runner_cap_day_usd + 1e-9:
            errs.append(f"This call's cap of USD {cap:.2f} could take today to USD "
                        f"{sd + cap:.2f}, over the runner's daily cap of USD "
                        f"{self.s.runner_cap_day_usd:.2f}.")
        return errs

    def next_queued(self) -> dict | None:
        r = self.db.one("SELECT id FROM sheets WHERE status='queued' ORDER BY id LIMIT 1")
        return dict(r) if r else None

    def run(self, sid: int) -> None:
        sh = self.get(sid)
        if sh["status"] != "queued":
            return
        errs = self.preflight()
        if errs:
            self._set(sid, "refused", " ".join(errs))
            self.db.event("runner", "sheet refused", None, sheet=sid, reasons=errs)
            return
        try:
            self._call(sh)
        except Exception as e:
            msg = f"Order Desk could not finish this call: {type(e).__name__}: {e}"
            self.db.run("UPDATE sheet_calls SET outcome='failed_here', finished_at=? WHERE"
                        " sheet_id=? AND finished_at IS NULL", now(), sid)
            self._set(sid, "needs_person", msg)
            self.db.event("runner", "sheet needs a person", None, sheet=sid, error=msg)

    def _call(self, sh: dict) -> None:
        sid = sh["id"]
        folder = self.folder(sid)
        launcher = self.r.sheet_launcher(folder)
        session = str(uuid.uuid4())
        call = cc.Call(prompt=PROMPT.format(name=sh["read_as"]), allowed=["Read"],
                       schema=answer_schema(), model=self.s.runner_model,
                       max_budget_usd=self.r.cap("sheet"), max_turns=self.r.max_turns("sheet"),
                       instructions=self.r._instructions("read_sheet", common=False),
                       time_limit_s=self.r.time_limit_s("sheet"), session_id=session,
                       isolated=True, tools=["Read"])
        version = cc.version(launcher)
        with self.db.conn() as c:
            cur = c.execute(
                "INSERT INTO sheet_calls(sheet_id, started_at, started_by, session_id, model,"
                " claude_version, cap_usd, outcome) VALUES (?,?,?,?,?,?,?, 'running')",
                (sid, now(), sh["queued_by"], session, call.model, version,
                 call.max_budget_usd))
            call_id = cur.lastrowid
        self._set(sid, "reading")

        def started(pid: int) -> None:
            self.db.run("UPDATE sheet_calls SET pid=? WHERE id=?", pid, call_id)

        try:
            o = cc.run(call, launcher, grace_s=self.s.runner_stop_grace_s,
                       on_start=started, stop=self.r._stop)
        except cc.CallError as e:
            o = cc.Outcome("could_not_start", output_tail=str(e))
        if o.outcome == "stopped":
            o.outcome = "interrupted"
        status, reason, answer = self._judge(o)
        if cc.init_matters(o):
            wrong = cc.check_init(o.init, ["Read"])
            if wrong:
                status = "needs_person"
                reason = ("Not trusted, the call was not sealed as it should be: "
                          + " ".join(wrong) + (" " + reason if reason else ""))
        if o.session_id and o.session_id != session:
            status = "needs_person"
            reason = (reason + " " if reason else "") + (
                f"The call reported session {o.session_id}, not {session}.")
        self.db.run("UPDATE sheet_calls SET finished_at=?, cost_reported_usd=?, cost_usd=?,"
                    " num_turns=?, outcome=?, denials_json=?, output_tail=?, init_json=?"
                    " WHERE id=?",
                    now(), o.cost_reported_usd, o.cost_reported_usd, o.num_turns, o.outcome,
                    json.dumps(o.denials), o.output_tail,
                    json.dumps(o.init) if o.init is not None else None, call_id)
        cols = {"answer_json": json.dumps(answer)} if answer is not None else {}
        self._set(sid, status, reason, **cols)
        self.db.event("runner", f"sheet {status}", None, sheet=sid, outcome=o.outcome,
                      cost_usd=o.cost_reported_usd)

    def _judge(self, o: cc.Outcome) -> tuple[str, str, dict | None]:
        limits = {
            "time_limit": "Stopped at its time limit of "
                          f"{self.r.time_limit_s('sheet') / 60:g} minutes.",
            "budget": f"Stopped at its cost cap of USD {self.r.cap('sheet'):.2f}.",
            "turns": f"Stopped at its turn limit of {self.r.max_turns('sheet')}.",
            "interrupted": "Cut off when Order Desk stopped.",
            "could_not_start": ("Claude Code refused to start: " + o.failure if o.failure
                                else "The call could not start: " + o.output_tail[-300:]),
            "no_result": "The call ended with no result.",
            "error": "The call ended with an error: " + (o.result_text or o.subtype)[:300],
        }
        if o.outcome != "ok":
            return "needs_person", limits.get(o.outcome, o.outcome), None
        if o.structured is None:
            return "needs_person", "The call gave no answer in the required shape.", None
        errs = check_answer(o.structured)
        if errs:
            return "needs_person", "The answer's shape is wrong: " + " ".join(errs[:5]), None
        reason = ""
        if o.denials:
            reason = (f"The call tried {len(o.denials)} thing(s) outside reading the sheet; "
                      "they were refused and are listed with the call. Check the answer.")
        return "read", reason, o.structured

    def draft(self, sh: dict) -> Draft | None:
        if not sh.get("answer"):
            return None
        return to_draft(sh["answer"], self.text(sh["id"]))

    # ----- Start -----

    def start(self, person: Person, sid: int, order: intake.OrderIn, form: dict):
        """Makes the order, once every question has an answer. Returns (order id, intake
        result, errors)."""
        sh = self.get(sid)
        if sh["status"] != "read":
            return None, None, [f"This sheet is {sh['status_text']}; only a read sheet starts "
                                "an order."]
        d = self.draft(sh)
        answers, errs = answers_from_form(d.questions if d else [], form)
        if errs:
            return None, None, errs
        if answers:
            order.notes = (order.notes.rstrip() + "\n\n" if order.notes.strip() else "") + (
                "Answers to the sheet's questions:\n" + "\n".join(
                    f"- {x['question']} {x['answer']}" for x in answers))
        oid, result = self.r.desk.create_order(person, order)
        if oid is None:
            return None, result, []
        self.db.run("UPDATE sheets SET status='started', reason='', order_id=?, started_by=?,"
                    " started_at=?, answers_json=?, updated_at=? WHERE id=?", oid, person.name,
                    now(), json.dumps(answers), now(), sid)
        self.db.event(person.name, "order started from a sheet", oid, sheet=sid,
                      sha256=sh["sha256"], answers=len(answers))
        return oid, result, []

    def stamp(self) -> str:
        r = self.db.one("SELECT COUNT(*) n, COALESCE(MAX(updated_at), '') u FROM sheets")
        return f"{r['n']}.{r['u']}"
