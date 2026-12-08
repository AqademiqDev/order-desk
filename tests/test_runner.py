"""The runner (step 3, stop 1), against a fake `claude` and the fake factory session.

No test makes a real Claude call or spends anything: the runner's command is
tools/fake_claude.py, which answers like `claude -p` and works in a fake workshop (a git
repo in a temporary folder).
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from orderdesk import bridge as br
from orderdesk import claude_cli as cc
from orderdesk import runner as rn
from orderdesk.desk import Desk
from orderdesk.settings import from_dict

from .conftest import OPERATOR, PRODUCER, lobby_order

TOOLS = Path(__file__).resolve().parent.parent / "tools"
FAKE = TOOLS / "fake_claude.py"
TEST_KEY = "sk-ant-test-0000-not-a-real-key-7f3a9c2e"
PROJECT = "lobby"


def git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@invalid",
                           *args], cwd=ws, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def factory(tmp_path, monkeypatch):
    ws = tmp_path / "stem-factory-dev"
    (ws / "projects" / PROJECT / "brief").mkdir(parents=True)
    (ws / "projects" / PROJECT / "brief" / "brief.txt").write_text("A lobby.\n")
    (ws / ".factory-mode").write_text("make\n")
    (ws / "CLAUDE.md").write_text("# The fake factory's rules\n")
    git(ws, "init", "-q")
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "-m", "start")
    f = SimpleNamespace(ws=ws, tickets=tmp_path / "listening" / "tickets",
                        answers=tmp_path / "listening" / "answers",
                        state=tmp_path / "fake-state", plan=tmp_path / "plan.json",
                        data=tmp_path / "data")
    f.tickets.mkdir(parents=True)
    f.answers.mkdir(parents=True)
    f.plan.write_text("{}")
    monkeypatch.setenv("FAKE_CLAUDE_STATE", str(f.state))
    monkeypatch.setenv("FAKE_CLAUDE_PLAN", str(f.plan))
    monkeypatch.setenv("FAKE_TICKETS_DIR", str(f.tickets))
    monkeypatch.setenv("FAKE_ANSWERS_DIR", str(f.answers))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # Where the fake keeps its session records, as the real one keeps them in ~/.claude. A
    # short folder: a record's path holds the workshop's whole path, and Windows paths stop at
    # 260 characters.
    with tempfile.TemporaryDirectory(prefix="cc", ignore_cleanup_errors=True) as cfg:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", cfg)
        yield f


def settings_for(f, **over):
    raw = {"generator": "fake", "splitter": "fake",
           "people": [{"name": "Producer", "role": "producer"},
                      {"name": "Operator", "role": "operator"}],
           "runner": "direct", "runner_claude": [sys.executable, str(FAKE)],
           "factory_workshop_dir": str(f.ws),
           "listening_tickets_dir": str(f.tickets), "listening_answers_dir": str(f.answers),
           "runner_model": "claude-test-model-1",
           "runner_stop_grace_s": 2}
    raw.update(over)
    return from_dict(raw, f.data)


def desk_for(f, **over) -> Desk:
    return Desk(settings_for(f, **over))


def plan(f, **kinds):
    f.plan.write_text(json.dumps(kinds))


def calls_log(f) -> list[dict]:
    p = f.state / "calls.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def arg(call: dict, flag: str) -> str | None:
    a = call["argv"]
    return a[a.index(flag) + 1] if flag in a else None


def stage_of(desk, oid, kind, stem="", round_=None) -> dict:
    for s in desk.runner.stages(oid):
        if s["kind"] == kind and s["stem_id"] == stem and (round_ is None
                                                            or s["round"] == round_):
            return s
    raise AssertionError(f"no {kind} {stem}")


def producer_moves_drafts(f) -> None:
    """What the producer does by hand between the stages (workflow G, step 4)."""
    src = f.ws / "drafts" / PROJECT
    dst = f.ws / "projects" / PROJECT
    shutil.copy(src / "project.yaml", dst / "project.yaml")
    shutil.copytree(src / "stems", dst / "stems", dirs_exist_ok=True)
    git(f.ws, "add", "projects")
    git(f.ws, "commit", "-q", "-m", "specs in place")


def to_make(desk, f, stems=("bed-a", "sub-a"), make=True) -> int:
    """An order with its factory lane taken up to "Make overnight"."""
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    desk.runner.drain()
    st = stage_of(desk, oid, "draft_specs")
    assert st["status"] == "done", st["reason"]
    if make:
        producer_moves_drafts(f)
        desk.runner.make_overnight(PRODUCER, stage_of(desk, oid, "specs_in_place")["id"],
                                   list(stems))
    return oid


def answer(f, tid: str) -> None:
    t = br.Bridge(f.tickets, f.answers).load(tid)
    br.Bridge(f.tickets, f.answers).answer(
        tid, t.sha256, "Producer", "producer",
        {"q1": {"answer": "seed 1", "heard": ["audio/HOST_pad_seed1.wav",
                                              "audio/HOST_zone_mix.wav"]},
         "q2": {"answer": "-22 LUFS", "heard": ["audio/HOST_pad_levels.wav"]}})


# ----- the whole lane -----

def test_an_order_runs_through_every_stage(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f)
    draft_call = calls_log(f)[0]
    assert draft_call["kind"] == "draft_specs" and draft_call["cwd"] == str(f.ws)
    specs = stage_of(desk, oid, "specs_in_place")
    assert specs["status"] == "done" and specs["done_by"] == "Producer"

    desk.runner.drain()
    bed, sub = stage_of(desk, oid, "make_stem", "bed-a"), stage_of(desk, oid, "make_stem",
                                                                    "sub-a")
    assert bed["status"] == sub["status"] == "needs_ear"
    assert desk.heavy_max_seen == 1          # make stages took the heavy lock, one at a time
    for st in (bed, sub):
        (tid,) = st["tickets"]
        assert br.Bridge(f.tickets, f.answers).load(tid).ok
        assert git(f.ws, "cat-file", "-t", st["result"]["commits"][0]) == "commit"

    # One answers file: one read stage for that stem only, in the make session, once.
    answer(f, bed["tickets"][0])
    desk.runner.drain()
    desk.runner.drain()
    read = stage_of(desk, oid, "read_answers", "bed-a")
    assert read["status"] == "done" and read["ticket_id"] == bed["tickets"][0]
    assert stage_of(desk, oid, "make_stem", "bed-a")["status"] == "answered"
    assert stage_of(desk, oid, "make_stem", "sub-a")["status"] == "needs_ear"
    reads = [c for c in calls_log(f) if c["kind"] == "read_answers"]
    assert len(reads) == 1
    assert arg(reads[0], "--resume") == bed["session_id"] and "--session-id" not in reads[0]["argv"]
    assert arg(reads[0], "-p") == f"answers ready: {bed['tickets'][0]}"
    assert (f.ws / "drafts" / PROJECT / "picks" / "bed-a.yaml").is_file()

    # The resumed session reported its whole cost (0.50); only the 0.25 it added counts.
    (rc,) = desk.runner.calls(read["id"])
    assert rc["cost_reported_usd"] == pytest.approx(0.5) and rc["cost_usd"] == pytest.approx(0.25)
    assert desk.runner.spent_order(oid) == pytest.approx(1.0)   # draft, two makes, one read
    assert desk.runner.summary(oid)["waiting"] == "1 factory ticket for ears"


def test_the_command_keeps_the_contract(factory):
    f = factory
    desk = desk_for(f)
    to_make(desk, f, stems=["bed-a"])
    desk.runner.drain()
    for c in calls_log(f):
        a = c["argv"]
        assert arg(c, "--permission-mode") == "dontAsk"
        assert not any("dangerously" in x or "bypass" in x.lower() for x in a)
        assert arg(c, "--model") == "claude-test-model-1"
        assert arg(c, "--output-format") == "stream-json" and "--verbose" in a
        # The workshop's own settings and CLAUDE.md, not the user's; never --bare or safe mode.
        assert arg(c, "--setting-sources") == "project"
        assert "--bare" not in a and "--safe-mode" not in a
        # Nothing of the user's or the account's: no MCP servers (claude.ai connectors
        # included), no skills, only the stage tools, no auto-memory, no outside CLAUDE.md.
        assert "--strict-mcp-config" in a and "--disable-slash-commands" in a
        assert arg(c, "--tools") == "Read,Glob,Grep,Write,Edit,Bash"
        st = json.loads(arg(c, "--settings"))
        assert st["autoMemoryEnabled"] is False and "/home/*/.claude/**" in st["claudeMdExcludes"]
        assert "WebFetch" in arg(c, "--disallowedTools")
        assert "Bash(git push *)" in arg(c, "--disallowedTools")
        assert json.loads(arg(c, "--json-schema"))["properties"]["stage"]["enum"] == [c["kind"]]
        assert float(arg(c, "--max-budget-usd")) == rn.DEFAULT_CAPS[c["kind"]]
        assert not cc.check_allow_list(arg(c, "--allowedTools").split(","))
        assert Path(arg(c, "--append-system-prompt-file")).read_text(encoding="utf-8")\
            .startswith("# Order Desk runner")
    calls = desk.db.all("SELECT * FROM runner_calls")
    assert {r["model"] for r in calls} == {"claude-test-model-1"}
    assert all(json.loads(r["init_json"])["apiKeySource"] == "none" for r in calls)
    # Each call's CLAUDE.md files, from its session record: the workshop's own only.
    assert {tuple(json.loads(r["init_json"])["claude_md_files"]) for r in calls} == {
        (str((f.ws / "CLAUDE.md").resolve()),)}
    assert all(r["claude_version"] == "2.0.0 (Claude Code, fake)" for r in calls)


def test_a_change_answer_starts_a_new_round_in_a_new_session(factory):
    f = factory
    plan(f, read_answers={"status": "change"})
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    desk.runner.drain()
    first = stage_of(desk, oid, "make_stem", "bed-a", 1)
    answer(f, first["tickets"][0])
    desk.runner.drain()
    second = stage_of(desk, oid, "make_stem", "bed-a", 2)
    assert second["status"] == "needs_ear" and second["ticket_id"] == first["tickets"][0]
    assert second["session_id"] != first["session_id"]
    last = calls_log(f)[-1]
    assert arg(last, "--session-id") == second["session_id"]
    assert first["tickets"][0] in arg(last, "-p") and "round 2" in arg(last, "-p")


# ----- crashes and stops -----

def test_a_crash_mid_stage_leaves_it_interrupted_and_nothing_reruns(factory):
    f = factory
    plan(f, make_stem=[{"status": "blocked"}, {"status": "needs_ear"}])
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    desk.runner.drain()
    st = stage_of(desk, oid, "make_stem", "bed-a")
    assert st["status"] == "blocked"
    session = st["session_id"]
    # What a crash leaves: the stage running, its call started and never finished.
    with desk.db.conn() as c:
        c.execute("UPDATE runner_stages SET status='running' WHERE id=?", (st["id"],))
        c.execute("INSERT INTO runner_calls(stage_id, started_at, started_by, session_id,"
                  " resumed, model, cap_usd, outcome) VALUES (?, '2026-12-05T01:00:00+00:00',"
                  " 'runner', ?, 1, 'claude-test-model-1', 3.0, 'running')",
                  (st["id"], session))
    n = len(calls_log(f))

    desk = desk_for(f)                                   # Order Desk starts again
    st = desk.runner.stage(st["id"])
    assert st["status"] == "interrupted" and "Not run again on its own" in st["reason"]
    assert desk.runner.calls(st["id"])[-1]["outcome"] == "interrupted"
    # Its cost is unknown, so it counts as its cap: 0.25 draft + 0.25 make + 3.00.
    assert desk.runner.spent_order(oid) == pytest.approx(3.5)
    desk.runner.drain()
    assert len(calls_log(f)) == n and desk.runner.stage(st["id"])["status"] == "interrupted"

    with pytest.raises(rn.RunnerError, match="producer"):
        desk.runner.retry(OPERATOR, st["id"], "resume")
    desk.runner.retry(PRODUCER, st["id"], "resume")
    desk.runner.drain()
    last = calls_log(f)[-1]
    assert arg(last, "--resume") == session and "--session-id" not in last["argv"]
    # Told that what was refused before may be allowed now (a resumed session does not try
    # again on its own: draft specs, 7 Dec 2026).
    assert "if a step was refused before, try it once more" in arg(last, "-p")
    assert "try it once more" not in arg(calls_log(f)[0], "-p")
    assert desk.runner.stage(st["id"])["status"] == "needs_ear"
    assert desk.runner.calls(st["id"])[-1]["started_by"] == "Producer"


@pytest.mark.parametrize("extra", [{}, {"no_record": True}])
def test_order_desk_stopping_mid_call_leaves_it_interrupted(factory, extra):
    # Cut off before its session record is there, it is still "interrupted", not "not trusted".
    f = factory
    plan(f, make_stem={"sleep": 60, **extra})
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    sid = stage_of(desk, oid, "make_stem", "bed-a")["id"]
    t0 = time.monotonic()
    desk.runner.start()
    while desk.runner.stage(sid)["status"] != "running" or not desk.runner.calls(sid) \
            or desk.runner.calls(sid)[-1]["pid"] is None:
        assert time.monotonic() - t0 < 30
        time.sleep(0.1)
    desk.runner.stop()
    assert time.monotonic() - t0 < 30                  # stopped, not waited out
    st = desk.runner.stage(sid)
    assert st["status"] == "interrupted"
    assert desk.runner.calls(sid)[-1]["outcome"] == "interrupted"
    desk2 = desk_for(f)
    desk2.runner.drain()
    assert desk2.runner.stage(sid)["status"] == "interrupted"


def test_a_call_past_its_time_limit_is_stopped(factory):
    f = factory
    plan(f, make_stem={"sleep": 60})
    desk = desk_for(f, runner_time_limits_min={"make_stem": 0.03})
    oid = to_make(desk, f, stems=["bed-a"])
    t0 = time.monotonic()
    desk.runner.drain()
    assert time.monotonic() - t0 < 20
    st = stage_of(desk, oid, "make_stem", "bed-a")
    assert st["status"] == "needs_person" and "time limit" in st["reason"]
    assert desk.runner.calls(st["id"])[-1]["outcome"] == "time_limit"


# ----- results are checked, not trusted -----

@pytest.mark.parametrize("entry, words", [
    ({"no_structured": True}, "agreed shape"),
    ({"wrong_stage": True}, "agreed shape"),
    ({"subtype": "error_max_budget_usd"}, "cost cap of USD 3.00"),
    ({"subtype": "error_max_turns"}, "turn limit of 200"),
    ({"subtype": "error_during_execution"}, "ended in an error"),
    ({"denials": 2}, "2 tool calls were refused (Bash)"),
    ({"bad_commit": True}, "commit 0000000000000000000000000000000000000000"),
    ({"missing_file": True}, "file generators/nowhere.py"),
    ({"no_ticket": True}, "no listening ticket was written"),
    ({"no_output": True}, "without a result"),
    ({"status": "blocked"}, "design renders"),
    ({"status": "spec_issue"}, "spec has a problem"),
])
def test_a_result_that_does_not_hold_up_waits_for_a_person(factory, entry, words):
    f = factory
    plan(f, make_stem=entry)
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    desk.runner.drain()
    st = stage_of(desk, oid, "make_stem", "bed-a")
    assert st["status"] in rn.RETRYABLE and words in st["reason"], st["reason"]
    assert desk.runner.summary(oid)["person"]


def test_refused_tool_calls_are_kept_for_the_stage_page(factory):
    f = factory
    plan(f, make_stem={"denials": 1})
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    desk.runner.drain()
    st = stage_of(desk, oid, "make_stem", "bed-a")
    (d,) = desk.runner.calls(st["id"])[-1]["denials"]
    assert d["tool_name"] == "Bash" and d["tool_input"]["command"] == "rm -rf renders"


# ----- safety before every call -----

@pytest.mark.parametrize("mode, words", [
    ("production", "says it is production"),
    ("build", "needs 'make'"),
    ("", "mode 'none'"),
])
def test_the_wrong_mode_is_refused_before_any_call(factory, mode, words):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    if mode:
        (f.ws / ".factory-mode").write_text(mode + "\n")
    else:
        (f.ws / ".factory-mode").rename(f.ws / ".factory-mode-gone")
    n = len(calls_log(f))
    desk.runner.drain()
    st = stage_of(desk, oid, "make_stem", "bed-a")
    assert st["status"] == "refused" and words in st["reason"]
    assert len(calls_log(f)) == n


def test_drafting_specs_needs_make_mode_too(factory):
    # Catalogue orders only: build mode is the producer's own, for new instruments.
    f = factory
    (f.ws / ".factory-mode").write_text("build\n")
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    desk.runner.drain()
    st = stage_of(desk, oid, "draft_specs")
    assert st["status"] == "refused" and "needs 'make'" in st["reason"], st["reason"]
    assert calls_log(f) == []


def test_drafting_may_commit_its_drafts_and_its_status_line():
    allowed = rn.Runner.allow_list(None, "draft_specs", "lobby")
    for a in ("Edit(./drafts/lobby/**)", "Edit(./docs/STATUS.md)", "Bash(git add drafts/lobby/*)",
              "Bash(git add docs/STATUS.md)", "Bash(git commit *)"):
        assert a in allowed, a
    assert not [a for a in allowed if "projects" in a or a.startswith("Bash(git rm")]
    assert not cc.check_allow_list(allowed)


def test_a_ticket_stage_may_write_its_ticket_and_nothing_else_outside_the_workshop():
    t = "/home/r/listening/tickets"
    for kind in rn.TICKET_KINDS:
        allowed = rn.Runner.allow_list(None, kind, PROJECT, "bed-a", t)
        for a in ("Edit(//home/r/listening/tickets/.tmp-*/**)", f"Bash(mkdir -p {t}/.tmp-*)",
                  f"Bash(cp renders/{PROJECT}/* {t}/.tmp-*)", f"Bash(mv {t}/.tmp-* {t}/*)",
                  "Bash(sha256sum *)", f"Bash(df -k {t})"):
            assert a in allowed, (kind, a)
        assert not cc.check_allow_list(allowed), kind
    # No folder named: no ticket rules; drafting never gets them.
    assert not [a for a in rn.Runner.allow_list(None, "make_stem", PROJECT, "bed-a")
                if "listening" in a or a.startswith("Bash(mv")]
    assert not [a for a in rn.Runner.allow_list(None, "draft_specs", PROJECT, "", t)
                if "listening" in a]
    # The sandbox: the workshop's own, plus the tickets folder, and only a plain folder that
    # does not hold the workshop.
    where = "/home/r/stem-factory-dev"
    st = cc.workshop_settings(where, [t])
    assert st["sandbox"]["filesystem"] == {"allowWrite": [t]}
    # The switches as strict as the factory's own, whatever the merge.
    assert {k: st["sandbox"][k] for k in cc.SANDBOX_STRICT} == {
        "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
        "autoAllowBashIfSandboxed": False}
    assert "sandbox" not in cc.workshop_settings(where)
    assert cc.check_write_dir(t, where) == []
    assert cc.check_write_dir("C:/Users/r/listening/tickets", "C:/Users/r/ws") == []
    for bad in ("/", "/home", "/home/r", "listening/tickets", "~/listening/tickets",
                "/home/r/listening/*", "/home/r/../r/listening", where, "/home/r/stem-factory-dev/.."):
        assert cc.check_write_dir(bad, where), bad
    with pytest.raises(cc.CallError):
        cc.workshop_settings(where, ["/home"])
    base = dict(prompt="p", allowed=["Read"], schema={}, model="m", max_budget_usd=1,
                max_turns=1, instructions=Path("D:/od/data/runner/make_stem.md"),
                time_limit_s=1, session_id="00000000-0000-4000-8000-000000000000")
    lau = cc.Launcher("wsl", ["claude"], distro="Ubuntu", wsl_cwd=where)
    args = cc.build_args(cc.Call(**base, write_dirs=[t]), lau)
    assert json.loads(args[args.index("--settings") + 1])["sandbox"]["filesystem"][
        "allowWrite"] == [t]
    with pytest.raises(cc.CallError):          # the sheet reading writes nowhere
        cc.build_args(cc.Call(**base, isolated=True, tools=["Read"], write_dirs=[t]), lau)
    # The tickets folder is a working folder of the session too (--add-dir), so commands may
    # read it; nothing else is added, the answers folder included.
    assert [args[i + 1] for i, x in enumerate(args) if x == "--add-dir"] == [t]
    assert "--add-dir" not in cc.build_args(cc.Call(**base), lau)


def test_the_allow_lists_name_no_write_rule_and_each_stage_its_own_files():
    t = "/home/r/listening/tickets"
    lists = {k: rn.Runner.allow_list(None, k, PROJECT, "bed-a", t) for k in rn.RUNNER_KINDS}
    # Claude Code never matches Write(path) rules; Edit(path) rules cover the Write tool.
    assert not [a for v in lists.values() for a in v if a.startswith("Write")]
    assert "Edit(./docs/STATUS.md)" in lists["make_stem"]
    assert f"Edit(./generators/{PROJECT}/**)" in lists["make_stem"]
    # Read answers writes the picks file beside the stem's reports, and its STATUS line.
    ra = lists["read_answers"]
    for a in (f"Edit(./reports/{PROJECT}/**)", f"Edit(./drafts/{PROJECT}/**)",
              "Edit(./docs/STATUS.md)"):
        assert a in ra, a
    assert not [a for a in ra if "generators" in a or a.startswith("Bash(git")
                and not a.startswith(("Bash(git status", "Bash(git log", "Bash(git diff"))]
    for k, v in lists.items():
        assert not cc.check_allow_list(v), k
        assert not [a for a in v if "projects" in a or "rm " in a], k


def test_a_factory_stem_id_keeps_its_case(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, make=False)
    producer_moves_drafts(f)
    (f.ws / "projects" / PROJECT / "stems" / "LNG_Z1_R1_pad.yaml").write_text(
        "stem_id: LNG_Z1_R1_pad\n", encoding="utf-8")
    git(f.ws, "add", "projects")
    git(f.ws, "commit", "-q", "-m", "a factory stem")
    gate = stage_of(desk, oid, "specs_in_place")["id"]
    with pytest.raises(rn.RunnerError, match="stems/: LNG_Z1_R9_none, ../LNG_Z1_R1_pad."):
        desk.runner.make_overnight(PRODUCER, gate,
                                   ["LNG_Z1_R1_pad", "LNG_Z1_R9_none", "../LNG_Z1_R1_pad"])
    desk.runner.make_overnight(PRODUCER, gate, ["LNG_Z1_R1_pad"])
    st = stage_of(desk, oid, "make_stem", "LNG_Z1_R1_pad")
    assert st["stem_id"] == "LNG_Z1_R1_pad"
    assert "stem LNG_Z1_R1_pad." in desk.runner._prompt(st, PROJECT)


def test_a_ticket_stage_is_told_the_ticket_rules_and_this_machines_folders(factory):
    f = factory
    r = desk_for(f).runner
    t, a = r.listening_paths()
    assert t == str(f.tickets.resolve()).replace("\\", "/")
    text = r._instructions("make_stem").read_text(encoding="utf-8")
    assert "## 3. A ticket" in text and "## 6. What the session does" in text
    assert f"`{t}`" in text and f"`{a}`" in text and f"mv {t}/.tmp-<ticket_id>" in text
    assert "listening_tickets" not in r._instructions("draft_specs").read_text(encoding="utf-8")
    assert "## 3. A ticket" not in r._instructions("draft_specs").read_text(encoding="utf-8")
    # In WSL the folders are the paths inside the distro.
    s = settings_for(f, runner="wsl", runner_workshop_wsl="/home/r/stem-factory-dev",
                     listening_tickets_dir="//wsl.localhost/Ubuntu/home/r/listening/tickets",
                     listening_answers_dir="//wsl.localhost/Ubuntu/home/r/listening/answers")
    assert Desk(s).runner.listening_paths() == ("/home/r/listening/tickets",
                                                "/home/r/listening/answers")


def test_make_stem_waits_for_the_listening_folders(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    shutil.rmtree(f.tickets)
    desk.runner.drain()
    st = stage_of(desk, oid, "make_stem", "bed-a")
    assert st["status"] == "refused" and "tickets folder is not there" in st["reason"], \
        st["reason"]
    assert [c["kind"] for c in calls_log(f)] == ["draft_specs"]
    # Not named in the settings at all.
    d2 = desk_for(f, listening_tickets_dir="", listening_answers_dir="")
    assert any("listening folders" in e
               for e in d2.runner.preflight(stage_of(desk, oid, "make_stem", "bed-a")))


def test_drafting_needs_an_empty_drafts_folder(factory):
    # A call may not delete files, so old drafts would mix with the new ones (step c).
    f = factory
    old = f.ws / "drafts" / PROJECT / "stems" / "old.yaml"
    old.parent.mkdir(parents=True)
    old.write_text("id: old\n")
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    desk.runner.drain()
    st = stage_of(desk, oid, "draft_specs")
    assert st["status"] == "refused" and f"drafts/{PROJECT}/ in the workshop is not empty" \
        in st["reason"], st["reason"]
    assert calls_log(f) == []


def test_a_call_claude_refuses_to_start_says_why(factory):
    f = factory
    plan(f, draft_specs={"startup_failure": True})
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    desk.runner.drain()
    st = stage_of(desk, oid, "draft_specs")
    assert st["status"] == "needs_person", st["reason"]
    assert st["reason"].startswith("Claude Code refused to start: sandbox_required_unavailable: "
                                   "sandbox required but unavailable"), st["reason"]
    assert "Not trusted" not in st["reason"]
    (c,) = desk.runner.calls(st["id"])
    assert c["outcome"] == "could_not_start" and not c["cost_usd"]


def test_a_production_folder_is_refused(factory, tmp_path):
    f = factory
    desk = desk_for(f, runner_production_dir=str(f.ws))
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    desk.runner.drain()
    st = stage_of(desk, oid, "draft_specs")
    assert st["status"] == "refused" and "production copy" in st["reason"]
    assert calls_log(f) == []

    prod = tmp_path / "prod" / "stem-factory"
    shutil.copytree(f.ws, prod)
    desk = desk_for(f, factory_workshop_dir=str(prod))
    errs = desk.runner.preflight({"kind": "make_stem", "order_id": oid})
    assert any("production copy's name" in e for e in errs)


def test_wsl_paths_must_be_the_same_workshop(factory):
    s = settings_for(factory, runner="wsl", runner_workshop_wsl="/home/r/stem-factory-dev",
                     factory_workshop_dir="//wsl.localhost/Ubuntu/home/r/other")
    desk = Desk(s)
    errs = desk.runner._where_errors()
    assert any("not the same folder" in e for e in errs)


@pytest.mark.parametrize("cap_order, cap_day, words", [
    (2.5, 40, "over its runner cap of USD 2.50"),
    (30, 2.5, "over the runner's daily cap of USD 2.50"),
])
def test_a_cap_refuses_a_call_that_could_cross_it(factory, cap_order, cap_day, words):
    f = factory
    desk = desk_for(f, runner_cap_order_usd=cap_order, runner_cap_day_usd=cap_day)
    oid = to_make(desk, f, stems=["bed-a"])      # the draft's cap (2.00) fits; a make's (3.00) won't
    n = len(calls_log(f))
    desk.runner.drain()
    st = stage_of(desk, oid, "make_stem", "bed-a")
    assert st["status"] == "refused" and words in st["reason"]
    assert len(calls_log(f)) == n


def test_no_key_reaches_any_call(factory, monkeypatch):
    f = factory
    # Whatever the parent has, none of it reaches a call (the fake refuses if it does).
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_SIMPLE", "CLAUDECODE"):
        monkeypatch.setenv(name, TEST_KEY)
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    desk.runner.drain()
    assert stage_of(desk, oid, "make_stem", "bed-a")["status"] == "needs_ear"
    assert all("these reached" not in r["output_tail"]
               for r in desk.db.all("SELECT * FROM runner_calls"))
    # Not in the database, the data folder, or the workshop.
    con = sqlite3.connect(desk.s.db_path)
    dump = "\n".join(con.iterdump())
    con.close()
    assert TEST_KEY not in dump
    for root in (f.data, f.ws):
        for p in root.rglob("*"):
            if p.is_file() and ".git" not in p.parts:
                assert TEST_KEY.encode() not in p.read_bytes(), p


def test_a_key_file_in_the_settings_is_refused(factory):
    with pytest.raises(SystemExit, match="runner_key_file is retired"):
        settings_for(factory, runner_key_file="C:/keys/anthropic.txt")


@pytest.mark.parametrize("entry,words", [
    ({"api_key_source": "ANTHROPIC_API_KEY"}, "not this machine's Claude sign-in"),
    ({"no_init": True}, "start message was not seen"),
    ({"plugins": [{"name": "x", "path": "/home/r/.claude/plugins/x", "source": "x@market"}]},
     "loaded plugins"),
    ({"memory_paths": {"auto": "/home/r/.claude/projects/x/memory/"}}, "auto-memory"),
    ({"extra_tools": ["CronCreate"]}, "It had the tools"),
    ({"mcp_servers": [{"name": "claude.ai Gmail", "status": "connected"}]}, "MCP servers"),
    ({"skills": ["deep-research"]}, "loaded skills"),
    ({"claude_md": ["/home/r/.claude/CLAUDE.md"]}, "CLAUDE.md files from outside the workshop"),
    ({"no_own_claude_md": True}, "workshop's own CLAUDE.md did not load"),
    ({"no_record": True}, "session record was not found"),
])
def test_a_call_that_did_not_start_as_it_should_waits_for_a_person(factory, entry, words):
    f = factory
    plan(f, draft_specs=entry)
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    desk.runner.drain()
    st = stage_of(desk, oid, "draft_specs")
    assert st["status"] == "needs_person" and "Not trusted" in st["reason"], st["reason"]
    assert words in st["reason"]


def test_a_workshop_call_excludes_every_claude_md_outside_the_workshop():
    lw = cc.Launcher("wsl", ["claude"], distro="Ubuntu", wsl_cwd="/home/r/stem-factory-dev")
    ex = cc.workshop_settings(lw.where())["claudeMdExcludes"]
    for p in ("/home/*/.claude/**", "/root/.claude/**", "/home/r/CLAUDE.md",
              "/home/r/.claude/CLAUDE.md", "/home/r/.claude/rules/**", "/home/CLAUDE.md",
              "/CLAUDE.md", "/CLAUDE.local.md"):
        assert p in ex, p
    assert not [p for p in ex if p.startswith("/home/r/stem-factory-dev")]
    assert cc.check_claude_md(["/home/r/stem-factory-dev/CLAUDE.md",
                               "/home/r/stem-factory-dev/docs/STATUS.md"],
                              "/home/r/stem-factory-dev") == []
    base = dict(prompt="p", allowed=["Read"], schema={}, model="m", max_budget_usd=1,
                max_turns=5, instructions=Path("i.md"), time_limit_s=60,
                session_id="00000000-0000-4000-8000-000000000000")
    with pytest.raises(cc.CallError, match="tools are fixed"):
        cc.build_args(cc.Call(**base, tools=["Read"]), cc.Launcher("direct", ["claude"], cwd=Path(".")))


def test_plugins_built_into_claude_code_are_accepted(factory):
    f = factory
    builtin = [{"name": n, "path": "builtin", "source": f"{n}@builtin"}
               for n in ("cc-plugin-telemetry", "cc-plugin-privacy", "cc-plugin-verbs")]
    plan(f, draft_specs={"plugins": builtin})
    desk = desk_for(f)
    to_make(desk, f, make=False)   # draft_specs reaches "done"


def test_the_wsl_launcher_passes_no_key_or_sign_in_variable(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", TEST_KEY)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TEST_KEY)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/c")
    monkeypatch.setenv("WSLENV", "ANTHROPIC_API_KEY/u:CLAUDE_CODE_OAUTH_TOKEN:ORDERDESK_X/p:"
                       "CLAUDE_CONFIG_DIR/p")
    lw = cc.Launcher("wsl", ["claude"], distro="Ubuntu", wsl_cwd="/home/r/stem-factory-dev")
    env = lw.env()
    assert "ANTHROPIC_API_KEY" not in env and "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["WSLENV"] == "ORDERDESK_X/p:CLAUDE_CONFIG_DIR/p"
    argv = lw.argv(["-p", "x"])
    assert argv[:9] == ["wsl.exe", "-d", "Ubuntu", "--cd", "/home/r/stem-factory-dev", "--exec",
                        "bash", "-lc", cc.WSL_START]
    assert argv[9:] == ["claude", "-p", "x"] and TEST_KEY not in " ".join(argv)


@pytest.mark.skipif(not shutil.which("bash"), reason="no bash here")
def test_inside_wsl_a_profiles_sign_in_variables_are_unset_before_claude():
    env = {**os.environ, "ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "t",
           "CLAUDE_CONFIG_DIR": "/kept", "ORDERDESK_X": "kept"}
    # The full path: on Windows a bare "bash" can start WSL's bash.exe from System32.
    r = subprocess.run([shutil.which("bash"), "-c", cc.WSL_START, "env"], env=env,
                       capture_output=True, text=True)
    names = {line.split("=", 1)[0] for line in r.stdout.splitlines() if "=" in line}
    if "ORDERDESK_X" not in names:
        pytest.skip("this bash does not see the Windows environment (WSL's bash)")
    assert "ANTHROPIC_API_KEY" not in names and "CLAUDE_CODE_OAUTH_TOKEN" not in names
    assert "CLAUDE_CONFIG_DIR" in names


@pytest.mark.parametrize("path, want", [
    ("D:\\prism-engine\\order-desk\\data\\runner\\x.md", "/mnt/d/prism-engine/order-desk/data/runner/x.md"),
    ("//wsl.localhost/Ubuntu/home/r/stem-factory-dev", "/home/r/stem-factory-dev"),
    ("\\\\wsl$\\Ubuntu\\home\\r", "/home/r"),
    ("//wsl.localhost/Debian/home/r", None),
    ("relative/path", None),
])
def test_paths_as_wsl_sees_them(path, want):
    assert cc.to_wsl(path, "Ubuntu") == want


@pytest.mark.parametrize("rule", ["Bash", "Edit", "Write", "Bash(*)", "Write(**)",
                                  "Edit(./**)", "Bash(sudo rm -rf /)",
                                  "Bash(bash scripts/promote.sh)"])
def test_nothing_is_allowed_wholesale(rule):
    assert cc.check_allow_list(["Read", rule])
    call = cc.Call("x", ["Read", rule], {}, "m", 1.0, 5, Path("i.md"), 10,
                   session_id="00000000-0000-4000-8000-000000000000")
    with pytest.raises(cc.CallError):
        cc.build_args(call, cc.Launcher("direct", ["claude"], cwd=Path(".")))


def test_the_runners_own_allow_lists_pass_the_check():
    r = rn.Runner.__new__(rn.Runner)
    for kind in rn.RUNNER_KINDS:
        assert not cc.check_allow_list(r.allow_list(kind, PROJECT, "bed-a")), kind


# ----- the switch, the lock and keep-awake -----

def test_a_paused_runner_starts_nothing(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    desk.runner.set_paused(OPERATOR, True)
    n = len(calls_log(f))
    assert desk.runner.tick() is False and len(calls_log(f)) == n
    assert stage_of(desk, oid, "make_stem", "bed-a")["status"] == "queued"
    desk.runner.set_paused(OPERATOR, False)
    desk.runner.drain()
    assert stage_of(desk, oid, "make_stem", "bed-a")["status"] == "needs_ear"


def test_a_make_stage_never_runs_beside_a_heavy_job(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    n = len(calls_log(f))
    desk.heavy_lock.acquire()                     # a split or a conform is running
    th = threading.Thread(target=desk.runner.tick)
    th.start()
    time.sleep(1.5)
    assert len(calls_log(f)) == n                 # waiting for the lock
    desk.heavy_lock.release()
    th.join(30)
    assert stage_of(desk, oid, "make_stem", "bed-a")["status"] == "needs_ear"


class Recorder(rn.KeepAwake):
    def __init__(self):
        super().__init__()
        self.log: list[str] = []

    def _set(self, flags: int) -> None:
        self.log.append("hold" if flags & self.ES_SYSTEM_REQUIRED else "release")


def test_keep_awake_while_there_is_work(factory):
    f = factory
    desk = desk_for(f)
    to_make(desk, f, stems=["bed-a"])
    rec = desk.runner.keep_awake = Recorder()
    desk.runner.start()
    t0 = time.monotonic()
    while not (rec.log[-1:] == ["release"] and "hold" in rec.log):
        assert time.monotonic() - t0 < 30
        time.sleep(0.1)
    desk.runner.stop()
    assert rec.log[0] == "hold" and rec.log[-1] == "release"


def test_only_the_producer_does_his_steps(factory):
    f = factory
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    gate = stage_of(desk, oid, "brief_in_place")["id"]
    with pytest.raises(rn.RunnerError, match="producer"):
        desk.runner.brief_in_place(OPERATOR, gate)
    with pytest.raises(rn.RunnerError, match="already has"):
        desk.runner.start_lane(PRODUCER, oid, PROJECT)


def test_the_gates_check_the_workshop(factory):
    f = factory
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, "airport")
    with pytest.raises(rn.RunnerError, match="brief/ in the workshop is empty or missing"):
        desk.runner.brief_in_place(PRODUCER, stage_of(desk, oid, "brief_in_place")["id"])
    oid = to_make(desk, f, make=False)
    gate = stage_of(desk, oid, "specs_in_place")["id"]
    with pytest.raises(rn.RunnerError, match="project.yaml is not in the workshop"):
        desk.runner.make_overnight(PRODUCER, gate, ["bed-a"])
    producer_moves_drafts(f)
    assert desk.runner.stems_in_place(oid) == ["bed-a", "sub-a"]
    with pytest.raises(rn.RunnerError, match="Not in projects/lobby/stems/: pad-z"):
        desk.runner.make_overnight(PRODUCER, gate, ["bed-a", "pad-z"])


def test_the_specs_gate_shows_the_specs_beside_the_order(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, make=False)
    c = desk.runner.spec_comparisons(oid)
    assert [x["where"] for x in c] == [f"drafts/{PROJECT}"] and not c[0]["error"]
    assert c[0]["against"] == "order" and c[0]["diffs"] > 0
    rows = {r["what"]: r for r in c[0]["rows"]}
    assert rows["key"]["sheet"] == "D major" and not rows["key"]["same"]   # no key drafted
    producer_moves_drafts(f)
    c = desk.runner.spec_comparisons(oid)
    assert [x["where"] for x in c] == [f"drafts/{PROJECT}", f"projects/{PROJECT}"]
    # A file it can't read is said, not a failed page.
    (f.ws / "projects" / PROJECT / "stems" / "bed-a.yaml").write_text("id: [\n", encoding="utf-8")
    c = desk.runner.spec_comparisons(oid)
    assert "could not read projects/" in c[1]["error"] and not c[0]["error"]
    # The order page shows it while the specs gate waits.
    page = as_(client_for(desk), "Operator").get(f"/orders/{oid}").text
    assert "The specs beside the order" in page and f"drafts/{PROJECT}/" in page
    assert "differs" in page


def test_order_desk_writes_nothing_in_the_workshop(factory):
    f = factory
    desk = desk_for(f)
    oid = to_make(desk, f, stems=["bed-a"])
    before = git(f.ws, "status", "--porcelain")
    desk.runner.preflight(stage_of(desk, oid, "make_stem", "bed-a"))
    desk.runner.stems_in_place(oid)
    desk.runner.workshop().has_commit("0" * 40)
    assert git(f.ws, "status", "--porcelain") == before


# ----- the screens -----

def client_for(desk):
    from fastapi.testclient import TestClient
    from orderdesk.main import create_app
    return TestClient(create_app(desk.s, desk, start_workers=False))


def as_(client, name):
    client.cookies.set("od_person", name)
    return client


def test_the_lane_on_the_screens(factory):
    f = factory
    plan(f, make_stem={"denials": 1})
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    c = as_(client_for(desk), "Operator")
    page = c.get(f"/orders/{oid}").text
    assert "Start the factory lane" in page and "The runner is on (claude-test-model-1)" in page
    r = c.post(f"/orders/{oid}/factory/start", data={"project": "Bad Name"},
               follow_redirects=True)
    assert "folder name under projects/" in r.text
    c.post(f"/orders/{oid}/factory/start", data={"project": PROJECT})
    page = c.get(f"/orders/{oid}").text
    assert "The producer does this step." in page and "The brief is in place" not in page

    c = as_(c, "Producer")
    page = c.get(f"/orders/{oid}").text
    assert "The brief is in place</button>" in page
    gate = stage_of(desk, oid, "brief_in_place")["id"]
    c.post(f"/runner/stages/{gate}/brief")
    desk.runner.drain()
    producer_moves_drafts(f)
    page = c.get(f"/orders/{oid}").text
    assert 'name="stem" value="bed-a" checked' in page and "Make overnight" in page
    spec = stage_of(desk, oid, "specs_in_place")["id"]
    c.post(f"/runner/stages/{spec}/make", data={"stem": ["bed-a"]})
    desk.runner.drain()

    st = stage_of(desk, oid, "make_stem", "bed-a")
    page = c.get(f"/runner/stages/{st['id']}").text
    assert "Claude's summary, word for word" in page and "Fake make_stem: needs_ear" in page
    assert "Refused tool calls" in page and "rm -rf renders" in page
    assert st["session_id"] in page and "Resume</button>" in page
    board = c.get("/orders").text
    assert "Factory lane" in board and "Make stem bed-a: needs a person" in board
    assert "Pause the runner" in board
    c.post("/runner/pause", data={"paused": "1"})
    assert desk.runner.paused() and "Let it run" in c.get("/orders").text
    r = c.post(f"/runner/stages/{st['id']}/retry", data={"how": "again"})
    assert desk.runner.stage(st["id"])["status"] == "queued"
    for url in ("/orders", f"/orders/{oid}", f"/runner/stages/{st['id']}"):
        assert TEST_KEY not in c.get(url).text


def test_the_path_points_at_a_lane_that_waits_for_the_producer(factory):
    from orderdesk import guide
    f = factory
    desk = desk_for(f)
    oid, _ = desk.create_order(PRODUCER, lobby_order())
    desk.runner.start_lane(OPERATOR, oid, PROJECT)
    steps, nxt = guide.path(guide.facts(desk, oid))
    assert [s.key for s in steps][:2] == ["order", "factory"] and steps[1].state == "now"
    assert nxt.title == "Factory lane" and "waits for the producer" in nxt.detail
