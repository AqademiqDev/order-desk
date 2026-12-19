"""Engine checks (step 2, stop 4): the zone rules, the trial manifest, the stem check's verdict
in plain words, and the Check mix ticket.

Tests that run the engine need the release build in engine_dir (prism_sweep and the engine
library); they are skipped without it. The real-data test also needs the LNL delivery and
the stop 3 Lyria take on this machine, which stay local and are never committed.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from orderdesk import checks as ck
from orderdesk import conform as cf
from orderdesk import engine as E
from orderdesk.settings import REPO_ROOT

from .conftest import OPERATOR, PRODUCER
from .test_lane import one_ticket, run_to_review

ENGINE_DIR = REPO_ROOT.parent / "engine"
HAVE_ENGINE = (ENGINE_DIR / E.SWEEP_EXE).is_file() and (ENGINE_DIR / E.CORE_LIB).is_file()
needs_engine = pytest.mark.skipif(not HAVE_ENGINE, reason="no release engine build in engine/")

LNL_ZONE1 = Path(r"D:\prism_venues\LNL_delivery_20261019-205547\LNL_delivery_20261019-205547"
                 r"\Zone 1")
LYRIA_TAKE = REPO_ROOT.parent / "data" / "orders" / "order-0003" / "splits" / "take-001" / "piano.wav"
RATE = 48_000


# ----- synthetic zones -----

def tone(seconds: float, freqs, amp: float, seed: int = 1) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    rng = np.random.default_rng(seed)
    x = sum(np.sin(2 * np.pi * f * t + rng.uniform(0, 6)) for f in freqs) / len(freqs)
    # A slow swell, so the stem is not a static tone; ends where it starts, so it loops.
    swell = 0.75 + 0.25 * np.sin(2 * np.pi * t / seconds)
    return (amp * x * swell).astype(np.float32)


def clicks(seconds: float, amp: float, per_s: float = 2.0) -> np.ndarray:
    n = int(seconds * RATE)
    x = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(7)
    hit = (rng.standard_normal(int(0.08 * RATE)) * np.exp(-np.linspace(0, 8, int(0.08 * RATE))))
    for start in range(0, n - len(hit), int(RATE / per_s)):
        x[start:start + len(hit)] += amp * hit.astype(np.float32)
    return x


def make_zone(folder: Path, sub_amp: float, bed_s=13, sub_s=11, pulse_s=7) -> Path:
    """A factory-style zone folder: bed, sub and pulse, named the factory's way."""
    folder.mkdir(parents=True, exist_ok=True)
    sf.write(str(folder / f"T_Z1_R1_pad_{bed_s}s.wav"),
             tone(bed_s, [220.0, 277.2, 329.6, 440.0], 0.30), RATE, subtype="PCM_24")
    sf.write(str(folder / f"T_Z1_R6_foundation_{sub_s}s.wav"),
             tone(sub_s, [55.0, 110.0], sub_amp, seed=2), RATE, subtype="PCM_24")
    sf.write(str(folder / f"T_Z1_R4_pulse_{pulse_s}s.wav"), clicks(pulse_s, 0.25), RATE,
             subtype="PCM_24")
    return folder


def zone_members(folder: Path) -> list[E.Member]:
    return [E.Member(s["role"], s["file"], "factory", s["name"], s["samples"], s["sample_rate"],
                     s["channels"]) for s in E.read_zone(folder) if s["role"]]


def M(role, origin="factory", samples=RATE * 10, rate=RATE, label=None):
    return E.Member(role, f"/x/{role}-{origin}.wav", origin, label or f"{role} {origin}",
                    samples, rate, 1)


# ----- the rules, no engine needed -----

