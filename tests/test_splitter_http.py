"""Our splitter's HTTP client, against a fake splitter (httpx.MockTransport): no network."""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from orderdesk.desk import Desk, DeskError
from orderdesk.lanes.base import SIX_STEMS
from orderdesk.lanes.demucs_splitter import SplitError
from orderdesk.lanes.splitter_http import HttpSplitter, check_local
from orderdesk.settings import from_dict

from .conftest import OPERATOR, PRODUCER, lobby_order


def stem_bytes(level: float) -> bytes:
    buf = io.BytesIO()
    x = np.sin(np.arange(44100 * 2) / 7.0)[:, None].repeat(2, axis=1) * level
    sf.write(buf, x.astype("float32"), 44100, subtype="FLOAT", format="WAV")
    return buf.getvalue()


class FakeSplitterServer:
    """Behaves like the Prism Stem Splitter's API. `forget()` acts like a restart."""

    def __init__(self, polls_before_done: int = 2, fail: str | None = None):
        self.jobs: dict[str, dict] = {}
        self.polls_before_done = polls_before_done
        self.fail = fail
        self.submitted: list[str] = []
        self.up = True
        self.n = 0

    def forget(self):
        self.jobs.clear()

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"service": "Prism Stem Splitter",
                                             "model": "htdemucs_6s", "device": "cpu",
                                             "stems": list(SIX_STEMS)})
        if path == "/split" and request.method == "POST":
            self.n += 1
            jid = f"job{self.n}"
            self.jobs[jid] = {"polls": 0}
            self.submitted.append(jid)
            return httpx.Response(200, json={"job_id": jid, "status": "queued"})
        if path.startswith("/status/"):
            jid = path.split("/")[-1]
            job = self.jobs.get(jid)
            if job is None:
                return httpx.Response(404, json={"detail": "job not found"})
            job["polls"] += 1
            if self.fail:
                return httpx.Response(200, json={"job_id": jid, "status": "failed",
                                                 "progress": 0.0, "error": self.fail})
            done = job["polls"] > self.polls_before_done
            return httpx.Response(200, json={
                "job_id": jid, "status": "complete" if done else "processing",
                "progress": 1.0 if done else 0.5, "stems_done": [], "error": None})
        if path.startswith("/download/"):
            _, _, jid, stem = path.split("/")
            if jid not in self.jobs:
                return httpx.Response(404)
            return httpx.Response(200, content=stem_bytes(0.001 if stem == "vocals" else 0.2))
        return httpx.Response(404)


def splitter(server, tmp_path, **kw):
    return HttpSplitter("http://127.0.0.1:8000", transport=httpx.MockTransport(server.handler),
                        sleep=lambda s: None, **kw)


@pytest.fixture
def take(tmp_path):
    p = tmp_path / "take.wav"
    sf.write(str(p), np.zeros((4410, 2)), 44100)
    return p


def test_a_split_submits_polls_and_downloads_six_stems(tmp_path, take):
    server = FakeSplitterServer()
    sp = splitter(server, tmp_path)
    seen, progress = [], []
    stems = sp.split(take, tmp_path / "out", on_submit=seen.append, on_progress=progress.append)
    assert set(stems) == set(SIX_STEMS) and seen == ["job1"]
    assert all(p.read_bytes()[:4] == b"RIFF" for p in stems.values())
    assert not list((tmp_path / "out").glob("*.part"))
    assert 0.5 in progress and progress[-1] == 1.0
    info = sp.last_info
    assert info["job_id"] == "job1" and info["shifts"] == 10 and info["model"] == "htdemucs_6s"
    assert info["recovered_from_disk"] is False


def test_a_saved_job_id_is_asked_for_again_not_sent_again(tmp_path, take):
    server = FakeSplitterServer()
    sp = splitter(server, tmp_path)
    jid = server.handler(httpx.Request("POST", "http://127.0.0.1:8000/split")).json()["job_id"]
    stems = sp.split(take, tmp_path / "out", job_id=jid)
    assert server.submitted == [jid] and set(stems) == set(SIX_STEMS)


def test_a_forgotten_job_is_recovered_from_the_splitters_folder(tmp_path, take):
    server = FakeSplitterServer()
    outputs = tmp_path / "splitter-outputs"
    (outputs / "job7").mkdir(parents=True)
    for s in SIX_STEMS:
        (outputs / "job7" / f"{s}.wav").write_bytes(stem_bytes(0.2))
    sp = splitter(server, tmp_path, outputs_dir=outputs)
    stems = sp.split(take, tmp_path / "out", job_id="job7")  # The splitter restarted.
    assert server.submitted == []  # Nothing sent again.
    assert sp.last_info["recovered_from_disk"] is True
    assert (stems["piano"]).read_bytes() == (outputs / "job7" / "piano.wav").read_bytes()
    # The splitter's own files stay where they are.
    assert (outputs / "job7" / "piano.wav").exists()


