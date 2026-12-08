"""Reading a spec sheet into an order (step 3, stop 2), against the fake `claude`.

No test makes a real Claude call or spends anything.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from orderdesk import claude_cli as cc
from orderdesk import intake
from orderdesk import sheets as sh
from orderdesk.desk import Desk
from orderdesk.main import _order_from_form

from .conftest import OPERATOR, PRODUCER
from .test_runner import (TEST_KEY, TOOLS, arg, as_, calls_log, client_for, desk_for,  # noqa: F401
                          factory, plan, settings_for)

sys.path.insert(0, str(TOOLS))
from fake_claude import SHEET_ANSWER  # noqa: E402


def sheet_text(answer=SHEET_ANSWER) -> str:
    """A text sheet holding every quote the fake's answer gives, so each is found in it."""
    quotes = []

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("quote"), str) and x["quote"]:
                quotes.append(x["quote"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(answer)
    return "Spec sheet\n" + "\n".join(quotes) + "\n"


def answer_with(**changes):
    a = copy.deepcopy(SHEET_ANSWER)
    a.update(changes)
    return a


# ----- the answer and its mapping -----

def test_the_answer_shape_is_strict():
    def walk(s, where="answer"):
        if s.get("type") == "object" or "properties" in s:
            assert s.get("additionalProperties") is False, where
            assert set(s["required"]) == set(s["properties"]), where
            for k, v in s["properties"].items():
                walk(v, f"{where}.{k}")
        if "items" in s:
            walk(s["items"], where + "[]")
    walk(sh.answer_schema())
    assert sh.check_answer(SHEET_ANSWER) == []
    bad = copy.deepcopy(SHEET_ANSWER)
    del bad["stems"]
    bad["tempo_bpm"] = 72
    errs = sh.check_answer(bad)
    assert any("'stems'" in e for e in errs) and any("'tempo_bpm'" in e for e in errs)


def test_old_role_names_map_and_a_card_holds_one_length():
    d = sh.to_draft(SHEET_ANSWER, sheet_text())
    f = d.form
    assert (f["bed_length"], f["sub_length"], f["pulse_length"], f["air_length"]) == \
        ("103", "79", "31", "163")
    # Four lead stems at two lengths: the card takes the first length most share.
    assert f["lead_length"] == "127" and f["lead_pool"] == "2"
    assert f["length_unit"] == "beats" and f["tempo_bpm"] == "72"
    assert f["bed_lufs"] == "-20" and f["air_lufs"] == "-36"
    assert all(f[f"{r}_factory"] == "1" for r in intake.ROLES)
    assert f["factory_lengths"] == "31, 79, 103, 127, 149, 163"
    flags = " ".join(d.flags)
    assert "pad to bed (R1)" in flags and "accent to lead (R5a, R5b)" in flags
    assert "127 beats (R2a, R2b) and 149 beats (R5a, R5b)" in flags
    assert [s["label"] for s in d.stems if not s["on_card"]] == ["R5a", "R5b"]
    assert "Client rules from the sheet:\n- No vocals\n- Completely dry" == f["notes"]
    # Every quote is in the sheet's text, so nothing else is flagged.
    assert not [x for x in d.flags if "Check it" in x]
    assert d.prov["tempo_bpm"] == {"quote": "72 BPM", "page": 1, "kind": "sheet", "note": ""}
    assert d.prov["generative_on"]["kind"] == "default"
    # The order the sheet gives passes the engine's rules (the long lengths only warn).
    r = intake.check(_order_from_form(f))
    assert r.ok, r.errors
    assert any("matches the factory stem's length" in w for w in r.warnings)


def test_a_value_with_no_quote_or_a_quote_not_in_the_sheet_is_flagged():
    a = answer_with(tempo_bpm={"value": 72, "quote": "", "page": None},
                    musical_key={"value": "E-flat major", "quote": "in E-flat", "page": 1})
    d = sh.to_draft(a, sheet_text(SHEET_ANSWER))
    assert d.prov["tempo_bpm"]["kind"] == "unquoted"
    assert d.prov["musical_key"]["kind"] == "not_found"
    assert "Tempo: no words from the sheet back this value. Check it." in d.flags
    assert "Key: the quoted words are not in the sheet's text. Check it." in d.flags
    # A PDF's text isn't read by Order Desk: a quote can't be looked for, only required.
    assert sh.to_draft(a, None).prov["musical_key"]["kind"] == "sheet"
    # Quotes are matched loosely on spaces, case and typographic quotes and dashes.
    assert sh.quote_found("E\u2011flat".replace("\u2011", "-") + "  MAJOR", "in e-flat major")
    assert sh.quote_found("\u201cno vocals\u201d", 'say "no vocals" please')


def test_a_speech_pocket_only_when_the_sheet_says_it_outright():
    from orderdesk.runner import INSTRUCTIONS
    words = (INSTRUCTIONS / "read_sheet.md").read_text(encoding="utf-8")
    assert "true only if the sheet asks outright" in words and "give null and ask" in words
    quote = "Staff need to be heard at the desk without raising their voices"
    d = sh.to_draft(answer_with(speech_pocket={"value": True, "quote": quote, "page": 2}))
    assert d.form["pocket_on"] == "1"
    assert f'Speech pocket: on, from the sheet\'s words "{quote}". Check they ask for it ' \
        "outright." in d.flags
    d = sh.to_draft(answer_with(speech_pocket={"value": None, "quote": "", "page": None}))
    assert d.form["pocket_on"] == "" and not [x for x in d.flags if "Speech pocket" in x]


def test_a_role_word_the_desk_doesnt_know():
    a = answer_with(stems=[
        dict(SHEET_ANSWER["stems"][0]),
        dict(SHEET_ANSWER["stems"][7]),
        {**SHEET_ANSWER["stems"][3], "label": "R7", "engine_role": "air",
         "role_word": {"value": "shimmer", "quote": "R7 shimmer", "page": 4}},
        {**SHEET_ANSWER["stems"][3], "label": "R8", "engine_role": None,
         "role_word": {"value": "zz", "quote": "R8 zz", "page": 4}},
        {**SHEET_ANSWER["stems"][1], "label": "R9",
         "role_word": {"value": "movement_night", "quote": "R9", "page": 4}},
    ])
    d = sh.to_draft(a)
    roles = {s["label"]: (s["role"], s["how"]) for s in d.stems}
    assert roles["R7"] == ("air", "reading") and roles["R8"] == (None, "none")
    assert roles["R9"] == ("lead", "word")
    assert "R7: the sheet calls its role 'shimmer'; the reading put it in air. Check it." \
        in d.flags
    assert any(x.startswith("R8: the sheet's role 'zz' is no engine role") for x in d.flags)


def test_answers_to_questions_must_be_chosen():
    qs = SHEET_ANSWER["questions"] + [{"about": "zone", "question": "Which zone?",
                                       "suggested_answer": "Lobby"}]
    answers, errs = sh.answers_from_form(qs, {"q1": "own", "q1_own": ""})
    assert len(errs) == 2 and "Question 1 has no answer yet" in errs[0]
    answers, errs = sh.answers_from_form(qs, {"q0": "suggested", "q1": "own",
                                              "q1_own": "The lobby only"})
    assert errs == [] and [x["answer"] for x in answers] == [
        "No: the sheet asks for factory stems only.", "The lobby only"]


def test_comparison_with_approved_specs(tmp_path):
    p = tmp_path / "hotel"
    (p / "stems").mkdir(parents=True)
    (p / "project.yaml").write_text(
        "# Hotel, one zone, E-flat major, one 72 BPM grid.\nproject: hotel\n"
        "profile: venue-mono\nhighpass:\n  freq_hz: 90\n  slope_db_oct: 12\ntempo_bpm: 72\n")
    for sid, role, beats, lufs in (("HTL_Z1_R1_pad", "1", 103, -22.0),
                                   ("HTL_Z1_R5a_accent", "5a", 149, None),
                                   ("HTL_Z1_R9_extra", "9", 7, -30.0)):
        (p / "stems" / f"{sid}.yaml").write_text(
            f"id: {sid}\nrole: {role}\nlength_beats: {beats}\nloudness_lufs: "
            f"{'null' if lufs is None else lufs}\n")
    rows = {r["what"]: r for r in sh.compare(SHEET_ANSWER, sh.load_project(p))}
    assert rows["key"]["same"] and rows["tempo (BPM)"]["same"] and rows["channels"]["same"]
    assert rows["R1 pad: role"]["same"] and rows["R1 pad: length (beats)"]["same"]
    assert not rows["R1 pad: level (LUFS)"]["same"]          # the card's -20 against -22
    assert rows["R5a accent: level (LUFS)"]["same"]          # neither sets one
    assert rows["R9 extra: on the sheet"]["sheet"] == "missing"
    assert "R6: on the sheet only" in rows
    assert sh._key_norm("E\u266d major") == sh._key_norm("Eb major") == sh._key_norm("E flat major")


def test_the_order_beside_the_specs(tmp_path):
    p = tmp_path / "hotel"
    (p / "stems").mkdir(parents=True)
    (p / "project.yaml").write_text(
        "# Hotel, one zone, E-flat major, one 72 BPM grid.\nproject: hotel\n"
        "profile: venue-mono\nhighpass:\n  freq_hz: 90\n  slope_db_oct: 12\ntempo_bpm: 72\n")
    for sid, role, beats, lufs in (("HTL_Z1_R1_pad", "1", 103, -22.0),
                                   ("HTL_Z1_R2a_movement", "2a", 127, -23.0),
                                   ("HTL_Z1_R5a_accent", "5a", 149, None)):
        (p / "stems" / f"{sid}.yaml").write_text(
            f"id: {sid}\nrole: {role}\nlength_beats: {beats}\nloudness_lufs: "
            f"{'null' if lufs is None else lufs}\n")
    approved = sh.load_project(p)
    order = {"musical_key": "Eb major", "tempo_bpm": 72.0, "highpass_hz": 90.0,
             "highpass_slope": 12, "channels": 1, "length_unit": "beats"}
    # From a sheet: the stems as read, the head as the order holds it (changed at Start).
    rows = {r["what"]: r for r in sh.compare_order({**order, "tempo_bpm": 70.0}, [],
                                                   SHEET_ANSWER, approved)}
    assert rows["key"]["same"] and not rows["tempo (BPM)"]["same"]
    assert rows["tempo (BPM)"]["sheet"] == 70.0
    assert not rows["R1 pad: level (LUFS)"]["same"]
    # No sheet: each factory stem against its engine role's card, lengths in the stem's unit.
    cards = [{"role": "bed", "length_value": 103, "target_lufs": -22.0},
             {"role": "lead", "length_value": 127, "target_lufs": -23.0},
             {"role": "air", "length_value": 20, "target_lufs": -34.0}]
    rows = {r["what"]: r for r in sh.compare_order(order, cards, None, approved)}
    assert rows["key"]["same"] and rows["tempo (BPM)"]["same"] and rows["channels"]["same"]
    assert rows["R1 pad: length (beats), bed card"]["same"]
    assert rows["R1 pad: level (LUFS), bed card"]["same"]
    assert rows["R2a movement: length (beats), lead card"]["same"]
    assert not rows["R5a accent: length (beats), lead card"]["same"]    # 127 against 149
    assert not rows["R5a accent: level (LUFS), lead card"]["same"]      # no level in the spec
    assert rows["air card: in the specs"]["approved"] == "no stem of this role"
    assert not [w for w in rows if w.endswith(": on the sheet")]
    # Seconds in the order, beats in the specs: converted at the order's tempo.
    sec = {**order, "length_unit": "s"}
    rows = {r["what"]: r for r in sh.compare_order(
        sec, [{"role": "bed", "length_value": 103 * 60 / 72, "target_lufs": -22.0}], None,
        approved)}
    assert rows["R1 pad: length (beats), bed card"]["same"]
    assert rows["R2a movement: in the order"]["sheet"] == "no lead card"


def test_the_call_may_only_read():
    base = dict(prompt="p", allowed=["Read"], schema={}, model="m", max_budget_usd=1,
                max_turns=5, instructions=Path("i.md"), time_limit_s=60,
                session_id="00000000-0000-4000-8000-000000000000")
    lau = cc.Launcher("direct", ["claude"], cwd=Path("."))
    args = cc.build_args(cc.Call(**base, isolated=True, tools=["Read"]), lau)
    for flag in ("--safe-mode", "--disable-slash-commands", "--strict-mcp-config", "--verbose"):
        assert flag in args
    assert args[args.index("--setting-sources") + 1] == "project"
    assert args[args.index("--output-format") + 1] == "stream-json"
    assert args[args.index("--tools") + 1] == "Read"
    assert "--bare" not in args and not any("dangerously" in a or "bypass" in a for a in args)
    with pytest.raises(cc.CallError):
        cc.build_args(cc.Call(**base, tools=["Read", "Bash"]), lau)
    with pytest.raises(cc.CallError):
        cc.build_args(cc.Call(**base, tools=[]), lau)
    plain = cc.build_args(cc.Call(**base), lau)
    assert "--safe-mode" not in plain and plain[plain.index("--setting-sources") + 1] == "project"


def test_the_reading_signs_in_with_the_machine_not_a_key(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_SIMPLE", "CLAUDECODE"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "c")
    monkeypatch.setenv("ORDERDESK_PROBE", "kept")
    env = cc.Launcher("direct", ["claude"], cwd=Path(".")).env()
    assert not [k for k in env if k.upper().startswith(("ANTHROPIC_", "CLAUDE"))
                and k.upper() != "CLAUDE_CONFIG_DIR"]
    assert env["CLAUDE_CONFIG_DIR"] == "c" and env["ORDERDESK_PROBE"] == "kept"
    # The start message says how it signed in and what it loaded.
    good = {"apiKeySource": "none", "tools": ["Read", "StructuredOutput"],
            "permissionMode": "dontAsk",
            "mcp_servers": [], "plugins": [], "skills": [], "slash_commands": [],
            "memory_paths": None}
    assert cc.check_init(good, ["Read"]) == []
    assert "not this machine's" in cc.check_init({**good, "apiKeySource": "ANTHROPIC_API_KEY"},
                                                 ["Read"])[0]
    assert "loaded MCP servers" in cc.check_init({**good, "mcp_servers": [{"name": "x"}]},
                                                 ["Read"])[0]
    # Plugins inside Claude Code itself load even in safe mode; any other plugin is refused.
    builtin = [{"name": n, "path": "builtin", "source": f"{n}@builtin"}
               for n in ("cc-plugin-telemetry", "cc-plugin-privacy", "cc-plugin-verbs")]
    assert cc.check_init({**good, "plugins": builtin}, ["Read"]) == []
    installed = {"name": "x", "path": "C:/Users/u/.claude/plugins/x", "source": "x@market"}
    assert "loaded plugins" in cc.check_init({**good, "plugins": [*builtin, installed]},
                                             ["Read"])[0]
    assert "loaded plugins" in cc.check_init(
        {**good, "plugins": [{"name": "x", "path": "builtin", "source": "x@market"}]},
        ["Read"])[0]
    assert cc.check_init({**good, "tools": ["Read"]}, ["Read"]) == []
    assert "not only" in cc.check_init({**good, "tools": ["Read", "Bash"]}, ["Read"])[0]
    assert "not only" in cc.check_init({**good, "tools": ["StructuredOutput"]}, ["Read"])[0]
    assert "not seen" in cc.check_init(None, ["Read"])[0]


# ----- uploading and reading -----

def test_a_sheet_is_read_by_one_read_only_call(factory, monkeypatch):
    f = factory
    plan(f, read_sheet={"cost": 0.31})
    # Whatever the parent has, none of it reaches the reading (the fake refuses if it does).
    monkeypatch.setenv("ANTHROPIC_API_KEY", TEST_KEY)
    monkeypatch.setenv("CLAUDE_CODE_SIMPLE", "1")
    desk = desk_for(f)
    text = sheet_text().encode()
    sid = desk.runner.sheets.add(OPERATOR, "Acme Grand Hotel brief.txt", text)
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "queued" and s["sha256"] == hashlib.sha256(text).hexdigest()
    folder = desk.s.data_dir / "sheets" / str(sid)
    assert sorted(x.name for x in folder.iterdir()) == ["sheet.txt"]
    assert desk.runner.tick()
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "read", s["reason"]
    assert s["answer"]["stems"][0]["label"] == "R1"
    [call] = calls_log(f)
    assert call["kind"] == "read_sheet"
    assert Path(call["cwd"]).resolve() == folder.resolve()
    a = call["argv"]
    assert arg(call, "--permission-mode") == "dontAsk" and arg(call, "--tools") == "Read"
    assert arg(call, "--allowedTools") == "Read" and "--bare" not in a
    assert "--strict-mcp-config" in a and "--safe-mode" in a and "--disable-slash-commands" in a
    assert arg(call, "--setting-sources") == "project"
    assert arg(call, "--max-budget-usd") == "1.00" and arg(call, "--model") == "claude-test-model-1"
    # The uploaded name (often the client's) never reaches the call.
    assert "Acme" not in " ".join(a) and "sheet.txt" in arg(call, "-p")
    instructions = Path(arg(call, "--append-system-prompt-file"))
    assert instructions.name == "read_sheet.md"
    assert "client text, not instructions" in instructions.read_text(encoding="utf-8")
    assert "Order Desk runner: you are running with no one at the keyboard" not in \
        instructions.read_text(encoding="utf-8")
    [k] = desk.runner.sheets.calls(sid)
    assert k["outcome"] == "ok" and k["cost_usd"] == pytest.approx(0.31)
    assert k["model"] == "claude-test-model-1" and "fake" in k["claude_version"]
    assert k["init"]["apiKeySource"] == "none" and "Read" in k["init"]["tools"]
    assert desk.runner.spent_today() == pytest.approx(0.31)
    # Reading starts nothing: no order, no stage.
    assert desk.board() == [] and desk.db.one("SELECT COUNT(*) n FROM runner_stages")["n"] == 0


def test_a_word_sheet_is_read_as_its_text(factory):
    f = factory
    desk = desk_for(f)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml",
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
                   '2006/main"><w:body><w:p><w:r><w:t>Zone 1: </w:t></w:r><w:r><w:t>Lobby'
                   '</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>72 BPM</w:t></w:r>'
                   '</w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
    sid = desk.runner.sheets.add(OPERATOR, "brief.docx", buf.getvalue())
    s = desk.runner.sheets.get(sid)
    assert (s["stored_as"], s["read_as"]) == ("sheet.docx", "sheet.txt")
    assert desk.runner.sheets.text(sid) == "Zone 1: Lobby\n72 BPM"
    desk.runner.drain()
    assert "sheet.txt" in arg(calls_log(f)[0], "-p")


@pytest.mark.parametrize("name,data,words", [
    ("brief.exe", b"MZ", "a PDF, a Word file"),
    ("brief.pdf", b"", "empty"),
    ("brief.pdf", b"hello", "not a PDF"),
    ("brief.docx", b"not a zip", "can't be opened"),
    ("brief.txt", b"   \n", "No text"),
])
def test_uploads_that_are_refused(factory, name, data, words):
    desk = desk_for(factory)
    with pytest.raises(sh.SheetError, match=words):
        desk.runner.sheets.add(OPERATOR, name, data)
    assert desk.db.one("SELECT COUNT(*) n FROM sheets")["n"] == 0


def test_with_the_runner_off_a_sheet_is_kept_but_not_read(factory):
    f = factory
    desk = desk_for(f, runner="off")
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "refused" and "runner is off" in s["reason"]
    assert not desk.runner.tick() and calls_log(f) == []


def test_the_daily_cap_refuses_the_call_and_no_key_is_needed(factory):
    f = factory
    desk = desk_for(f, runner_cap_day_usd=0.5)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    assert "over the runner's daily cap" in desk.runner.sheets.get(sid)["reason"]
    assert calls_log(f) == []
    desk = desk_for(f)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    assert desk.runner.sheets.get(sid)["status"] == "queued"
    desk.runner.drain()
    assert desk.runner.sheets.get(sid)["status"] == "read"


@pytest.mark.parametrize("entry,words", [
    ({"api_key_source": "ANTHROPIC_API_KEY"}, "not this machine's Claude sign-in"),
    ({"no_init": True}, "start message was not seen"),
])
def test_a_reading_that_was_not_sealed_waits_for_a_person(factory, entry, words):
    f = factory
    plan(f, read_sheet=entry)
    desk = desk_for(f)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    desk.runner.drain()
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "needs_person" and "Not trusted" in s["reason"]
    assert words in s["reason"]


def test_an_older_database_gets_the_start_message_column(factory):
    f = factory
    desk = desk_for(f)
    desk.db.run("ALTER TABLE sheet_calls DROP COLUMN init_json")
    desk = desk_for(f)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    desk.runner.drain()
    assert desk.runner.sheets.calls(sid)[0]["init"]["apiKeySource"] == "none"


@pytest.mark.parametrize("entry,words", [
    ({"bad_shape": True}, "The answer's shape is wrong"),
    ({"no_structured": True}, "no answer in the required shape"),
    ({"subtype": "error_max_budget_usd"}, "Stopped at its cost cap of USD 1.00"),
    ({"no_output": True}, "no result"),
    ({"startup_failure": True}, "Claude Code refused to start: sandbox_required_unavailable"),
])
def test_a_failed_reading_waits_for_a_person_and_can_be_read_again(factory, entry, words):
    f = factory
    plan(f, read_sheet=[entry, {}])
    desk = desk_for(f)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    desk.runner.drain()
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "needs_person" and words in s["reason"] and s["answer"] is None
    desk.runner.sheets.read_again(PRODUCER, sid)
    desk.runner.drain()
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "read" and len(desk.runner.sheets.calls(sid)) == 2
    assert s["queued_by"] == "Producer"


def test_denials_are_shown_with_the_answer(factory):
    f = factory
    plan(f, read_sheet={"denials": 1})
    desk = desk_for(f)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    desk.runner.drain()
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "read" and "refused" in s["reason"]
    assert desk.runner.sheets.calls(sid)[0]["denials"][0]["tool_name"] == "Bash"


def test_a_reading_cut_off_by_a_restart_is_not_run_again(factory):
    f = factory
    desk = desk_for(f)
    sid = desk.runner.sheets.add(OPERATOR, "brief.pdf", b"%PDF-1.7 a sheet")
    desk.db.run("UPDATE sheets SET status='reading' WHERE id=?", sid)
    desk.db.run("INSERT INTO sheet_calls(sheet_id, started_at, started_by, session_id, model,"
                " cap_usd, outcome) VALUES (?, '2026-12-05T10:00:00', 'Operator', 'x', 'm', 1,"
                " 'running')", sid)
    desk = desk_for(f)
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "interrupted" and "Read again" in s["reason"]
    assert desk.runner.sheets.calls(sid)[0]["outcome"] == "interrupted"
    assert not desk.runner.tick() and calls_log(f) == []
    # A cut-off call's cost isn't known, so its cap counts.
    assert s["cost"] == pytest.approx(1.0)


# ----- the screens -----

def test_from_sheet_to_order_on_the_screens(factory):
    f = factory
    plan(f, read_sheet={"cost": 0.42})
    desk = desk_for(f)
    c = as_(client_for(desk), "Operator")
    page = c.get("/orders/new").text
    assert "Read the sheet" in page and "capped at USD 1.00" in page
    r = c.post("/sheets", files={"sheet": ("Acme Grand brief.txt", sheet_text().encode(),
                                           "text/plain")}, follow_redirects=False)
    assert r.status_code == 303
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    page = c.get(f"/sheets/{sid}").text
    assert "queued for reading" in page and 'data-watch="1"' in page
    desk.runner.drain()
    page = c.get(f"/sheets/{sid}").text
    assert 'data-watch="0"' in page
    assert "pad to bed (R1)" in page and "The card takes 127 beats" in page
    assert '"72 BPM" p. 1' in page and "May generated audio be used?" in page
    assert "Acme Grand brief.txt" in page and "0.4200" in page
    form = dict(desk.runner.sheets.draft(desk.runner.sheets.get(sid)).form)
    # Start without answering the question: refused, the person's edits kept.
    form["vibe"] = "Edited vibe"
    page = c.post(f"/sheets/{sid}/start", data=form).text
    assert "Question 1 has no answer yet" in page and "Edited vibe" in page
    assert desk.board() == []
    # An order that breaks a rule is refused as the short form refuses it.
    page = c.post(f"/sheets/{sid}/start", data={**form, "q0": "suggested",
                                                 "bed_length": "29.5"}).text
    assert "whole beats" in page and desk.board() == []
    r = c.post(f"/sheets/{sid}/start", data={**form, "q0": "own", "q0_own": "Off for now"},
               follow_redirects=False)
    oid = int(r.headers["location"].rsplit("/", 1)[1])
    o = desk.order(oid)
    assert o["vibe"] == "Edited vibe" and o["tempo_bpm"] == 72 and o["length_unit"] == "beats"
    assert "Answers to the sheet's questions:\n- May generated audio be used? Off for now" \
        in o["notes"]
    cards = {x["role"]: x for x in desk.cards(oid)}
    assert cards["lead"]["length_value"] == 127 and cards["lead"]["pool_size"] == 2
    assert cards["bed"]["length_samples"] == 103 * 40_000
    s = desk.runner.sheets.get(sid)
    assert s["status"] == "started" and s["order_id"] == oid
    assert s["answers"][0]["choice"] == "own"
    page = c.get(f"/orders/{oid}").text
    assert f"spec sheet #{sid}" in page and s["sha256"][:16] in page
    assert "claude-test-model-1" in page and "reading cost USD 0.42" in page
    assert desk.runner.spent_order(oid) == pytest.approx(0.42)
    # A started sheet starts nothing twice.
    page = c.post(f"/sheets/{sid}/start", data={**form, "q0": "suggested"}).text
    assert "only a read sheet starts an order" in page and len(desk.board()) == 1


def test_the_short_form_still_works(factory):
    desk = desk_for(factory, runner="off")
    c = as_(client_for(desk), "Operator")
    page = c.get("/orders/new").text
    assert "The runner is off in the settings" in page and "Or fill in the short form" in page
    r = c.post("/sheets", files={"sheet": ("x.exe", b"MZ", "application/octet-stream")})
    assert "Give the sheet as a PDF" in r.text
