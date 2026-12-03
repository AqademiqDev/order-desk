"""The desk: orders, the Gemini lane's steps, tickets and the job queue.

The web pages and the tests both drive this module. A person's click is the only thing that
keeps, ticks or accepts a sound; the desk only suggests and measures.
"""

from __future__ import annotations

import json
import re
import os
import shutil
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from . import conform as cf
from . import files, intake, ledger, prompts
from .db import Db, now, today_prefix
from .lanes.base import SUGGESTED_ROLE, Generator, Splitter
from .lanes.demucs_splitter import DemucsSplitter
from .lanes.fake import FakeGenerator, FakeSplitter
from .lanes.local import LocalGenerator
from .lanes.splitter_http import HttpSplitter
from .lanes import lyria
from .lanes.lyria import LyriaGenerator
from .settings import REPO_ROOT, Person, Settings

HEAVY_KINDS = {"split", "conform_take"}  # One at a time on this laptop (plan section 10).
# A file the browser is still streaming can't be moved on Windows: try again every 30 s, for
# up to about 15 minutes.
SET_ASIDE_ATTEMPTS = 30
SET_ASIDE_RETRY_S = 30


class DeskError(Exception):
    """A refusal with a message for the person."""


class Desk:
    def __init__(self, settings: Settings, generator: Generator | None = None,
                 splitter: Splitter | None = None):
        self.s = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Db(settings.db_path)
        self.generator = generator or self._make_generator()
        self.splitter = splitter or self._make_splitter()
        self.heavy_lock = threading.Lock()
        self.heavy_running = 0  # Observed by tests: must never exceed 1.
        self.heavy_max_seen = 0
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        # Resume: a job that was running when the app stopped runs again, except a
        # generation, which may already have been paid for: it is marked failed, not re-sent.
        self._fail_interrupted_generations()
        self.db.run("UPDATE jobs SET status='queued', started_at=NULL WHERE status='running'")

    # ----- setup -----

    def _make_generator(self) -> Generator:
        if self.s.generator == "fake":
            return FakeGenerator(self.s.fake_take_s)
        if self.s.generator == "lyria":
            return self._make_lyria()
        if self.s.generator == "local":
            if not self.s.stand_in_dir:
                raise SystemExit("generator = 'local' needs stand_in_dir in the settings.")
            return LocalGenerator(self.s.stand_in_dir)
        raise SystemExit(f"Unknown generator {self.s.generator!r}; use 'fake', 'local' or "
                         "'lyria'.")

    def _make_lyria(self) -> Generator:
        if self.s.lyria_backend == lyria.VERTEX:
            if not self.s.gcp_project:
                raise SystemExit("lyria_backend = 'vertex' needs gcp_project in the settings.")
            lyria.check_google_sign_in()
            return LyriaGenerator(backend=lyria.VERTEX, project=self.s.gcp_project,
                                  location=self.s.gcp_location,
                                  timeout_s=self.s.gemini_timeout_s)
        if self.s.lyria_backend != lyria.GEMINI_API:
            raise SystemExit(f"Unknown lyria_backend {self.s.lyria_backend!r}; use 'vertex' "
                             "or 'gemini_api'.")
        key_file = self.s.gemini_key_file
        if not key_file:
            raise SystemExit("generator = 'lyria' needs gemini_key_file in the settings.")
        try:
            key_file.resolve().relative_to(REPO_ROOT.resolve())
        except ValueError:
            pass
        else:
            raise SystemExit(f"The Gemini key file {key_file} is inside the repo. Keep it "
                             "outside, so it can never be committed.")
        return LyriaGenerator(key_file, timeout_s=self.s.gemini_timeout_s)

    def _fail_interrupted_generations(self) -> None:
        rows = self.db.all("SELECT * FROM jobs WHERE kind='generate' AND status='running'")
        for j in rows:
            bid = json.loads(j["payload_json"])["batch_id"]
            msg = ("Interrupted when the app stopped. Not sent again: the calls may already "
                   "have been charged. Check the takes folder, then ask for new takes.")
            with self.db.conn() as c:
                c.execute("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?",
                          (msg, now(), j["id"]))
                c.execute("UPDATE batches SET status='failed', error=? WHERE id=?", (msg, bid))

    def _make_splitter(self) -> Splitter:
        if self.s.splitter == "fake":
            if self.s.generator != "fake":
                raise SystemExit("The fake splitter only splits fake takes; use 'demucs'.")
            return FakeSplitter()
        if self.s.splitter == "demucs":
            if not self.s.demucs_python:
                raise SystemExit("splitter = 'demucs' needs demucs_python in the settings.")
            return DemucsSplitter(
                python=self.s.demucs_python,
                models_dir=self.s.demucs_models_dir or (self.s.data_dir.parent / "models"),
                model=self.s.demucs_model,
                shifts=self.s.demucs_shifts,
                timeout_s=self.s.demucs_timeout_s,
            )
        if self.s.splitter == "http":
            return HttpSplitter(self.s.splitter_url, outputs_dir=self.s.splitter_outputs_dir,
                                timeout_s=self.s.split_timeout_s)
        raise SystemExit(f"Unknown splitter {self.s.splitter!r}; use 'fake', 'demucs' or "
                         "'http'.")

    @property
    def generator_label(self) -> str:
        return {"FakeGenerator": "the fake generator (synthetic takes)",
                "LocalGenerator": "the stand-in generator (local audio we already own)",
                "LyriaGenerator": (
                    "Lyria, through Vertex AI in our Google Cloud project"
                    if getattr(self.generator, "backend", "") == "vertex"
                    else "Lyria, through the paid Gemini API")}.get(
            type(self.generator).__name__, type(self.generator).__name__)

    def person(self, name: str | None) -> Person | None:
        for p in self.s.people:
            if p.name == name:
                return p
        return None

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.s.data_dir.resolve()).as_posix()

    def abs(self, rel: str) -> Path:
        return self.s.data_dir / rel

    # ----- orders -----

    def create_order(self, person: Person, order: intake.OrderIn) -> tuple[int | None,
                                                                          intake.IntakeResult]:
        result = intake.check(order)
        if not result.ok:
            return None, result
        with self.db.conn() as c:
            cur = c.execute(
                "INSERT INTO orders(created_at, created_by, zone, client_name, venue_name, vibe,"
                " musical_key, tempo_bpm, length_unit, generative_on, target, notes, channels,"
                " highpass_hz, highpass_slope, pocket_json, factory_project, factory_zone,"
                " factory_lengths_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (now(), person.name, order.zone.strip(), order.client_name.strip(),
                 order.venue_name.strip(), order.vibe.strip(), order.musical_key.strip(),
                 order.tempo_bpm, order.length_unit, int(order.generative_on), order.target,
                 order.notes.strip(), order.channels, order.highpass_hz,
                 order.highpass_slope_db_oct,
                 json.dumps(order.pocket) if order.pocket else None,
                 order.factory_project.strip(), order.factory_zone.strip(),
                 json.dumps(list(order.factory_lengths))),
            )
            oid = cur.lastrowid
            for card in result.cards:
                c.execute(
                    "INSERT INTO cards(order_id, role, length_value, length_samples, pool_size,"
                    " target_lufs, instruments, notes, matches_factory)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (oid, card.role, card.length_value, card.length_samples, card.pool_size,
                     card.target_lufs, card.instruments, card.notes, int(card.matches_factory)),
                )
        self.db.event(person.name, "order created", oid, warnings=result.warnings)
        return oid, result

    def order(self, oid: int) -> dict:
        row = self.db.one("SELECT * FROM orders WHERE id=?", oid)
        if row is None:
            raise DeskError(f"No order {oid}.")
        return dict(row)

    def cards(self, oid: int) -> list[dict]:
        rows = self.db.all("SELECT * FROM cards WHERE order_id=?", oid)
        order = {r: i for i, r in enumerate(intake.ROLES)}
        return sorted((dict(r) for r in rows), key=lambda c: order[c["role"]])

    def card(self, oid: int, role: str) -> dict:
        row = self.db.one("SELECT * FROM cards WHERE order_id=? AND role=?", oid, role)
        if row is None:
            raise DeskError(f"This order has no {role} card.")
        return dict(row)

    def order_warnings(self, oid: int) -> list[str]:
        o = self.order(oid)
        cards = self.cards(oid)
        oi = intake.OrderIn(
            zone=o["zone"], length_unit=o["length_unit"], tempo_bpm=o["tempo_bpm"],
            target=o["target"], generative_on=bool(o["generative_on"]),
            cards=[intake.CardIn(c["role"], c["length_value"], c["pool_size"], c["target_lufs"],
                                 matches_factory=bool(c["matches_factory"]))
                   for c in cards],
            channels=o["channels"], highpass_hz=o["highpass_hz"],
            highpass_slope_db_oct=o["highpass_slope"],
            pocket=json.loads(o["pocket_json"]) if o["pocket_json"] else None,
            factory_lengths=json.loads(o["factory_lengths_json"] or "[]"),
        )
        return intake.check(oi).warnings

    def conform_settings(self, oid: int, role: str) -> "cf.ConformSettings":
        """The conform settings an order and its card give, before any Change round."""
        o = self.order(oid)
        card = self.card(oid, role)
        return cf.ConformSettings(
            target_lufs=card["target_lufs"],
            channels=int(o["channels"]),
            highpass_hz=o["highpass_hz"],
            highpass_slope_db_oct=int(o["highpass_slope"]),
            pocket=json.loads(o["pocket_json"]) if o["pocket_json"] else None,
        )

    # ----- spend -----

    def spent_order(self, oid: int) -> float:
        row = self.db.one(
            "SELECT COALESCE(SUM(cost_usd),0) s FROM batches WHERE order_id=?", oid)
        return round(row["s"], 2)

    def spent_today(self) -> float:
        row = self.db.one(
            "SELECT COALESCE(SUM(cost_usd),0) s FROM batches WHERE created_at LIKE ?",
            today_prefix() + "%")
        return round(row["s"], 2)

    # ----- the Gemini lane -----

    def draft_prompt(self, oid: int) -> str:
        return prompts.draft(self.order(oid), self.cards(oid))

    def check_request(self, oid: int, model: str, n: int, prompt: str) -> list[str]:
        """Everything that refuses a request, checked before any call is made."""
        o = self.order(oid)
        errs = []
        if not o["generative_on"]:
            errs.append("Generative audio is off for this order, so the Gemini lane is closed.")
        if model not in prompts.MODELS:
            errs.append(f"Unknown model {model!r}.")
            return errs
        if not 1 <= n <= self.s.max_takes_per_request:
            errs.append(f"Ask for 1 to {self.s.max_takes_per_request} takes at a time.")
        if not prompt.strip():
            errs.append("The prompt is empty.")
        named = prompts.names_in_prompt(prompt, [o["client_name"], o["venue_name"]])
        if named:
            errs.append(
                "The prompt names " + ", ".join(repr(x) for x in named)
                + ". No client or venue name goes into a prompt."
            )
        cost = prompts.cost(model, max(n, 0))
        if self.spent_order(oid) + cost > self.s.cap_order_usd + 1e-9:
            errs.append(
                f"USD {cost:.2f} would take this order to USD {self.spent_order(oid) + cost:.2f},"
                f" over its cap of USD {self.s.cap_order_usd:.2f}."
            )
        if self.spent_today() + cost > self.s.cap_day_usd + 1e-9:
            errs.append(
                f"USD {cost:.2f} would take today to USD {self.spent_today() + cost:.2f}, over "
                f"the daily cap of USD {self.s.cap_day_usd:.2f}."
            )
        return errs

    def request_takes(self, person: Person, oid: int, model: str, n: int, prompt: str) -> int:
        errs = self.check_request(oid, model, n, prompt)
        if errs:
            raise DeskError(" ".join(errs))
        cost = prompts.cost(model, n)
        bid = self.db.run(
            "INSERT INTO batches(order_id, created_at, created_by, model, prompt, n_takes,"
            " cost_usd, simulated, status) VALUES (?,?,?,?,?,?,?,?, 'queued')",
            oid, now(), person.name, model, prompt.strip(), n, cost,
            int(getattr(self.generator, "simulated", False)),
        )
        self.db.event(person.name, "takes requested", oid, batch=bid, model=model, n=n,
                      cost_usd=cost)
        self.enqueue("generate", batch_id=bid)
        return bid

    def _generate(self, batch_id: int) -> None:
        b = dict(self.db.one("SELECT * FROM batches WHERE id=?", batch_id))
        o = self.order(b["order_id"])
        out_dir = self.s.order_dir(o["id"]) / "takes"
        # Number takes by the files already there, so a failed batch's kept files are never
        # overwritten by the next one.
        first = self._next_take_index(o["id"], out_dir)
        try:
            takes = self.generator.generate(prompt=b["prompt"], model=b["model"],
                                            n=b["n_takes"], out_dir=out_dir, first_index=first,
                                            order=o)
        except Exception as e:
            # No takes are recorded. Calls that returned audio were likely charged, so the
            # batch keeps that cost; files they returned are kept on disk and named here.
            completed = int(getattr(e, "completed", 0))
            saved = [self.rel(p) for p in getattr(e, "saved", []) if Path(p).exists()]
            charged = 0.0 if b["simulated"] else prompts.cost(b["model"], completed)
            msg = f"{type(e).__name__}: {e}"
            with self.db.conn() as c:
                c.execute("UPDATE batches SET status='failed', cost_usd=?, error=? WHERE id=?",
                          (charged, msg, batch_id))
                c.execute("INSERT INTO events(at, person, order_id, what, detail_json) VALUES"
                          " (?,?,?,?,?)", (now(), "desk", o["id"], "takes failed",
                                           json.dumps({"batch": batch_id, "error": msg,
                                                       "completed": completed,
                                                       "kept_files": saved})))
            raise
        with self.db.conn() as c:
            for t in takes:
                info = cf.sf.info(str(t.path))
                raw = Path(t.raw_path) if t.raw_path else None
                c.execute(
                    "INSERT INTO takes(batch_id, order_id, path, sha256, sample_rate, channels,"
                    " duration_s, source_format, raw_path, raw_sha256, status)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?, 'new')",
                    (batch_id, o["id"], self.rel(t.path), cf.sha256_file(t.path),
                     info.samplerate, info.channels, round(info.duration, 2), t.source_format,
                     self.rel(raw) if raw else None, cf.sha256_file(raw) if raw else None))
            c.execute("UPDATE batches SET status='done' WHERE id=?", (batch_id,))
            c.execute("INSERT INTO tickets(order_id, kind, ref_id, status, created_at)"
                      " VALUES (?, 'take_audition', ?, 'open', ?)", (o["id"], batch_id, now()))

    def _next_take_index(self, oid: int, out_dir: Path) -> int:
        n = self.db.one("SELECT COUNT(*) n FROM takes WHERE order_id=?", oid)["n"]
        found = [int(m.group(1)) for p in (out_dir.glob("take-*") if out_dir.exists() else [])
                 if (m := re.match(r"take-(\d+)", p.name))]
        return max([n] + found) + 1

    def decide_takes(self, person: Person, ticket_id: int,
                     keep: dict[int, bool | str]) -> None:
        """keep: take id -> "split" (keep and split), "whole" (keep, use the whole take with
        no split, for a solo-instrument prompt) or "toss". True and False mean split and
        toss."""
        t = self.ticket(ticket_id, "take_audition")
        takes = self.db.all("SELECT * FROM takes WHERE batch_id=?", t["ref_id"])
        if any(r["id"] not in keep for r in takes):
            raise DeskError("Keep or toss every take before submitting.")
        choice = {i: ("split" if v is True else "toss" if v is False else v)
                  for i, v in keep.items()}
        if any(v not in ("split", "whole", "toss") for v in choice.values()):
            raise DeskError("Each take is split, used whole or tossed.")
        aside: list[str] = []
        with self.db.conn() as c:
            self._close(c, person, ticket_id)
            for r in takes:
                k = choice[r["id"]]
                status = {"split": "kept", "whole": "kept_whole", "toss": "tossed"}[k]
                c.execute("UPDATE takes SET status=?, decided_by=?, decided_at=? WHERE id=?",
                          (status, person.name, now(), r["id"]))
                if k == "split":
                    self._enqueue(c, "split", take_id=r["id"])
                elif k == "whole":
                    self._enqueue(c, "use_whole", take_id=r["id"])
                else:
                    aside += [r["path"], Path(r["path"]).with_suffix(".parts").as_posix()]
                    if r["raw_path"]:
                        aside.append(r["raw_path"])
            self._set_aside_later(c, aside)
            self._event(c, person, "takes decided", t["order_id"],
                        split=[i for i, k in choice.items() if k == "split"],
                        whole=[i for i, k in choice.items() if k == "whole"],
                        tossed=[i for i, k in choice.items() if k == "toss"])

    def _use_whole(self, take_id: int) -> None:
        """The whole take becomes the only stem to pick from: Demucs is skipped.

        The stem is a hard link to the take (a copy where links aren't possible), so setting
        it aside later never moves the raw take itself.
        """
        tk = dict(self.db.one("SELECT * FROM takes WHERE id=?", take_id))
        take_path = self.abs(tk["path"])
        out_dir = self.s.order_dir(tk["order_id"]) / "splits" / take_path.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = out_dir / f"whole{take_path.suffix}"
        if not stem.exists():
            try:
                os.link(take_path, stem)
            except OSError:
                shutil.copyfile(take_path, stem)
        x, _ = cf.load(stem)
        info = {"splitter": "none: whole take used"}
        with self.db.conn() as c:
            c.execute("UPDATE takes SET split_info_json=? WHERE id=?", (json.dumps(info),
                                                                        take_id))
            c.execute("INSERT INTO splits(take_id, stem_name, path, sha256, rms_dbfs, hidden,"
                      " suggested_role, status) VALUES (?,?,?,?,?,0,NULL,'new')",
                      (take_id, "whole", self.rel(stem), cf.sha256_file(stem),
                       round(cf.rms_dbfs(x), 1)))
            c.execute("INSERT INTO tickets(order_id, kind, ref_id, status, created_at)"
                      " VALUES (?, 'stem_pick', ?, 'open', ?)", (tk["order_id"], take_id, now()))

    def _split(self, take_id: int) -> None:
        tk = dict(self.db.one("SELECT * FROM takes WHERE id=?", take_id))
        take_path = self.abs(tk["path"])
        out_dir = self.s.order_dir(tk["order_id"]) / "splits" / take_path.stem
        self._disk_guard(tk["duration_s"])
        if getattr(self.splitter, "resumable", False):
            # Save the splitter's job id the moment it exists, so a crash or restart asks
            # for the same job again instead of losing it.
            saved = json.loads(tk.get("split_info_json") or "{}")

            def on_submit(job_id: str) -> None:
                self.db.run("UPDATE takes SET split_info_json=? WHERE id=?",
                            json.dumps({"splitter": type(self.splitter).__name__,
                                        "job_id": job_id, "state": "submitted"}), take_id)

            def on_progress(p: float) -> None:
                self.db.run("UPDATE jobs SET progress=? WHERE status='running' AND kind='split'"
                            " AND payload_json=?", p, json.dumps({"take_id": take_id}))

            stems = self.splitter.split(take_path, out_dir, job_id=saved.get("job_id"),
                                        on_submit=on_submit, on_progress=on_progress)
        else:
            stems = self.splitter.split(take_path, out_dir)
        info = {"splitter": type(self.splitter).__name__,
                **getattr(self.splitter, "last_info", {})}
        self.db.run("UPDATE takes SET split_info_json=? WHERE id=?", json.dumps(info), take_id)
        for name, path in stems.items():
            x, _ = cf.load(path)
            level = cf.rms_dbfs(x)
            self.db.run(
                "INSERT INTO splits(take_id, stem_name, path, sha256, rms_dbfs, hidden,"
                " suggested_role, status) VALUES (?,?,?,?,?,?,?, 'new')",
                take_id, name, self.rel(path), cf.sha256_file(path), round(level, 1),
                int(level < cf.NEAR_SILENT_DBFS), SUGGESTED_ROLE.get(name),
            )
        self.open_ticket(tk["order_id"], "stem_pick", take_id)

    def _disk_guard(self, take_seconds: float) -> None:
        """Refuse a split when the data drive is short of space.

        Six 32-bit float stereo stems at 44.1 kHz take about 2.1 MB per second of take, and
        the splitter keeps its own copy, so a split needs about twice that.
        """
        need_gb = 2 * 6 * 44_100 * 2 * 4 * float(take_seconds or 0) / 1e9
        free_gb = shutil.disk_usage(self.s.data_dir).free / 1e9
        floor = max(self.s.min_free_gb, need_gb)
        if free_gb < floor:
            raise DeskError(
                f"Only {free_gb:.1f} GB free on the data drive; a split needs at least "
                f"{floor:.1f} GB (about {need_gb:.2f} GB for this take, and a "
                f"{self.s.min_free_gb:g} GB floor). Free some space, then retry this step.")

    def pick_stems(self, person: Person, ticket_id: int, picks: dict[int, str | None]) -> None:
        """picks: split id -> role for ticked stems, None for stems left unticked."""
        t = self.ticket(ticket_id, "stem_pick")
        roles = {c["role"] for c in self.cards(t["order_id"])}
        splits = self.db.all("SELECT * FROM splits WHERE take_id=?", t["ref_id"])
        for sid, role in picks.items():
            if role == "":
                raise DeskError("Choose a role for every ticked stem.")
            if role is not None and role not in roles:
                raise DeskError(f"This order has no {role} card.")
        ticked = 0
        aside: list[str] = []
        with self.db.conn() as c:
            self._close(c, person, ticket_id)
            for r in splits:
                role = picks.get(r["id"])
                if role:
                    ticked += 1
                    c.execute("UPDATE splits SET status='ticked', role=?, decided_by=?,"
                              " decided_at=? WHERE id=?", (role, person.name, now(), r["id"]))
                else:
                    c.execute("UPDATE splits SET status='unticked', decided_by=?, decided_at=?"
                              " WHERE id=?", (person.name, now(), r["id"]))
                    aside.append(r["path"])
            if ticked:
                self._enqueue(c, "conform_take", take_id=t["ref_id"])
            self._set_aside_later(c, aside)
            self._event(c, person, "stems picked", t["order_id"], take=t["ref_id"],
                        picks={str(k): v for k, v in picks.items() if v})

    def _conform_take(self, take_id: int) -> None:
        tk = dict(self.db.one("SELECT * FROM takes WHERE id=?", take_id))
        oid = tk["order_id"]
        rows = self.db.all("SELECT * FROM splits WHERE take_id=? AND status='ticked'", take_id)
        for r in rows:
            if self.db.one("SELECT id FROM loops WHERE split_id=?", r["id"]):
                continue  # Already conformed before a restart.
            card = self.card(oid, r["role"])
            try:
                x, sr = cf.load(self.abs(r["path"]))
                res = cf.conform(x, sr, role=r["role"], length_samples=card["length_samples"],
                                 settings=self.conform_settings(oid, r["role"]))
            except cf.ConformError as e:
                self.db.run("INSERT INTO loops(split_id, order_id, role, origin, status, error)"
                            " VALUES (?,?,?, 'gemini', 'failed', ?)", r["id"], oid, r["role"],
                            str(e))
                continue
            path = (self.s.order_dir(oid) / "loops"
                    / f"loop-take{take_id:03d}-{r['stem_name']}-{r['role']}.wav")
            cf.write_wav(path, res.audio)
            readings, processing = res.as_dicts()
            # Written last, so a restart mid-conform simply conforms this stem again.
            self.db.run(
                "INSERT INTO loops(split_id, order_id, role, origin, path, sha256, length_samples,"
                " sample_rate, channels, readings_json, processing_json, status)"
                " VALUES (?,?,?, 'gemini', ?,?,?,?,?,?,?, 'review')",
                r["id"], oid, r["role"], self.rel(path), cf.sha256_file(path),
                res.audio.shape[0], cf.SAMPLE_RATE, res.audio.shape[1], json.dumps(readings),
                json.dumps(processing),
            )
        self.open_ticket(oid, "loop_review", take_id)

    def review_loops(self, person: Person, ticket_id: int, accept: dict[int, bool]) -> None:
        t = self.ticket(ticket_id, "loop_review")
        loops = self.loops_for_take(t["ref_id"])
        pending = [lp for lp in loops if lp["status"] == "review"]
        if any(lp["id"] not in accept for lp in pending):
            raise DeskError("Accept or reject every loop before submitting.")
        # Check every file first, so a refusal changes nothing.
        for lp in pending:
            if accept[lp["id"]] and cf.sha256_file(self.abs(lp["path"])) != lp["sha256"]:
                raise DeskError(f"Loop {lp['id']} changed on disk since it was made; nothing "
                                "was accepted.")
        texts: list[str] = []
        aside: list[str] = []
        with self.db.conn() as c:
            self._close(c, person, ticket_id)
            for lp in pending:
                if accept[lp["id"]]:
                    texts.append(self._accept(c, person, lp))
                else:
                    c.execute("UPDATE loops SET status='rejected', decided_by=?, decided_at=?"
                              " WHERE id=?", (person.name, now(), lp["id"]))
                    aside.append(lp["path"])
            self._set_aside_later(c, aside)
            self._event(c, person, "loops reviewed", t["order_id"],
                        accepted=[i for i, a in accept.items() if a],
                        rejected=[i for i, a in accept.items() if not a])
        ledger.mirror(self.s.ledger_jsonl, texts)

    def _accept(self, c, person: Person, lp: dict) -> str:
        split = dict(c.execute("SELECT * FROM splits WHERE id=?", (lp["split_id"],)).fetchone())
        take = dict(c.execute("SELECT * FROM takes WHERE id=?", (split["take_id"],)).fetchone())
        batch = dict(c.execute("SELECT * FROM batches WHERE id=?",
                               (take["batch_id"],)).fetchone())
        order = dict(c.execute("SELECT * FROM orders WHERE id=?", (lp["order_id"],)).fetchone())
        at = now()
        c.execute("UPDATE loops SET status='accepted', decided_by=?, decided_at=? WHERE id=?",
                  (person.name, at, lp["id"]))
        return ledger.append(c, lp["id"], {
            "order_id": order["id"],
            "zone": order["zone"],
            "role": lp["role"],
            "origin": "gemini",
            "file": lp["path"],
            "sha256": lp["sha256"],
            "length_samples": lp["length_samples"],
            "sample_rate": lp["sample_rate"],
            "channels": lp["channels"],
            "model": batch["model"],
            "generated_at": batch["created_at"],
            "simulated": bool(batch["simulated"]),
            "prompt": batch["prompt"],
            "take": {"file": take["path"], "sha256": take["sha256"],
                     "source_format": take["source_format"],
                     "sample_rate": take["sample_rate"],
                     **({"raw_file": take["raw_path"], "raw_sha256": take["raw_sha256"]}
                        if take.get("raw_path") else {})},
            "split": {"stem": split["stem_name"], "file": split["path"],
                      "sha256": split["sha256"],
                      **json.loads(take.get("split_info_json") or "{}")},
            "processing": lp["processing"],
            "readings": lp["readings"],
            "approved_by": person.name,
            "approver_role": person.role,
            "approved_at": at,
        })

    # ----- one decision, one transaction -----

    def _close(self, c, person: Person, ticket_id: int) -> None:
        cur = c.execute("UPDATE tickets SET status='done', done_by=?, done_at=? WHERE id=? AND"
                        " status='open'", (person.name, now(), ticket_id))
        if cur.rowcount != 1:
            raise DeskError("That ticket is already done.")

    def _event(self, c, person: Person, what: str, oid: int, **detail) -> None:
        c.execute("INSERT INTO events(at, person, order_id, what, detail_json) VALUES"
                  " (?,?,?,?,?)", (now(), person.name, oid, what,
                                   json.dumps(detail, sort_keys=True)))

    def _enqueue(self, c, kind: str, not_before: str | None = None, **payload) -> None:
        c.execute("INSERT INTO jobs(kind, heavy, payload_json, status, created_at, not_before)"
                  " VALUES (?,?,?, 'queued', ?, ?)",
                  (kind, int(kind in HEAVY_KINDS), json.dumps(payload), now(), not_before))

    def _set_aside_later(self, c, paths: list[str]) -> None:
        if paths:
            self._enqueue(c, "set_aside", paths=paths, attempt=1)

    def _set_aside(self, paths: list[str], attempt: int) -> None:
        """Move files to set-aside. A file in use (Windows) is tried again later."""
        busy = []
        for rel in paths:
            try:
                files.set_aside(self.abs(rel), self.s.data_dir, self.s.set_aside_dir)
            except files.SetAsideBusy:
                busy.append(rel)
        if not busy:
            return
        if attempt >= SET_ASIDE_ATTEMPTS:
            raise RuntimeError("Still in use after every try, so left in place (set them aside "
                               "by hand): " + ", ".join(busy))
        later = (datetime.now(timezone.utc) + timedelta(seconds=SET_ASIDE_RETRY_S)).isoformat(
            timespec="seconds")
        with self.db.conn() as c:
            self._enqueue(c, "set_aside", not_before=later, paths=busy, attempt=attempt + 1)

    # ----- queries for the pages -----

    def loops_for_take(self, take_id: int) -> list[dict]:
        rows = self.db.all(
            "SELECT l.* FROM loops l JOIN splits s ON s.id=l.split_id WHERE s.take_id=?"
            " ORDER BY l.id", take_id)
        return [self._loop(r) for r in rows]

    def _loop(self, r) -> dict:
        d = dict(r)
        d["readings"] = json.loads(d["readings_json"]) if d["readings_json"] else None
        d["processing"] = json.loads(d["processing_json"]) if d["processing_json"] else None
        return d

    def accepted_loops(self, oid: int | None = None) -> list[dict]:
        sql = ("SELECT l.*, s.stem_name, t.id take_id, b.model, b.prompt, b.simulated, o.zone"
               " FROM loops l JOIN splits s ON s.id=l.split_id JOIN takes t ON t.id=s.take_id"
               " JOIN batches b ON b.id=t.batch_id JOIN orders o ON o.id=l.order_id"
               " WHERE l.status='accepted'")
        args: tuple = ()
        if oid is not None:
            sql += " AND l.order_id=?"
            args = (oid,)
        return [self._loop(r) for r in self.db.all(sql + " ORDER BY l.id", *args)]

    def role_flags(self, lp: dict) -> list[str]:
        """Flags that depend on the role's other loops in the same order."""
        flags = []
        if lp.get("readings"):
            others = [o["readings"]["plr_db"] for o in self.accepted_loops(lp["order_id"])
                      if o["role"] == lp["role"] and o["id"] != lp["id"]]
            f = cf.plr_spread_flag(lp["readings"]["plr_db"], others)
            if f:
                flags.append(f)
        card = self.card(lp["order_id"], lp["role"])
        n_gemini = sum(1 for o in self.accepted_loops(lp["order_id"]) if o["role"] == lp["role"])
        slots = intake.gemini_slots(card["pool_size"])
        if lp["status"] == "review" and n_gemini >= slots:
            flags.append(
                f"The {lp['role']} pool holds {card['pool_size']}, so {slots} Gemini "
                f"loop{'s' if slots != 1 else ''} at most (one place stays for a factory stem); "
                f"{n_gemini} already accepted. The package picks from the Library (step 2)."
            )
        return flags

    # ----- tickets -----

    def open_ticket(self, oid: int, kind: str, ref_id: int) -> int:
        return self.db.run("INSERT INTO tickets(order_id, kind, ref_id, status, created_at)"
                           " VALUES (?,?,?, 'open', ?)", oid, kind, ref_id, now())

    def ticket(self, ticket_id: int, kind: str | None = None) -> dict:
        row = self.db.one("SELECT * FROM tickets WHERE id=?", ticket_id)
        if row is None or (kind and row["kind"] != kind):
            raise DeskError("No such ticket.")
        if row["status"] != "open":
            raise DeskError("That ticket is already done.")
        return dict(row)

    def close_ticket(self, person: Person, ticket_id: int) -> None:
        self.db.run("UPDATE tickets SET status='done', done_by=?, done_at=? WHERE id=?",
                    person.name, now(), ticket_id)

    def open_tickets(self, oid: int | None = None) -> list[dict]:
        sql = ("SELECT t.*, o.zone FROM tickets t JOIN orders o ON o.id=t.order_id"
               " WHERE t.status='open'")
        if oid is not None:
            return [dict(r) for r in self.db.all(sql + " AND t.order_id=? ORDER BY t.id", oid)]
        return [dict(r) for r in self.db.all(sql + " ORDER BY t.id")]

    # ----- jobs: one heavy job at a time -----

    def enqueue(self, kind: str, **payload) -> None:
        with self.db.conn() as c:
            self._enqueue(c, kind, **payload)

    def _handler(self, kind: str) -> Callable[..., None]:
        return {"generate": self._generate, "split": self._split,
                "use_whole": self._use_whole, "conform_take": self._conform_take,
                "set_aside": self._set_aside}[kind]

    def _claim(self, heavy: bool) -> dict | None:
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE status='queued' AND heavy=? AND"
                            " (not_before IS NULL OR not_before <= ?) ORDER BY id LIMIT 1",
                            (int(heavy), now())).fetchone()
            if row is None:
                return None
            cur = c.execute("UPDATE jobs SET status='running', started_at=? WHERE id=? AND"
                            " status='queued'", (now(), row["id"]))
            if cur.rowcount != 1:
                return None
            return dict(row)

    def _run(self, job: dict) -> None:
        payload = json.loads(job["payload_json"])
        heavy = bool(job["heavy"])
        if heavy:
            self.heavy_lock.acquire()
            self.heavy_running += 1
            self.heavy_max_seen = max(self.heavy_max_seen, self.heavy_running)
        try:
            self._handler(job["kind"])(**payload)
            self.db.run("UPDATE jobs SET status='done', finished_at=? WHERE id=?", now(),
                        job["id"])
        except Exception as e:
            self.db.run("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?",
                        f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}", now(),
                        job["id"])
        finally:
            if heavy:
                self.heavy_running -= 1
                self.heavy_lock.release()

    def drain(self) -> None:
        """Run every queued job in this thread (tests and the command line)."""
        while True:
            job = self._claim(False) or self._claim(True)
            if job is None:
                return
            self._run(job)

    def start_workers(self) -> None:
        def loop(heavy: bool) -> None:
            while not self._stop.is_set():
                job = self._claim(heavy)
                if job is None:
                    self._stop.wait(0.5)
                    continue
                self._run(job)

        # One worker for network jobs, one for heavy jobs: generation can overlap a split,
        # two heavy jobs never overlap.
        for heavy in (False, True):
            th = threading.Thread(target=loop, args=(heavy,), daemon=True,
                                  name=f"orderdesk-{'heavy' if heavy else 'network'}")
            th.start()
            self._threads.append(th)

    def stop_workers(self) -> None:
        self._stop.set()
        for th in self._threads:
            th.join(timeout=30)

    def jobs(self, active_only: bool = True) -> list[dict]:
        sql = "SELECT * FROM jobs"
        if active_only:
            sql += " WHERE status IN ('queued','running')"
        return [dict(r) for r in self.db.all(sql + " ORDER BY id")]

    def failed_jobs(self, oid: int | None = None) -> list[dict]:
        rows = [dict(r) for r in self.db.all("SELECT * FROM jobs WHERE status='failed'"
                                             " ORDER BY id DESC LIMIT 20")]
        return rows

    # ----- the board -----

    def board(self) -> list[dict]:
        out = []
        for o in self.db.all("SELECT * FROM orders ORDER BY id DESC"):
            oid = o["id"]
            tickets = self.open_tickets(oid)
            running = [j for j in self.jobs() if self._job_order(j) == oid]
            accepted = self.accepted_loops(oid)
            if tickets:
                waiting = f"{len(tickets)} listening ticket{'s' if len(tickets) != 1 else ''}"
            elif running:
                waiting = "the machine (" + ", ".join(j["kind"] for j in running) + ")"
            else:
                waiting = "nothing: start takes" if not accepted else "nothing"
            out.append({**dict(o), "waiting": waiting, "accepted": len(accepted),
                        "spent": self.spent_order(oid), "tickets": len(tickets)})
        return out

    def _job_order(self, job: dict) -> int | None:
        p = json.loads(job["payload_json"])
        if "batch_id" in p:
            r = self.db.one("SELECT order_id FROM batches WHERE id=?", p["batch_id"])
        elif "take_id" in p:
            r = self.db.one("SELECT order_id FROM takes WHERE id=?", p["take_id"])
        else:
            return None
        return r["order_id"] if r else None


def wait_idle(desk: Desk, timeout: float = 60.0) -> None:
    end = time.time() + timeout
    while desk.jobs() and time.time() < end:
        time.sleep(0.1)


__all__ = ["Desk", "DeskError", "wait_idle", "asdict"]
