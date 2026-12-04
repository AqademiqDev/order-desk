"""The package (step 2, stop 5): a factory delivery plus the order's accepted Gemini loops,
one engine scene per zone, ready for the producer to send.

    <data>/packages/order-NNNN/<stamp>/
      factory/          the factory's delivery (its package/), byte for byte, with its own
                        SHA256SUMS.txt
      gemini/Zone N/    the Gemini loops of each scene, named by role, take and loop
      scenes.json       engine manifest 1.1: one scene a zone, "files" with origin per role
      README.txt        zones, roles, which stems are Gemini made, their models and prompt dates
      record/           each zone's engine check and the check mixes heard, with who passed
                        each; package.json with every pin and the engine loads
      SHA256SUMS.txt    every file above, for sha256sum -c

A zone goes in only through an engine check that passed and whose four check mixes a person
passed. The delivery is checked against its own SHA256SUMS.txt first; every checked stem must
still be the file that was checked. The package is built in <stamp>.part and renamed only
when every file has been read back against its checksum and every scene loaded in the
engine: whole or not at all, like the factory's own build. Order Desk never sends it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import engine as E
from .checks import MIXES
from .db import now
from .intake import ROLES
from .settings import REPO_ROOT

SUMS = "SHA256SUMS.txt"

PACKAGES_SCHEMA = """
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    delivery_dir TEXT NOT NULL,         -- the folder holding the factory's SHA256SUMS.txt
    zones_json TEXT NOT NULL,           -- zone folder name -> engine check id
    folder TEXT,                        -- relative to the data folder, once built
    status TEXT NOT NULL,               -- queued, done, refused, failed
    test INTEGER NOT NULL DEFAULT 0,    -- 1: holds stand-in audio, not Gemini
    result_json TEXT,
    error TEXT,
    made_by TEXT NOT NULL,
    made_at TEXT NOT NULL,
    finished_at TEXT
);
"""


class PackageError(Exception):
    """A refusal with a message for the person."""


# ----- checksums, the factory's way -----

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_sums(path: Path) -> dict[str, str]:
    listed = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, rel = line.split("  ", 1)
            listed[rel] = digest
    return listed


def check_sums(folder: Path, sums_name: str = SUMS) -> list[str]:
    """What is wrong with folder against its own sums file, in plain words: every file listed,
    nothing else, every checksum matching (the factory's core.pack.verify, step 2)."""
    sums = folder / sums_name
    if not sums.is_file():
        return [f"{sums_name} is missing"]
    listed = read_sums(sums)
    have = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
    have.discard(sums_name)
    out = [f"{rel} is not listed" for rel in sorted(have - set(listed))]
    out += [f"{rel} is listed and missing" for rel in sorted(set(listed) - have)]
    out += [f"{rel} does not match its checksum" for rel in sorted(set(listed) & have)
            if sha256(folder / rel) != listed[rel]]
    return out


def write_sums(folder: Path) -> int:
    rows = [f"{sha256(p)}  {p.relative_to(folder).as_posix()}"
            for p in sorted(q for q in folder.rglob("*") if q.is_file()) if p.name != SUMS
            or p.parent != folder]
    (folder / SUMS).write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")
    return len(rows)


# ----- deliveries -----

def delivery_root(folder: Path) -> Path:
    """The folder whose SHA256SUMS.txt covers the delivered files: a factory build folder's
    package/, or the package/ contents as sent."""
    if (folder / "package" / SUMS).is_file():
        return folder / "package"
    if (folder / SUMS).is_file():
        return folder
    raise PackageError(f"{folder} holds no {SUMS}: it is not a factory delivery.")


def deliveries(root: Path | None, depth: int = 3) -> list[Path]:
    if root is None or not root.is_dir():
        return []
    found: list[Path] = []

    def walk(p: Path, d: int) -> None:
        try:
            kids = sorted(k for k in p.iterdir() if k.is_dir())
        except OSError:
            return
        for k in kids:
            if k.name.endswith(".part"):
                continue
            if (k / SUMS).is_file() or (k / "package" / SUMS).is_file():
                found.append(k)
            elif d > 0:
                walk(k, d - 1)

    walk(root, depth)
    return found


def delivery_label(folder: Path, root: Path | None) -> str:
    """The delivery's path under the deliveries folder, so two copies of one delivery differ."""
    try:
        return " / ".join(Path(folder).relative_to(root).parts) if root else Path(folder).name
    except ValueError:
        return Path(folder).name


def delivery_stamp(folder: Path) -> str:
    for part in [folder.name] + [p.name for p in folder.parents]:
        m = re.search(r"\d{8}-\d{6}", part)
        if m:
            return m.group(0)
    return ""


def zone_folders(root: Path) -> list[str]:
    return sorted((p.name for p in root.iterdir() if p.is_dir() and p.name.lower()
                   .startswith("zone") and any(p.glob("*.wav"))),
                  key=lambda n: (len(n), n))


def scene_id(zone: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", zone.lower()) or "zone"


def order_desk_commit() -> str:
    try:
        head = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=20).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO_ROOT), "status", "--porcelain",
                                "--untracked-files=no"], capture_output=True, text=True,
                               timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return (head or "unknown") + (" (with uncommitted changes)" if dirty else "")


