"""Recorded sounds, trial bundles and the catalogue (step 2, stop 3).

The bundle test runs the bundle's own copy command, under Git Bash, against a fake workshop
that holds the stem factory's real blocks/takes.py (from the code export), and checks that the
factory's own reader accepts every file.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from orderdesk import catalogue as cat
from orderdesk import sources as src
from orderdesk.desk import Desk
from orderdesk.main import create_app
from orderdesk.settings import from_dict

from .conftest import OPERATOR, PRODUCER, lobby_order

APP = Path(__file__).resolve().parent.parent
FACTORY = APP.parent / "R13_stem_factory_code_d146756_20261203" / "R13_stem_factory_code_d146756_20261203"
GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
IOWA_QUOTE = ("Since 1997, these recordings have been freely available on this website and may "
              "be downloaded and used for any projects, without restrictions.")


def sound_bytes(fmt: str, channels: int, seconds: float = 2.0, rate: int = 44100,
                freq: float = 261.6) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    x = (np.sin(2 * np.pi * freq * t) * np.exp(-t * 2) * 0.3)[:, None].repeat(channels, axis=1)
    buf = io.BytesIO()
    sf.write(buf, x, rate, format=fmt, subtype="PCM_16")
    return buf.getvalue()


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "iowa"
    lib.mkdir()
    (lib / "Piano.pp.C4.aiff").write_bytes(sound_bytes("AIFF", 1))
    (lib / "Piano.pp.D4.aiff").write_bytes(sound_bytes("AIFF", 1, freq=293.7))
    (tmp_path / "iowa-terms.html").write_text("<p>" + IOWA_QUOTE + "</p>", encoding="utf-8")
    return {"name": "Iowa MIS", "path": str(lib), "licence": "Iowa MIS terms",
            "title": "Piano, University of Iowa Musical Instrument Samples",
            "creator": "Lawrence Fritts", "url": "https://theremin.music.uiowa.edu/MISpiano.html",
            "terms_quote": IOWA_QUOTE, "terms_page": str(tmp_path / "iowa-terms.html")}


@pytest.fixture
def sdesk(tmp_path, library):
    s = from_dict({"generator": "fake", "splitter": "fake", "libraries": [library],
                   "factory_workshop_dir": str(FACTORY),
                   "people": [{"name": "Producer", "role": "producer"},
                              {"name": "Operator", "role": "operator"}]}, tmp_path / "data")
    d = Desk(s)
    oid, _ = d.create_order(PRODUCER, lobby_order())
    return d, oid


def freesound(**over):
    base = dict(set_name="freesound-rain", origin="freesound", licence="CC0",
                title="Soft rain on leaves", creator="someone",
                url="https://freesound.org/people/someone/sounds/824671/")
    base.update(over)
    return src.SourceIn(**base)


# ----- licences -----

@pytest.mark.parametrize("licence", src.ALLOWED_LICENCES[:4])
def test_the_factorys_licences_pass(licence):
    assert src.check_licence(freesound(licence=licence), False) == []


@pytest.mark.parametrize("licence,why", [("CC BY-NC 4.0", "non-commercial"),
                                         ("CC BY-SA", "share-alike is the producer's call"),
                                         ("Other", "not on the factory's list"),
                                         ("Attribution 4.0", "not on the factory's list")])
def test_other_licences_are_refused(licence, why):
    assert any(why in e for e in src.check_licence(freesound(licence=licence), False))


def test_cc_by_needs_creator_and_link_and_iowa_needs_its_terms():
    assert any("creator and its link" in e
               for e in src.check_licence(freesound(licence="CC BY 4.0", creator=""), False))
    iowa = src.SourceIn("iowa-piano", "library", "Iowa MIS terms")
    errs = src.check_licence(iowa, False)
    assert any("word for word" in e for e in errs) and any("terms page" in e for e in errs)
    iowa.terms_quote = IOWA_QUOTE
    assert src.check_licence(iowa, True) == []


def test_freesound_links_and_set_names():
    assert src.parse_freesound("https://freesound.org/people/ab_c/sounds/1534/") == {
        "freesound_id": 1534, "creator": "ab_c"}
    assert src.parse_freesound("https://freesound.org/s/757276/")["freesound_id"] == 757276
    assert any("Freesound sound link" in e
               for e in src.check_licence(freesound(url="https://example.com/x"), False))
    assert any("Name the set" in e for e in src.check_licence(freesound(set_name="my set!"), False))


# ----- adding, hearing, bundling -----

def test_a_sound_is_kept_byte_for_byte_and_pinned(sdesk):
    d, oid = sdesk
    data = sound_bytes("WAV", 2)
    sid = d.sourcing.add(PRODUCER, oid, freesound(), data=data, original_name="rain on leaves.wav")
    row = d.sourcing.for_order(oid)[0]
    assert row["id"] == sid and row["status"] == "shortlisted" and row["freesound_id"] == 824671
    assert d.abs(row["path"]).read_bytes() == data and row["original_name"] == "rain on leaves.wav"
    assert Path(row["path"]).name == "rain_on_leaves.wav"  # ASCII file names
    assert row["readings"]["channels"] == 2 and row["readings"]["sample_rate"] == 44100
    with pytest.raises(src.SourceError, match="on the list already"):
        d.sourcing.add(PRODUCER, oid, freesound(), data=data, original_name="again.wav")


def test_bad_files_are_refused_and_never_deleted(sdesk):
    d, oid = sdesk
    with pytest.raises(src.SourceError, match="WAV, FLAC or AIFF"):
        d.sourcing.add(PRODUCER, oid, freesound(), data=b"x", original_name="rain.mp3")
    with pytest.raises(src.SourceError, match="can't be read as audio"):
        d.sourcing.add(PRODUCER, oid, freesound(), data=b"not audio", original_name="rain.wav")
    assert list(d.s.set_aside_dir.rglob("rain.wav"))  # Moved aside, not deleted.
    with pytest.raises(src.SourceError, match="non-commercial"):
        d.sourcing.add(PRODUCER, oid, freesound(licence="CC BY-NC 4.0"),
                       data=sound_bytes("WAV", 2), original_name="r.wav")


def test_the_ear_keeps_or_tosses_and_a_tossed_sound_stays_out(sdesk):
    d, oid = sdesk
    a = d.sourcing.add(PRODUCER, oid, freesound(), data=sound_bytes("WAV", 2),
                       original_name="a.wav")
    b_data = sound_bytes("WAV", 2, freq=300)
    b = d.sourcing.add(PRODUCER, oid, freesound(), data=b_data, original_name="b.wav")
    tid = d.sourcing.ask_listen(OPERATOR, oid)
    assert d.sourcing.ask_listen(OPERATOR, oid) == tid  # One open audition per order.
    from orderdesk.sources import SourceError
    with pytest.raises(SourceError, match="Say why"):
        d.sourcing.decide(PRODUCER, tid, {a: ("keep", ""), b: ("toss", "")})
    d.sourcing.decide(PRODUCER, tid, {a: ("keep", ""), b: ("toss", "too bright")})
    st = {r["id"]: (r["status"], r["reason"]) for r in d.sourcing.for_order(oid)}
    assert st == {a: ("ticked", ""), b: ("rejected", "too bright")}
    with pytest.raises(SourceError, match="turned down for this order earlier: too bright"):
        d.sourcing.add(PRODUCER, oid, freesound(), data=b_data, original_name="b2.wav")
    assert d.sourcing.rejected_reasons(oid) == ["too bright"]


def test_none_of_these_turns_down_every_sound(sdesk):
    d, oid = sdesk
    ids = [d.sourcing.add(PRODUCER, oid, freesound(), data=sound_bytes("WAV", 2, freq=f),
                          original_name=f"{f}.wav") for f in (200, 220, 240)]
    tid = d.sourcing.ask_listen(OPERATOR, oid)
    d.sourcing.decide(PRODUCER, tid, {}, none_reason="all sound processed")
    assert {r["status"] for r in d.sourcing.for_order(oid)} == {"rejected"}
    assert len(ids) == 3


def make_bundle(d, oid, library):
    rain = sound_bytes("WAV", 2)
    a = d.sourcing.add(PRODUCER, oid, freesound(), data=rain, original_name="rain.wav")
    terms = Path(library["terms_page"])
    lib_files = sorted(Path(library["path"]).iterdir())
    b = d.sourcing.add(PRODUCER, oid, src.SourceIn(
        "iowa-piano", "library", "Iowa MIS terms", title="Piano C4, University of Iowa MIS",
        creator=library["creator"], url=library["url"], terms_quote=IOWA_QUOTE),
        library_file=lib_files[0], licence_page=(terms.name, terms.read_bytes()))
    tid = d.sourcing.ask_listen(OPERATOR, oid)
    d.sourcing.decide(PRODUCER, tid, {a: ("keep", ""), b: ("keep", "")})
    return d.sourcing.bundle(PRODUCER, oid, "freesound-rain"), d.sourcing.bundle(
        PRODUCER, oid, "iowa-piano"), rain, lib_files[0]


def test_a_bundle_is_in_the_factorys_exact_format(sdesk, library):
    d, oid = sdesk
    rain_b, iowa_b, rain, piano = make_bundle(d, oid, library)
    folder = rain_b["folder"]
    assert (folder / "files" / "freesound-rain" / "rain.wav").read_bytes() == rain
    manifest = (folder / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
    assert re.fullmatch(r"[0-9a-f]{64}  assets/trial/freesound-rain/rain\.wav", manifest[0])
    rows = list(csv.reader(io.StringIO((folder / "ledger-rows.csv").read_text(encoding="utf-8"))))
    assert len(rows) == 1 and len(rows[0]) == 7  # file, source, licence, commercial_ok, ...
    file, source, licence, ok, who, day, notes = rows[0]
    assert file == "assets/trial/freesound-rain/rain.wav" and licence == "CC0" and ok == "yes"
    assert "by someone, https://freesound.org/people/someone/sounds/824671/" in source
    assert who == "Producer" and re.search(r"File SHA-256 [0-9a-f]{64}\.$", notes)
    iowa_rows = list(csv.reader(io.StringIO(
        (iowa_b["folder"] / "ledger-rows.csv").read_text(encoding="utf-8"))))
    assert IOWA_QUOTE in iowa_rows[0][1] and "assets/trial/licences/iowa-piano-" in iowa_rows[0][1]
    assert (iowa_b["folder"] / "files" / "iowa-piano" / piano.name).read_bytes() == \
        piano.read_bytes()
    assert iowa_b["command"].startswith("bash /mnt/") and iowa_b["command"].endswith(
        "copy-into-trial.sh")
    assert {r["status"] for r in d.sourcing.for_order(oid)} == {"bundled"}


def fake_workshop(tmp_path) -> Path:
    w = tmp_path / "stem-factory-dev"
    (w / "blocks").mkdir(parents=True)
    shutil.copyfile(FACTORY / "blocks" / "takes.py", w / "blocks" / "takes.py")
    (w / "blocks" / "__init__.py").write_text("", encoding="utf-8")
    (w / "assets" / "trial").mkdir(parents=True)
    (w / "assets" / "trial" / "ledger-trial.csv").write_text(
        "file,source,licence,commercial_ok,added_by,date,notes\n", encoding="utf-8")
    (w / "assets" / "trial" / "MANIFEST.sha256").write_text("", encoding="utf-8")
    (w / ".factory-mode").write_text("make\n", encoding="utf-8")
    return w


def run_script(script: Path, workshop: Path):
    env = dict(os.environ, FACTORY_WORKSHOP=workshop.as_posix(),
               PY=(APP / ".venv" / "Scripts" / "python.exe").as_posix())
    return subprocess.run([str(GIT_BASH), script.as_posix()], capture_output=True, text=True,
                          env=env, timeout=300)


@pytest.mark.skipif(not GIT_BASH.exists() or not FACTORY.exists(),
                    reason="needs Git Bash and the factory code export")
def test_the_bundles_command_brings_it_in_and_the_factory_reads_it(sdesk, library, tmp_path):
    d, oid = sdesk
    rain_b, iowa_b, rain, piano = make_bundle(d, oid, library)
    w = fake_workshop(tmp_path)
    for b in (rain_b, iowa_b):
        r = run_script(b["folder"] / "copy-into-trial.sh", w)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "read back by blocks.takes" in r.stdout and "TRIAL: set" in r.stdout
    # The factory's own reader, on every file, from the workshop.
    import importlib.util
    spec = importlib.util.spec_from_file_location("factory_takes", w / "blocks" / "takes.py")
    takes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(takes)
    rows = takes.trial_ledger(w)
    assert set(rows) == {"assets/trial/freesound-rain/rain.wav",
                         f"assets/trial/iowa-piano/{piano.name}"}
    x, rec = takes.read_trial("assets/trial/freesound-rain/rain.wav",
                              rows["assets/trial/freesound-rain/rain.wav"]["file_sha256"],
                              "left", w)
    assert rec["licence"] == "CC0" and rec["rate"] == 44100
    x, rec = takes.read_trial(f"assets/trial/iowa-piano/{piano.name}",
                              rows[f"assets/trial/iowa-piano/{piano.name}"]["file_sha256"],
                              "mono", w)
    assert rec["licence"] == "Iowa MIS terms"
    # The manifest checks, and the licence page came too.
    assert (w / "assets" / "trial" / "licences").is_dir()
    # Run twice: refused, nothing changed.
    before = (w / "assets" / "trial" / "ledger-trial.csv").read_bytes()
    r = run_script(rain_b["folder"] / "copy-into-trial.sh", w)
    assert r.returncode != 0 and "exists already" in r.stdout
    assert (w / "assets" / "trial" / "ledger-trial.csv").read_bytes() == before


@pytest.mark.skipif(not GIT_BASH.exists(), reason="needs Git Bash")
def test_the_command_refuses_production_and_a_changed_file(sdesk, library, tmp_path):
    d, oid = sdesk
    rain_b, _, _, _ = make_bundle(d, oid, library)
    w = fake_workshop(tmp_path)
    (w / ".factory-mode").write_text("production\n", encoding="utf-8")
    r = run_script(rain_b["folder"] / "copy-into-trial.sh", w)
    assert r.returncode != 0 and "This is production" in r.stdout
    (w / ".factory-mode").write_text("make\n", encoding="utf-8")
    with open(rain_b["folder"] / "files" / "freesound-rain" / "rain.wav", "ab") as f:
        f.write(b"\0")
    r = run_script(rain_b["folder"] / "copy-into-trial.sh", w)
    assert r.returncode != 0 and "is not SHA-256" in r.stdout
    assert not (w / "assets" / "trial" / "freesound-rain").exists()


# ----- the catalogue -----

@pytest.mark.skipif(not FACTORY.exists(), reason="needs the factory code export")
def test_the_catalogue_reads_the_factorys_instruments():
    items = cat.read(FACTORY)
    by = {(i.status, i.where, i.name): i for i in items}
    grand = by[("approved", "hotel-lobby", "grand_sus_vl2_R")]
    assert grand.kind == "recorded" and grand.takes == 14
    assert ("draft", "hotel-lobby", "grand_sus_vl2_R") in by  # The draft spec's copy, apart.
    assert grand.notes[0] == "D3" and grand.notes[-1] == "E5"
    assert ("demo", "rec-piano-demo", "grand_sus_vl2_L") in by
    assert {i.status for i in items} == {"approved", "demo", "draft"}
    assert cat.unknown("grand_sus_vl2_R, theremin", items) == ["theremin"]


# ----- the screens -----

def test_the_screens(sdesk, library, tmp_path):
    d, oid = sdesk
    app = create_app(d.s, d, start_workers=False)
    with TestClient(app) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        page = c.get(f"/orders/{oid}/sources").text
        assert "Add a sound" in page and "CC BY-NC" in page and "(refused)" in page
        r = c.post(f"/orders/{oid}/sources/add",
                   data={"origin": "freesound", "set_name": "freesound-rain", "licence": "CC0",
                         "url": "https://freesound.org/people/someone/sounds/824671/",
                         "creator": "someone", "title": "Soft rain"},
                   files={"file": ("rain.wav", sound_bytes("WAV", 2), "audio/wav")},
                   follow_redirects=False)
        assert "error" not in r.headers["location"]
        found = c.get(f"/orders/{oid}/sources?q=C4").text
        assert "Piano.pp.C4.aiff" in found
        c.post(f"/orders/{oid}/sources/add", data={"origin": "library", "library": "Iowa MIS",
                                                  "rel": "Piano.pp.C4.aiff",
                                                  "set_name": "iowa-piano"})
        bad = c.post(f"/orders/{oid}/sources/add",
                     data={"origin": "library", "library": "Iowa MIS",
                           "rel": "../iowa-terms.html", "set_name": "x"}, follow_redirects=False)
        assert "error=" in bad.headers["location"]
        r = c.post(f"/orders/{oid}/sources/listen", follow_redirects=False)
        tid = int(r.headers["location"].rsplit("/", 1)[1])
        audition = c.get(f"/listen/{tid}").text
        sids = re.findall(r'name="sound_(\d+)" value="keep"', audition)
        assert len(sids) == 2 and "Source audition" in c.get("/listen").text
        for sid in sids:
            a = c.get(f"/audio/source/{sid}")
            assert a.status_code == 200 and a.content[:4] == b"RIFF"  # AIFF decoded for listening
        c.post(f"/listen/{tid}", data={f"sound_{sids[0]}": "keep", f"sound_{sids[1]}": "keep"})
        r = c.post(f"/orders/{oid}/sources/bundle", data={"set_name": "iowa-piano"},
                   follow_redirects=False)
        assert "made=" in r.headers["location"]
        page = c.get(r.headers["location"]).text
        assert "Trial bundle made" in page and "copy-into-trial.sh" in page
        catalogue = c.get("/catalogue?q=grand").text
        assert "grand_sus_vl2_R" in catalogue and "approved" in catalogue
        from orderdesk.intake import CardIn
        named, _ = d.create_order(PRODUCER, lobby_order(zone="Named", cards=[
            CardIn("bed", 13, 2, instruments="grand_sus_vl2_R, theremin"), CardIn("sub", 11, 2)]))
        order = c.get(f"/orders/{named}").text
        assert "Not in the catalogue: theremin" in order and "grand_sus_vl2_R," in order
