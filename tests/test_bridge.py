"""Listening tickets in the producer's format (LISTENING_TICKETS.md, draft v0.1, sections 3 to
5): a fake factory session writes tickets his way, a person answers on the Listen screen, and
the answers file is his r13.listening-answers/1, in the shape of his section 8 example."""

from __future__ import annotations

import copy
import hashlib
import json
import os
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

HEX = "<64 hex>"
# LISTENING_TICKETS.md section 8, the answers file, word for word.
EXAMPLE_ANSWERS = {
    "schema": "r13.listening-answers/1",
    "ticket_id": "lnl-brio-b7-20261204-1530-1",
    "ticket_sha256": HEX,
    "answered_by": "Producer",
    "role": "producer",
    "answered_at": "2026-12-04T16:05:00+04:00",
    "device": "AirPods",
    "answers": [
        {"id": "q1", "answer": "change", "note": "seed 2 is closest but too bright next to the mix",
         "heard": [{"file": "audio/HOST_pad_seed2.wav", "sha256": HEX}],
         "change": {"tags": ["darker"], "text": "seed 2, a little less top",
                    "time_marks": ["0:42"]}},
        {"id": "q2", "answer": "-22 LUFS", "note": "",
         "heard": [{"file": "audio/HOST_pad_levels.wav", "sha256": HEX}]},
    ],
}
TID = "lnl-brio-b7-20261204-1530-1"


def shape(x):
    """The structure of a JSON value: keys and value types, not the values."""
    if isinstance(x, dict):
        return {k: shape(v) for k, v in x.items()}
    if isinstance(x, list):
        return sorted({json.dumps(shape(v), sort_keys=True) for v in x})
    return type(x).__name__


def check_answers_schema(rec: dict, ticket: dict) -> None:
    """r13.listening-answers/1 as section 5 gives it."""
    assert rec["schema"] == "r13.listening-answers/1"
    assert set(rec) - {"device"} == {"schema", "ticket_id", "ticket_sha256", "answered_by",
                                     "role", "answered_at", "answers"}
    assert rec["role"] in ("producer", "operator")
    assert len(rec["ticket_sha256"]) == 64
    from datetime import datetime
    assert datetime.fromisoformat(rec["answered_at"]).tzinfo is not None
    assert [a["id"] for a in rec["answers"]] == [q["id"] for q in ticket["questions"]]
    for a in rec["answers"]:
        keys = {"id", "answer", "note", "heard"} | ({"change"} if a["answer"] == "change"
                                                   else set())
        assert set(a) == keys, a
        assert isinstance(a["note"], str)
        for h in a["heard"]:
            assert set(h) == {"file", "sha256"} and len(h["sha256"]) == 64
        if "change" in a:
            assert set(a["change"]) == {"tags", "text", "time_marks"}
            assert set(a["change"]["tags"]) <= set(br.CHANGE_TAGS)


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def tickets(tmp_path):
    d = tmp_path / "listening" / "tickets"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def answers(tmp_path):
    return tmp_path / "listening" / "answers"  # Order Desk makes it when it first answers.


@pytest.fixture
def ticket(tickets):
    return fake.write(tickets, TID)


def data(tickets, tid=TID) -> dict:
    return json.loads((tickets / tid / "ticket.json").read_text(encoding="utf-8"))


def shown(tickets, tid=TID) -> str:
    return hashlib.sha256((tickets / tid / "ticket.json").read_bytes()).hexdigest()


def good(tickets, tid=TID) -> dict:
    return {"q1": {"answer": "seed 1", "heard": ["audio/HOST_pad_seed1.wav",
                                                 "audio/HOST_zone_mix.wav"]},
            "q2": {"answer": "-22 LUFS", "heard": ["audio/HOST_pad_levels.wav"]}}


def test_a_ticket_written_his_way_is_valid_and_listed(tickets, answers, ticket):
    b = br.Bridge(tickets, answers)
    ts = b.open_tickets()
    assert [t.id for t in ts] == [TID] and ts[0].ok
    t = b.load(TID)  # Audio checked against MANIFEST.sha256 and ticket.json.
    assert t.ok, t.errors
    assert set(t.manifest) == {"audio/HOST_zone_mix.wav", "audio/HOST_pad_levels.wav"} | {
        f"audio/HOST_pad_seed{n}.wav" for n in range(3)}
    other = fake.write(tickets, "lnl-brio-b7-20261204-1531-2", "all_types")
    assert b.load(other).ok
    assert sorted(q["type"] for q in data(tickets, other)["questions"]) == sorted(br.QUESTION_TYPES)


