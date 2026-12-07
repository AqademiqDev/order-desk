"""The runner (step 3): drives Claude Code in the factory's workshop, one `claude -p` call per
stage, for catalogue orders only.

The factory lane of an order, stage by stage (step 3 plan, section 4.2):

    brief_in_place   the producer puts the brief in projects/<project>/brief/ and clicks
    draft_specs      the runner: workflow G steps 2 and 3, drafts only
    specs_in_place   the producer moves the drafts into projects/, commits, and clicks
                     "Make overnight" with the stems to make
    make_stem        the runner, one per stem: workflow C, then an Order picks ticket
    read_answers     the runner, when the answers file arrives: the same session, resumed
                     with "answers ready: <ticket_id>"

Every stage and call is a row, written before and after each call, so a restart never runs a
finished stage again. A stage cut off by a crash or a sleep is "interrupted" and waits for a
person (decision 6). Order Desk itself only reads the workshop; the sessions it starts work
there under the workshop's own settings and sandbox (decision 1).
"""

from __future__ import annotations

import json
import re
import sys
import threading
import uuid
from pathlib import Path

from . import bridge as br
from . import claude_cli as cc
from . import sheets as sh
from .db import now, today_prefix
from .settings import Person

RUNNER_SCHEMA = """
CREATE TABLE IF NOT EXISTS runner_lanes (
    order_id INTEGER PRIMARY KEY REFERENCES orders(id),
    project TEXT NOT NULL,              -- the factory project folder (projects/<project>)
    started_by TEXT NOT NULL,
    started_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runner_stages (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    kind TEXT NOT NULL,                 -- brief_in_place, draft_specs, specs_in_place,
                                        -- make_stem, read_answers
    stem_id TEXT NOT NULL DEFAULT '',
    ticket_id TEXT NOT NULL DEFAULT '', -- read_answers: the ticket answered; make_stem round
                                        -- 2 and on: the ticket whose answers asked a change
    round INTEGER NOT NULL DEFAULT 1,
    parent_id INTEGER,                  -- read_answers: its make stage
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',    -- why it waits, in plain words
    session_id TEXT,                    -- the Claude Code session this stage runs in
    resume_next INTEGER NOT NULL DEFAULT 0,  -- the next call resumes session_id
    queued_by TEXT NOT NULL DEFAULT 'runner',  -- who sent it to the runner last
    result_json TEXT,
    tickets_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    done_by TEXT,
    done_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS runner_one_read_per_ticket
    ON runner_stages(ticket_id) WHERE kind = 'read_answers';
CREATE TABLE IF NOT EXISTS runner_calls (
    id INTEGER PRIMARY KEY,
    stage_id INTEGER NOT NULL REFERENCES runner_stages(id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    started_by TEXT NOT NULL,           -- "runner", or the person who pressed Resume
    session_id TEXT NOT NULL,
    resumed INTEGER NOT NULL,
    model TEXT NOT NULL,
    claude_version TEXT NOT NULL DEFAULT '',
    cap_usd REAL NOT NULL,              -- --max-budget-usd
    cost_reported_usd REAL,             -- total_cost_usd as the call reported it (an estimate)
    cost_usd REAL,                      -- what this call added; NULL while unknown, and then
                                        -- its cap counts against the caps
    num_turns INTEGER,
    outcome TEXT,                       -- running, ok, error, budget, turns, no_result,
                                        -- time_limit, stopped, interrupted, could_not_start
    denials_json TEXT NOT NULL DEFAULT '[]',
    output_tail TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    init_json TEXT                      -- the call's start message: sign-in, tools, what loaded
);
CREATE TABLE IF NOT EXISTS runner_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

RUNNER_KINDS = ("draft_specs", "make_stem", "read_answers")
PERSON_KINDS = ("brief_in_place", "specs_in_place")
HEAVY = {"make_stem", "read_answers"}   # take the same lock as splits and conforms
# The workshop mode each runner stage needs (.factory-mode).
# Catalogue orders only, so every stage runs in make mode (decided 6 Dec 2026); build mode
# is the producer's own, for new instruments.
MODES = {"draft_specs": ("make",), "make_stem": ("make",), "read_answers": ("make",)}
# The stages that write or read listening tickets (LISTENING_TICKETS.md). A read stage may
# write one too: an operator's Order picks answer goes on to the producer as a new ticket.
TICKET_KINDS = ("make_stem", "read_answers")


def ticket_rules(tickets: str, project: str) -> list[str]:
    """The allow rules for writing one ticket (LISTENING_TICKETS.md section 3) and checking
    hashes, with the folder as the session sees it. The ticket is built in .tmp-<id>/ and
    renamed whole; audio is copied from the project's renders only. The workshop's sandbox
    lets the session write in this folder only because the call names it (write_dirs)."""
    t = tickets.replace("\\", "/").rstrip("/")
    r = "//" + t.lstrip("/")               # a permission rule's absolute path
    # Edit rules cover the Write tool too; Claude Code does not match Write(path) rules at
    # all (it says so in its debug log, 2.1.337).
    return [f"Edit({r}/.tmp-*/**)",
            f"Bash(df -k {t})", f"Bash(mkdir -p {t}/.tmp-*)",
            # sha256sum on the ticket's copies was refused under "sha256sum *" alone (7 Dec
            # 2026). The next call had these two rules and --add-dir for both folders, and
            # passed; which of the two was needed is not known, so both stay.
            f"Bash(cp renders/{project}/* {t}/.tmp-*)", "Bash(sha256sum *)",
            f"Bash(sha256sum {t}/.tmp-*)", f"Bash(sha256sum {t}/*)",
            f"Bash(du -sb {t}/.tmp-*)", f"Bash(mv {t}/.tmp-* {t}/*)"]


def ticket_note(tickets: str, answers: str) -> str:
    """This machine's listening folders and the exact way to write a ticket here, after the
    producer's rules in the instructions."""
    t, a = tickets.rstrip("/"), answers.rstrip("/")
    return f"""## On this machine (from Order Desk)

- The tickets folder is `{t}` and the answers folder is `{a}`. Use these wherever the rules
  above say `~/listening/tickets/` or `~/listening/answers/`.
- Write a ticket with exactly these steps. Run each command on its own (no `&&`, `;`, `|`
  or `cd`), with the full paths as written here; other commands outside the workshop are
  refused.
  1. `df -k {t}`: refuse to write the ticket if less than 2 GB would be left free.
  2. `mkdir -p {t}/.tmp-<ticket_id>/audio`
  3. `cp renders/<project>/<file>.wav {t}/.tmp-<ticket_id>/audio/`, one file at a time,
     straight from the render (never re-encoded).
  4. `sha256sum <file>` on each source and each copy. They must be equal.
  5. With the Write tool: `{t}/.tmp-<ticket_id>/ticket.json` and
     `{t}/.tmp-<ticket_id>/MANIFEST.sha256`.
  6. `du -sb {t}/.tmp-<ticket_id>`: the ticket's total size, for your summary.
  7. Last: `mv {t}/.tmp-<ticket_id> {t}/<ticket_id>`
- The ticket is outside the workshop: put its id in `tickets`, and do not list its files in
  `files`.
- To read answers: `{a}/<ticket_id>.json` with the Read tool only (never a command: the
  answers folder is not a working folder here). Check the hashes it names with `sha256sum` on
  the ticket's own files, in the tickets folder.
"""
DEFAULT_CAPS = {"sheet": 1.0, "draft_specs": 2.0, "make_stem": 3.0, "read_answers": 1.0}
DEFAULT_TURNS = {"sheet": 10, "draft_specs": 60, "make_stem": 200, "read_answers": 40}
DEFAULT_MINUTES = {"sheet": 10, "draft_specs": 30, "make_stem": 120, "read_answers": 30}