def test_a_forgotten_job_with_nothing_on_disk_is_sent_again_once(tmp_path, take):
    server = FakeSplitterServer()
    sp = splitter(server, tmp_path, outputs_dir=tmp_path / "empty")
    seen = []
    stems = sp.split(take, tmp_path / "out", job_id="lost", on_submit=seen.append)
    assert seen == ["job1"] and set(stems) == set(SIX_STEMS)
    assert sp.last_info["sent_again"] is True


def test_a_failed_split_and_a_missing_splitter_say_so(tmp_path, take):
    with pytest.raises(SplitError, match="The splitter failed: out of memory"):
        splitter(FakeSplitterServer(fail="out of memory"), tmp_path).split(take, tmp_path / "o")
    down = FakeSplitterServer()
    down.up = False
    with pytest.raises(SplitError, match="isn't answering"):
        splitter(down, tmp_path).split(take, tmp_path / "o")


def test_only_a_local_splitter_is_allowed():
    for ok in ("http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000"):
        check_local(ok)
    for bad in ("http://10.0.0.5:8000", "https://splitter.example.com"):
        with pytest.raises(SystemExit, match="isn't on this machine"):
            check_local(bad)


def http_desk(tmp_path, server, **extra):
    s = from_dict({"generator": "fake", "splitter": "http", "fake_take_s": 40,
                   "people": [{"name": "Operator", "role": "operator"},
                              {"name": "Producer", "role": "producer"}], **extra},
                  tmp_path / "data")
    sp = splitter(server, tmp_path, outputs_dir=tmp_path / "splitter-outputs")
    return Desk(s, splitter=sp), s


def kept_take(desk):
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.request_takes(OPERATOR, oid, "lyria-3-pro-preview", 1, desk.draft_prompt(oid))
    desk.drain()
    t = desk.open_tickets()[0]
    take = desk.db.one("SELECT * FROM takes")
    desk.decide_takes(OPERATOR, t["id"], {take["id"]: True})
    return take["id"]


def test_the_desk_splits_through_the_splitter_and_records_it(tmp_path):
    server = FakeSplitterServer()
    desk, _ = http_desk(tmp_path, server)
    tid = kept_take(desk)
    desk.drain()
    info = json.loads(desk.db.one("SELECT split_info_json FROM takes WHERE id=?", tid)[0])
    assert info["splitter"] == "HttpSplitter" and info["job_id"] == "job1"
    assert desk.db.one("SELECT COUNT(*) n FROM splits")["n"] == 6
    hidden = {r["stem_name"] for r in desk.db.all("SELECT * FROM splits WHERE hidden=1")}
    assert hidden == {"vocals"}
    assert [t["kind"] for t in desk.open_tickets()] == ["stem_pick"]


def test_a_restart_during_a_split_asks_for_the_same_job(tmp_path):
    server = FakeSplitterServer(polls_before_done=10**9)  # Never finishes in this run.
    desk, s = http_desk(tmp_path, server)
    tid = kept_take(desk)
    job = desk._claim(True)
    # The split is submitted, then the app stops while it runs.
    sp = desk.splitter
    with pytest.raises(SplitError, match="longer than"):
        sp.timeout_s = 0.0
        desk._handler("split")(take_id=tid)
    saved = json.loads(desk.db.one("SELECT split_info_json FROM takes WHERE id=?", tid)[0])
    assert saved == {"splitter": "HttpSplitter", "job_id": "job1", "state": "submitted"}
    del desk
    # Start again: the running job is queued again and asks for job1, not a new split.
    server.polls_before_done = 0
    again = Desk(s, splitter=splitter(server, tmp_path))
    again.drain()
    assert server.submitted == ["job1"]
    assert again.db.one("SELECT COUNT(*) n FROM splits")["n"] == 6
    assert job["kind"] == "split"


def test_the_disk_guard_refuses_a_split(tmp_path):
    server = FakeSplitterServer()
    desk, _ = http_desk(tmp_path, server, min_free_gb=10**6)  # A million GB: always short.
    tid = kept_take(desk)
    desk.drain()
    job = desk.db.one("SELECT * FROM jobs WHERE kind='split'")
    assert job["status"] == "failed" and "GB free on the data drive" in job["error"]
    assert server.submitted == []
    with pytest.raises(DeskError, match="GB free"):
        desk._disk_guard(120.0)
    assert tid