def test_names_starting_with_a_dot_are_ignored(tickets, answers, ticket):
    os.rename(tickets / TID, tickets / f".tmp-{TID}")  # As if still being written.
    (tickets / ".DS_Store").mkdir()
    b = br.Bridge(tickets, answers)
    assert b.open_tickets() == []
    with pytest.raises(br.BridgeError):
        b.load(f".tmp-{TID}")


@pytest.mark.parametrize("edit,message", [
    (lambda d: d.update(schema="orderdesk.ticket/1"), "schema must be r13.listening-ticket/1"),
    (lambda d: d.update(ticket_id="other-1-20261204-1530-1"), "equal the ticket's folder"),
    (lambda d: d.update(created="2026-12-04T15:30:00"), "time offset"),
    (lambda d: d["source"].update(workshop_head="abc"), "full commit"),
    (lambda d: d["source"].update(mode="play"), "build or make"),
    (lambda d: d.update(kind="finals"), "kind must be one of"),
    (lambda d: d.update(waiting="LNL_Z3_HOST_pad"), "waiting must be a list"),
    (lambda d: d.update(questions=[]), "at least one question"),
    (lambda d: d["questions"][1].update(id="q1"), "used twice"),
    (lambda d: d["questions"][0].update(type="tick_lines"), "type must be one of"),
    (lambda d: d["questions"][0].update(default="seed 9"), "default must be one of"),
    (lambda d: d["questions"][0]["files"][0].update(file="../../secrets.wav"), "under audio/"),
    (lambda d: d["questions"][0]["files"][0].update(play_with="C:/mix.wav"), "play_with must"),
    (lambda d: d["questions"][0]["files"][0].update(sha256="abc"), "64 hex digits"),
    (lambda d: d["questions"][1]["options"][1].update(end="0:01"), "end after start"),
    (lambda d: d["questions"][1]["files"].append(d["questions"][0]["files"][0]),
     "exactly one stepped file"),
])
def test_validation_says_what_is_wrong(tickets, ticket, edit, message):
    d = copy.deepcopy(data(tickets))
    edit(d)
    errs = br.validate(d, TID)
    assert any(message in e for e in errs), errs


def tamper(tickets, how):
    folder = tickets / TID
    if how == "audio":
        with open(folder / "audio" / "HOST_pad_seed1.wav", "ab") as f:
            f.write(b"\0")
    elif how == "missing":
        os.rename(folder / "audio" / "HOST_pad_seed1.wav", folder / "seed1-moved.wav")
    elif how == "extra":
        (folder / "audio" / "stray.wav").write_bytes(b"RIFF")
    elif how == "manifest":
        m = folder / "MANIFEST.sha256"
        lines = m.read_text(encoding="utf-8").splitlines()
        m.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
    elif how == "ticket_sha":
        d = data(tickets)
        d["questions"][0]["files"][1]["sha256"] = "0" * 64
        (folder / "ticket.json").write_text(json.dumps(d), encoding="utf-8")
    elif how == "no_manifest":
        os.rename(folder / "MANIFEST.sha256", folder / "manifest-moved")


@pytest.mark.parametrize("how,sentence", [
    ("audio", "audio/HOST_pad_seed1.wav changed since the ticket was written"),
    ("missing", "audio/HOST_pad_seed1.wav is missing from the ticket folder."),
    ("extra", "audio/stray.wav is in the ticket folder but not in MANIFEST.sha256."),
    ("manifest", "is not listed in MANIFEST.sha256."),
    ("ticket_sha", "audio/HOST_pad_seed1.wav has one SHA-256 in ticket.json and another in "
                   "MANIFEST.sha256."),
    ("no_manifest", "MANIFEST.sha256 is missing."),
])
def test_a_changed_or_missing_file_refuses_the_ticket(tickets, answers, ticket, how, sentence):
    tamper(tickets, how)
    b = br.Bridge(tickets, answers)
    t = b.load(TID)
    assert not t.ok and any(sentence in e for e in t.errors), t.errors
    with pytest.raises(br.BridgeError, match="This ticket is refused"):
        b.answer(TID, t.sha256, "Producer", "producer", good(tickets))
    assert not answers.exists()


