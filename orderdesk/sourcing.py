"""The desk's side of recorded sounds: candidates, the source audition, and trial bundles.

The app shortlists; the ear chooses. Nothing reaches a bundle that a person did not tick, and
nothing reaches the factory unless the producer runs the bundle's command himself.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import conform as cf
from . import sources as src
from .db import now

SOURCES_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    set_name TEXT NOT NULL,
    origin TEXT NOT NULL,               -- freesound, library or file
    url TEXT NOT NULL DEFAULT '',
    freesound_id INTEGER,
    title TEXT NOT NULL DEFAULT '',
    creator TEXT NOT NULL DEFAULT '',
    licence TEXT NOT NULL,
    terms_quote TEXT NOT NULL DEFAULT '',
    licence_path TEXT,                  -- the saved licence page, relative to the data folder
    licence_sha256 TEXT,
    path TEXT NOT NULL,                 -- the file, unchanged bytes, relative to the data folder
    original_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    readings_json TEXT NOT NULL,
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    status TEXT NOT NULL,               -- shortlisted, ticked, rejected, bundled
    reason TEXT NOT NULL DEFAULT '',
    decided_by TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS bundles (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    set_name TEXT NOT NULL,
    folder TEXT NOT NULL,
    script_sha256 TEXT NOT NULL,
    files INTEGER NOT NULL,
    made_by TEXT NOT NULL,
    made_at TEXT NOT NULL
);
"""


def readings(path: Path) -> dict:
    x, sr = cf.load(path)
    info = cf.sf.info(str(path))
    head = x[: int(min(len(x), 60 * sr))]
    try:
        loud = round(cf.lufs(head, sr), 1)
    except Exception:  # noqa: BLE001  a very short file
        loud = None
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    return {"seconds": round(len(x) / sr, 2), "sample_rate": sr, "channels": x.shape[1],
            "format": f"{info.format} {info.subtype}", "lufs": loud,
            "peak_dbfs": round(cf.db(peak), 1)}


def to_wsl(path: Path) -> str:
    """D:\\x\\y -> /mnt/d/x/y, for the command the producer pastes into WSL."""
    p = Path(path).resolve()
    drive = p.drive.rstrip(":").lower()
    rest = "/".join(p.parts[1:])
    return f"/mnt/{drive}/{rest}" if drive else p.as_posix()