def test_factory_names_give_default_roles():
    assert E.default_role("LNL_Z1_R1_pad_97s.wav") == "bed"
    assert E.default_role("LNL_Z1_R6_foundation_89s.wav") == "sub"
    assert E.default_role("LNL_Z1_R3_texture_151s.wav") == "air"
    assert E.default_role("LNL_Z1_R4_pulse_29s.wav") == "pulse"
    assert E.default_role("LNL_Z1_R2_movement_113s.wav") == "lead"
    # Accents have no default: the lead holds the movement, and a role plays one length.
    assert E.default_role("LNL_Z1_R5a_accent_131s.wav") is None
    assert E.default_role("LNL_Z2_R5_accent_107s.wav") is None
    assert E.default_role("notes.wav") is None
    # Other words: the role number decides (R2 pedal, R3 canopy, R6 rootdrone in LNL).
    assert E.default_role("LNL_Z2_R2_pedal_139s.wav") == "lead"
    assert E.default_role("LNL_Z3_R3_canopy_179s.wav") == "air"
    assert E.default_role("LNL_Z3_R6_rootdrone_71s.wav") == "sub"


def test_a_gemini_only_role_is_refused_in_plain_words():
    with pytest.raises(E.CheckRefused, match="The air has only Gemini loops"):
        E.check_rules([M("bed"), M("sub"), M("air", "gemini")])


def test_pool_size_length_and_rate_rules():
    with pytest.raises(E.CheckRefused, match="takes 4 a role at most"):
        E.check_rules([M("bed")] * 3 + [M("bed", "gemini")] * 2 + [M("sub")])
    with pytest.raises(E.CheckRefused, match="different lengths"):
        E.check_rules([M("bed"), M("bed", "gemini", samples=RATE * 29), M("sub")])
    with pytest.raises(E.CheckRefused, match="sample rate"):
        E.check_rules([M("bed"), M("sub", rate=44_100)])
    with pytest.raises(E.CheckRefused, match="no sub"):
        E.check_rules([M("bed")])
    E.check_rules([M("bed"), M("bed", "gemini"), M("sub")])  # A pool that obeys every rule.


def test_the_trial_manifest(tmp_path):
    zone = make_zone(tmp_path / "Zone 1", 0.05)
    gem = tmp_path / "gemini-bed.wav"
    sf.write(str(gem), tone(13, [261.6], 0.2), RATE, subtype="PCM_24")
    ms = zone_members(zone) + [E.Member("bed", str(gem), "gemini", "g", 13 * RATE, RATE, 1)]
    # Gemini listed first on purpose: the factory stem still leads its role.
    ms.insert(0, ms.pop())
    path = E.write_scene(tmp_path / "check", ms, "z1", "D major", generative_on=False)
    m = json.loads(path.read_text(encoding="utf-8"))
    assert m["schema_version"] == "1.1" and m["default_scene"] == "z1"
    assert m["exclude_origins"] == ["gemini"]
    bed = next(s for s in m["scenes"][0]["stems"] if s["role"] == "bed")
    assert [f["origin"] for f in bed["files"]] == ["factory", "gemini"]
    for s in m["scenes"][0]["stems"]:
        for f in s["files"]:
            assert not Path(f["file"]).is_absolute()
            assert (path.parent / f["file"]).resolve().is_file()


PASS_TEXT = """# Stem check: x
| slice | neutral (LUFS) | readiness 0 (LUFS) | change (LU) | readiness 1 (LUFS) | change (LU) | |
|---|---|---|---|---|---|---|
| 0 | -30.44 | -36.74 | -6.30 | -25.18 | +5.26 | pass |
| 1 | -26.46 | -34.35 | -7.89 | -21.15 | +5.31 | pass |

**PASS**.

| layer | open at neutral | under the mix (LU) |
|---|---|---|
| bed | yes | -3.6 |
| lead | no | - |
"""


def test_the_stem_check_is_read_into_plain_sentences():
    ok = E.parse_stem_check(PASS_TEXT)
    assert ok.passed and len(ok.slices) == 2 and not ok.sentences
    assert ok.shares == [{"role": "bed", "open": "yes", "under_lu": -3.6},
                         {"role": "lead", "open": "no", "under_lu": None}]
    bad = (PASS_TEXT.replace("| 1 | -26.46 | -34.35 | -7.89 |", "| worst | -26.46 | -24.66 | +1.80 |")
           .replace("+5.31 | pass", "+5.31 | FAIL").replace("**PASS**.", "**FAIL**: the sub ...")
           .replace("| bed | yes | -3.6 |", "| sub | yes | -2.1 |"))
    r = E.parse_stem_check(bad)
    assert not r.passed
    assert r.sentences[0] == ("The worst pool combination: readiness 0 is 1.80 LU louder than "
                              "neutral (-24.66 against -26.46 LUFS). It must be no louder.")
    assert r.sentences[1].startswith("The sub is the loudest layer at neutral (-2.1 LU")
    with pytest.raises(RuntimeError, match="no verdict"):
        E.parse_stem_check("nothing here")