def test_changed_audio_is_never_played(tickets, answers, ticket):
    b = br.Bridge(tickets, answers)
    assert b.audio_file(TID, "audio/HOST_pad_seed1.wav").is_file()
    assert b.audio_file(TID, "audio/HOST_zone_mix.wav").is_file()  # a play_with file
    tamper(tickets, "audio")
    with pytest.raises(br.BridgeError, match="changed since"):
        b.audio_file(TID, "audio/HOST_pad_seed1.wav")
    for rel in ("ticket.json", "MANIFEST.sha256", "audio/../ticket.json", "audio/other.wav"):
        with pytest.raises(br.BridgeError):
            b.audio_file(TID, rel)
    with pytest.raises(br.BridgeError):
        b.load("../escape")


@pytest.mark.parametrize("qid,answer,message", [
    ("q1", {"answer": "seed 9"}, "give an answer"),
    ("q1", {"answer": None}, "give an answer"),
    ("q1", {"answer": "change"}, "say what to change"),
    ("q1", {"answer": "change", "change": {"tags": ["sparkly"]}}, "not a change tag"),
    ("q1", {"answer": "change", "change": {"time_marks": ["soon"]}}, "times like 0:42"),
    ("q2", {"answer": "change", "change": {"text": "louder"}}, "Change is not offered"),
    ("q1", {"answer": "seed 1", "heard": ["audio/HOST_pad_levels.wav"]}, "not part of this"),
])
def test_answers_are_checked_against_the_question(tickets, answers, ticket, qid, answer,
                                                  message):
    a = good(tickets)
    a[qid] = answer
    with pytest.raises(br.BridgeError, match=message):
        br.Bridge(tickets, answers).answer(TID, shown(tickets), "Producer", "producer", a)
    assert not answers.exists()


def test_written_once_through_a_temporary_name(tickets, answers, ticket):
    b = br.Bridge(tickets, answers)
    path = b.answer(TID, shown(tickets), "Producer", "producer", good(tickets))
    assert path == answers / f"{TID}.json"
    assert sorted(p.name for p in answers.iterdir()) == [f"{TID}.json"]  # no .tmp- left
    with pytest.raises(br.BridgeError, match="already answered"):
        b.answer(TID, shown(tickets), "Producer", "producer", good(tickets))
    rec = json.loads(path.read_text(encoding="utf-8"))
    check_answers_schema(rec, data(tickets))
    assert "device" not in rec  # Optional: only when given.
    assert rec["answers"][0]["heard"] == [
        {"file": "audio/HOST_pad_seed1.wav", "sha256": data(tickets)["questions"][0]["files"][1]
         ["sha256"]},
        {"file": "audio/HOST_zone_mix.wav",
         "sha256": hashlib.sha256((tickets / TID / "audio" / "HOST_zone_mix.wav")
                                  .read_bytes()).hexdigest()}]
    assert b.open_tickets() == []


def app_for(tmp_path, tickets, answers, configured=True):
    raw = {"generator": "fake", "splitter": "fake",
           "people": [{"name": "Producer", "role": "producer"},
                      {"name": "Operator", "role": "operator"}]}
    if configured:
        raw |= {"listening_tickets_dir": str(tickets), "listening_answers_dir": str(answers)}
    s = from_dict(raw, tmp_path / "data")
    return create_app(s, Desk(s), start_workers=False)


