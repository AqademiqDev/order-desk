"""The ticket bridge between a factory session and the Listen screen (step 2, stop 2)."""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from orderdesk import bridge as br
from orderdesk.desk import Desk
from orderdesk.main import create_app
from orderdesk.settings import from_dict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fake_factory_session as fake  # noqa: E402


@pytest.fixture
def desk_dir(tmp_path):
    d = tmp_path / "stem-factory-dev" / "renders" / "_desk"
    (d / "inbox").mkdir(parents=True)
    return d


@pytest.fixture
def dropped(desk_dir):
    fake.drop(desk_dir, "hotel-ear-1")
    return desk_dir


def ticket_data(desk_dir, tid="hotel-ear-1"):
    return json.loads((desk_dir / "inbox" / tid / "ticket.json").read_text(encoding="utf-8"))


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def good_answers():
    return [{"question": "q1", "value": "grand"},
            {"question": "q2", "value": [0, 1]},
            {"question": "q3", "value": "keep"},
            {"question": "q4", "value": None},  # takes its default, pass
            {"question": "q5", "value": None}]  # takes its default, m3


def test_a_dropped_ticket_is_valid_and_listed(dropped):
    b = br.Bridge(dropped)
    ts = b.open_tickets()
    assert [t.id for t in ts] == ["hotel-ear-1"] and ts[0].ok
    assert b.load("hotel-ear-1").ok  # Audio checked too.


@pytest.mark.parametrize("edit,message", [
    (lambda d: d.update(schema="x/2"), "schema must be"),
    (lambda d: d.update(id="other"), "equal its folder name"),
    (lambda d: d.update(kind="gossip"), "kind must be one of"),
    (lambda d: d.update(questions=[]), "at least one question"),
    (lambda d: d["questions"][1].update(id="q1"), "unique id"),
    (lambda d: d["questions"][0].update(type="rate_it"), "type must be one of"),
    (lambda d: d["questions"][0].update(options=d["questions"][0]["options"][:1]),
     "at least two options"),
    (lambda d: d["questions"][4].update(default="nope"), "default must be an option id"),
    (lambda d: d["questions"][2].update(audio="../../secrets.wav"), "under audio/"),
    (lambda d: d["questions"][2].update(audio="C:/x/audio/a.wav"), "under audio/"),
    (lambda d: d["questions"][2].update(sha256="abc"), "SHA-256"),
    (lambda d: d["questions"][1].update(lines=[]), "listening lines"),
    (lambda d: d["questions"][3].update(default="maybe"), "default must be one of"),
])
def test_validation_says_what_is_wrong(dropped, edit, message):
    d = copy.deepcopy(ticket_data(dropped))
    edit(d)
    errs = br.validate(d, "hotel-ear-1")
    assert any(message in e for e in errs), errs


def test_a_half_written_ticket_is_ignored(desk_dir):
    (desk_dir / "inbox" / "still-writing" / "audio").mkdir(parents=True)
    (desk_dir / "inbox" / "still-writing" / "audio" / "a.wav").write_bytes(b"RIFF")
    assert br.Bridge(desk_dir).open_tickets() == []


def test_changed_audio_is_refused_everywhere(dropped):
    b = br.Bridge(dropped)
    f = dropped / "inbox" / "hotel-ear-1" / "audio" / "grand_felt.wav"
    with open(f, "ab") as fh:
        fh.write(b"\0")
    t = b.load("hotel-ear-1")
    assert not t.ok and any("changed since the ticket was written" in e for e in t.errors)
    with pytest.raises(br.BridgeError, match="changed since"):
        b.audio_file("hotel-ear-1", "audio/grand_felt.wav")
    with pytest.raises(br.BridgeError, match="can't be answered"):
        b.answer("hotel-ear-1", "Ridhwan", "producer", good_answers())
    assert not b.answered("hotel-ear-1")


def test_only_named_audio_is_served(dropped):
    b = br.Bridge(dropped)
    assert b.audio_file("hotel-ear-1", "audio/grand_felt.wav").is_file()
    for rel in ("ticket.json", "audio/../ticket.json", "audio/other.wav"):
        with pytest.raises(br.BridgeError):
            b.audio_file("hotel-ear-1", rel)
    with pytest.raises(br.BridgeError):
        b.load("../escape")


def test_answers_are_written_once_and_whole(dropped):
    b = br.Bridge(dropped)
    path = b.answer("hotel-ear-1", "Ridhwan", "producer", good_answers())
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert rec["schema"] == br.ANSWERS_SCHEMA and rec["by"] == "Ridhwan"
    assert rec["ticket_sha256"] == hashlib.sha256(
        (dropped / "inbox" / "hotel-ear-1" / "ticket.json").read_bytes()).hexdigest()
    by_q = {a["question"]: a for a in rec["answers"]}
    assert by_q["q1"]["value"] == "grand"
    assert by_q["q4"]["value"] == "pass" and by_q["q5"]["value"] == "m3"  # Defaults.
    assert by_q["q2"]["value"] == [
        {"line": "Must not sound like rain, wind, sea, hiss or static", "ticked": True},
        {"line": "No join can be heard", "ticked": True}]
    assert not list((dropped / "answers").glob("*.part"))
    with pytest.raises(br.BridgeError, match="already answered"):
        b.answer("hotel-ear-1", "Ridhwan", "producer", good_answers())
    assert b.open_tickets() == []