KIND_NAMES = {"brief_in_place": "Brief in place", "draft_specs": "Draft specs",
              "specs_in_place": "Specs in place", "make_stem": "Make stem",
              "read_answers": "Read answers"}
# Status words on the screens.
STATUS = {
    "waiting_person": "waits for the producer",
    "queued": "queued",
    "running": "running",
    "done": "done",
    "needs_ear": "waits for ears",
    "answered": "answered",
    "needs_person": "needs a person",
    "blocked": "blocked",
    "spec_issue": "spec issue",
    "failed": "failed",
    "interrupted": "interrupted",
    "refused": "refused",
}
# A person can send these back to the runner, by Resume (same session) or Start again.
RETRYABLE = {"needs_person", "blocked", "spec_issue", "failed", "interrupted", "refused"}
WAITING_ON_PERSON = RETRYABLE | {"waiting_person"}

RESULT_STATUSES = ("done", "needs_ear", "needs_person", "blocked", "spec_issue", "failed",
                   "change")
SHA = re.compile(r"^[0-9a-f]{7,40}$")
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")   # a project id: a folder name
# A stem id: the factory's own are upper case (LNG_Z1_R1_pad), so case is kept.
STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

INSTRUCTIONS = Path(__file__).parent / "runner_instructions"
APP_DIR = Path(__file__).resolve().parent


def result_schema(kind: str) -> dict:
    """The shape every factory stage answers in (step 3 plan, section 4.2)."""
    statuses = {"draft_specs": ["done", "spec_issue", "needs_person", "failed"],
                "make_stem": ["needs_ear", "done", "blocked", "spec_issue", "needs_person",
                              "failed"],
                "read_answers": ["done", "change", "needs_person", "failed"]}[kind]
    return {
        "type": "object", "additionalProperties": False,
        "required": ["stage", "stem_id", "status", "summary", "commits", "tickets", "files",
                     "spec_issues", "renders"],
        "properties": {
            "stage": {"type": "string", "enum": [kind]},
            "stem_id": {"type": "string"},
            "status": {"type": "string", "enum": statuses},
            "summary": {"type": "string"},
            "commits": {"type": "array", "items": {"type": "string",
                                                   "pattern": "^[0-9a-f]{7,40}$"}},
            "tickets": {"type": "array", "items": {"type": "string"}},
            "files": {"type": "array", "items": {"type": "string"}},
            "spec_issues": {"type": "array", "items": {"type": "integer"}},
            "renders": {"type": "integer", "minimum": 0},
        },
    }


def check_result(kind: str, stem_id: str, r) -> list[str]:
    """What is wrong with a stage's result, in plain words. The schema is asked for, but the
    answer is still checked here."""
    if not isinstance(r, dict):
        return ["The call gave no result object."]
    errs = []
    want = result_schema(kind)
    missing = [k for k in want["required"] if k not in r]
    if missing:
        errs.append("The result has no " + ", ".join(missing) + ".")
    if r.get("stage") != kind:
        errs.append(f"The result is for stage {r.get('stage')!r}, not {kind!r}.")
    if r.get("status") not in want["properties"]["status"]["enum"]:
        errs.append(f"The result's status {r.get('status')!r} is not one this stage gives.")
    if kind != "draft_specs" and r.get("stem_id") != stem_id:
        errs.append(f"The result is for stem {r.get('stem_id')!r}, not {stem_id!r}.")
    for k in ("commits", "tickets", "files", "spec_issues"):
        if k in r and not isinstance(r[k], list):
            errs.append(f"The result's {k} is not a list.")
    if not isinstance(r.get("summary", ""), str):
        errs.append("The result's summary is not text.")
    if any(not isinstance(c, str) or not SHA.match(c) for c in r.get("commits") or []):
        errs.append("A commit in the result is not a commit hash.")
    if any(not isinstance(t, str) or not br.TICKET_ID.match(t) for t in r.get("tickets") or []):
        errs.append("A ticket in the result is not a ticket id.")
    return errs


class RunnerError(Exception):
    """A refusal with a message for the person."""


class KeepAwake:
    """Asks Windows not to sleep while the runner has a stage to run (step 3 plan, 4.2).
    Must be called from one thread: the runner's. Closing the lid can still sleep a laptop."""
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001

    def __init__(self):
        self.held = False

    def _set(self, flags: int) -> None:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(flags)

    def hold(self) -> None:
        if not self.held:
            self._set(self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED)
            self.held = True

    def release(self) -> None:
        if self.held:
            self._set(self.ES_CONTINUOUS)
            self.held = False


