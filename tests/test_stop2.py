"""Stop 2: the stand-in generator and the Demucs splitter.

The plumbing tests drive DemucsSplitter with a stand-in runner script, so they run anywhere.
The last test runs the real Demucs, and is skipped when its environment is not installed.
"""

from __future__ import annotations

import json
import os
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from orderdesk import conform as cf
from orderdesk import ledger
from orderdesk.desk import Desk
from orderdesk.lanes.base import SIX_STEMS
from orderdesk.lanes.demucs_splitter import DemucsSplitter, SplitError
from orderdesk.lanes.fake import FAKE_RATE, synth_parts
from orderdesk.lanes.local import LocalGenerator
from orderdesk.settings import from_dict

from .conftest import OPERATOR, PRODUCER, lobby_order

APP = Path(__file__).resolve().parent.parent
REAL_DEMUCS = Path(os.environ.get("ORDERDESK_DEMUCS_PYTHON",
                                  APP.parent / "demucs-env" / "Scripts" / "python.exe"))
MODELS = Path(os.environ.get("ORDERDESK_DEMUCS_MODELS", APP.parent / "models"))


@pytest.fixture
def stand_ins(tmp_path):
    folder = tmp_path / "stand-ins"
    folder.mkdir()
    for i, seed in enumerate((1, 2)):
        parts = synth_parts(seconds=40, key="A minor", tempo=72, seed=seed)
        sf.write(str(folder / f"mix-{i + 1}.wav"), sum(parts.values()), FAKE_RATE,
                 subtype="PCM_24")
    (folder / "notes.txt").write_text("not audio")
    return folder


