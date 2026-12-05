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
no_ticket, wrong_stage, stems (draft: the stem ids to draft), echo_key (prints the key on
stderr, to test that it is scrubbed).

Environment: FAKE_CLAUDE_STATE (a folder for its sessions and call log), FAKE_CLAUDE_PLAN,
FAKE_TICKETS_DIR and FAKE_ANSWERS_DIR (the listening folders).
"""

from __future__ import annotations

import contextlib
import hashlib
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
                    "--model", "--append-system-prompt-file", "--session-id", "--resume"}


def fail(msg: str) -> int:
    print(f"fake claude: {msg}", file=sys.stderr)
    return 2


def parse(argv: list[str]) -> tuple[dict, list[str]]:
    opts, bare = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in FLAGS_WITH_VALUE:
            opts[a] = argv[i + 1]
            i += 2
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
    if opts.get("--output-format") != "json":
        return fail("output format is not json")
    if float(opts["--max-budget-usd"]) <= 0:
        return fail("no cost cap")
    if bare:
        return fail(f"unknown arguments {bare}")

    state = Path(os.environ["FAKE_CLAUDE_STATE"])
    state.mkdir(parents=True, exist_ok=True)
    sessions_file = state / "sessions.json"
    sessions = json.loads(sessions_file.read_text()) if sessions_file.exists() else {}
    counts_file = state / "counts.json"
    counts = json.loads(counts_file.read_text()) if counts_file.exists() else {}
    plan = json.loads(Path(os.environ["FAKE_CLAUDE_PLAN"]).read_text()) \
        if os.environ.get("FAKE_CLAUDE_PLAN") else {}

    kind = Path(opts["--append-system-prompt-file"]).stem
    n = counts.get(kind, 0)
    counts[kind] = n + 1
    counts_file.write_text(json.dumps(counts))
    entry = plan.get(kind, {})
    if isinstance(entry, list):
        entry = entry[min(n, len(entry) - 1)] if entry else {}

    key = os.environ.get("ANTHROPIC_API_KEY")
    with open(state / "calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "kind": kind,
                            "key_sha256": hashlib.sha256(key.encode()).hexdigest()
                            if key else None,
                            "wslenv": os.environ.get("WSLENV")}) + "\n")
    if entry.get("echo_key") and key:
        print(f"debug: key is {key}", file=sys.stderr)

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
        s = re.search(r"stem ([a-z0-9._-]+?)\.(?:\s|$)", prompt)
        sessions[sid] = {"cost": 0.0, "project": m.group(1) if m else "",
                         "stem": s.group(1) if s else ""}
    sess = sessions[sid]
    project, stem = sess["project"], sess["stem"]

    if entry.get("sleep"):
        time.sleep(float(entry["sleep"]))

    cost = float(entry.get("cost", 0.25))
    sess["cost"] = round(sess["cost"] + cost, 6)
    sessions_file.write_text(json.dumps(sessions))
    if entry.get("no_output"):
        print("something went wrong before the result", file=sys.stderr)
        return 1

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
