"""A stand-in for `claude -p`, for the runner's tests (step 3, stop 1). It makes no network
call and spends nothing.

It reads the flags the runner passes, refuses a call that breaks the runner's contract (no
dontAsk, a mode that skips permission checks, no cost cap, no schema), does what a factory
session would do in a fake workshop, and prints one JSON result like the real one:
type, subtype, is_error, result, session_id, total_cost_usd, num_turns, permission_denials
and structured_output. A resumed session reports the whole session's cost, as the real one
does.

What it does per stage is set by a plan file (FAKE_CLAUDE_PLAN), keyed by stage kind, one
entry or a list (one entry per call, the last repeated):

    {"make_stem": [{"sleep": 30}, {"status": "needs_ear", "cost": 0.5}]}

Entry keys: status, cost (USD, default 0.25), sleep (s), denials (n), subtype (an error
subtype such as error_max_budget_usd), no_structured, no_output, bad_commit, missing_file,
no_ticket, wrong_stage, stems (draft: the stem ids to draft), answer (read_sheet: the
answer to give; default SHEET_ANSWER, a hotel lobby sheet), bad_shape (read_sheet: an answer
missing its stems), api_key_source (what its start message says signed it in; default
"none", the claude's own sign-in), plugins (the start message's plugins), memory_paths,
no_init (no start message), startup_failure (refuse to start as the real one does when
a sandbox the settings require is missing: no start message, a result with
startup_failure_reason, nothing spent), extra_tools, mcp_servers and skills (more in its
start message), claude_md (more CLAUDE.md files in its session record), no_own_claude_md (the
workshop's own CLAUDE.md left out of it) and no_record (no session record).

A workshop call must be sealed the runner's way (--strict-mcp-config,
--disable-slash-commands, only the stage tools, auto-memory off, CLAUDE.md files outside the
workshop excluded). Like the real one it writes a session record with the CLAUDE.md files it
"loaded", under $CLAUDE_CONFIG_DIR/projects/ (only when CLAUDE_CONFIG_DIR is set).

Every call streams its messages (stream-json) like the real one: a start message
("system"/"init") first, the result last. It refuses any call with --bare or with an
ANTHROPIC_ or CLAUDE variable in its environment, and a workshop call that loads settings
other than the project's. A sheet reading must also be sealed: safe mode, no slash commands,
no MCP servers, only Read.

Environment: FAKE_CLAUDE_STATE (a folder for its sessions and call log), FAKE_CLAUDE_PLAN,
FAKE_TICKETS_DIR and FAKE_ANSWERS_DIR (the listening folders).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_factory_session as ffs  # noqa: E402

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FLAGS_WITH_VALUE = {"-p", "--output-format", "--json-schema", "--permission-mode",
                    "--allowedTools", "--disallowedTools", "--max-budget-usd", "--max-turns",
                    "--model", "--append-system-prompt-file", "--session-id", "--resume",
                    "--tools", "--setting-sources", "--settings"}
REPEATED = {"--add-dir"}       # given once per folder
BOOL_FLAGS = {"--bare", "--strict-mcp-config", "--safe-mode", "--disable-slash-commands",
              "--verbose"}
KEEP_ENV = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH"}


def sourced(value, quote="", page=1):
    return {"value": value, "quote": quote if value is not None else "",
            "page": page if value is not None else None}


def stem(label, name, word, beats, lufs, inst, page=3):
    return {"label": label, "name": name, "engine_role": None, "notes": "",
            "role_word": sourced(word, f"{label} {word}", page),
            "length": sourced(beats, f"{beats} beats", page),
            "target_lufs": sourced(lufs, f"{lufs} LUFS" if lufs is not None else "", page),
            "instruments": sourced(inst, inst, page)}


# A sheet like the hotel lobby brief, as its card reads (the pad at -20 LUFS).
SHEET_ANSWER = {
    "title": "Hotel Lobby Concept: Stem Production Brief",
    "client_name": sourced("Example Hotels", "Example Hotels"),
    "venue_name": sourced("Grand Example", "Grand Example lobby"),
    "zone": sourced("Lobby", "Zone 1: Lobby"),
    "musical_key": sourced("E-flat major", "E-flat major"),
    "tempo_bpm": sourced(72, "72 BPM"),
    "length_unit": sourced("beats", "lengths in beats"),
    "vibe": sourced("Warm, unhurried lobby", "warm, unhurried"),
    "target": sourced("venue", "hotel lobby"),
    "generative_on": sourced(None),
    "channels": sourced(1, "mono"),
    "highpass_hz": sourced(90, "high-pass at 90 Hz", 2),
    "highpass_slope_db_oct": sourced(12, "12 dB/oct", 2),
    "speech_pocket": sourced(None),
    "other_zones": [],
    "stems": [
        stem("R1", "Harmonic pad", "pad", 103, -20, "bowed strings"),
        stem("R2a", "Harmonic movement", "movement", 127, -23, "felt piano chords"),
        stem("R2b", "Harmonic movement, Night Hush", "movement", 127, -23, "felt piano chords"),
        stem("R3", "Texture bed", "texture", 163, -36, "lobby air"),
        stem("R4", "Rhythmic pulse", "pulse", 31, -26, "felt piano"),
        stem("R5a", "Accents", "accent", 149, None, "harp"),
        stem("R5b", "Accents, Night Hush", "accent", 149, None, "harp"),
        stem("R6", "Foundation", "foundation", 79, -31, "two held notes"),
    ],
    "client_rules": [{"text": "No vocals", "quote": "no vocals", "page": 2},
                     {"text": "Completely dry", "quote": "completely dry", "page": 2}],
    "questions": [{"about": "generative_on", "question": "May generated audio be used?",
                   "suggested_answer": "No: the sheet asks for factory stems only."}],
}


def fail(msg: str) -> int:
    print(f"fake claude: {msg}", file=sys.stderr)
    return 2


def parse(argv: list[str]) -> tuple[dict, list[str]]:
    opts, bare = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in REPEATED:
            opts.setdefault(a, []).append(argv[i + 1])
            i += 2
        elif a in FLAGS_WITH_VALUE:
            opts[a] = argv[i + 1]
            i += 2
        elif a in BOOL_FLAGS:
            opts[a] = True
            i += 1
        else:
            bare.append(a)
            i += 1
    return opts, bare


def git(*args: str) -> str:
    r = subprocess.run(["git", "-c", "user.name=fake", "-c", "user.email=fake@invalid", *args],
                       capture_output=True, text=True, check=True)
    return r.stdout.strip()


def safe(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "x"


def main(argv: list[str]) -> int:
    if argv == ["--version"]:
        print("2.0.0 (Claude Code, fake)")
        return 0
    opts, bare = parse(argv)
    # The runner's contract: refuse loudly so a test sees it.
    if any("dangerously" in a or "bypass" in a.lower() for a in argv):
        return fail("a mode that skips permission checks was asked for")
    if opts.get("--permission-mode") != "dontAsk":
        return fail("permission mode is not dontAsk")
    for need in ("-p", "--json-schema", "--max-budget-usd", "--max-turns", "--model",
                 "--allowedTools", "--append-system-prompt-file"):
        if need not in opts:
            return fail(f"{need} is missing")
    if float(opts["--max-budget-usd"]) <= 0:
        return fail("no cost cap")
    if bare:
        return fail(f"unknown arguments {bare}")
    if opts.get("--output-format") != "stream-json" or not opts.get("--verbose"):
        return fail("a call streams its messages (stream-json, --verbose)")
    if opts.get("--bare"):
        return fail("no call uses --bare: every call uses its claude's own sign-in")
    if opts.get("--setting-sources") != "project":
        return fail("a call loads project settings only")
    leaks = sorted(k for k in os.environ if k.upper() not in KEEP_ENV
                   and k.upper().startswith(("ANTHROPIC_", "CLAUDE")))
    if leaks:
        return fail(f"these reached the call's environment: {leaks}")

    state = Path(os.environ["FAKE_CLAUDE_STATE"])
    state.mkdir(parents=True, exist_ok=True)
    sessions_file = state / "sessions.json"
    sessions = json.loads(sessions_file.read_text()) if sessions_file.exists() else {}
    counts_file = state / "counts.json"
    counts = json.loads(counts_file.read_text()) if counts_file.exists() else {}
    plan = json.loads(Path(os.environ["FAKE_CLAUDE_PLAN"]).read_text()) \
        if os.environ.get("FAKE_CLAUDE_PLAN") else {}

    kind = Path(opts["--append-system-prompt-file"]).stem
    if kind == "read_sheet":
        # The sheet reading: only reading, sealed, on the machine's sign-in, in a folder of its
        # own with no CLAUDE.md.
        for need in ("--safe-mode", "--disable-slash-commands", "--strict-mcp-config"):
            if not opts.get(need):
                return fail(f"a sheet reading needs {need}")
        if opts.get("--tools") != "Read" or opts.get("--allowedTools") != "Read":
            return fail("a sheet reading may only Read")
        if Path("CLAUDE.md").exists():
            return fail("the sheet's folder holds a CLAUDE.md")
        m = re.search(r"spec sheet (\S+) in this folder", opts["-p"])
        if not m or not Path(m.group(1)).is_file():
            return fail("the sheet named in the prompt is not in this folder")
    elif opts.get("--safe-mode"):
        return fail("a workshop call loads the workshop's own CLAUDE.md, so no safe mode")
    else:
        for need in ("--strict-mcp-config", "--disable-slash-commands"):
            if not opts.get(need):
                return fail(f"a workshop call needs {need}")
        if opts.get("--tools") != "Read,Glob,Grep,Write,Edit,Bash":
            return fail("a workshop call has only the stage tools")
        st = json.loads(opts.get("--settings") or "{}")
        if st.get("autoMemoryEnabled") is not False or not st.get("claudeMdExcludes"):
            return fail("a workshop call turns auto-memory off and excludes outside CLAUDE.md")
        # A ticket stage's sandbox may also write the tickets folder, and nothing else; no
        # other call names a folder outside the workshop.
        extra = ((st.get("sandbox") or {}).get("filesystem") or {}).get("allowWrite") or []
        if kind in ("make_stem", "read_answers"):
            want = os.path.normcase(os.path.normpath(os.environ.get("FAKE_TICKETS_DIR", "")))
            if [os.path.normcase(os.path.normpath(x)) for x in extra] != [want]:
                return fail("a ticket stage's sandbox may write the tickets folder only")
            if not any(r.startswith("Bash(mv ") for r in opts["--allowedTools"].split(",")):
                return fail("a ticket stage may rename its finished ticket into place")
            # The tickets folder is a working folder too, so commands may read it; the answers
            # folder never is (it is only read with Read).
            added = [os.path.normcase(os.path.normpath(x)) for x in opts.get("--add-dir", [])]
            if added != [want]:
                return fail("a ticket stage's only added folder is the tickets folder")
        elif extra or opts.get("--add-dir"):
            return fail("only a ticket stage reaches outside the workshop")
    n = counts.get(kind, 0)
    counts[kind] = n + 1
    counts_file.write_text(json.dumps(counts))
    entry = plan.get(kind, {})
    if isinstance(entry, list):
        entry = entry[min(n, len(entry) - 1)] if entry else {}

    with open(state / "calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "kind": kind,
                            "wslenv": os.environ.get("WSLENV")}) + "\n")

    prompt = opts["-p"]
    if "--resume" in opts:
        sid = opts["--resume"]
        if sid not in sessions:
            print(json.dumps({"type": "result", "subtype": "error_during_execution",
                              "is_error": True, "result": f"No conversation found with "
                              f"session ID: {sid}", "session_id": sid,
                              "total_cost_usd": 0, "num_turns": 0,
                              "permission_denials": []}))
            return 1
    else:
        sid = opts.get("--session-id", "")
        if not UUID.match(sid):
            return fail("no session id")
        m = re.search(r"project ([a-z0-9._-]+)", prompt)
        s = re.search(r"stem ([A-Za-z0-9._-]+?)\.(?:\s|$)", prompt)
        sessions[sid] = {"cost": 0.0, "project": m.group(1) if m else "",
                         "stem": s.group(1) if s else ""}
    sess = sessions[sid]
    project, stem = sess["project"], sess["stem"]

    if entry.get("startup_failure"):
        print(json.dumps({"type": "result", "subtype": "error_during_execution",
                          "is_error": True, "duration_ms": 0, "num_turns": 0,
                          "session_id": sid, "total_cost_usd": 0, "permission_denials": [],
                          "errors": ["sandbox required but unavailable: socat not installed"],
                          "startup_failure_reason": "sandbox_required_unavailable"}))
        print("Error: sandbox required but unavailable", file=sys.stderr)
        return 1
    if not entry.get("no_init") and kind != "read_sheet" and os.environ.get("CLAUDE_CONFIG_DIR") \
            and not entry.get("no_record"):
        where = str(Path.cwd().resolve())
        files = [] if entry.get("no_own_claude_md") or not Path("CLAUDE.md").is_file() \
            else [str(Path(where) / "CLAUDE.md")]
        rec = (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects"
               / re.sub(r"[^A-Za-z0-9]", "-", where) / f"{sid}.jsonl")
        rec.parent.mkdir(parents=True, exist_ok=True)
        with open(rec, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "attachment", "attachment": {
                "type": "instructions", "files": [{"path": p} for p in
                                                  files + entry.get("claude_md", [])]}},
                separators=(",", ":")) + "\n")
    if not entry.get("no_init"):
        tools = ["Read", "StructuredOutput"] if kind == "read_sheet" else \
            ["Bash", "Edit", "Glob", "Grep", "Read", "Write", "StructuredOutput"]
        print(json.dumps({"type": "system", "subtype": "init", "cwd": os.getcwd(),
                          "session_id": sid, "tools": tools + entry.get("extra_tools", []),
                          "mcp_servers": entry.get("mcp_servers", []),
                          "model": opts["--model"], "permissionMode": "dontAsk",
                          "slash_commands": [], "apiKeySource":
                          entry.get("api_key_source", "none"),
                          "plugins": entry.get("plugins", []),
                          "skills": entry.get("skills", []),
                          "memory_paths": entry.get("memory_paths"),
                          "claude_code_version": "2.0.0"}), flush=True)
    if entry.get("sleep"):
        time.sleep(float(entry["sleep"]))

    cost = float(entry.get("cost", 0.25))
    sess["cost"] = round(sess["cost"] + cost, 6)
    sessions_file.write_text(json.dumps(sessions))
    if entry.get("no_output"):
        print("something went wrong before the result", file=sys.stderr)
        return 1

    if kind == "read_sheet":
        answer = entry.get("answer", SHEET_ANSWER)
        if entry.get("bad_shape"):
            answer = {k: v for k, v in answer.items() if k != "stems"}
        subtype = entry.get("subtype", "success")
        out = {"type": "result", "subtype": subtype, "is_error": subtype != "success",
               "duration_ms": 1234, "num_turns": 2, "result": "Read the sheet.",
               "session_id": sid, "total_cost_usd": sess["cost"],
               "permission_denials": [{"tool_name": "Bash", "tool_use_id": f"t{i}",
                                       "tool_input": {"command": "curl example.com"}}
                                      for i in range(int(entry.get("denials", 0)))]}
        if not entry.get("no_structured") and subtype == "success":
            out["structured_output"] = answer
        print(json.dumps(out))
        return 0 if subtype == "success" else 1

    commits, tickets, files = [], [], []
    status = entry.get("status")
    if kind == "draft_specs":
        status = status or "done"
        d = Path("drafts") / project
        (d / "stems").mkdir(parents=True, exist_ok=True)
        (d / "project.yaml").write_text(f"project: {project}\n", encoding="utf-8")
        files.append(f"drafts/{project}/project.yaml")
        for st in entry.get("stems", ["bed-a", "sub-a"]):
            (d / "stems" / f"{st}.yaml").write_text(f"stem_id: {st}\n", encoding="utf-8")
            files.append(f"drafts/{project}/stems/{st}.yaml")
        (d / "BRIEF_NOTES.md").write_text("Fake notes.\n", encoding="utf-8")
        files.append(f"drafts/{project}/BRIEF_NOTES.md")
    elif kind == "make_stem":
        status = status or "needs_ear"
        if status in ("needs_ear", "done"):
            g = Path("generators") / project / f"{stem}.py"
            g.parent.mkdir(parents=True, exist_ok=True)
            g.write_text(f"# fake generator for {stem}, made {datetime.now()}\n",
                         encoding="utf-8")
            git("add", str(g).replace("\\", "/"))
            git("commit", "-q", "-m", f"fake: {stem}")
            commits.append(git("rev-parse", "HEAD"))
            files.append(str(g).replace("\\", "/"))
            if not entry.get("no_ticket"):
                stamp = datetime.now()
                tid = f"{safe(project)}-{safe(stem)}-{stamp:%Y%m%d-%H%M}-{n + 1}"
                with contextlib.redirect_stdout(sys.stderr):
                    ffs.write(Path(os.environ["FAKE_TICKETS_DIR"]), tid, "example")
                tickets.append(tid)
    elif kind == "read_answers":
        status = status or "done"
        tid = prompt.split("answers ready:", 1)[1].strip()
        with contextlib.redirect_stdout(sys.stderr):
            ffs.read(Path(os.environ["FAKE_TICKETS_DIR"]),
                     Path(os.environ["FAKE_ANSWERS_DIR"]), tid)
        if status == "done":
            p = Path("drafts") / project / "picks" / f"{stem}.yaml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"ticket: {tid}\n", encoding="utf-8")
            files.append(str(p).replace("\\", "/"))
    if entry.get("bad_commit"):
        commits.append("0" * 40)
    if entry.get("missing_file"):
        files.append("generators/nowhere.py")

    structured = {"stage": "elsewhere" if entry.get("wrong_stage") else kind,
                  "stem_id": stem if kind != "draft_specs" else "", "status": status,
                  "summary": f"Fake {kind}: {status}. QC numbers would be here.",
                  "commits": commits, "tickets": tickets, "files": files,
                  "spec_issues": [], "renders": 5 if kind == "make_stem" else 0}
    subtype = entry.get("subtype", "success")
    out = {"type": "result", "subtype": subtype, "is_error": subtype != "success",
           "duration_ms": 1234, "num_turns": 7, "result": structured["summary"],
           "session_id": sid, "total_cost_usd": sess["cost"],
           "permission_denials": [{"tool_name": "Bash", "tool_use_id": f"t{i}",
                                   "tool_input": {"command": "rm -rf renders"}}
                                  for i in range(int(entry.get("denials", 0)))],
           "modelUsage": {opts["--model"]: {"costUSD": cost}}}
    if not entry.get("no_structured") and subtype == "success":
        out["structured_output"] = structured
    print(json.dumps(out))
    return 0 if subtype == "success" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