class Workshop:
    """The workshop, read only. Order Desk never writes here (decision 1): only the sessions
    it starts do, under the workshop's own settings and sandbox."""

    def __init__(self, folder: Path | None, launcher: cc.Launcher | None):
        self.folder = folder
        self.launcher = launcher

    def readable(self) -> bool:
        try:
            return bool(self.folder) and self.folder.is_dir()
        except OSError:
            return False

    def mode(self) -> str:
        try:
            return (self.folder / ".factory-mode").read_text(encoding="utf-8").strip()
        except (OSError, TypeError):
            return "none"

    def _inside(self, rel: str) -> Path | None:
        if not rel or "\\" in rel or rel.startswith("/") or ".." in rel.split("/"):
            return None
        return self.folder / rel

    def has_file(self, rel: str) -> bool:
        p = self._inside(rel)
        try:
            return p is not None and p.is_file()
        except OSError:
            return False

    def holds_files(self, rel_dir: str) -> bool:
        """Any file at all under rel_dir. True when it can't be told (the caller refuses)."""
        p = self._inside(rel_dir)
        if p is None:
            return True
        try:
            return p.is_dir() and any(f.is_file() for f in p.rglob("*"))
        except OSError:
            return True

    def files(self, rel_dir: str, pattern: str = "*") -> list[str]:
        p = self._inside(rel_dir)
        try:
            return sorted(f.name for f in p.glob(pattern) if f.is_file()) if p else []
        except OSError:
            return []

    def has_commit(self, sha: str) -> bool:
        """`git cat-file -e <sha>^{commit}` in the workshop: read only."""
        import subprocess
        if not SHA.match(sha) or self.launcher is None:
            return False
        try:
            r = subprocess.run(self.launcher.argv_git(["cat-file", "-e", sha + "^{commit}"]),
                               cwd=self.launcher.run_cwd(), capture_output=True, timeout=60,
                               stdin=subprocess.DEVNULL)
            return r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False


