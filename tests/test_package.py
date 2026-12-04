"""The package (step 2, stop 5): built from a factory delivery and accepted loops, only through
passing, heard engine checks; the factory folder byte for byte; scenes.json loads in the
engine, also with every Gemini file taken away; the checksums verify.

Needs the release engine build in engine/ (skipped without it).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from orderdesk import checks as ck
from orderdesk import engine as E
from orderdesk import packaging as pk

from .conftest import OPERATOR, PRODUCER, lobby_order
from .test_engine import ENGINE_DIR, make_zone, needs_engine
from .test_lane import one_ticket, run_to_review

pytestmark = needs_engine


def make_delivery(root: Path) -> Path:
    """A factory delivery as sent: two zones, notes, and a SHA256SUMS.txt over the rest."""
    d = root / "TST_delivery_20261201-120000"
    make_zone(d / "Zone 1", 0.04)
    make_zone(d / "Zone 2", 0.03)
    (d / "TST_production_notes.txt").write_text("Credits: none under CC BY.\n", encoding="utf-8")
    pk.write_sums(d)
    assert pk.check_sums(d) == []
    return d


def all_pass(desk, person=OPERATOR):
    t = one_ticket(desk, "check_mix")
    desk.checks.decide(person, t["id"], {n: ("pass", "") for n in ck.MIXES})


def checked(desk, oid, zone: Path, gemini_roles=()) -> int:
    form = desk.checks.form(oid, zone)
    roles = {s["name"]: s["role"] for s in form["factory"]}
    loops = {lp["id"]: True for lp in form["loops"] if lp["role"] in gemini_roles}
    cid = desk.checks.ask(OPERATOR, oid, zone, roles, loops)
    desk.drain()
    assert desk.checks.get(cid)["status"] == "done"
    return cid


@pytest.fixture
def built(desk, order_id, settings, tmp_path):
    """Order with accepted bed, sub and air loops; Zone 1 checked with the Gemini bed and sub,
    Zone 2 checked with factory stems only; both heard; one package of both."""
    settings.engine_dir = ENGINE_DIR
    review, _ = run_to_review(desk, order_id)
    desk.review_loops(PRODUCER, review["id"],
                      {lp["id"]: True for lp in desk.loops_for_take(review["ref_id"])})
    desk.drain()
    delivery = make_delivery(tmp_path / "deliveries")
    c1 = checked(desk, order_id, delivery / "Zone 1", ("bed", "sub"))
    all_pass(desk)
    c2 = checked(desk, order_id, delivery / "Zone 2")
    all_pass(desk)
    zones = desk.packages.zones(order_id, delivery)
    assert [z["zone"] for z in zones] == ["Zone 1", "Zone 2"]
    assert [c["id"] for c in zones[0]["ready"]] == [c1]
    pid = desk.packages.ask(PRODUCER, order_id, delivery, {"Zone 1": c1, "Zone 2": c2})
    desk.drain()
    p = desk.packages.get(pid)
    assert p["status"] == "done", p["error"]
    return {"pid": pid, "p": p, "folder": desk.abs(p["folder"]), "delivery": delivery,
            "c1": c1, "c2": c2}


def test_the_package_is_whole_and_loads(desk, order_id, built, tmp_path):
    folder, delivery = built["folder"], built["delivery"]
    # Stand-in audio from the fake generator: marked a test package, everywhere.
    assert folder.name.endswith("_TEST") and built["p"]["test"]
    readme = (folder / "README.txt").read_text(encoding="utf-8")
    assert readme.startswith("TEST PACKAGE")
    assert "Order Desk does not send this folder" in readme
    assert "factory/TST_production_notes.txt" in readme

    # factory/ is the delivery byte for byte, nothing more, nothing less.
    src = {p.relative_to(delivery).as_posix(): p.read_bytes() for p in delivery.rglob("*")
           if p.is_file()}
    got = {p.relative_to(folder / "factory").as_posix(): p.read_bytes()
           for p in (folder / "factory").rglob("*") if p.is_file()}
    assert got == src

    # The checksums verify, and a changed byte is caught.
    assert pk.check_sums(folder) == [] and desk.packages.verify(built["pid"]) == []
    lines = (folder / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert any(line.endswith("  factory/SHA256SUMS.txt") for line in lines)
    assert not any(line.endswith("  SHA256SUMS.txt") and "/" not in line.split("  ")[1]
                   for line in lines)
    copy = tmp_path / "copy"
    shutil.copytree(folder, copy)
    wav = next((copy / "gemini" / "Zone 1").glob("bed_*.wav"))
    b = bytearray(wav.read_bytes())
    b[-1] ^= 1
    wav.write_bytes(bytes(b))
    assert pk.check_sums(copy) == [f"gemini/Zone 1/{wav.name} does not match its checksum"]

    # scenes.json: one scene a zone, factory stem first in each role, origins marked.
    m = json.loads((folder / "scenes.json").read_text(encoding="utf-8"))
    assert m["schema_version"] == "1.1" and m["default_scene"] == "zone1"
    assert [s["id"] for s in m["scenes"]] == ["zone1", "zone2"]
    assert "exclude_origins" not in m
    z1 = {s["role"]: s["files"] for s in m["scenes"][0]["stems"]}
    assert [f["origin"] for f in z1["bed"]] == ["factory", "gemini"]
    assert [f["origin"] for f in z1["sub"]] == ["factory", "gemini"]
    assert [f["origin"] for f in z1["pulse"]] == ["factory"]
    assert "air" not in z1  # The Gemini air loop was not in the check.
    for s in m["scenes"]:
        for st in s["stems"]:
            for f in st["files"]:
                assert (folder / f["file"]).is_file()
    assert all(f["origin"] == "factory" for st in m["scenes"][1]["stems"] for f in st["files"])

    # It loads in the engine as it is.
    r = E.load_scene(ENGINE_DIR, folder / "scenes.json")
    assert r["sample_rate"] == 48000 and not r["silent"]
    assert set(built["p"]["result"]["engine_loads"]) == {
        "zone1 as packaged", "zone1 factory only", "zone2 as packaged", "zone2 factory only"}
    # Each load says what set its gain, so a Gemini stem that pulls the scene down shows.
    assert all({"peak_dbtp", "headroom_limited"} <= set(v)
               for v in built["p"]["result"]["engine_loads"].values())

    # Every Gemini file taken away: still a complete scene in every zone.
    os.rename(copy / "gemini", tmp_path / "gemini-gone")
    for s in m["scenes"]:
        for st in s["stems"]:
            st["files"] = [f for f in st["files"] if f["origin"] == "factory"]
    for sid in ("zone1", "zone2"):
        m["default_scene"] = sid
        (copy / "scenes.json").write_text(json.dumps(m), encoding="utf-8")
        assert not E.load_scene(ENGINE_DIR, copy / "scenes.json")["silent"]

    # The record: each zone's check, its mixes, and who passed each.
    rec = json.loads((folder / "record" / "Zone 1" / "engine-check.json").read_text("utf-8"))
    assert rec["engine_check"] == built["c1"] and rec["stem_check"]["passed"]
    assert {n: x["heard"]["verdict"] for n, x in rec["check_mixes"].items()} == {
        n: "pass" for n in ck.MIXES}
    assert all((folder / "record" / "Zone 1" / f"check-{n}.wav").is_file() for n in ck.MIXES)
    pins = json.loads((folder / "record" / "package.json").read_text("utf-8"))
    assert pins["factory_delivery"]["stamp"] == "20261201-120000"
    assert len(pins["order_desk_commit"]) >= 40 or pins["order_desk_commit"] == "unknown"
    assert pins["prism_sweep_commits"] and pins["prism_sweep_commits"][0]


def test_a_zone_goes_in_only_through_a_passed_heard_check(desk, order_id, settings, tmp_path):
    settings.engine_dir = ENGINE_DIR
    delivery = make_delivery(tmp_path / "d")
    cid = checked(desk, order_id, delivery / "Zone 1")
    with pytest.raises(pk.PackageError, match="have not been heard"):
        desk.packages.ask(PRODUCER, order_id, delivery, {"Zone 1": cid})
    t = one_ticket(desk, "check_mix")
    verdicts = {n: ("pass", "") for n in ck.MIXES}
    verdicts["arousal-1.0"] = ("fail", "the lead jumps out")
    desk.checks.decide(OPERATOR, t["id"], verdicts)
    with pytest.raises(pk.PackageError, match="a check mix failed by ear"):
        desk.packages.ask(PRODUCER, order_id, delivery, {"Zone 1": cid})
    with pytest.raises(pk.PackageError, match="at least one zone"):
        desk.packages.ask(PRODUCER, order_id, delivery, {"Zone 1": 0})
    with pytest.raises(pk.PackageError, match="not a factory delivery"):
        desk.packages.ask(PRODUCER, order_id, tmp_path, {"Zone 1": cid})
    assert not desk.jobs()


def test_a_changed_delivery_or_stem_is_refused(desk, settings, tmp_path):
    settings.engine_dir = ENGINE_DIR
    oid, _ = desk.create_order(PRODUCER, lobby_order(generative_on=False))
    delivery = make_delivery(tmp_path / "d")
    cid = checked(desk, oid, delivery / "Zone 1")
    all_pass(desk)

    # Generative audio off: the manifest leaves Gemini out by rule.
    pid = desk.packages.ask(PRODUCER, oid, delivery, {"Zone 1": cid})
    desk.drain()
    p = desk.packages.get(pid)
    assert p["status"] == "done" and not p["test"], p["error"]
    m = json.loads((desk.abs(p["folder"]) / "scenes.json").read_text("utf-8"))
    assert m["exclude_origins"] == ["gemini"]
    assert p["result"]["left_out"] == ["Zone 2"]

    # A byte changed in the delivery: it no longer matches its own SHA256SUMS.txt.
    pad = next((delivery / "Zone 1").glob("*_pad_*.wav"))
    b = bytearray(pad.read_bytes())
    b[-1] ^= 1
    pad.write_bytes(bytes(b))
    pid = desk.packages.ask(PRODUCER, oid, delivery, {"Zone 1": cid})
    desk.drain()
    p = desk.packages.get(pid)
    assert p["status"] == "refused"
    assert f"Zone 1/{pad.name} does not match its checksum" in p["error"]

    # A new delivery whose stem differs from the one the check heard.
    pk.write_sums(delivery)
    pid = desk.packages.ask(PRODUCER, oid, delivery, {"Zone 1": cid})
    desk.drain()
    p = desk.packages.get(pid)
    assert p["status"] == "refused" and "is not the file engine check" in p["error"]
    assert not list((settings.data_dir / "packages").glob("*/*.part"))


def test_two_copies_of_one_delivery_are_told_apart(tmp_path):
    a = tmp_path / "LNL_delivery_1" / "LNL_delivery_1"
    b = tmp_path / "client" / "lobby" / "LNL_delivery_1"
    assert pk.delivery_label(a, tmp_path) == "LNL_delivery_1 / LNL_delivery_1"
    assert pk.delivery_label(b, tmp_path) == "client / lobby / LNL_delivery_1"
    assert pk.delivery_label(b, None) == "LNL_delivery_1"
    assert pk.delivery_label(b, tmp_path / "elsewhere") == "LNL_delivery_1"
