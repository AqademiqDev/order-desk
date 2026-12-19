"""The desk's side of engine checks (step 2, stop 4): asking for a check, the heavy job that
runs it, and the "Check mix" ticket where a person passes or fails each mix.

The engine's verdict is the stem check's; the ear's verdict is the person's, one mix at a
time. Order Desk records both and changes nothing in the delivery or the engine.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from . import engine as E
from .conform import sha256_file
from .db import now

CHECKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS engine_checks (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    zone_dir TEXT NOT NULL,             -- the factory delivery's Zone folder, read only
    scene_id TEXT NOT NULL,
    members_json TEXT NOT NULL,         -- role, path, origin, label, length of every stem
    generative_on INTEGER NOT NULL,
    folder TEXT NOT NULL,               -- data/checks/check-NNNN, relative to the data folder
    status TEXT NOT NULL,               -- queued, done, refused, failed
    passed INTEGER,                     -- the stem check's verdict
    result_json TEXT,
    error TEXT,
    mixes_json TEXT,                    -- the ear's verdict per mix: verdict, note, by, at
    asked_by TEXT NOT NULL,
    asked_at TEXT NOT NULL,
    finished_at TEXT
);
"""

# The four check mixes (plan 4.4), in the order they are heard.
MIXES = {
    "neutral": "Neutral: every dimension 0.5",
    "arousal-1.0": "Arousal 1.0, the rest neutral",
    "cognitive_load-1.0": "Cognitive load 1.0, the rest neutral",
    "readiness-0.0": "Readiness 0, the rest neutral",
}


# What each check mix moves, from prism-core pgae/src/mapping.cpp (map_from_effectives): the
# layers a mix brings up are where a fault heard in it most likely sits. Words only; the
# person still decides which stem it is.
MIX_MOVES = {
    "neutral": ("every layer sits at its resting level", ("bed", "sub", "pulse", "lead", "air")),
    "arousal-1.0": ("pulse, lead and air come up and the sound gets brighter",
                    ("pulse", "lead", "air")),
    "cognitive_load-1.0": ("the bed comes up; pulse, lead and air drop back or out",
                           ("bed",)),
    "readiness-0.0": ("the sub comes up; bed, pulse, lead and air come down", ("sub",)),
}


def fail_help(c: dict) -> list[dict]:
    """For each mix failed by ear: what that mix moves, and the zone's stems in those layers."""
    out = []
    for name, m in (c.get("mixes") or {}).items():
        if m.get("verdict") != "fail" or name not in MIX_MOVES:
            continue
        words, roles = MIX_MOVES[name]
        stems = [{"role": x["role"], "label": x["label"], "origin": x["origin"]}
                 for x in c.get("members") or [] if x.get("role") in roles]
        out.append({"mix": MIXES[name], "note": m.get("note") or "", "moves": words,
                    "stems": stems})
    return out


class CheckError(Exception):
    """A refusal with a message for the person."""