def write_runner(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "runner.py"
    p.write_text(textwrap.dedent(body), encoding="utf-8")
    return p


GOOD_RUNNER = """
    import json, os, sys
    import numpy as np, soundfile as sf
    take, out = sys.argv[1], sys.argv[2]
    x, sr = sf.read(take, always_2d=True)
    os.makedirs(out, exist_ok=True)
    stems = {}
    names = ["drums", "bass", "other", "vocals", "guitar", "piano"]
    for i, n in enumerate(names):
        p = os.path.join(out, n + ".wav")
        sf.write(p, (x * (1.0 if n == "piano" else 0.0)).astype("float32"), sr, subtype="FLOAT")
        stems[n] = p
    print("loading...")
    print(json.dumps({"stems": stems, "model": sys.argv[sys.argv.index("--model") + 1],
                      "split_s": 1.5, "TORCH_HOME": os.environ.get("TORCH_HOME")}))
"""


def test_the_stand_in_generator_copies_files_in_turn(stand_ins, tmp_path):
    gen = LocalGenerator(stand_ins)
    before = {p.name: cf.sha256_file(p) for p in stand_ins.iterdir()}
    takes = gen.generate(prompt="x", model="lyria-3-pro-preview", n=3, out_dir=tmp_path / "takes",
                         first_index=1, order={"id": 1})
    assert [t.path.name for t in takes] == ["take-001.wav", "take-002.wav", "take-003.wav"]
    assert "stand-in: mix-1.wav" in takes[0].source_format
    assert "stand-in: mix-2.wav" in takes[1].source_format
    assert "stand-in: mix-1.wav" in takes[2].source_format  # Wraps round.
    assert cf.sha256_file(takes[0].path) == before["mix-1.wav"]
    # The source folder is only read.
    assert {p.name: cf.sha256_file(p) for p in stand_ins.iterdir()} == before


def test_settings_refuse_mismatched_lanes(tmp_path):
    with pytest.raises(SystemExit, match="stand_in_dir"):
        Desk(from_dict({"generator": "local", "splitter": "demucs",
                        "demucs_python": "x"}, tmp_path / "d1"))
    with pytest.raises(SystemExit, match="only splits fake takes"):
        Desk(from_dict({"generator": "local", "stand_in_dir": str(tmp_path),
                        "splitter": "fake"}, tmp_path / "d2"))
    with pytest.raises(SystemExit, match="demucs_python"):
        Desk(from_dict({"generator": "fake", "splitter": "demucs"}, tmp_path / "d3"))


def test_relative_paths_resolve_against_the_settings_folder(tmp_path):
    s = from_dict({"stand_in_dir": "audio", "demucs_python": "env/python.exe",
                   "demucs_models_dir": "models"}, tmp_path / "data", base=tmp_path)
    assert s.stand_in_dir == (tmp_path / "audio").resolve()
    assert s.demucs_python == (tmp_path / "env" / "python.exe").resolve()
    assert s.demucs_models_dir == (tmp_path / "models").resolve()


def test_the_splitter_runs_its_runner_in_another_process(tmp_path):
    runner = write_runner(tmp_path, GOOD_RUNNER)
    sp = DemucsSplitter(Path(sys.executable), tmp_path / "models", runner=runner)
    take = tmp_path / "take.wav"
    sf.write(str(take), np.zeros((4410, 2)), 44100)
    stems = sp.split(take, tmp_path / "out")
    assert set(stems) == set(SIX_STEMS)
    assert sp.last_info["model"] == "htdemucs_6s" and sp.last_info["split_s"] == 1.5
    assert sp.last_info["TORCH_HOME"] == str(tmp_path / "models")


def test_a_failing_split_reports_the_end_of_its_output(tmp_path):
    runner = write_runner(tmp_path, """
        import sys
        print("step one", file=sys.stderr)
        print("RuntimeError: out of memory", file=sys.stderr)
        sys.exit(3)
    """)
    sp = DemucsSplitter(Path(sys.executable), tmp_path, runner=runner)
    with pytest.raises(SplitError, match="exit 3(.|\\n)*out of memory"):
        sp.split(tmp_path / "take.wav", tmp_path / "out")


def test_a_split_missing_a_stem_is_refused(tmp_path):
    runner = write_runner(tmp_path, GOOD_RUNNER.replace('"guitar", ', ""))
    sp = DemucsSplitter(Path(sys.executable), tmp_path, runner=runner)
    take = tmp_path / "take.wav"
    sf.write(str(take), np.zeros((4410, 2)), 44100)
    with pytest.raises(SplitError, match="no guitar stem"):
        sp.split(take, tmp_path / "out")


def test_a_split_that_hangs_is_stopped(tmp_path):
    runner = write_runner(tmp_path, "import time\ntime.sleep(30)\n")
    sp = DemucsSplitter(Path(sys.executable), tmp_path, runner=runner, timeout_s=2)
    with pytest.raises(SplitError, match="longer than 2 s"):
        sp.split(tmp_path / "take.wav", tmp_path / "out")


def test_a_missing_environment_fails_the_job_with_a_clear_message(tmp_path, stand_ins):
    s = from_dict({"generator": "local", "stand_in_dir": str(stand_ins), "splitter": "demucs",
                   "demucs_python": str(tmp_path / "nowhere" / "python.exe"),
                   "people": [{"name": "Operator", "role": "operator"}]}, tmp_path / "data")
    desk = Desk(s)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.request_takes(OPERATOR, oid, "lyria-3-pro-preview", 1, desk.draft_prompt(oid))
    desk.drain()
    t = desk.open_tickets()[0]
    take = desk.db.one("SELECT id FROM takes")["id"]
    desk.decide_takes(OPERATOR, t["id"], {take: True})
    desk.drain()
    job = desk.db.one("SELECT * FROM jobs WHERE kind='split'")
    assert job["status"] == "failed" and "No Demucs environment" in job["error"]
    assert not desk.open_tickets()


def test_stand_in_takes_through_the_splitter_to_the_ledger(tmp_path, stand_ins):
    runner = write_runner(tmp_path, GOOD_RUNNER)
    s = from_dict({"generator": "local", "stand_in_dir": str(stand_ins), "splitter": "demucs",
                   "demucs_python": sys.executable}, tmp_path / "data")
    desk = Desk(s, splitter=DemucsSplitter(Path(sys.executable), tmp_path / "m",
                                           runner=runner))
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.request_takes(OPERATOR, oid, "lyria-3-pro-preview", 1, desk.draft_prompt(oid))
    desk.drain()
    t = desk.open_tickets()[0]
    take = dict(desk.db.one("SELECT * FROM takes"))
    assert take["sample_rate"] == FAKE_RATE and "stand-in" in take["source_format"]
    desk.decide_takes(OPERATOR, t["id"], {take["id"]: True})
    desk.drain()
    pick = desk.open_tickets()[0]
    splits = {r["stem_name"]: r for r in desk.db.all("SELECT * FROM splits")}
    # The stand-in runner leaves every stem but piano silent: those are hidden.
    assert [n for n, r in splits.items() if not r["hidden"]] == ["piano"]
    desk.pick_stems(OPERATOR, pick["id"], {r["id"]: ("bed" if n == "piano" else None)
                                           for n, r in splits.items()})
    desk.drain()
    review = desk.open_tickets()[0]
    loops = desk.loops_for_take(take["id"])
    assert loops[0]["length_samples"] == 13 * 48000
    desk.review_loops(PRODUCER, review["id"], {loops[0]["id"]: True})
    row = ledger.entries(desk.db)[0]
    assert row["split"]["splitter"] == "DemucsSplitter"
    assert row["split"]["model"] == "htdemucs_6s"
    assert row["take"]["source_format"].endswith("(stand-in: mix-1.wav)")


@pytest.mark.skipif(not REAL_DEMUCS.exists(), reason="Demucs environment not installed")
def test_real_demucs_splits_a_mix_into_six_stems(tmp_path):
    parts = synth_parts(seconds=12, key="D major", tempo=80, seed=3)
    mix = sum(parts.values())
    take = tmp_path / "take.wav"
    sf.write(str(take), mix, FAKE_RATE, subtype="PCM_24")
    sp = DemucsSplitter(REAL_DEMUCS, MODELS)
    stems = sp.split(take, tmp_path / "out")
    assert set(stems) == set(SIX_STEMS)
    out = {n: sf.read(str(p), always_2d=True) for n, p in stems.items()}
    for n, (x, sr) in out.items():
        assert sr == 44100 and x.shape == mix.shape, n
    # The six stems add back up to the mix.
    total = sum(x for x, _ in out.values())
    snr = 10 * np.log10(np.sum(mix ** 2) / np.sum((total - mix) ** 2))
    assert snr > 20, snr
    # The bass stem takes most of the low sine; the vocals stem stays nearly empty.
    def low(x):
        spec = np.abs(np.fft.rfft(x[:, 0]))
        f = np.fft.rfftfreq(len(x), 1 / 44100)
        return np.sum(spec[(f > 20) & (f < 120)] ** 2)
    assert low(out["bass"][0]) > 0.5 * sum(low(x) for x, _ in out.values())
    assert cf.rms_dbfs(out["vocals"][0]) < cf.rms_dbfs(mix) - 15
    assert sp.last_info["model"] == "htdemucs_6s" and sp.last_info["split_s"] > 0
    json.dumps(sp.last_info)