@pytest.mark.parametrize("change,message", [
    ({"question": "q1", "value": "harp"}, "pick one"),
    ({"question": "q2", "value": [0]}, "needs a note"),
    ({"question": "q3", "value": "change"}, "say what to change"),
    ({"question": "q4", "value": "fail"}, "say why it fails"),
    ({"question": "q5", "value": "m9"}, "pick one"),
])
def test_answers_are_checked_against_the_question(dropped, change, message):
    answers = [a for a in good_answers() if a["question"] != change["question"]] + [change]
    with pytest.raises(br.BridgeError, match=message):
        br.Bridge(dropped).answer("hotel-ear-1", "Ridhwan", "producer", answers)


def test_a_change_and_notes_are_kept_word_for_word(dropped):
    answers = [a for a in good_answers() if a["question"] not in ("q2", "q3", "q4")] + [
        {"question": "q2", "value": [0], "note": "the join at 7.5 s clicks"},
        {"question": "q3", "value": "change",
         "change": {"tags": ["darker", "made-up"], "text": "less hammer noise", "time_s": 3.2}},
        {"question": "q4", "value": "fail", "note": "a tick at the join"}]
    rec = json.loads(br.Bridge(dropped).answer("hotel-ear-1", "Ridhwan", "producer",
                                               answers).read_text(encoding="utf-8"))
    by_q = {a["question"]: a for a in rec["answers"]}
    assert by_q["q3"]["change"] == {"tags": ["darker"], "text": "less hammer noise",
                                    "time_s": 3.2}
    assert by_q["q2"]["note"] == "the join at 7.5 s clicks"
    assert by_q["q2"]["value"][1] == {"line": "No join can be heard", "ticked": False}


def bridged_app(tmp_path, desk_dir):
    s = from_dict({"generator": "fake", "splitter": "fake",
                   "factory_desk_dir": str(desk_dir),
                   "people": [{"name": "Ridhwan", "role": "producer"}]}, tmp_path / "data")
    return create_app(s, Desk(s), start_workers=False)


def test_a_fake_session_drops_a_ticket_the_person_answers_it_the_session_reads_it(
        tmp_path, desk_dir, capsys):
    fake.drop(desk_dir, "hotel-ear-1")
    before = tree(desk_dir / "inbox")
    with TestClient(bridged_app(tmp_path, desk_dir)) as c:
        c.post("/person", data={"name": "Ridhwan", "next": "/orders"})
        listen = c.get("/listen").text
        assert "From the factory" in listen and "/listen/factory/hotel-ear-1" in listen
        assert c.get("/api/status").json()["open_tickets"] == 1
        page = c.get("/listen/factory/hotel-ear-1").text
        assert "Which set sounds most like a soft felt piano?" in page
        assert "No join can be heard" in page and "Listen at 0 s, 7.5 s" in page
        audio = c.get("/audio/factory/hotel-ear-1?f=audio/grand_felt.wav")
        assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
        assert c.get("/audio/factory/hotel-ear-1?f=ticket.json").status_code == 409
        r = c.post("/listen/factory/hotel-ear-1", data={
            "q_q1": "upright", "q_q2": ["0", "1"], "q_q3": "change",
            "tags_q3": "warmer", "text_q3": "softer attack", "time_q3": "2",
            "q_q4": "pass", "q_q5": "m6", "note_q1": "the felt one buzzes"},
            follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/listen"
        # Order Desk wrote one file, and touched nothing in the inbox.
        assert tree(desk_dir / "inbox") == before
        assert sorted(p.name for p in (desk_dir / "answers").iterdir()) == ["hotel-ear-1.json"]
        assert "From the factory" not in c.get("/listen").text
    # The session reads the answers, word for word, and moves its ticket to done/.
    rec = fake.read(desk_dir, "hotel-ear-1")
    out = capsys.readouterr().out
    assert 'q1 [pick_one]: "upright"  note: the felt one buzzes' in out
    assert '"tags": ["warmer"], "text": "softer attack", "time_s": 2.0' in out
    assert rec["by"] == "Ridhwan"
    assert (desk_dir / "done" / "hotel-ear-1" / "ticket.json").exists()
    assert not (desk_dir / "inbox" / "hotel-ear-1").exists()


def test_a_wrong_answer_comes_back_with_the_reason(tmp_path, dropped):
    with TestClient(bridged_app(tmp_path, dropped)) as c:
        c.post("/person", data={"name": "Ridhwan", "next": "/orders"})
        r = c.post("/listen/factory/hotel-ear-1", data={"q_q1": "grand", "q_q3": "keep",
                                                        "q_q4": "fail"},
                   follow_redirects=False)
        assert "error=" in r.headers["location"]
        assert not (dropped / "answers").exists() or not list((dropped / "answers").iterdir())


def test_an_unreachable_factory_desk_is_said_plainly(tmp_path):
    with TestClient(bridged_app(tmp_path, tmp_path / "no-wsl" / "_desk")) as c:
        c.post("/person", data={"name": "Ridhwan", "next": "/orders"})
        assert "isn't reachable" in c.get("/listen").text