class EngineChecks:
    def __init__(self, desk):
        self.desk = desk
        self.db = desk.db
        self.s = desk.s
        with self.db.conn() as c:
            c.executescript(CHECKS_SCHEMA)

    # ----- what the form offers -----

    @property
    def engine_dir(self) -> Path:
        return Path(self.s.engine_dir)

    def engine_missing(self) -> list[str]:
        return [n for n in (E.SWEEP_EXE, E.CORE_LIB) if not (self.engine_dir / n).is_file()]

    def zones(self) -> list[Path]:
        return E.factory_zones(self.s.factory_deliveries_dir)

    def form(self, oid: int, zone_dir: Path) -> dict:
        """The zone's factory stems with default roles, and the order's accepted Gemini loops
        with a tick where the loop's length matches the factory stem in its role."""
        o = self.desk.order(oid)
        factory = E.read_zone(zone_dir)
        lengths = {s["role"]: s["samples"] for s in factory if s["role"]}
        loops = []
        for lp in self.desk.accepted_loops(oid):
            path = self.desk.abs(lp["path"]) if lp.get("path") else None
            if path is None or not path.exists():
                continue
            want = lengths.get(lp["role"])
            loops.append({**lp, "seconds": lp["length_samples"] / lp["sample_rate"],
                          "matches": want == lp["length_samples"],
                          "factory_seconds": want / 48_000 if want else None})
        return {"factory": factory, "loops": loops, "generative_on": bool(o["generative_on"])}

    # ----- asking -----

    def members(self, oid: int, zone_dir: Path, factory_roles: dict[str, str | None],
                gemini: dict[int, bool]) -> list[E.Member]:
        o = self.desk.order(oid)
        if not zone_dir.is_dir() or not any(zone_dir.glob("*.wav")):
            raise CheckError(f"{zone_dir} is not a zone folder with WAV files in it.")
        names = {p.name: p for p in zone_dir.glob("*.wav")}
        out: list[E.Member] = []
        for name, role in factory_roles.items():
            if not role:
                continue
            if name not in names:
                raise CheckError(f"{name} is not in {zone_dir.name}.")
            samples, rate, channels = E.describe(names[name])
            out.append(E.Member(role, str(names[name]), "factory", name, samples, rate, channels,
                                sha256_file(names[name])))
        used = [lid for lid, on in gemini.items() if on]
        if used and not o["generative_on"]:
            raise CheckError("This order has generative audio off, so its zones hold no "
                             "Gemini loops.")
        accepted = {lp["id"]: lp for lp in self.desk.accepted_loops(oid)}
        for lid in used:
            lp = accepted.get(lid)
            if lp is None:
                raise CheckError(f"Loop {lid} is not an accepted loop of this order.")
            path = self.desk.abs(lp["path"])
            if sha256_file(path) != lp["sha256"]:
                raise CheckError(f"Loop {lid}'s file changed since it was accepted, so it is "
                                 f"left out of checks and packages.")
            samples, rate, channels = E.describe(path)
            out.append(E.Member(lp["role"], str(path), "gemini",
                                f"Gemini loop {lid} ({path.name})", samples, rate, channels,
                                lp["sha256"], lid))
        return out

    def ask(self, person, oid: int, zone_dir: Path, factory_roles: dict[str, str | None],
            gemini: dict[int, bool]) -> int:
        """Check the zone's rules now (a refusal says why, before anything renders), then queue
        the engine check as a heavy job."""
        missing = self.engine_missing()
        if missing:
            raise CheckError(f"{' and '.join(missing)} not found in {self.engine_dir}. Put the "
                             f"release build there, or set engine_dir in the settings.")
        o = self.desk.order(oid)
        ms = self.members(oid, zone_dir, factory_roles, gemini)
        try:
            E.check_rules(ms)
        except E.CheckRefused as e:
            raise CheckError(str(e)) from None
        scene_id = f"order{oid}_{zone_dir.name.lower().replace(' ', '')}"
        with self.db.conn() as c:
            cur = c.execute(
                "INSERT INTO engine_checks(order_id, zone_dir, scene_id, members_json,"
                " generative_on, folder, status, asked_by, asked_at)"
                " VALUES (?,?,?,?,?, '', 'queued', ?, ?)",
                (oid, str(zone_dir), scene_id, json.dumps([asdict(m) for m in ms]),
                 int(o["generative_on"]), person.name, now()))
            cid = cur.lastrowid
            folder = f"checks/check-{cid:04d}"
            c.execute("UPDATE engine_checks SET folder=? WHERE id=?", (folder, cid))
            self.desk._enqueue(c, "engine_check", check_id=cid)
            self.desk._event(c, person, "engine check asked", oid, check=cid,
                             zone=str(zone_dir), stems=len(ms),
                             gemini=sum(1 for m in ms if m.origin == "gemini"))
        return cid

    # ----- the heavy job -----

    def run(self, check_id: int) -> None:
        row = self.db.one("SELECT * FROM engine_checks WHERE id=?", check_id)
        ms = [E.Member(**m) for m in json.loads(row["members_json"])]
        folder = self.desk.abs(row["folder"])
        if folder.exists():  # A run cut short by a restart: start clean, never delete.
            from . import files
            files.set_aside(folder, self.s.data_dir, self.s.set_aside_dir)
        o = self.desk.order(row["order_id"])
        try:
            scene = E.write_scene(folder, ms, row["scene_id"], o["musical_key"] or "",
                                  bool(row["generative_on"]))
            sc = E.run_stem_check(self.engine_dir, scene, folder / "stem-check")
            eng = E.run_mixes(self.engine_dir, scene, folder / "mixes")
        except E.CheckRefused as e:
            self.db.run("UPDATE engine_checks SET status='refused', error=?, finished_at=?"
                        " WHERE id=?", str(e), now(), check_id)
            return
        except Exception as e:
            self.db.run("UPDATE engine_checks SET status='failed', error=?, finished_at=?"
                        " WHERE id=?", f"{type(e).__name__}: {e}", now(), check_id)
            raise
        for m in eng["mixes"].values():
            m["file"] = self.desk.rel(Path(m["file"]))
        result = {"stem_check": {"passed": sc.passed,
                                 "slices": [asdict(s) for s in sc.slices],
                                 "shares": sc.shares, "sentences": sc.sentences},
                  "engine": eng,
                  "calibration_sentences": E.calibration_sentences(
                      eng["calibration"], eng["profile"]["target_lufs"]),
                  "engine_build": _engine_build(self.engine_dir),
                  "sweep_commit": _sweep_commit(sc.report)}
        with self.db.conn() as c:
            c.execute("UPDATE engine_checks SET status='done', passed=?, result_json=?,"
                      " finished_at=? WHERE id=?",
                      (int(sc.passed), json.dumps(result), now(), check_id))
            c.execute("INSERT INTO tickets(order_id, kind, ref_id, status, created_at)"
                      " VALUES (?, 'check_mix', ?, 'open', ?)", (row["order_id"], check_id, now()))

    # ----- reading -----

    def get(self, check_id: int) -> dict:
        row = self.db.one("SELECT * FROM engine_checks WHERE id=?", check_id)
        if row is None:
            raise CheckError("No such engine check.")
        return self._row(row)

    def for_order(self, oid: int) -> list[dict]:
        return [self._row(r) for r in self.db.all(
            "SELECT * FROM engine_checks WHERE order_id=? ORDER BY id DESC", oid)]

    def _row(self, row) -> dict:
        d = dict(row)
        d["members"] = json.loads(d["members_json"])
        d["result"] = json.loads(d["result_json"]) if d["result_json"] else None
        d["mixes"] = json.loads(d["mixes_json"]) if d["mixes_json"] else {}
        d["zone_name"] = Path(d["zone_dir"]).name
        heard = [v["verdict"] for v in d["mixes"].values()]
        d["ear"] = ("" if not heard else "every mix passed" if all(v == "pass" for v in heard)
                    else f"{heard.count('fail')} mix{'es' if heard.count('fail') != 1 else ''} "
                         f"failed")
        return d

    def eligible(self, c: dict) -> str:
        """Why a check can't go into a package, or "" when it can."""
        if c["status"] != "done":
            return {"queued": "it has not run yet", "refused": "the engine refused the zone",
                    "failed": "it could not run"}.get(c["status"], c["status"])
        if not c["passed"]:
            return "the readiness balance failed"
        if not c["mixes"]:
            return "its check mixes have not been heard"
        failed = [MIXES[n] for n, m in c["mixes"].items() if m["verdict"] != "pass"]
        if failed:
            return "a check mix failed by ear (" + "; ".join(failed) + ")"
        if any(not m.get("sha256") for m in c["members"]):
            return "it was made before checks recorded each stem's checksum: run it again"
        return ""

    def mix_file(self, check_id: int, name: str) -> Path | None:
        d = self.get(check_id)
        if name not in MIXES or not d["result"]:
            return None
        return self.desk.abs(d["result"]["engine"]["mixes"][name]["file"])

    # ----- the ear's verdict -----

    def decide(self, person, ticket_id: int, verdicts: dict[str, tuple[str, str]]) -> None:
        """verdicts: mix name -> ("pass", note) or ("fail", note). A fail needs a note."""
        t = self.desk.ticket(ticket_id, "check_mix")
        missing = [MIXES[n] for n in MIXES if n not in verdicts or verdicts[n][0] not in
                   ("pass", "fail")]
        if missing:
            raise CheckError("Pass or fail every mix (" + "; ".join(missing) + ").")
        no_note = [MIXES[n] for n, (v, note) in verdicts.items() if v == "fail"
                   and not note.strip()]
        if no_note:
            raise CheckError("Say what is wrong with each failed mix (" + "; ".join(no_note)
                             + ").")
        at = now()
        mixes = {n: {"verdict": verdicts[n][0], "note": verdicts[n][1].strip(),
                     "by": person.name, "at": at} for n in MIXES}
        with self.db.conn() as c:
            self.desk._close(c, person, ticket_id)
            c.execute("UPDATE engine_checks SET mixes_json=? WHERE id=?",
                      (json.dumps(mixes), t["ref_id"]))
            self.desk._event(c, person, "check mixes heard", t["order_id"], check=t["ref_id"],
                             **{n: m["verdict"] for n, m in mixes.items()})


def _sweep_commit(report: str) -> str:
    m = re.search(r"commit ([0-9a-f]{7,40})( \(dirty\))?", report)
    return (m.group(1) + (" dirty" if m.group(2) else "")) if m else ""


def _engine_build(engine_dir: Path) -> str:
    note = engine_dir / "VERSION.txt"
    if note.is_file():
        return note.read_text(encoding="utf-8-sig").strip().splitlines()[0]
    return ""


__all__ = ["EngineChecks", "CheckError", "MIXES"]