class Runner:
    def __init__(self, desk, keep_awake: KeepAwake | None = None):
        self.desk = desk
        self.db = desk.db
        self.s = desk.s
        self.keep_awake = keep_awake or KeepAwake()
        self.bridge = br.Bridge(self.s.listening_tickets_dir, self.s.listening_answers_dir)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.running_stage: int | None = None
        with self.db.conn() as c:
            c.executescript(RUNNER_SCHEMA)
            c.executescript(sh.SHEETS_SCHEMA)
            have = {r[1] for r in c.execute("PRAGMA table_info(runner_calls)")}
            if "init_json" not in have:
                c.execute("ALTER TABLE runner_calls ADD COLUMN init_json TEXT")
            sh.migrate(c)
        self.sheets = sh.SheetReader(self)
        self._recover()

    # ----- setup -----

    @property
    def on(self) -> bool:
        return self.s.runner in ("wsl", "direct")

    def launcher(self) -> cc.Launcher | None:
        if self.s.runner == "wsl":
            return cc.Launcher("wsl", list(self.s.runner_claude), distro=self.s.runner_wsl_distro,
                               wsl_cwd=self.s.runner_workshop_wsl)
        if self.s.runner == "direct":
            return cc.Launcher("direct", list(self.s.runner_claude),
                               cwd=self.s.factory_workshop_dir)
        return None

    def sheet_launcher(self, folder: Path) -> cc.Launcher | None:
        """A sheet is read in its own folder on this machine, never in the workshop: through
        WSL with the factory's claude, or here with runner_sheet_claude (or runner_claude in
        "direct" mode). Either way it signs in with that claude's own Claude Code sign-in, and
        no ANTHROPIC_ or CLAUDE variable reaches it."""
        if self.s.runner == "wsl" and not self.s.runner_sheet_claude:
            where = cc.to_wsl(folder, self.s.runner_wsl_distro)
            if where is None:
                raise RunnerError(f"{folder} can't be reached from WSL.")
            return cc.Launcher("wsl", list(self.s.runner_claude),
                               distro=self.s.runner_wsl_distro, wsl_cwd=where)
        if self.on:
            return cc.Launcher("direct", list(self.s.runner_sheet_claude or self.s.runner_claude),
                               cwd=folder)
        return None

    def workshop(self) -> Workshop:
        return Workshop(self.s.factory_workshop_dir, self.launcher())

    def cap(self, kind: str) -> float:
        return float(self.s.runner_caps_usd.get(kind, DEFAULT_CAPS[kind]))

    def max_turns(self, kind: str) -> int:
        return int(self.s.runner_max_turns.get(kind, DEFAULT_TURNS[kind]))

    def time_limit_s(self, kind: str) -> float:
        return 60.0 * float(self.s.runner_time_limits_min.get(kind, DEFAULT_MINUTES[kind]))

    def _recover(self) -> None:
        """After a restart: a call that was running is over, and its stage is "interrupted".
        Nothing runs again on its own (decision 6)."""
        at = now()
        with self.db.conn() as c:
            c.execute("UPDATE runner_calls SET outcome='interrupted', finished_at=? WHERE"
                      " finished_at IS NULL", (at,))
            c.execute("UPDATE sheet_calls SET outcome='interrupted', finished_at=? WHERE"
                      " finished_at IS NULL", (at,))
            c.execute("UPDATE sheets SET status='interrupted', reason=?, updated_at=? WHERE"
                      " status='reading'", ("Cut off when Order Desk stopped. Not read again "
                                            "on its own: Read again starts a new call.", at))
            for st in c.execute("SELECT id FROM runner_stages WHERE status='running'").fetchall():
                c.execute("UPDATE runner_stages SET status='interrupted', reason=?, updated_at=?"
                          " WHERE id=?",
                          ("Cut off when Order Desk stopped. Not run again on its own: it may "
                           "already have spent money and made renders. Resume carries on in the "
                           "same session, told to read git status and docs/STATUS.md first; "
                           "Start again opens a new session.", at, st["id"]))

    # ----- the state switch -----

    def paused(self) -> bool:
        r = self.db.one("SELECT value FROM runner_state WHERE key='paused'")
        return bool(r and r["value"] == "1")

    def set_paused(self, person: Person, paused: bool) -> None:
        self.db.run("INSERT INTO runner_state(key, value) VALUES ('paused', ?) ON CONFLICT(key)"
                    " DO UPDATE SET value=excluded.value", "1" if paused else "0")
        self.db.event(person.name, "runner paused" if paused else "runner unpaused")

    # ----- spend -----

    def _spent(self, where: str, *args) -> float:
        # A call whose cost is not known yet (running, or cut off) counts as its cap.
        r = self.db.one("SELECT COALESCE(SUM(COALESCE(k.cost_usd, k.cap_usd)), 0) s FROM"
                        " runner_calls k JOIN runner_stages st ON st.id = k.stage_id WHERE "
                        + where, *args)
        return round(r["s"], 2)

    def _sheet_spent(self, where: str, *args) -> float:
        r = self.db.one("SELECT COALESCE(SUM(COALESCE(k.cost_usd, k.cap_usd)), 0) s FROM"
                        " sheet_calls k JOIN sheets sh ON sh.id = k.sheet_id WHERE " + where,
                        *args)
        return round(r["s"], 2)

    def spent_order(self, oid: int) -> float:
        """The order's runner calls, its sheet's reading included."""
        return round(self._spent("st.order_id = ?", oid)
                     + self._sheet_spent("sh.order_id = ?", oid), 2)

    def spent_today(self) -> float:
        day = today_prefix() + "%"
        return round(self._spent("k.started_at LIKE ?", day)
                     + self._sheet_spent("k.started_at LIKE ?", day), 2)

    # ----- lanes and stages -----

    def lane(self, oid: int) -> dict | None:
        r = self.db.one("SELECT * FROM runner_lanes WHERE order_id=?", oid)
        return dict(r) if r else None

    def stages(self, oid: int) -> list[dict]:
        return [self._stage(r) for r in self.db.all(
            "SELECT * FROM runner_stages WHERE order_id=? ORDER BY id", oid)]

    def stage(self, sid: int) -> dict:
        r = self.db.one("SELECT * FROM runner_stages WHERE id=?", sid)
        if r is None:
            raise RunnerError("No such stage.")
        return self._stage(r)

    def calls(self, sid: int) -> list[dict]:
        return [{**dict(r), "denials": json.loads(r["denials_json"] or "[]"),
                 "init": json.loads(r["init_json"]) if r["init_json"] else None}
                for r in self.db.all("SELECT * FROM runner_calls WHERE stage_id=? ORDER BY id",
                                     sid)]

    def _stage(self, r) -> dict:
        d = dict(r)
        d["result"] = json.loads(d["result_json"]) if d.get("result_json") else None
        d["tickets"] = json.loads(d.get("tickets_json") or "[]")
        d["name"] = KIND_NAMES[d["kind"]]
        d["status_text"] = STATUS.get(d["status"], d["status"])
        d["cost"] = self._spent("k.stage_id = ?", d["id"])
        return d

    def _add_stage(self, c, oid: int, kind: str, by: str, status: str, reason: str = "",
                   **cols) -> int:
        names = ["order_id", "kind", "status", "reason", "created_at", "created_by",
                 "updated_at", *cols]
        at = now()
        vals = [oid, kind, status, reason, at, by, at, *cols.values()]
        cur = c.execute(f"INSERT INTO runner_stages({', '.join(names)}) VALUES"
                        f" ({', '.join('?' * len(names))})", vals)
        return cur.lastrowid

    def _set(self, c, sid: int, status: str, reason: str = "", **cols) -> None:
        sets = ", ".join(["status=?", "reason=?", "updated_at=?"] + [f"{k}=?" for k in cols])
        c.execute(f"UPDATE runner_stages SET {sets} WHERE id=?",
                  [status, reason, now(), *cols.values(), sid])

    def _need_producer(self, person: Person) -> None:
        if person.role != "producer":
            raise RunnerError("Only the producer does this step.")

    def start_lane(self, person: Person, oid: int, project: str) -> None:
        """A catalogue order's factory lane (decision 8). Nothing runs until the producer has
        put the brief in place."""
        o = self.desk.order(oid)
        project = project.strip()
        if not NAME.match(project):
            raise RunnerError("The factory project is a folder name under projects/: lower "
                              "case letters, digits, dots, dashes and underscores.")
        if self.lane(oid):
            raise RunnerError("This order already has a factory lane.")
        with self.db.conn() as c:
            c.execute("INSERT INTO runner_lanes(order_id, project, started_by, started_at)"
                      " VALUES (?,?,?,?)", (oid, project, person.name, now()))
            self._add_stage(c, oid, "brief_in_place", person.name, "waiting_person",
                            f"Put the client's brief in projects/{project}/brief/ in the "
                            "workshop, then click.")
        self.db.event(person.name, "factory lane started", o["id"], project=project)

    def brief_in_place(self, person: Person, sid: int) -> None:
        self._need_producer(person)
        st = self._gate(sid, "brief_in_place")
        project = self.lane(st["order_id"])["project"]
        ws = self.workshop()
        if not ws.readable():
            raise RunnerError("Order Desk can't read the workshop (factory_workshop_dir).")
        if not ws.files(f"projects/{project}/brief"):
            raise RunnerError(f"projects/{project}/brief/ in the workshop is empty or missing.")
        with self.db.conn() as c:
            self._set(c, sid, "done", done_by=person.name, done_at=now())
            self._add_stage(c, st["order_id"], "draft_specs", person.name, "queued")
        self.db.event(person.name, "brief in place", st["order_id"], project=project)

    def stems_in_place(self, oid: int) -> list[str]:
        """The stem specs the producer has put in projects/<project>/stems/, read only."""
        lane = self.lane(oid)
        if not lane:
            return []
        return [n[:-5] for n in self.workshop().files(f"projects/{lane['project']}/stems",
                                                      "*.yaml")]

    def spec_comparisons(self, oid: int) -> list[dict]:
        """The specs gate: the order beside the drafts and beside projects/, read only, each
        difference marked (step 3 plan, Specs in place). One entry per folder that holds a
        project.yaml: where, against (the sheet or the order's cards), rows, diffs, error."""
        lane = self.lane(oid)
        if not lane:
            return []
        ws, p = self.workshop(), lane["project"]
        sheet = self.sheets.for_order(oid)
        answer = sheet.get("answer") if sheet else None
        out = []
        for rel in (f"drafts/{p}", f"projects/{p}"):
            if not ws.has_file(f"{rel}/project.yaml"):
                continue
            c = {"where": rel, "against": "sheet" if answer and answer.get("stems") else "order",
                 "rows": [], "diffs": 0, "error": ""}
            try:
                rows = sh.compare_order(self.desk.order(oid), self.desk.cards(oid), answer,
                                        sh.load_project(ws.folder / rel))
                c.update(rows=rows, diffs=sum(not r["same"] for r in rows))
            except Exception as e:      # a file the producer is still editing, say
                c["error"] = f"Order Desk could not read {rel}/: {type(e).__name__}: {e}"
            out.append(c)
        return out

    def make_overnight(self, person: Person, sid: int, stem_ids: list[str]) -> None:
        self._need_producer(person)
        st = self._gate(sid, "specs_in_place")
        oid = st["order_id"]
        lane = self.lane(oid)
        ws = self.workshop()
        if not ws.has_file(f"projects/{lane['project']}/project.yaml"):
            raise RunnerError(f"projects/{lane['project']}/project.yaml is not in the workshop "
                              "yet. Move the drafts into projects/ and commit first.")
        in_place = set(self.stems_in_place(oid))
        stem_ids = [s for s in dict.fromkeys(x.strip() for x in stem_ids) if s]
        if not stem_ids:
            raise RunnerError("Tick at least one stem to make.")
        bad = [s for s in stem_ids if not STEM.match(s) or s not in in_place]
        if bad:
            raise RunnerError("Not in projects/" + lane["project"] + "/stems/: "
                              + ", ".join(bad) + ".")
        with self.db.conn() as c:
            self._set(c, sid, "done", done_by=person.name, done_at=now())
            for s in stem_ids:
                self._add_stage(c, oid, "make_stem", person.name, "queued", stem_id=s)
        self.db.event(person.name, "make overnight", oid, stems=stem_ids)

    def _gate(self, sid: int, kind: str) -> dict:
        st = self.stage(sid)
        if st["kind"] != kind or st["status"] != "waiting_person":
            raise RunnerError("That step is not waiting.")
        return st

    def retry(self, person: Person, sid: int, how: str) -> None:
        """Resume (the same session) or Start again (a new session), by a person only."""
        self._need_producer(person)
        st = self.stage(sid)
        if st["kind"] not in RUNNER_KINDS or st["status"] not in RETRYABLE:
            raise RunnerError("That stage is not waiting for a person.")
        if how == "resume":
            if not st["session_id"]:
                raise RunnerError("This stage has no session to resume. Start it again.")
            if st["kind"] == "read_answers":
                raise RunnerError("A read stage resumes its make session by itself. Start it "
                                  "again.")
            resume_next, session = 1, st["session_id"]
        elif how == "again":
            if st["kind"] == "read_answers":
                # It has no session of its own: it resumes the make stage's session again.
                resume_next, session = 1, st["session_id"]
            else:
                resume_next, session = 0, None
        else:
            raise RunnerError("Resume or Start again.")
        with self.db.conn() as c:
            self._set(c, sid, "queued", resume_next=resume_next, session_id=session,
                      queued_by=person.name)
        self.db.event(person.name, "stage resumed" if how == "resume" else "stage started again",
                      st["order_id"], stage=sid, kind=st["kind"], stem=st["stem_id"])

    # ----- before every call -----

    def preflight(self, st: dict) -> list[str]:
        """Every reason not to make this call, checked before anything starts."""
        kind = st["kind"]
        errs = []
        if not self.on:
            return ["The runner is off in the settings (runner)."]
        if not self.s.runner_model:
            errs.append("No model is set (runner_model).")
        # No key: the call signs in with the workshop claude's own Claude Code sign-in.
        errs += self._where_errors()
        mode = self.workshop().mode()
        if mode == "production":
            errs.append("The folder says it is production (.factory-mode). The runner never "
                        "works in production.")
        elif mode not in MODES[kind]:
            errs.append(f"The workshop is in mode {mode!r}; {KIND_NAMES[kind].lower()} needs "
                        + " or ".join(repr(m) for m in MODES[kind]) + ". Only the producer "
                        "switches modes.")
        lane = self.lane(st["order_id"])
        if kind == "draft_specs" and lane and not st.get("resume_next") \
                and self.workshop().holds_files(f"drafts/{lane['project']}"):
            # Drafting writes a whole project there, and no call may delete files (decided
            # 6 Dec 2026, after step c): old drafts would mix with the new ones.
            errs.append(f"drafts/{lane['project']}/ in the workshop is not empty. Drafting "
                        "writes a whole project there and a call may not delete files, so the "
                        "producer clears or archives the old drafts first.")
        if kind in TICKET_KINDS:
            errs += self._listening_errors()
        cap = self.cap(kind)
        so, sd = self.spent_order(st["order_id"]), self.spent_today()
        if so + cap > self.s.runner_cap_order_usd + 1e-9:
            errs.append(f"This call's cap of USD {cap:.2f} could take the order to USD "
                        f"{so + cap:.2f}, over its runner cap of USD "
                        f"{self.s.runner_cap_order_usd:.2f}.")
        if sd + cap > self.s.runner_cap_day_usd + 1e-9:
            errs.append(f"This call's cap of USD {cap:.2f} could take today to USD "
                        f"{sd + cap:.2f}, over the runner's daily cap of USD "
                        f"{self.s.runner_cap_day_usd:.2f}.")
        return errs

    def _where_errors(self) -> list[str]:
        """The call runs in the workshop, never in production."""
        errs = []
        folder = self.s.factory_workshop_dir
        if not folder:
            return ["No workshop is set (factory_workshop_dir)."]
        if not self.workshop().readable():
            errs.append("Order Desk can't read the workshop (factory_workshop_dir).")
        if self.s.runner == "wsl":
            where = self.s.runner_workshop_wsl
            if not where.startswith("/"):
                return errs + ["runner_workshop_wsl must be the workshop's path inside WSL."]
            seen = cc.to_wsl(folder, self.s.runner_wsl_distro)
            if seen != where:
                errs.append("factory_workshop_dir and runner_workshop_wsl are not the same "
                            "folder.")
        else:
            where = str(Path(folder).resolve())
        prod = self.s.runner_production_dir
        name = where.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if name == "stem-factory":
            errs.append("That folder has the production copy's name (stem-factory). The runner "
                        "works only in the workshop.")
        if prod:
            a = where.replace("\\", "/").rstrip("/").lower()
            b = (prod if self.s.runner == "wsl" else str(Path(prod).resolve())
                 ).replace("\\", "/").rstrip("/").lower()
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                errs.append("That folder is the production copy (runner_production_dir). The "
                            "runner works only in the workshop.")
        return errs

    def listening_paths(self) -> tuple[str, str] | None:
        """The listening tickets and answers folders as the session sees them (inside WSL for
        a wsl runner), or None if the settings do not name them or a session can't reach
        them."""
        if not self.s.listening_configured or not self.s.listening_answers_dir:
            return None
        out = []
        for p in (self.s.listening_tickets_dir, self.s.listening_answers_dir):
            if self.s.runner == "wsl":
                w = cc.to_wsl(p, self.s.runner_wsl_distro)
            else:
                w = str(Path(p).resolve()).replace("\\", "/")
            if not w:
                return None
            out.append(w.rstrip("/"))
        return out[0], out[1]

    def _listening_errors(self) -> list[str]:
        paths = self.listening_paths()
        if paths is None:
            return ["Make stem and read answers need the listening folders: name "
                    "listening_tickets_dir and listening_answers_dir in the settings, in a "
                    "place the sessions can reach (inside WSL for a wsl runner)."]
        where = self.launcher().where() if self.launcher() else ""
        errs = cc.check_write_dir(paths[0], where)
        if not self.bridge.tickets.is_dir():
            errs.append("The listening tickets folder is not there "
                        f"({self.s.listening_tickets_dir}).")
        if not self.bridge.answers.is_dir():
            errs.append("The listening answers folder is not there "
                        f"({self.s.listening_answers_dir}).")
        return errs

    # ----- the call -----

    def _prompt(self, st: dict, project: str) -> str:
        k = st["kind"]
        if k == "draft_specs":
            return (f"Workflow G, steps 2 and 3, for project {project}: read the brief in "
                    f"projects/{project}/brief/, draft drafts/{project}/, and run the spec "
                    f"check on drafts/{project}. Do not change projects/." + self._again(st))
        if k == "make_stem":
            p = (f"Workflow C, steps 1 to 8, for project {project}, stem {st['stem_id']}. "
                 "Then write one Order picks ticket for the variants and stop.")
            if st["round"] > 1:
                p += (f" This is round {st['round']}: the answers to ticket {st['ticket_id']} "
                      "ask for a change. Read them first, as LISTENING_TICKETS.md section 6 "
                      "says.")
            return p + self._again(st)
        return f"answers ready: {st['ticket_id']}"

    @staticmethod
    def _again(st: dict) -> str:
        """A person pressed Resume: what was refused before may be allowed now. Without this a
        resumed session does not try again (draft specs, 7 Dec 2026: no commit, as the commit
        had been refused the day before)."""
        if not (st.get("resume_next") and st.get("session_id")):
            return ""
        return (" This call resumes the session after a person looked at it. Order Desk may "
                "allow more now: if a step was refused before, try it once more, as a command "
                "of its own, and report it if it is still refused.")

    def _instructions(self, kind: str, common: bool = True) -> Path:
        """The stage's instructions, one file for --append-system-prompt-file, kept in Order
        Desk's own data folder. common=False: the kind's own file alone (the sheet reading,
        which is no factory session). A ticket stage also gets the producer's ticket rules
        and this machine's folders."""
        out = self.s.data_dir / "runner" / f"{kind}.md"
        text = (((INSTRUCTIONS / "_common.md").read_text(encoding="utf-8") + "\n")
                if common else "") + (INSTRUCTIONS / f"{kind}.md").read_text(encoding="utf-8")
        paths = self.listening_paths() if kind in TICKET_KINDS else None
        if paths:
            text += "\n" + (INSTRUCTIONS / "listening_tickets.md").read_text(encoding="utf-8")
            text += "\n" + ticket_note(*paths)
        out.parent.mkdir(parents=True, exist_ok=True)
        if not out.is_file() or out.read_text(encoding="utf-8") != text:
            out.write_text(text, encoding="utf-8")
        return out

    def allow_list(self, kind: str, project: str, stem_id: str = "",
                   tickets: str = "") -> list[str]:
        """First drafts, written before any real session. Stop 3 replaces them with lists
        found from a real session's refusals, and the producer reviews them. `tickets`: the
        listening tickets folder as the session sees it; a ticket stage writes its ticket
        there with the commands ticket_note() names, and nothing else outside the workshop."""
        py = ".venv/bin/python"
        base = ["Read", "Glob", "Grep", "Bash(cat .factory-mode)", "Bash(git status *)",
                "Bash(git status)", "Bash(git log *)", "Bash(git diff *)"]
        if kind in TICKET_KINDS and tickets:
            base += ticket_rules(tickets, project)
        if kind == "draft_specs":
            # It commits its drafts by path and adds its line to docs/STATUS.md, as the
            # factory's workflow asks (decided 6 Dec 2026, after step c).
            # Edit(path) rules cover the Write tool too; Write(path) rules are never matched.
            return base + [f"Edit(./drafts/{project}/**)",
                           f"Bash({py} -m core.qc.spec check *)",
                           "Edit(./docs/STATUS.md)", f"Bash(git add drafts/{project}/*)",
                           "Bash(git add docs/STATUS.md)", "Bash(git commit *)"]
        if kind == "make_stem":
            # Its line in docs/STATUS.md too: the factory updates it at the end of every task
            # (the real session's Edit was refused, 7 Dec 2026).
            return base + [f"Edit(./generators/{project}/**)", "Edit(./docs/STATUS.md)",
                           f"Bash({py} -m core.qc.spec show *)", f"Bash({py} -m core.qc.run *)",
                           f"Bash({py} generators/{project}/*)",
                           f"Bash(git add generators/{project}/*)", "Bash(git commit *)"]
        # read_answers: the factory keeps the picks file beside the stem's QC reports, and
        # the ear line goes into docs/STATUS.md (the real session asked for both, 7 Dec 2026).
        return base + [f"Edit(./drafts/{project}/**)", f"Edit(./reports/{project}/**)",
                       "Edit(./docs/STATUS.md)"]

    def _previous_reported(self, session_id: str) -> float:
        r = self.db.one("SELECT MAX(cost_reported_usd) m FROM runner_calls WHERE session_id=?",
                        session_id)
        return float(r["m"] or 0.0)

    def run_stage(self, sid: int) -> None:
        """One call for one queued stage, with every check first."""
        st = self.stage(sid)
        if st["status"] != "queued":
            return
        errs = self.preflight(st)
        if errs:
            with self.db.conn() as c:
                self._set(c, sid, "refused", " ".join(errs))
            self.db.event("runner", "stage refused", st["order_id"], stage=sid, reasons=errs)
            return
        heavy = st["kind"] in HEAVY
        if heavy:
            self.desk.heavy_lock.acquire()
            self.desk.heavy_running += 1
            self.desk.heavy_max_seen = max(self.desk.heavy_max_seen, self.desk.heavy_running)
        try:
            self._call(st, st["queued_by"])
        except Exception as e:
            # Never left "running": the stage waits for a person, with what happened.
            msg = f"Order Desk could not finish this call: {type(e).__name__}: {e}"
            with self.db.conn() as c:
                c.execute("UPDATE runner_calls SET outcome='failed_here', finished_at=? WHERE"
                          " stage_id=? AND finished_at IS NULL", (now(), sid))
                self._set(c, sid, "needs_person", msg)
            self.db.event("runner", "stage needs a person", st["order_id"], stage=sid,
                          error=msg)
        finally:
            if heavy:
                self.desk.heavy_running -= 1
                self.desk.heavy_lock.release()

    def _call(self, st: dict, by: str) -> None:
        sid, kind = st["id"], st["kind"]
        project = self.lane(st["order_id"])["project"]
        launcher = self.launcher()
        if kind == "read_answers":
            resume, session = True, st["session_id"]
        elif st["resume_next"] and st["session_id"]:
            resume, session = True, st["session_id"]
        else:
            resume, session = False, str(uuid.uuid4())
        if resume and not session:
            with self.db.conn() as c:
                self._set(c, sid, "needs_person", "There is no session to resume.")
            return
        # A ticket stage may also write the listening tickets folder (preflight has checked
        # it is set, there and not above the workshop); every other call writes nowhere else.
        paths = self.listening_paths() if kind in TICKET_KINDS else None
        tickets = paths[0] if paths else ""
        call = cc.Call(prompt=self._prompt(st, project),
                       allowed=self.allow_list(kind, project, st["stem_id"], tickets),
                       write_dirs=[tickets] if tickets else [],
                       schema=result_schema(kind), model=self.s.runner_model,
                       max_budget_usd=self.cap(kind), max_turns=self.max_turns(kind),
                       instructions=self._instructions(kind),
                       time_limit_s=self.time_limit_s(kind),
                       session_id=None if resume else session,
                       resume=session if resume else None)
        version = cc.version(launcher)
        before = self._previous_reported(session) if resume else 0.0
        # Written before the call: a crash from here on leaves the stage "interrupted".
        with self.db.conn() as c:
            cur = c.execute(
                "INSERT INTO runner_calls(stage_id, started_at, started_by, session_id, resumed,"
                " model, claude_version, cap_usd, outcome) VALUES (?,?,?,?,?,?,?,?, 'running')",
                (sid, now(), by, session, int(resume), call.model, version, call.max_budget_usd))
            call_id = cur.lastrowid
            self._set(c, sid, "running", session_id=session, resume_next=0)
        self.running_stage = sid

        def started(pid: int) -> None:
            self.db.run("UPDATE runner_calls SET pid=? WHERE id=?", pid, call_id)

        try:
            o = cc.run(call, launcher, grace_s=self.s.runner_stop_grace_s,
                       on_start=started, stop=self._stop)
        except cc.CallError as e:
            o = cc.Outcome("could_not_start", output_tail=str(e))
        finally:
            self.running_stage = None
        if o.outcome == "stopped":
            # Order Desk is stopping: the same as a crash, so the stage waits for a person.
            o.outcome = "interrupted"
        cost = None
        if o.cost_reported_usd is not None:
            # A resumed session reports what the whole session spent (Claude Code docs), so
            # only the difference is this call's.
            rep = o.cost_reported_usd
            cost = round(rep - before, 6) if resume and rep >= before else rep
        status, reason, result = self._judge(st, o)
        if cc.init_matters(o):
            wrong = cc.check_init(o.init)
            if o.init is not None:
                # The start message does not list CLAUDE.md files; the session record does.
                files = cc.claude_md_loaded(launcher, session)
                o.init["claude_md_files"] = files
                # A call cut off may have left no record yet; it waits for a person as
                # "interrupted" all the same. A record that is there is always checked.
                if files is not None or o.outcome not in ("interrupted", "time_limit"):
                    wrong += cc.check_claude_md(files, launcher.where())
            if wrong:
                # Its result is kept but not acted on: nothing it reports moves the order on.
                status = "needs_person"
                reason = ("Not trusted, the call did not start as it should: " + " ".join(wrong)
                          + (" " + reason if reason else ""))
        with self.db.conn() as c:
            c.execute("UPDATE runner_calls SET finished_at=?, cost_reported_usd=?, cost_usd=?,"
                      " num_turns=?, outcome=?, denials_json=?, output_tail=?, init_json=?"
                      " WHERE id=?",
                      (now(), o.cost_reported_usd, cost, o.num_turns, o.outcome,
                       json.dumps(o.denials), o.output_tail,
                       json.dumps(o.init) if o.init is not None else None, call_id))
            if o.session_id and o.session_id != session:
                reason = (reason + " " if reason else "") + (
                    f"The call reported session {o.session_id}, not {session}.")
                status = "needs_person"
            self._set(c, sid, status, reason,
                      result_json=json.dumps(result) if result is not None else None,
                      tickets_json=json.dumps((result or {}).get("tickets", [])
                                              if status == "needs_ear" else st["tickets"]))
            self._after(c, st, status, result)
        self.db.event("runner", f"stage {status}", st["order_id"], stage=sid, kind=kind,
                      stem=st["stem_id"], outcome=o.outcome, cost_usd=cost)

    def _judge(self, st: dict, o: cc.Outcome) -> tuple[str, str, dict | None]:
        """The stage's status from the call. Nothing is taken on trust: every commit, ticket
        and file the result names is looked for."""
        kind = st["kind"]
        limits = {
            "time_limit": f"Stopped at its time limit of {self.time_limit_s(kind) / 60:g} "
                          "minutes.",
            "interrupted": "Cut off when Order Desk stopped. Not run again on its own.",
            "budget": f"Stopped at its cost cap of USD {self.cap(kind):.2f}.",
            "turns": f"Stopped at its turn limit of {self.max_turns(kind)}.",
            "no_result": "The call ended without a result. Its last output is on the stage's "
                         "page.",
            "could_not_start": ("Claude Code refused to start: " + o.failure if o.failure
                                else "The call could not start: " + o.output_tail),
            "error": "The call ended in an error"
                     + (f" ({o.subtype})" if o.subtype else "") + ".",
        }
        if o.outcome != "ok":
            status = "interrupted" if o.outcome == "interrupted" else "needs_person"
            return status, limits.get(o.outcome, o.outcome), o.structured
        r = o.structured
        errs = check_result(kind, st["stem_id"], r)
        if errs:
            return "needs_person", "The result does not have the agreed shape: " + " ".join(
                errs), r if isinstance(r, dict) else None
        if o.denials:
            names = sorted({str(d.get("tool_name", "a tool")) if isinstance(d, dict) else "a tool"
                            for d in o.denials})
            return ("needs_person", f"{len(o.denials)} tool call"
                    f"{'s were' if len(o.denials) != 1 else ' was'} refused ("
                    + ", ".join(names) + "); they are listed with the calls.", r)
        missing = self._verify(r)
        if missing:
            return "needs_person", "The result names what is not there: " + "; ".join(
                missing) + ".", r
        s = r["status"]
        if kind == "make_stem" and s in ("done", "needs_ear"):
            if not r["tickets"]:
                return "needs_person", ("The stem passed, but no listening ticket was written. "
                                        "A person has to hear the variants."), r
            return "needs_ear", "", r
        if s in ("done", "change"):
            return "done", "", r
        reasons = {"blocked": "Did not pass within the session's design renders.",
                   "spec_issue": "The spec has a problem a person must answer.",
                   "needs_person": "The session stopped for a person.",
                   "failed": "The session reports that it failed."}
        return s, reasons.get(s, ""), r

    def _verify(self, r: dict) -> list[str]:
        ws = self.workshop()
        out = []
        for sha in r.get("commits") or []:
            if not ws.has_commit(sha):
                out.append(f"commit {sha}")
        for tid in r.get("tickets") or []:
            try:
                t = self.bridge.load(tid)
            except br.BridgeError:
                out.append(f"ticket {tid}")
                continue
            if not t.ok:
                out.append(f"ticket {tid} ({' '.join(t.errors)})")
        for f in r.get("files") or []:
            if not isinstance(f, str) or not ws.has_file(f):
                out.append(f"file {f}")
        return out

    def _after(self, c, st: dict, status: str, result: dict | None) -> None:
        """The stage that follows a finished one."""
        oid = st["order_id"]
        if st["kind"] == "draft_specs" and status == "done":
            project = self.lane(oid)["project"]
            self._add_stage(c, oid, "specs_in_place", "runner", "waiting_person",
                            f"Compare drafts/{project}/ with the brief, move the drafts into "
                            f"projects/{project}/, commit, then tick the stems to make.")
        if st["kind"] == "read_answers" and status == "done" and result \
                and result["status"] == "change":
            make = self.stage(st["parent_id"])
            self._add_stage(c, oid, "make_stem", "runner", "queued", stem_id=make["stem_id"],
                            round=make["round"] + 1, ticket_id=st["ticket_id"],
                            parent_id=make["id"])

    # ----- answers -----

    def watch_answers(self) -> int:
        """A read stage for each answered ticket, once. Returns how many were added."""
        added = 0
        for st in self.db.all("SELECT * FROM runner_stages WHERE status='needs_ear'"):
            tickets = json.loads(st["tickets_json"] or "[]")
            answered = [t for t in tickets if self.bridge.answered(t)]
            with self.db.conn() as c:
                for t in answered:
                    have = c.execute("SELECT 1 FROM runner_stages WHERE kind='read_answers'"
                                     " AND ticket_id=?", (t,)).fetchone()
                    if not have:
                        self._add_stage(c, st["order_id"], "read_answers", "runner", "queued",
                                        stem_id=st["stem_id"], ticket_id=t,
                                        parent_id=st["id"], session_id=st["session_id"],
                                        round=st["round"])
                        added += 1
                if tickets and len(answered) == len(tickets):
                    self._set(c, st["id"], "answered")
        return added

    # ----- the loop -----

    def next_queued(self) -> dict | None:
        r = self.db.one("SELECT * FROM runner_stages WHERE status='queued' ORDER BY id LIMIT 1")
        return dict(r) if r else None

    def tick(self) -> bool:
        """One turn of the runner: look for answers, then run the next queued stage unless
        paused. Returns True if a stage ran."""
        self.watch_answers()
        if self.paused() or not self.on:
            return False
        sheet = self.sheets.next_queued()
        if sheet is not None:
            self.sheets.run(sheet["id"])
            return True
        st = self.next_queued()
        if st is None:
            return False
        self.run_stage(st["id"])
        return True

    def drain(self) -> None:
        """Run until nothing is queued (tests)."""
        while self.tick():
            pass

    def start(self) -> None:
        if not self.on or self._thread is not None:
            return

        def loop() -> None:
            try:
                while not self._stop.is_set():
                    try:
                        self.watch_answers()
                        busy = (not self.paused()) and (
                            self.next_queued() is not None
                            or self.sheets.next_queued() is not None)
                        if busy:
                            self.keep_awake.hold()
                            self.tick()
                        else:
                            self.keep_awake.release()
                            self._stop.wait(2.0)
                    except Exception as e:  # keep the loop alive; say what happened
                        self.db.event("runner", "runner error", None,
                                      error=f"{type(e).__name__}: {e}")
                        self._stop.wait(10.0)
            finally:
                self.keep_awake.release()

        self._thread = threading.Thread(target=loop, daemon=True, name="orderdesk-runner")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.s.runner_stop_grace_s + 30)

    # ----- for the screens -----

    def stamp(self) -> str:
        """Changes whenever any stage changes or the switch moves."""
        r = self.db.one("SELECT COUNT(*) n, COALESCE(MAX(updated_at), '') u, COALESCE("
                        "SUM(id * LENGTH(status)), 0) h FROM runner_stages")
        return f"{r['n']}.{r['u']}.{r['h']}.{int(self.paused())}.{self.sheets.stamp()}"

    def summary(self, oid: int) -> dict | None:
        """The order's factory lane in a line: stems made, waiting, spend against the cap."""
        lane = self.lane(oid)
        if not lane:
            return None
        stages = self.stages(oid)
        makes = [s for s in stages if s["kind"] == "make_stem"]
        latest = {}
        for s in makes:
            latest[s["stem_id"]] = s
        wait_person = [s for s in stages if s["status"] in WAITING_ON_PERSON]
        ears = [s for s in stages if s["status"] == "needs_ear"]
        running = [s for s in stages if s["status"] == "running"]
        queued = [s for s in stages if s["status"] == "queued"]
        made = sum(1 for s in latest.values() if s["status"] in ("needs_ear", "answered", "done"))
        if wait_person:
            s = wait_person[0]
            waiting = (f"{s['name']}{' ' + s['stem_id'] if s['stem_id'] else ''}: "
                       f"{s['status_text']}")
        elif ears:
            waiting = f"{len(ears)} factory ticket{'s' if len(ears) != 1 else ''} for ears"
        elif running:
            waiting = f"the runner ({running[0]['name'].lower()})"
        elif queued:
            waiting = f"the runner ({len(queued)} queued)"
        else:
            waiting = "nothing"
        return {"project": lane["project"], "stems": len(latest), "made": made,
                "waiting": waiting, "person": bool(wait_person), "spent": self.spent_order(oid),
                "cap": self.s.runner_cap_order_usd}