class Sourcing:
    def __init__(self, desk):
        self.desk = desk
        self.db = desk.db
        with self.db.conn() as c:
            c.executescript(SOURCES_SCHEMA)

    # ----- candidates -----

    def add(self, person, oid: int, s: src.SourceIn, *, data: bytes | None = None,
            original_name: str = "", library_file: Path | None = None,
            licence_page: tuple[str, bytes] | None = None) -> int:
        self.desk.order(oid)
        errs = src.check_licence(s, licence_page is not None)
        if errs:
            raise src.SourceError(" ".join(errs))
        if library_file is not None:
            data = Path(library_file).read_bytes()
            original_name = original_name or Path(library_file).name
        if not data:
            raise src.SourceError("Give the sound file: the one you downloaded, or one from a "
                                  "library.")
        name = src.safe_name(original_name)
        if Path(name).suffix.lower() not in src.AUDIO_EXT:
            raise src.SourceError(f"{original_name}: a sound file is WAV, FLAC or AIFF.")
        import hashlib
        sha = hashlib.sha256(data).hexdigest()
        earlier = self.db.one("SELECT * FROM sources WHERE order_id=? AND sha256=?", oid, sha)
        if earlier is not None:
            if earlier["status"] == "rejected":
                raise src.SourceError(
                    f"This sound was turned down for this order earlier"
                    f"{': ' + earlier['reason'] if earlier['reason'] else ''}. It isn't shown "
                    "again.")
            raise src.SourceError("This sound is on the list already.")
        folder = self.desk.s.data_dir / "sources" / f"order-{oid:04d}" / s.set_name
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        if path.exists():
            raise src.SourceError(f"The set {s.set_name} has a file named {name} already.")
        path.write_bytes(data)
        try:
            r = readings(path)
        except Exception as e:  # noqa: BLE001
            # Keep what was given, but out of the set: the app never deletes.
            from . import files
            files.set_aside(path, self.desk.s.data_dir, self.desk.s.set_aside_dir)
            raise src.SourceError(f"{original_name} can't be read as audio ({e}).") from None
        lic_path = lic_sha = None
        if licence_page is not None:
            lic_name = f"{s.set_name}-{src.safe_name(licence_page[0])}"
            lic_file = self.desk.s.data_dir / "sources" / f"order-{oid:04d}" / "licences" / lic_name
            lic_file.parent.mkdir(parents=True, exist_ok=True)
            lic_file.write_bytes(licence_page[1])
            lic_path, lic_sha = self.desk.rel(lic_file), src.sha256_file(lic_file)
        fs_id = src.parse_freesound(s.url)["freesound_id"] if s.origin == "freesound" else None
        sid = self.db.run(
            "INSERT INTO sources(order_id, set_name, origin, url, freesound_id, title, creator,"
            " licence, terms_quote, licence_path, licence_sha256, path, original_name, sha256,"
            " size, readings_json, added_by, added_at, status)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'shortlisted')",
            oid, s.set_name, s.origin, s.url.strip(), fs_id, s.title.strip(), s.creator.strip(),
            s.licence, s.terms_quote.strip(), lic_path, lic_sha, self.desk.rel(path),
            original_name, sha, len(data), json.dumps(r), person.name, now())
        self.db.event(person.name, "sound added", oid, source=sid, set=s.set_name,
                      licence=s.licence, sha256=sha)
        return sid

    def for_order(self, oid: int) -> list[dict]:
        rows = [dict(r) for r in self.db.all(
            "SELECT * FROM sources WHERE order_id=? ORDER BY set_name, id", oid)]
        for r in rows:
            r["readings"] = json.loads(r["readings_json"])
        return rows

    # ----- the source audition -----

    def ask_listen(self, person, oid: int) -> int:
        if not self.db.one("SELECT id FROM sources WHERE order_id=? AND status='shortlisted'",
                           oid):
            raise src.SourceError("There are no sounds waiting to be heard.")
        open_t = self.db.one("SELECT id FROM tickets WHERE kind='source_audition' AND"
                             " order_id=? AND status='open'", oid)
        if open_t:
            return open_t["id"]
        return self.desk.open_ticket(oid, "source_audition", oid)

    def decide(self, person, ticket_id: int, decisions: dict[int, tuple[str, str]],
               none_reason: str = "") -> None:
        """decisions: source id -> ("keep", "") or ("toss", reason). With none_reason, every
        sound on the ticket is turned down with that reason ("None of these, find more")."""
        t = self.desk.ticket(ticket_id, "source_audition")
        waiting = self.db.all("SELECT * FROM sources WHERE order_id=? AND status='shortlisted'",
                              t["order_id"])
        if none_reason.strip():
            decisions = {r["id"]: ("toss", none_reason.strip()) for r in waiting}
        if any(r["id"] not in decisions for r in waiting):
            raise src.SourceError("Keep or toss every sound, or choose \"None of these\".")
        for sid, (k, reason) in decisions.items():
            if k not in ("keep", "toss"):
                raise src.SourceError("Each sound is kept or tossed.")
            if k == "toss" and not reason.strip():
                raise src.SourceError("Say why a sound is tossed (too bright, noisy, sounds "
                                      "processed...): the next search starts from it.")
        at = now()
        with self.db.conn() as c:
            self.desk._close(c, person, ticket_id)
            for r in waiting:
                k, reason = decisions[r["id"]]
                c.execute("UPDATE sources SET status=?, reason=?, decided_by=?, decided_at=?"
                          " WHERE id=?", ("ticked" if k == "keep" else "rejected",
                                          reason.strip(), person.name, at, r["id"]))
            self.desk._event(c, person, "sounds heard", t["order_id"],
                             kept=[i for i, (k, _) in decisions.items() if k == "keep"],
                             tossed={str(i): r for i, (k, r) in decisions.items()
                                     if k == "toss"},
                             none_of_these=none_reason.strip())

    def rejected_reasons(self, oid: int) -> list[str]:
        return [r["reason"] for r in self.db.all(
            "SELECT DISTINCT reason FROM sources WHERE order_id=? AND status='rejected' AND"
            " reason!=''", oid)]

    # ----- the trial bundle -----

    def bundle(self, person, oid: int, set_name: str) -> dict:
        rows = [dict(r) for r in self.db.all(
            "SELECT * FROM sources WHERE order_id=? AND set_name=? AND status='ticked'"
            " ORDER BY id", oid, set_name)]
        if not rows:
            raise src.SourceError(f"No ticked sounds in the set {set_name}.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        folder = self.desk.s.data_dir / "sources" / "bundles" / f"order-{oid:04d}-{set_name}-{stamp}"
        files_dir = folder / "files" / set_name
        lic_dir = folder / "licences"
        files_dir.mkdir(parents=True)
        lic_dir.mkdir()
        manifest, pinned, lic_pinned, ledger_in = [], [], [], []
        for r in rows:
            srcf = self.desk.abs(r["path"])
            if src.sha256_file(srcf) != r["sha256"]:
                raise src.SourceError(f"{r['original_name']} changed since it was added; not "
                                      "bundled.")
            name = Path(r["path"]).name
            shutil.copyfile(srcf, files_dir / name)
            manifest.append(f"{r['sha256']}  assets/trial/{set_name}/{name}")
            pinned.append((name, r["sha256"]))
            lic_name = ""
            if r["licence_path"]:
                lic_name = Path(r["licence_path"]).name
                shutil.copyfile(self.desk.abs(r["licence_path"]), lic_dir / lic_name)
                if (lic_name, r["licence_sha256"]) not in lic_pinned:
                    lic_pinned.append((lic_name, r["licence_sha256"]))
                    manifest.append(f"{r['licence_sha256']}  assets/trial/licences/{lic_name}")
            ledger_in.append({**r, "file_name": name, "licence_name": lic_name})
        day = datetime.now(timezone.utc).date().isoformat()
        (folder / "MANIFEST.sha256").write_text("\n".join(manifest) + "\n", encoding="utf-8",
                                                newline="\n")
        (folder / "ledger-rows.csv").write_text(
            src.ledger_rows(ledger_in, person.name, day, f"Order Desk order {oid}"),
            encoding="utf-8", newline="\n")
        script = src.copy_script(set_name, pinned, lic_pinned, len(rows), now())
        (folder / "copy-into-trial.sh").write_text(script, encoding="utf-8", newline="\n")
        (folder / "README.txt").write_text(
            f"Trial set {set_name} for Order Desk order {oid}, made {now()} by {person.name}.\n"
            f"{len(rows)} sound(s), each ticked by ear. Review copy-into-trial.sh, then run it in "
            "the workshop:\n  bash " + to_wsl(folder / "copy-into-trial.sh") + "\n",
            encoding="utf-8", newline="\n")
        with self.db.conn() as c:
            c.execute("INSERT INTO bundles(order_id, set_name, folder, script_sha256, files,"
                      " made_by, made_at) VALUES (?,?,?,?,?,?,?)",
                      (oid, set_name, self.desk.rel(folder),
                       src.sha256_file(folder / "copy-into-trial.sh"), len(rows), person.name,
                       now()))
            for r in rows:
                c.execute("UPDATE sources SET status='bundled' WHERE id=?", (r["id"],))
            self.desk._event(c, person, "trial bundle made", oid, set=set_name,
                             folder=self.desk.rel(folder), sounds=[r["id"] for r in rows])
        return {"folder": folder, "command": "bash " + to_wsl(folder / "copy-into-trial.sh")}

    def bundles(self, oid: int) -> list[dict]:
        out = []
        for r in self.db.all("SELECT * FROM bundles WHERE order_id=? ORDER BY id DESC", oid):
            d = dict(r)
            d["command"] = "bash " + to_wsl(self.desk.abs(r["folder"]) / "copy-into-trial.sh")
            out.append(d)
        return out


def library_index(libraries: list[dict], query: str = "", limit: int = 200) -> list[dict]:
    """Audio files in the local sample libraries named in the settings, matching a query."""
    q = query.lower().strip()
    out = []
    for lib in libraries:
        root = Path(lib["path"])
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            if p.suffix.lower() in src.AUDIO_EXT and (not q or q in p.name.lower()):
                out.append({"library": lib["name"], "path": str(p),
                            "rel": p.relative_to(root).as_posix(), "licence": lib["licence"]})
                if len(out) >= limit:
                    return out
    return out
