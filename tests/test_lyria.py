"""Stop 3: the Lyria generator, driven by a fake SDK client. No test makes a real call:
conftest.py replaces the real client factory with one that fails the test."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from orderdesk import conform as cf
from orderdesk import intake, ledger
from orderdesk.desk import Desk, DeskError
from orderdesk.lanes import lyria
from orderdesk.lanes.fake import FAKE_RATE, synth_parts
from orderdesk.lanes.lyria import LyriaGenerator
from orderdesk.settings import REPO_ROOT, from_dict

from .conftest import OPERATOR, PRODUCER, lobby_order

KEY = "AIza-test-key-not-real-0123456789"


def audio_bytes(fmt: str, seconds: float = 30.0, seed: int = 1) -> bytes:
    parts = synth_parts(seconds=seconds, key="D major", tempo=80, seed=seed)
    mix = sum(parts.values())
    buf = io.BytesIO()
    if fmt == "WAV":
        sf.write(buf, mix, FAKE_RATE, format="WAV", subtype="PCM_16")
    else:
        sf.write(buf, mix, FAKE_RATE, format="MP3")
    return buf.getvalue()


WAV = audio_bytes("WAV")
MP3 = audio_bytes("MP3")


def reply(data: bytes, mime: str, status: str = "completed"):
    return SimpleNamespace(status=status, output_audio=SimpleNamespace(
        data=base64.b64encode(data).decode(), mime_type=mime))


class FakeClient:
    """Stands in for google.genai.Client: interactions.create returns scripted replies."""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []
        self.interactions = self

    def create(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture
def key_file(tmp_path):
    p = tmp_path / "secrets" / "gemini-api-key.txt"
    p.parent.mkdir()
    p.write_text(KEY + "\n", encoding="utf-8")
    return p


def lyria_desk(settings, key_file, script):
    client = FakeClient(script)
    seen = {}

    def factory(api_key):
        seen["key"] = api_key
        return client

    gen = LyriaGenerator(key_file, client_factory=factory)
    return Desk(settings, generator=gen), client, seen


def one_ticket(desk, kind):
    ts = [t for t in desk.open_tickets() if t["kind"] == kind]
    assert len(ts) == 1, desk.jobs(active_only=False)
    return ts[0]


def everything_written(desk) -> str:
    """Every place a key could leak to: the database, the ledger mirror and job errors."""
    out = []
    with desk.db.conn() as c:
        for table in ("batches", "takes", "events", "jobs", "ledger", "orders"):
            out += [json.dumps([str(v) for v in r]) for r in c.execute(f"SELECT * FROM {table}")]
    if desk.s.ledger_jsonl.exists():
        out.append(desk.s.ledger_jsonl.read_text(encoding="utf-8"))
    return "\n".join(out)


def test_full_takes_ask_for_wav_and_keep_the_bytes_as_they_came(settings, key_file, order_id):
    desk, client, seen = lyria_desk(settings, key_file, [reply(WAV, "audio/wav")] * 2)
    prompt = desk.draft_prompt(order_id)
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, prompt)
    desk.drain()
    assert seen["key"] == KEY
    assert len(client.calls) == 2  # One call per take.
    for call in client.calls:
        assert call["model"] == "lyria-3-pro-preview" and call["input"] == prompt
        assert call["response_format"] == {"type": "audio", "mime_type": "audio/wav"}
    takes = [dict(r) for r in desk.db.all("SELECT * FROM takes ORDER BY id")]
    assert [t["source_format"] for t in takes] == ["wav", "wav"]
    for t in takes:
        assert desk.abs(t["path"]).read_bytes() == WAV
        assert t["raw_path"] is None and t["sample_rate"] == FAKE_RATE
    batch = dict(desk.db.one("SELECT * FROM batches"))
    assert (batch["status"], batch["simulated"], batch["cost_usd"]) == ("done", 0, 0.16)
    assert one_ticket(desk, "take_audition")["ref_id"] == batch["id"]
    assert KEY not in everything_written(desk)


def test_an_mp3_take_is_kept_raw_and_decoded_for_the_lane(settings, key_file, order_id):
    class NoSplitter:
        def split(self, *a, **k):
            raise AssertionError("no split for a whole take")

    client = FakeClient([reply(MP3, "audio/mp3")])
    gen = LyriaGenerator(key_file, client_factory=lambda k: client)
    desk = Desk(settings, generator=gen, splitter=NoSplitter())
    desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 1,
                       desk.draft_prompt(order_id))
    desk.drain()
    # The clip model is left on its default format.
    assert client.calls[0]["response_format"] == {"type": "audio"}
    take = dict(desk.db.one("SELECT * FROM takes"))
    assert take["source_format"] == "mp3 (lossy)"
    assert desk.abs(take["raw_path"]).read_bytes() == MP3
    assert take["raw_sha256"] == cf.sha256_file(desk.abs(take["raw_path"]))
    info = sf.info(str(desk.abs(take["path"])))
    assert (info.format, info.subtype, info.samplerate, info.channels) == ("WAV", "FLOAT",
                                                                           FAKE_RATE, 2)
    assert desk.db.one("SELECT cost_usd FROM batches")["cost_usd"] == 0.04
    # Through the lane, whole, to the ledger: the row names the raw MP3 and its fingerprint.
    t = one_ticket(desk, "take_audition")
    desk.decide_takes(OPERATOR, t["id"], {take["id"]: "whole"})
    desk.drain()
    pick = one_ticket(desk, "stem_pick")
    split = desk.db.one("SELECT id FROM splits")["id"]
    desk.pick_stems(OPERATOR, pick["id"], {split: "bed"})
    desk.drain()
    review = one_ticket(desk, "loop_review")
    loop = desk.loops_for_take(take["id"])[0]
    desk.review_loops(PRODUCER, review["id"], {loop["id"]: True})
    row = ledger.entries(desk.db)[0]
    assert row["take"]["source_format"] == "mp3 (lossy)"
    assert row["take"]["raw_file"] == take["raw_path"]
    assert row["take"]["raw_sha256"] == take["raw_sha256"]
    assert row["simulated"] is False


def test_tossing_a_lossy_take_sets_aside_its_raw_file_too(settings, key_file, order_id):
    desk, _, _ = lyria_desk(settings, key_file, [reply(MP3, "audio/mpeg")])
    desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    take = dict(desk.db.one("SELECT * FROM takes"))
    desk.decide_takes(OPERATOR, one_ticket(desk, "take_audition")["id"], {take["id"]: "toss"})
    desk.drain()
    for rel in (take["path"], take["raw_path"]):
        assert not desk.abs(rel).exists()
        assert (settings.set_aside_dir / rel).exists()


class FakeApiError(Exception):
    pass


def test_an_api_error_fails_the_batch_and_records_no_takes(settings, key_file, order_id):
    err = FakeApiError(f"400 INVALID_ARGUMENT: prompt blocked (request key={KEY})")
    desk, client, _ = lyria_desk(settings, key_file, [err])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, "Calm pads. No vocals.")
    desk.drain()
    assert len(client.calls) == 1  # The batch stops at the first failure.
    batch = dict(desk.db.one("SELECT * FROM batches"))
    assert batch["status"] == "failed" and batch["cost_usd"] == 0.0
    assert "INVALID_ARGUMENT" in batch["error"]
    assert desk.db.one("SELECT COUNT(*) n FROM takes")["n"] == 0
    assert not desk.open_tickets()
    job = desk.db.one("SELECT * FROM jobs WHERE kind='generate'")
    assert job["status"] == "failed"
    # The key in the error message never reaches the database, the ledger or a job error.
    written = everything_written(desk)
    assert KEY not in written and "[api key]" in written


BLOCK = FakeApiError("Error code: 400 - {'error': {'message': 'Request blocked due to "
                     "copyright/recitation content. Please modify your input and retry.', "
                     "'code': 'recitation'}}")


def test_a_copyright_block_stops_that_take_only_and_says_why(settings, key_file, order_id):
    # The producer's 10 Dec 2026 run: take 1 of 2 blocked. Take 2 is its own request, already
    # confirmed, so it is still made; the blocked one is never sent again.
    desk, client, _ = lyria_desk(settings, key_file, [BLOCK, reply(WAV, "audio/wav")])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, "Calm pads. No vocals.")
    desk.drain()
    assert len(client.calls) == 2
    batch = dict(desk.db.one("SELECT * FROM batches"))
    assert batch["status"] == "done" and batch["cost_usd"] == 0.08
    assert batch["error"].startswith("1 of 2 takes stopped by Lyria's copyright check")
    assert desk.db.one("SELECT COUNT(*) n FROM takes")["n"] == 1
    from fastapi.testclient import TestClient
    from orderdesk.main import create_app
    t = one_ticket(desk, "take_audition")
    with TestClient(create_app(settings, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        page = c.get(f"/listen/{t['id']}").text
    assert "stopped by Lyria&#39;s copyright check" in page


def test_every_take_blocked_fails_the_batch_in_plain_words(settings, key_file, order_id):
    desk, client, _ = lyria_desk(settings, key_file, [BLOCK, BLOCK])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, "Calm pads. No vocals.")
    desk.drain()
    batch = dict(desk.db.one("SELECT * FROM batches"))
    assert batch["status"] == "failed" and batch["cost_usd"] == 0.0
    assert "Every take stopped by Lyria's copyright check" in batch["error"]
    assert "name an instrument for each layer" in batch["error"]
    assert "recitation" in batch["error"]          # the raw reason is kept after the words
    assert not desk.open_tickets()


def test_a_failure_part_way_keeps_the_paid_take_on_disk(settings, key_file, order_id):
    desk, client, _ = lyria_desk(settings, key_file, [
        reply(WAV, "audio/wav"), TimeoutError("read timed out")])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, "Calm pads. No vocals.")
    desk.drain()
    batch = dict(desk.db.one("SELECT * FROM batches"))
    assert batch["status"] == "failed"
    assert batch["cost_usd"] == 0.08  # The first call returned audio, so count it as spent.
    assert "Take 2 of 2 failed" in batch["error"] and "TimeoutError" in batch["error"]
    assert desk.db.one("SELECT COUNT(*) n FROM takes")["n"] == 0
    event = json.loads(desk.db.one("SELECT detail_json FROM events WHERE what='takes failed'")
                       ["detail_json"])
    assert event["completed"] == 1
    kept = desk.abs(event["kept_files"][0])
    assert kept.read_bytes() == WAV
    # The next request numbers its takes after the kept file, so nothing is overwritten.
    client.script = [reply(WAV, "audio/wav")]
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    take = desk.db.one("SELECT * FROM takes")
    assert Path(take["path"]).name == "take-002.wav" and kept.read_bytes() == WAV


@pytest.mark.parametrize("bad", [
    reply(WAV, "audio/wav", status="failed"),
    reply(WAV, "audio/wav", status="budget_exceeded"),
    SimpleNamespace(status="completed", output_audio=None),
    reply(b"not audio at all", "audio/wav"),
])
def test_an_unusable_reply_fails_the_batch(settings, key_file, order_id, bad):
    desk, _, _ = lyria_desk(settings, key_file, [bad])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    assert desk.db.one("SELECT status FROM batches")["status"] == "failed"
    assert desk.db.one("SELECT COUNT(*) n FROM takes")["n"] == 0


def lyria_settings(tmp_path, key_file, **extra):
    return from_dict({"generator": "lyria", "splitter": "fake", "gemini_key_file": str(key_file),
                      **extra}, tmp_path / "data")


def test_the_app_refuses_to_start_without_a_key_file(tmp_path, key_file):
    with pytest.raises(SystemExit, match="No Gemini key file"):
        Desk(lyria_settings(tmp_path, tmp_path / "nowhere.txt"))
    with pytest.raises(SystemExit, match="needs gemini_key_file"):
        Desk(from_dict({"generator": "lyria"}, tmp_path / "data2"))
    empty = tmp_path / "empty.txt"
    empty.write_text("\n  \n", encoding="utf-8")
    with pytest.raises(SystemExit, match="is empty"):
        Desk(lyria_settings(tmp_path, empty))
    inside = REPO_ROOT / "key-should-not-be-here.txt"
    with pytest.raises(SystemExit, match="inside the repo"):
        Desk(lyria_settings(tmp_path, inside))
    assert not inside.exists()
    # The web app is built on the desk, so it refuses to start too.
    from orderdesk.main import create_app
    with pytest.raises(SystemExit, match="No Gemini key file"):
        create_app(lyria_settings(tmp_path, tmp_path / "nowhere.txt"), start_workers=False)


def test_the_key_file_takes_the_first_non_empty_line(tmp_path):
    p = tmp_path / "k.txt"
    p.write_text("﻿\n  " + KEY + "  \n", encoding="utf-8")
    assert lyria.read_key(p) == KEY
    assert KEY not in repr(LyriaGenerator(p, client_factory=lambda k: None))


def test_every_rule_refuses_before_any_call(settings, key_file, order_id):
    desk, client, _ = lyria_desk(settings, key_file, [])
    prompt = desk.draft_prompt(order_id)
    with pytest.raises(DeskError, match="1 to 4 takes"):
        desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 5, prompt)
    with pytest.raises(DeskError, match="No client or venue name"):
        desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, "Music for Acme Hotels")
    with pytest.raises(DeskError, match="over its cap"):  # Order cap 0.40 in the tests.
        desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 4, prompt)
        desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, prompt)
    closed, _ = desk.create_order(PRODUCER, lobby_order(zone="Closed", generative_on=False))
    with pytest.raises(DeskError, match="lane is closed"):
        desk.request_takes(OPERATOR, closed, "lyria-3-pro-preview", 1, prompt)
    assert client.calls == []  # Nothing was generated: the queued batch was never run.


def test_a_failed_batch_still_counts_what_it_was_charged(settings, key_file, order_id):
    desk, _, _ = lyria_desk(settings, key_file, [
        reply(WAV, "audio/wav"), reply(WAV, "audio/wav"), reply(WAV, "audio/wav"),
        FakeApiError("503 UNAVAILABLE")])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 4, "Calm pads. No vocals.")
    desk.drain()
    assert desk.spent_order(order_id) == 0.24  # Three calls returned audio.
    # 0.24 + 0.08 + 0.08 = 0.40 is the cap; one more full take is over it.
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, "Calm pads. No vocals.")
    with pytest.raises(DeskError, match="over its cap"):
        desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 1, "Calm. No vocals.")


def test_an_interrupted_generation_is_not_sent_again(settings, key_file, order_id):
    desk, client, _ = lyria_desk(settings, key_file, [])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, "Calm pads. No vocals.")
    job = desk._claim(False)  # The app stops while the calls are in flight.
    assert job["kind"] == "generate"
    del desk
    again, client2, _ = lyria_desk(settings, key_file, [])
    again.drain()
    assert client2.calls == []
    batch = dict(again.db.one("SELECT * FROM batches"))
    assert batch["status"] == "failed" and "Not sent again" in batch["error"]
    assert batch["cost_usd"] == 0.16  # Unknown, so the cap counts the full cost.


def test_the_gemini_page_warns_and_asks_before_a_real_send(settings, key_file, order_id):
    from fastapi.testclient import TestClient

    from orderdesk.main import create_app

    desk, _, _ = lyria_desk(settings, key_file, [])
    with TestClient(create_app(settings, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Operator", "next": "/orders"})
        page = c.get(f"/orders/{order_id}/gemini").text
        assert "Real Gemini." in page and 'data-real="1"' in page and "This is charged." in page
        assert "Test data" not in page
        assert KEY not in page
        # The fixture's cards name no instruments: the page says which layers are bare.
        assert "No instrument is named for bed, sub, pulse, air" in page
        assert "copyright check" in page
    oid, _ = desk.create_order(PRODUCER, lobby_order(zone="Named", cards=[
        intake.CardIn("bed", 13, 3, instruments="felt piano"),
        intake.CardIn("sub", 11, 2, instruments="sine sub-bass")]))
    with TestClient(create_app(settings, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Operator", "next": "/orders"})
        page = c.get(f"/orders/{oid}/gemini").text
        assert "No instrument is named" not in page and "(felt piano)" in page


def test_a_full_take_asks_lyria_3_pro_for_wav(settings, key_file, order_id):
    desk, client, _ = lyria_desk(settings, key_file, [reply(WAV, "audio/wav")])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["model"] == "lyria-3-pro-preview"
    assert call["response_format"] == {"type": "audio", "mime_type": "audio/wav"}
    assert lyria.FULL_TAKE == "lyria-3-pro-preview"
    assert desk.db.one("SELECT cost_usd FROM batches")["cost_usd"] == 0.08


def test_lyria_3_5_can_no_longer_be_asked_for(settings, key_file, order_id):
    desk, client, _ = lyria_desk(settings, key_file, [])
    with pytest.raises(DeskError, match="Unknown model 'lyria-3.5'"):
        desk.request_takes(OPERATOR, order_id, "lyria-3.5", 1, "Calm pads. No vocals.")
    assert client.calls == []


def test_pages_still_show_a_batch_made_with_a_model_no_longer_offered(settings, key_file,
                                                                       order_id):
    """History isn't rewritten: a batch recorded as lyria-3.5 keeps that id and still shows."""
    from fastapi.testclient import TestClient

    from orderdesk import prompts
    from orderdesk.main import create_app

    desk, _, _ = lyria_desk(settings, key_file, [reply(WAV, "audio/wav"),
                                                 FakeApiError("500 INTERNAL")])
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    desk.db.run("UPDATE batches SET model='lyria-3.5'")  # As a pre-1 Dec 2026 batch.
    take = dict(desk.db.one("SELECT * FROM takes"))
    desk.decide_takes(OPERATOR, one_ticket(desk, "take_audition")["id"], {take["id"]: "whole"})
    desk.drain()
    split = desk.db.one("SELECT id FROM splits")["id"]
    desk.pick_stems(OPERATOR, one_ticket(desk, "stem_pick")["id"], {split: "bed"})
    desk.drain()
    review = one_ticket(desk, "loop_review")
    with TestClient(create_app(settings, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        assert c.get(f"/listen/{review['id']}").status_code == 200
        loop = desk.loops_for_take(take["id"])[0]
        c.post(f"/listen/{review['id']}", data={f"loop_{loop['id']}": "accept"})
        for url in ("/orders", f"/orders/{order_id}", "/library", f"/library?order={order_id}",
                    f"/orders/{order_id}/gemini"):
            r = c.get(url)
            assert r.status_code == 200, url
        assert "lyria-3.5" in c.get(f"/orders/{order_id}").text
        assert "lyria-3.5" in c.get("/library").text
        # The Gemini page offers only the models that exist now.
        g = c.get(f"/orders/{order_id}/gemini").text
        assert 'value="lyria-3-pro-preview"' in g and 'value="lyria-3.5"' not in g
    assert ledger.entries(desk.db)[0]["model"] == "lyria-3.5"
    # A cap still counts an unlisted model, at the highest current price.
    assert prompts.cost("lyria-3.5", 2) == 0.16
    assert desk.spent_order(order_id) == 0.08  # The failed clip charged nothing.


# ----- Vertex AI: Google Cloud sign-in, no key -----

PROJECT = "393711057733"


def vertex_settings(tmp_path, **extra):
    return from_dict({"generator": "lyria", "splitter": "demucs",
                      "demucs_python": str(tmp_path / "never-run" / "python.exe"),
                      "lyria_backend": "vertex",
                      "gcp_project": PROJECT, "gcp_location": "global",
                      "people": [{"name": "Operator", "role": "operator"},
                                 {"name": "Producer", "role": "producer"}], **extra},
                     tmp_path / "data")


def vertex_desk(settings, script, monkeypatch):
    client = FakeClient(script)
    seen = {}

    def factory(project, location):
        seen.update(project=project, location=location)
        return client

    monkeypatch.setattr(lyria, "check_google_sign_in", lambda: None)
    monkeypatch.setattr(lyria, "_vertex_client", factory)
    return Desk(settings), client, seen


def test_vertex_sends_model_and_prompt_only_and_keeps_the_mp3(tmp_path, monkeypatch):
    s = vertex_settings(tmp_path)
    desk, client, seen = vertex_desk(s, [reply(MP3, "audio/mpeg")], monkeypatch)
    assert repr(desk.generator) == ("LyriaGenerator(vertex, project='393711057733', "
                                    "location='global')")
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    prompt = desk.draft_prompt(oid)
    desk.request_takes(OPERATOR, oid, "lyria-3-pro-preview", 1, prompt)
    desk.drain()
    assert seen == {"project": PROJECT, "location": "global"}
    # Vertex refuses an audio format without a bit rate, so none is sent: MP3 comes back.
    assert client.calls == [{"model": "lyria-3-pro-preview", "input": prompt, "timeout": 600.0}]
    take = dict(desk.db.one("SELECT * FROM takes"))
    assert take["source_format"] == "mp3 (lossy)"
    assert desk.abs(take["raw_path"]).read_bytes() == MP3
    assert desk.db.one("SELECT cost_usd FROM batches")["cost_usd"] == 0.08


def test_vertex_needs_no_key_file_but_a_project_and_a_sign_in(tmp_path, monkeypatch):
    from google.auth.exceptions import DefaultCredentialsError

    import google.auth

    # No key file anywhere in these settings, and the desk starts.
    monkeypatch.setattr(lyria, "check_google_sign_in", lambda: None)
    assert type(Desk(vertex_settings(tmp_path)).generator).__name__ == "LyriaGenerator"
    with pytest.raises(SystemExit, match="needs gcp_project"):
        Desk(vertex_settings(tmp_path, gcp_project=""))
    with pytest.raises(SystemExit, match="Unknown lyria_backend"):
        Desk(vertex_settings(tmp_path, lyria_backend="cloud"))
    # Without Application Default Credentials the app refuses to start.
    monkeypatch.undo()

    def no_adc(*a, **k):
        raise DefaultCredentialsError("not found")

    monkeypatch.setattr(google.auth, "default", no_adc)
    from orderdesk.lanes.lyria import check_google_sign_in as real_check
    monkeypatch.setattr(lyria, "check_google_sign_in", real_check)
    with pytest.raises(SystemExit, match="gcloud auth application-default login"):
        Desk(vertex_settings(tmp_path))


def test_vertex_errors_fail_the_batch(tmp_path, monkeypatch):
    err = FakeApiError("400 invalid_request: Unable to submit request because bit_rate must "
                       "be positive.")
    s = vertex_settings(tmp_path)
    desk, _, _ = vertex_desk(s, [err], monkeypatch)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.request_takes(OPERATOR, oid, "lyria-3-clip-preview", 1, "Calm pads. No vocals.")
    desk.drain()
    b = dict(desk.db.one("SELECT * FROM batches"))
    assert b["status"] == "failed" and b["cost_usd"] == 0.0 and "bit_rate" in b["error"]
    assert desk.db.one("SELECT COUNT(*) n FROM takes")["n"] == 0


def test_the_gemini_page_names_vertex(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from orderdesk.main import create_app

    s = vertex_settings(tmp_path)
    desk, _, _ = vertex_desk(s, [], monkeypatch)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    with TestClient(create_app(s, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Operator", "next": "/orders"})
        page = c.get(f"/orders/{oid}/gemini").text
        assert "Real Gemini." in page and "Vertex AI in our Google Cloud project" in page