class Packager:
    def __init__(self, desk):
        self.desk = desk
        self.db = desk.db
        self.s = desk.s
        with self.db.conn() as c:
            c.executescript(PACKAGES_SCHEMA)

    # ----- what the page offers -----

    def deliveries(self) -> list[Path]:
        return deliveries(self.s.factory_deliveries_dir)

    def zones(self, oid: int, delivery: Path) -> list[dict]:
        """Each zone of the delivery with this order's checks of it: those that can go in,
        and why the others can't."""
        root = delivery_root(delivery)
        checks = self.desk.checks.for_order(oid)
        out = []
        for z in zone_folders(root):
            mine = [c for c in checks if _same(Path(c["zone_dir"]), root / z)]
            for c in mine:
                c["why_not"] = self.desk.checks.eligible(c)
            out.append({"zone": z, "checks": mine,
                        "ready": [c for c in mine if not c["why_not"]]})
        return out

    # ----- asking -----

    def ask(self, person, oid: int, delivery: Path, zone_checks: dict[str, int]) -> int:
        o = self.desk.order(oid)
        root = delivery_root(delivery)
        zone_checks = {z: cid for z, cid in zone_checks.items() if cid}
        if not zone_checks:
            raise PackageError("Choose an engine check for at least one zone.")
        missing = self.desk.checks.engine_missing()
        if missing:
            raise PackageError(f"{' and '.join(missing)} not found in {self.s.engine_dir}: the "
                               f"package is loaded in the engine before it is kept.")
        zones = zone_folders(root)
        for z, cid in zone_checks.items():
            if z not in zones:
                raise PackageError(f"{z} is not a zone of {delivery.name}.")
            c = self.desk.checks.get(cid)
            if c["order_id"] != oid or not _same(Path(c["zone_dir"]), root / z):
                raise PackageError(f"Engine check {cid} is not a check of {z} in this delivery "
                                   f"for this order.")
            why = self.desk.checks.eligible(c)
            if why:
                raise PackageError(f"{z}: engine check {cid} can't go into a package: {why}.")
            if not o["generative_on"] and any(m["origin"] == "gemini" for m in c["members"]):
                raise PackageError(f"{z}: this order has generative audio off, and engine check "
                                   f"{cid} holds Gemini loops.")
        with self.db.conn() as c:
            cur = c.execute("INSERT INTO packages(order_id, delivery_dir, zones_json, status,"
                            " made_by, made_at) VALUES (?,?,?, 'queued', ?, ?)",
                            (oid, str(delivery), json.dumps(zone_checks), person.name, now()))
            pid = cur.lastrowid
            self.desk._enqueue(c, "package", package_id=pid)
            self.desk._event(c, person, "package asked", oid, package=pid,
                             delivery=str(delivery), zones=zone_checks)
        return pid

    # ----- the heavy job -----

    def run(self, package_id: int) -> None:
        row = dict(self.db.one("SELECT * FROM packages WHERE id=?", package_id))
        try:
            result = self._build(row)
        except PackageError as e:
            self.db.run("UPDATE packages SET status='refused', error=?, finished_at=? WHERE id=?",
                        str(e), now(), package_id)
            return
        except Exception as e:
            self.db.run("UPDATE packages SET status='failed', error=?, finished_at=? WHERE id=?",
                        f"{type(e).__name__}: {e}", now(), package_id)
            raise
        self.db.run("UPDATE packages SET status='done', folder=?, test=?, result_json=?,"
                    " finished_at=? WHERE id=?", result["folder"], int(result["test"]),
                    json.dumps(result), now(), package_id)

    def _build(self, row: dict) -> dict:
        oid = row["order_id"]
        o = self.desk.order(oid)
        delivery = Path(row["delivery_dir"])
        root = delivery_root(delivery)
        zone_checks: dict[str, int] = json.loads(row["zones_json"])

        # 1. The delivery against its own checksums, before anything is copied.
        problems = check_sums(root)
        if problems:
            raise PackageError("The delivery does not match its own SHA256SUMS.txt: "
                               + "; ".join(problems[:8]) + ("..." if len(problems) > 8 else "")
                               + ". It is not used.")
        sums = read_sums(root / SUMS)

        # 2. Every checked stem is still the file that was checked.
        accepted = {lp["id"]: lp for lp in self.desk.accepted_loops(oid)}
        batches = {r["id"]: dict(r) for r in self.db.all(
            "SELECT id, created_at, model, simulated FROM batches WHERE order_id=?", oid)}
        take_batch = {r["id"]: r["batch_id"] for r in self.db.all(
            "SELECT id, batch_id FROM takes WHERE order_id=?", oid)}
        zones = []
        for z in sorted(zone_checks, key=lambda n: (len(n), n)):
            c = self.desk.checks.get(zone_checks[z])
            why = self.desk.checks.eligible(c)
            if why:
                raise PackageError(f"{z}: engine check {c['id']} can't go in: {why}.")
            members = []
            for m in c["members"]:
                m = dict(m)
                if m["origin"] == "factory":
                    rel = Path(m["path"]).resolve().relative_to(root.resolve()).as_posix()
                    if sums.get(rel) != m["sha256"]:
                        raise PackageError(f"{z}: {m['label']} is not the file engine check "
                                           f"{c['id']} heard (its checksum differs). Run the "
                                           f"check again.")
                    m["package_path"] = f"factory/{rel}"
                else:
                    lp = accepted.get(m["ref"])
                    if lp is None or lp["sha256"] != m["sha256"]:
                        raise PackageError(f"{z}: Gemini loop {m['ref']} is no longer accepted "
                                           f"as it was checked. Run the check again.")
                    src = self.desk.abs(lp["path"])
                    if sha256(src) != lp["sha256"]:
                        raise PackageError(f"{z}: Gemini loop {m['ref']}'s file changed since "
                                           f"it was accepted.")
                    b = batches[take_batch[lp["take_id"]]]
                    m.update(src=str(src), take=lp["take_id"], model=b["model"],
                             prompt_date=b["created_at"][:10], simulated=bool(b["simulated"]),
                             package_path=f"gemini/{z}/{m['role']}_take{lp['take_id']:03d}"
                                          f"_loop{lp['id']}.wav")
                members.append(m)
            zones.append({"zone": z, "scene": scene_id(z), "check": c, "members": members})
        test = any(m.get("simulated") for zz in zones for m in zz["members"])

        # 3. Build in <stamp>.part.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ("_TEST" if test else "")
        base = self.s.data_dir / "packages" / f"order-{oid:04d}"
        part = base / f"{stamp}.part"
        final = base / stamp
        if part.exists() or final.exists():
            raise PackageError("A package with this stamp exists already: try again in a second.")
        part.mkdir(parents=True)

        # factory/: every listed file and the sums file itself, byte for byte.
        for rel in sorted(sums) + [SUMS]:
            dest = part / "factory" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / rel, dest)
        problems = check_sums(part / "factory")
        if problems:
            raise RuntimeError("The copy of the delivery does not read back: "
                               + "; ".join(problems[:5]))
        # gemini/
        for zz in zones:
            for m in zz["members"]:
                if m["origin"] == "gemini":
                    dest = part / m["package_path"]
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(m["src"], dest)
                    if sha256(dest) != m["sha256"]:
                        raise RuntimeError(f"{m['package_path']} does not read back.")
        # scenes.json
        manifest = self.manifest(zones, o)
        (part / "scenes.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                          encoding="utf-8", newline="\n")

        # 4. Load every scene in the engine, and every scene with its Gemini files taken away.
        loads = self._load_all(part, base / "_verify" / stamp, manifest)

        # 5. record/
        rec = part / "record"
        for zz in zones:
            c = zz["check"]
            zdir = rec / zz["zone"]
            zdir.mkdir(parents=True, exist_ok=True)
            cfolder = self.desk.abs(c["folder"])
            if (cfolder / "stem-check" / "stem-check.md").is_file():
                shutil.copyfile(cfolder / "stem-check" / "stem-check.md", zdir / "stem-check.md")
            for n in MIXES:
                shutil.copyfile(self.desk.abs(c["result"]["engine"]["mixes"][n]["file"]),
                                zdir / f"check-{n}.wav")
            (zdir / "engine-check.json").write_text(json.dumps({
                "engine_check": c["id"], "asked_by": c["asked_by"], "asked_at": c["asked_at"],
                "stems": [{k: m[k] for k in ("role", "origin", "label", "samples", "sample_rate",
                                             "sha256", "package_path")} for m in zz["members"]],
                "stem_check": c["result"]["stem_check"],
                "calibration": c["result"]["engine"]["calibration"],
                "check_mixes": {n: {**{k: v for k, v in c["result"]["engine"]["mixes"][n].items()
                                       if k != "file"}, "file": f"check-{n}.wav",
                                    "heard": c["mixes"][n]} for n in MIXES},
                "prism_sweep_commit": c["result"].get("sweep_commit", ""),
            }, indent=2) + "\n", encoding="utf-8", newline="\n")
        pins = {
            "order": oid, "zone": o["zone"], "made_by": row["made_by"], "made_at": now(),
            "stamp": stamp, "test": test,
            "factory_delivery": {"folder": str(delivery), "stamp": delivery_stamp(delivery),
                                 "sums_sha256": sha256(root / SUMS), "files": len(sums)},
            "order_desk_commit": order_desk_commit(),
            "prism_sweep_commits": sorted({zz["check"]["result"].get("sweep_commit", "")
                                           for zz in zones}),
            "engine_build": zones[0]["check"]["result"].get("engine_build", ""),
            "engine_version": next(iter(loads.values()))["engine_version"],
            "scenes": {zz["scene"]: {"zone": zz["zone"], "engine_check": zz["check"]["id"]}
                       for zz in zones},
            "engine_loads": loads,
        }
        (rec / "package.json").write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8",
                                          newline="\n")
        (part / "README.txt").write_text(self.readme(o, zones, pins, root), encoding="utf-8",
                                         newline="\n")

        # 6. The sums, read back; then the rename.
        n = write_sums(part)
        problems = check_sums(part)
        if problems:
            raise RuntimeError("The package does not read back against its own checksums: "
                               + "; ".join(problems[:5]))
        os.rename(part, final)
        return {"folder": self.desk.rel(final), "stamp": stamp, "test": test, "files": n,
                "scenes": pins["scenes"], "pins": {k: pins[k] for k in (
                    "factory_delivery", "order_desk_commit", "prism_sweep_commits",
                    "engine_build", "engine_version")}, "engine_loads": loads,
                "left_out": [z for z in zone_folders(root) if z not in zone_checks]}

    def manifest(self, zones: list[dict], o: dict) -> dict:
        scenes = []
        for zz in zones:
            stems = []
            for role in ROLES:
                ms = sorted((m for m in zz["members"] if m["role"] == role),
                            key=lambda m: m["origin"] != "factory")
                if ms:
                    stems.append({"role": role, "files": [
                        {"file": m["package_path"], "origin": m["origin"]} for m in ms]})
            scenes.append({"id": zz["scene"], "key": o["musical_key"] or "", "stems": stems})
        out: dict = {"schema_version": "1.1", "default_scene": scenes[0]["id"], "scenes": scenes}
        if not o["generative_on"]:
            out["exclude_origins"] = ["gemini"]
        return out

    def _load_all(self, part: Path, vdir: Path, manifest: dict) -> dict:
        """Each scene loaded as the default scene, and again with every Gemini file taken out
        of the manifest: dropping the generative stems must leave a complete scene. The trial
        manifests sit outside the package and point into it."""
        vdir.mkdir(parents=True, exist_ok=True)
        loads = {}
        for sc in manifest["scenes"]:
            for variant in ("as packaged", "factory only"):
                m = json.loads(json.dumps(manifest))
                m["default_scene"] = sc["id"]
                for s in m["scenes"]:
                    if variant == "factory only":
                        for st in s["stems"]:
                            st["files"] = [f for f in st["files"] if f["origin"] == "factory"]
                    for st in s["stems"]:
                        for f in st["files"]:
                            f["file"] = Path(os.path.relpath(part / f["file"], vdir)).as_posix()
                path = vdir / f"{sc['id']}-{variant.replace(' ', '-')}.json"
                path.write_text(json.dumps(m, indent=2), encoding="utf-8")
                try:
                    r = E.load_scene(self.s.engine_dir, path)
                except E.CheckRefused as e:
                    raise PackageError(f"Scene {sc['id']} ({variant}): {e}") from None
                if r["silent"]:
                    raise PackageError(f"Scene {sc['id']} ({variant}) is silent in the engine.")
                loads[f"{sc['id']} {variant}"] = r
        return loads

    def readme(self, o: dict, zones: list[dict], pins: dict, root: Path) -> str:
        fd = pins["factory_delivery"]
        notes = sorted(p.name for p in root.glob("*.txt") if p.name != SUMS)
        lines = []
        if pins["test"]:
            lines += ["TEST PACKAGE: some loops in gemini/ are stand-in audio from Order Desk's",
                      "test generator, not Gemini. Do not send it.", ""]
        lines += [f"Prism package: order {o['id']}, {o['zone']}",
                  f"Made {pins['made_at'][:16].replace('T', ' ')} UTC by {pins['made_by']} "
                  f"with Order Desk {pins['order_desk_commit']}.",
                  f"Factory delivery {fd['stamp'] or Path(fd['folder']).name} "
                  f"({fd['files']} files, its SHA256SUMS.txt {fd['sums_sha256'][:12]}).",
                  f"Engine {pins['engine_version']}; prism_sweep "
                  f"{', '.join(c for c in pins['prism_sweep_commits'] if c) or 'unknown'}.",
                  "",
                  "What is here",
                  "  factory/        the factory's delivery, byte for byte, with its own SHA256SUMS.txt",
                  "  gemini/         loops made with Gemini (Lyria) for this order, one folder per zone",
                  "  scenes.json     the Prism engine manifest (1.1): one scene per zone",
                  "  record/         each zone's engine check and its check mixes as heard, with who",
                  "                  passed each; package.json holds every pin and the engine loads",
                  "  SHA256SUMS.txt  every file above. Check it with: sha256sum -c SHA256SUMS.txt",
                  "", "Scenes"]
        for zz in zones:
            c = zz["check"]
            heard = sorted({m["by"] for m in c["mixes"].values()})
            lines.append(f"  {zz['zone']} (scene \"{zz['scene']}\"): engine check {c['id']}, "
                         f"readiness balance pass, every check mix passed by "
                         f"{' and '.join(heard)}")
            for role in ROLES:
                for m in sorted((m for m in zz["members"] if m["role"] == role),
                                key=lambda m: m["origin"] != "factory"):
                    what = ("factory" if m["origin"] == "factory" else
                            f"Gemini, {m['model']}, prompted {m['prompt_date']}"
                            + (" (STAND-IN AUDIO)" if m.get("simulated") else ""))
                    lines.append(f"    {role:<6} {m['package_path']}  ({what})")
        left = [z for z in zone_folders(root) if z not in {zz["zone"] for zz in zones}]
        if left:
            lines.append(f"  {', '.join(left)}: no scene in this package. Their stems are in "
                         f"factory/.")
        lines += ["",
                  "Gemini-made stems",
                  "  Every file in gemini/ is marked origin \"gemini\" in scenes.json. With "
                  "generative audio off,",
                  "  the engine leaves them out, and every role still has its factory stem.",
                  "",
                  "Credits",
                  "  Credits for recorded sounds under CC BY are in the factory's notes"
                  + (": " + ", ".join(f"factory/{n}" for n in notes) if notes else "") + ".",
                  "",
                  "Sending",
                  "  Order Desk does not send this folder. The producer sends it.", ""]
        if not o["generative_on"]:
            lines.insert(lines.index("Gemini-made stems") + 3,
                         "  This order has generative audio off: scenes.json excludes them.")
        return "\n".join(lines)

    # ----- reading -----

    def get(self, package_id: int) -> dict:
        row = self.db.one("SELECT * FROM packages WHERE id=?", package_id)
        if row is None:
            raise PackageError("No such package.")
        d = dict(row)
        d["zones"] = json.loads(d["zones_json"])
        d["result"] = json.loads(d["result_json"]) if d["result_json"] else None
        return d

    def for_order(self, oid: int) -> list[dict]:
        return [self.get(r["id"]) for r in self.db.all(
            "SELECT id FROM packages WHERE order_id=? ORDER BY id DESC", oid)]

    def verify(self, package_id: int) -> list[str]:
        """Read the package back now: its own checksums and the factory's. [] when whole."""
        p = self.get(package_id)
        if p["status"] != "done":
            raise PackageError("That package was not built.")
        folder = self.desk.abs(p["folder"])
        if not folder.is_dir():
            return [f"{folder} is not there any more"]
        return check_sums(folder) + [f"factory/{x}" for x in check_sums(folder / "factory")]


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


__all__ = ["Packager", "PackageError", "check_sums", "read_sums", "write_sums",
           "delivery_root", "deliveries", "delivery_stamp", "scene_id"]