# ----- the engine itself -----

@needs_engine
def test_a_balanced_zone_passes_and_a_sub_heavy_zone_fails(tmp_path):
    good = make_zone(tmp_path / "good" / "Zone 1", sub_amp=0.04)
    r = E.run_stem_check(ENGINE_DIR, E.write_scene(tmp_path / "c1", zone_members(good), "z"),
                         tmp_path / "c1" / "out")
    assert r.passed, r.report
    heavy = make_zone(tmp_path / "heavy" / "Zone 1", sub_amp=0.95)
    r = E.run_stem_check(ENGINE_DIR, E.write_scene(tmp_path / "c2", zone_members(heavy), "z"),
                         tmp_path / "c2" / "out")
    assert not r.passed
    assert "readiness 0 is" in r.sentences[0] and "LU louder than neutral" in r.sentences[0]
    assert any("Lower the sub stem" in s for s in r.sentences)


@needs_engine
def test_the_desk_runs_a_check_and_the_ear_passes_each_mix(desk, order_id, settings, tmp_path):
    settings.engine_dir = ENGINE_DIR
    review, _ = run_to_review(desk, order_id)
    desk.review_loops(PRODUCER, review["id"],
                      {lp["id"]: True for lp in desk.loops_for_take(review["ref_id"])})
    desk.drain()
    zone = make_zone(tmp_path / "delivery" / "Zone 1", sub_amp=0.04)
    form = desk.checks.form(order_id, zone)
    roles = {s["name"]: s["role"] for s in form["factory"]}
    loops = {lp["role"]: lp for lp in form["loops"]}
    assert loops["bed"]["matches"] and loops["sub"]["matches"]
    assert not loops["air"]["matches"] and loops["air"]["factory_seconds"] is None

    # The zone has no factory air: a Gemini air loop is refused before anything renders.
    with pytest.raises(ck.CheckError, match="The air has only Gemini loops"):
        desk.checks.ask(OPERATOR, order_id, zone, roles, {lp["id"]: True for lp in form["loops"]})
    assert not desk.jobs() and not desk.checks.for_order(order_id)

    cid = desk.checks.ask(OPERATOR, order_id, zone, roles,
                          {loops["bed"]["id"]: True, loops["sub"]["id"]: True})
    assert [j["kind"] for j in desk.jobs()] == ["engine_check"]
    desk.drain()
    c = desk.checks.get(cid)
    assert c["status"] == "done", c["error"]
    assert {m["origin"] for m in c["members"]} == {"factory", "gemini"}
    scene = json.loads((desk.abs(c["folder"]) / "scenes.json").read_text(encoding="utf-8"))
    assert "exclude_origins" not in scene
    assert set(c["result"]["engine"]["mixes"]) == set(ck.MIXES)
    for m in c["result"]["engine"]["mixes"].values():
        info = sf.info(str(desk.abs(m["file"])))
        assert info.channels == 1 and info.samplerate == RATE and info.subtype == "PCM_24"
        assert abs(info.frames / RATE - 30.0) < 0.01
    assert c["result"]["engine"]["profile"]["playback"] == 1  # Venues: mono, as heard.

    t = one_ticket(desk, "check_mix")
    assert t["ref_id"] == cid
    with pytest.raises(ck.CheckError, match="Pass or fail every mix"):
        desk.checks.decide(OPERATOR, t["id"], {"neutral": ("pass", "")})
    verdicts = {n: ("pass", "") for n in ck.MIXES}
    verdicts["readiness-0.0"] = ("fail", "")
    with pytest.raises(ck.CheckError, match="Say what is wrong"):
        desk.checks.decide(OPERATOR, t["id"], verdicts)
    verdicts["readiness-0.0"] = ("fail", "the pulse is still busy")
    desk.checks.decide(OPERATOR, t["id"], verdicts)
    c = desk.checks.get(cid)
    assert c["mixes"]["readiness-0.0"] == {"verdict": "fail", "note": "the pulse is still busy",
                                           "by": "Operator", "at": c["mixes"]["neutral"]["at"]}
    assert c["ear"] == "1 mix failed"
    assert not [x for x in desk.open_tickets() if x["kind"] == "check_mix"]
    # The check page says what to do next, pointing at the layers that mix brings up.
    from fastapi.testclient import TestClient
    from orderdesk.main import create_app
    with TestClient(create_app(settings, desk, start_workers=False)) as cl:
        cl.post("/person", data={"name": "Producer", "next": "/orders"})
        page = cl.get(f"/checks/{cid}").text
    assert "A mix failed by ear: what to do next." in page
    assert "the sub comes up" in page and "the pulse is still busy" in page