def test_a_person_answers_his_section_8_ticket_on_the_desk(tmp_path, tickets, answers, ticket,
                                                           capsys):
    before = tree(tickets)
    with TestClient(app_for(tmp_path, tickets, answers)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        listen = c.get("/listen").text
        assert "From the factory" in listen and f"/listen/factory/{TID}" in listen
        assert "LNL_Z3_HOST_pad" in listen
        assert c.get("/api/status").json()["open_tickets"] == 1
        page = c.get(f"/listen/factory/{TID}").text
        for text in ("Which pad sounds most even and real?", "Headphones. Play q1 alone first",
                     "Play with HOST_zone_mix.wav", "0:04 join", "-3.1 dBTP, worst join -1.2 dB",
                     "Play -22 LUFS", 'data-start="2.0" data-end="4.0"', "(suggested)",
                     'value="seed 0">', 'value="-22 LUFS">',
                     "never used to decide", "/static/listening.js"):
            assert text in page, text
        # Nothing starts ticked: a suggestion is shown, never chosen for the person.
        assert " checked" not in page.split("<form", 1)[1]
        assert 'name="a_q2" value="change"' not in page  # allow_change false
        # The WAV as it is: the same bytes, 24-bit, no re-encode.
        r = c.get(f"/audio/factory/{TID}?f=audio/HOST_pad_levels.wav")
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
        assert r.content == (tickets / TID / "audio" / "HOST_pad_levels.wav").read_bytes()
        assert c.get(f"/audio/factory/{TID}?f=ticket.json").status_code == 409
        js = c.get("/static/listening.js").text
        assert "s.start(t0, start, end - start)" in js and "markHeard" in js
        r = c.post(f"/listen/factory/{TID}", data={
            "ticket_sha256": shown(tickets), "device": "AirPods",
            "a_q1": "change", "tags_q1": "darker", "change_q1": "seed 2, a little less top",
            "marks_q1": "0:42", "note_q1": "seed 2 is closest but too bright next to the mix",
            "heard_q1": '["audio/HOST_pad_seed2.wav"]',
            "a_q2": "-22 LUFS", "heard_q2": '["audio/HOST_pad_levels.wav"]'},
            follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/listen/factory/{TID}"
        # Order Desk wrote one file in the answers folder and touched nothing else.
        assert tree(tickets) == before
        assert sorted(p.name for p in answers.iterdir()) == [f"{TID}.json"]
        listen = c.get("/listen").text
        assert "From the factory" not in listen and "Factory tickets answered" in listen
        assert "answered without listening" not in listen  # Both questions were played.
        done = c.get(f"/listen/factory/{TID}").text
        assert "Answered by Producer (producer)" in done and "Answered without listening" not in done
        assert "Send the answers" not in done
        again = c.post(f"/listen/factory/{TID}", data={"ticket_sha256": shown(tickets)},
                       follow_redirects=False)
        assert "already%20answered" in again.headers["location"]
    rec = json.loads((answers / f"{TID}.json").read_text(encoding="utf-8"))
    check_answers_schema(rec, data(tickets))
    assert shape(rec) == shape(EXAMPLE_ANSWERS)
    assert rec["ticket_sha256"] == shown(tickets)
    assert rec["answers"][0]["change"] == EXAMPLE_ANSWERS["answers"][0]["change"]
    assert rec["answers"][0]["note"] == EXAMPLE_ANSWERS["answers"][0]["note"]
    assert (rec["answered_by"], rec["role"], rec["device"]) == ("Producer", "producer", "AirPods")
    # The session reads it as section 6.2 says, and records the ear lines word for word.
    fake.read(tickets, answers, TID)
    out = capsys.readouterr().out
    assert "q1 ear (Producer, " in out and "): change; seed 2 is closest but too bright" in out
    assert "q2 ear (Producer, " in out and "): -22 LUFS; " in out


def test_an_operator_may_answer_every_type(tmp_path, tickets, answers):
    tid = fake.write(tickets, "lnl-brio-b7-20261204-1600-1", "all_types")
    with TestClient(app_for(tmp_path, tickets, answers)) as c:
        c.post("/person", data={"name": "Operator", "next": "/orders"})
        page = c.get(f"/listen/factory/{tid}").text
        assert 'name="pick_q3" value="pad">' in page and "Your answer" in page
        assert " checked" not in page.split("<form", 1)[1]
        # Sent with nothing chosen, the ticket is refused and nothing is written.
        r = c.post(f"/listen/factory/{tid}", data={"ticket_sha256": shown(tickets, tid)},
                   follow_redirects=False)
        assert "error=" in r.headers["location"] and not (answers / f"{tid}.json").exists()
        r = c.post(f"/listen/factory/{tid}", data={
            "ticket_sha256": shown(tickets, tid),
            "a_q1": "seed 2", "a_q2": "-24 LUFS", "pick_q3": ["pad", "pulse"],
            "a_q4": "fail", "note_q4": "a tick at 0:02", "a_q5": "toss",
            "text_q6": "the mix is quiet", "heard_q4": '["audio/pad_R1.wav"]'},
            follow_redirects=False)
        assert r.headers["location"] == f"/listen/factory/{tid}", r.headers
    rec = json.loads((answers / f"{tid}.json").read_text(encoding="utf-8"))
    check_answers_schema(rec, data(tickets, tid))
    assert rec["role"] == "operator" and rec["answered_by"] == "Operator"
    assert [a["answer"] for a in rec["answers"]] == [
        "seed 2", "-24 LUFS", ["pad", "pulse"], "fail", "toss", "the mix is quiet"]
    assert rec["answers"][3]["note"] == "a tick at 0:02"
    assert rec["answers"][1]["heard"] == []  # Not played: recorded as not played.


def test_a_ticket_json_changed_after_it_was_shown_is_refused(tmp_path, tickets, answers,
                                                             ticket):
    with TestClient(app_for(tmp_path, tickets, answers)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        sha_shown = shown(tickets)
        assert sha_shown in c.get(f"/listen/factory/{TID}").text
        d = data(tickets)
        d["questions"][0]["default"] = "seed 2"
        (tickets / TID / "ticket.json").write_text(json.dumps(d), encoding="utf-8")
        r = c.post(f"/listen/factory/{TID}", data={"ticket_sha256": sha_shown,
                                                   "a_q1": "seed 1", "a_q2": "-22 LUFS"},
                   follow_redirects=False)
        assert "changed%20since%20this%20page%20was%20opened" in r.headers["location"]
    assert not answers.exists()


def test_a_refused_ticket_says_why_and_offers_no_answer(tmp_path, tickets, answers, ticket):
    tamper(tickets, "audio")
    with TestClient(app_for(tmp_path, tickets, answers)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        page = c.get(f"/listen/factory/{TID}").text
        assert "This ticket is refused." in page and "changed since the ticket was written" in page
        assert "Send the answers" not in page


def test_his_fallback_inside_the_workshop_works(tmp_path):
    tickets = tmp_path / "stem-factory-dev" / "renders" / "_tickets"
    tickets.mkdir(parents=True)
    answers = tmp_path / "stem-factory-dev" / "renders" / "_answers"
    tid = fake.write(tickets, "lnl-brio-b7-20261204-1700-1")
    b = br.Bridge(tickets, answers)
    assert [t.id for t in b.open_tickets()] == [tid] and b.load(tid).ok
    assert b.answer(tid, shown(tickets, tid), "Producer", "producer", good(tickets, tid)).is_file()


def test_folders_are_settings_with_his_defaults(tmp_path, tickets, answers):
    s = from_dict({}, tmp_path / "data")
    assert s.listening_tickets_dir == Path("~/listening/tickets").expanduser()
    assert s.listening_answers_dir == Path("~/listening/answers").expanduser()
    assert not s.listening_configured
    with pytest.raises(SystemExit, match="factory_desk_dir is retired"):
        from_dict({"factory_desk_dir": "x"}, tmp_path / "data")
    # Named but unreachable (WSL not running): said plainly. Not named: nothing to say.
    with TestClient(app_for(tmp_path, tmp_path / "no-wsl" / "t", answers)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        assert "isn't reachable" in c.get("/listen").text


def test_answered_without_listening_is_flagged_not_blocked(tmp_path, tickets, answers):
    """heard: [] in his file is the signal: nothing is added to his schema. Order Desk shows it
    beside the question while answering, on the answered ticket and in the Listen list. A note
    question with no files is never flagged."""
    tid = fake.write(tickets, "lnl-brio-b7-20261204-1800-1", "all_types")
    with TestClient(app_for(tmp_path, tickets, answers)) as c:
        c.post("/person", data={"name": "Operator", "next": "/orders"})
        page = c.get(f"/listen/factory/{tid}").text
        # Beside each question with files, a warning the page shows when it is answered with
        # nothing played; never for the note question, which has nothing to play.
        for q in ("q1", "q2", "q3", "q4", "q5"):
            assert f'id="nolisten_{q}" hidden' in page, q
        assert 'id="nolisten_q6"' not in page
        assert "Answered without listening: no file has been played for q2" in page
        js = c.get("/static/listening.js").text
        assert 'form.addEventListener("submit", warnAll)' in js and "preventDefault" not in js
        r = c.post(f"/listen/factory/{tid}", data={
            "ticket_sha256": shown(tickets, tid), "a_q1": "seed 1", "a_q2": "-22 LUFS",
            "a_q4": "pass", "a_q5": "keep", "text_q6": "fine",
            "heard_q1": '["audio/HOST_pad_seed1.wav"]', "heard_q4": '["audio/pad_R1.wav"]',
            "heard_q5": '["audio/pulse_R4.wav"]'}, follow_redirects=False)
        assert r.headers["location"] == f"/listen/factory/{tid}"  # Sent: not blocked.
        done = c.get(f"/listen/factory/{tid}").text
        assert "Answered without listening: q2, q3." in done
        assert done.count('<span class="flag">answered without listening</span>') == 2
        listen = c.get("/listen").text
        assert "answered without listening: q2, q3" in listen
    rec = json.loads((answers / f"{tid}.json").read_text(encoding="utf-8"))
    check_answers_schema(rec, data(tickets, tid))  # His schema, nothing added.
    assert {a["id"]: a["heard"] for a in rec["answers"]}["q2"] == []
    assert br.unheard(rec, data(tickets, tid)) == ["q2", "q3"]
    assert br.unheard(rec) == ["q2", "q3", "q6"]  # Without the ticket, q6 can't be told apart.