def test_what_to_do_when_a_mix_fails():
    members = [{"role": r, "label": f"LNL_Z1_{r}.wav", "origin": "factory"}
               for r in ("bed", "sub", "pulse", "lead", "air")]
    c = {"members": members, "mixes": {
        "neutral": {"verdict": "pass", "note": ""},
        "arousal-1.0": {"verdict": "fail", "note": "the wind noise is too loud"}}}
    [h] = ck.fail_help(c)
    assert h["mix"] == "Arousal 1.0, the rest neutral" and h["note"] == "the wind noise is too loud"
    assert [s["role"] for s in h["stems"]] == ["pulse", "lead", "air"]
    assert "pulse, lead and air come up" in h["moves"]
    assert ck.fail_help({"members": members, "mixes": {}}) == []
    assert set(ck.MIX_MOVES) == set(ck.MIXES)


def test_a_check_needs_the_engine_build(desk, order_id, settings, tmp_path):
    settings.engine_dir = tmp_path / "nothing"
    zone = make_zone(tmp_path / "Zone 1", 0.04)
    roles = {s["name"]: s["role"] for s in E.read_zone(zone)}
    with pytest.raises(ck.CheckError, match="not found in"):
        desk.checks.ask(OPERATOR, order_id, zone, roles, {})
    assert not desk.jobs()


@needs_engine
@pytest.mark.skipif(not (LNL_ZONE1.is_dir() and LYRIA_TAKE.is_file()),
                    reason="the LNL delivery and the stop 3 Lyria take are local only")
def test_real_factory_zone_plus_a_lyria_loop(tmp_path):
    """The stop 4 done check: LNL zone 1 with a stop 3 Lyria piano conformed at the factory
    bed's length passes; the same zone with its sub 12 dB louder fails, in plain words."""
    factory = zone_members(LNL_ZONE1)
    bed = next(m for m in factory if m.role == "bed")
    x, sr = sf.read(str(LYRIA_TAKE), always_2d=True)
    loop = cf.conform(x, sr, role="bed", length_samples=bed.samples, target_lufs=-20.0)
    gem = tmp_path / "gemini-bed.wav"
    cf.write_wav(gem, loop.audio)
    lyria = E.Member("bed", str(gem), "gemini", "Lyria piano", bed.samples, RATE, 1)

    r = E.run_stem_check(ENGINE_DIR, E.write_scene(tmp_path / "pass", factory + [lyria], "z1"),
                         tmp_path / "pass" / "out")
    assert r.passed and len(r.slices) == 2, r.report  # Two pool slices: factory bed, Lyria bed.

    loud = []
    for m in factory:
        if m.role == "sub":
            y, rate = sf.read(m.path, always_2d=True)
            p = tmp_path / "sub-plus12.wav"
            sf.write(str(p), y * 10 ** (12 / 20), rate, subtype="FLOAT")
            m = E.Member("sub", str(p), "factory", "sub +12 dB", m.samples, rate, 1)
        loud.append(m)
    r = E.run_stem_check(ENGINE_DIR, E.write_scene(tmp_path / "fail", loud + [lyria], "z1"),
                         tmp_path / "fail" / "out")
    assert not r.passed
    assert "LU louder than neutral" in r.sentences[0]
