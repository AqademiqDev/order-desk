"""Claude Code with no chat window: one `claude -p` call per runner stage (step 3).

Builds the command, runs it with a time limit, and reads its one JSON result. Facts this
relies on (Claude Code docs, read 5 Dec 2026):

- `--output-format json` prints one result object: result, session_id, total_cost_usd (an
  estimate, not the bill), num_turns, is_error, subtype, permission_denials and, with
  `--json-schema`, the answer in structured_output.
- In print mode a tool call that would need approval is refused, not left waiting. Every
  call here runs in dontAsk mode with the stage's allow list, so anything else is refused.
  The workshop's own deny rules and sandbox still win over the allow list.
- `--max-budget-usd` stops a call at a cap but can overshoot a little; there is no time-out
  flag, so the time limit is kept here.

The API key goes only into the child's environment (through WSLENV in "wsl" mode). It never
reaches a command line, a log, a page or the database, and it is scrubbed from any text kept.
Never asks for a mode that skips permission checks.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

PERMISSION_MODE = "dontAsk"
# Refused in every call, whatever the stage's allow list says (deny rules win).
ALWAYS_DENIED = ["Bash(git push *)", "Bash(git push)", "Bash(sudo *)", "Bash(bash scripts/*)",
                 "Bash(pip *)", "Bash(*pip install *)", "Bash(apt *)", "Bash(apt-get *)",
                 "Bash(npm *)", "Bash(curl *)", "Bash(wget *)", "WebFetch", "WebSearch"]
# Tools that may stand alone in an allow list. Edit, Write and Bash always name a pattern.
BARE_OK = {"Read", "Glob", "Grep", "LS"}
TAIL_CHARS = 20_000
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class CallError(Exception):
    """A call that must not be made, in plain words."""


def check_allow_list(allowed: list[str]) -> list[str]:
    """What is wrong with an allow list, in plain words. Nothing may be allowed wholesale."""
    errs = []
    for rule in allowed:
        tool, _, rest = rule.partition("(")
        if not re.fullmatch(r"[A-Za-z]+", tool):
            errs.append(f"{rule!r} is not a tool rule.")
        elif not rest:
            if tool not in BARE_OK:
                errs.append(f"{rule!r} would allow every {tool} call; name a pattern.")
        elif not rest.endswith(")") or rest[:-1].strip() in ("", "*", "**", "./**", "/**"):
            errs.append(f"{rule!r} would allow every {tool} call; name a pattern.")
        elif tool == "Bash" and re.match(r"\s*(sudo|bash scripts)", rest):
            errs.append(f"{rule!r} is a human's command.")
    return errs


def to_wsl(path: Path | str, distro: str) -> str | None:
    """A Windows path as WSL sees it: D:\\a\\b -> /mnt/d/a/b, and a path inside the distro
    (\\\\wsl.localhost\\<distro>\\home\\x) -> /home/x. None if it can't be reached."""
    s = str(path).replace("\\", "/")
    m = re.match(r"^//(?:wsl\.localhost|wsl\$)/([^/]+)(/.*)?$", s, re.I)
    if m:
        if m.group(1).lower() != distro.lower():
            return None
        return (m.group(2) or "/").rstrip("/") or "/"
    m = re.match(r"^([A-Za-z]):(/.*)?$", s)
    if m:
        return f"/mnt/{m.group(1).lower()}{(m.group(2) or '/').rstrip('/')}"
    return None


@dataclass
class Launcher:
    """How a call is started. "wsl": through wsl.exe in the workshop inside WSL, from
    Windows (decision 3). "direct": the command runs here, in a local folder (tests)."""
    kind: str
    command: list[str]
    cwd: Path | None = None             # direct: the workshop folder
    distro: str = "Ubuntu"
    wsl_cwd: str = ""                   # wsl: the workshop folder inside WSL

    def argv(self, args: list[str]) -> list[str]:
        if self.kind == "wsl":
            # A login shell finds claude on the user's PATH; "$@" passes every argument
            # as it is, with no second round of shell quoting.
            return ["wsl.exe", "-d", self.distro, "--cd", self.wsl_cwd, "--exec", "bash",
                    "-lc", 'exec "$0" "$@"', *self.command, *args]
        return [*self.command, *args]

    def argv_git(self, args: list[str]) -> list[str]:
        """git in the workshop (read-only uses only)."""
        if self.kind == "wsl":
            return ["wsl.exe", "-d", self.distro, "--cd", self.wsl_cwd, "--exec", "git", *args]
        return ["git", *args]

    def run_cwd(self) -> str | None:
        return None if self.kind == "wsl" else str(self.cwd)

    def path_arg(self, p: Path) -> str:
        if self.kind == "wsl":
            w = to_wsl(p, self.distro)
            if w is None:
                raise CallError(f"{p} can't be reached from WSL.")
            return w
        return str(p)

    def env(self, key: str | None) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("ANTHROPIC_API_KEY", None)
        if key:
            env["ANTHROPIC_API_KEY"] = key
            if self.kind == "wsl":
                share = [w for w in env.get("WSLENV", "").split(":")
                         if w and not w.startswith("ANTHROPIC_API_KEY")]
                env["WSLENV"] = ":".join(share + ["ANTHROPIC_API_KEY/u"])
        return env


@dataclass
class Call:
    prompt: str
    allowed: list[str]
    schema: dict
    model: str
    max_budget_usd: float
    max_turns: int
    instructions: Path                  # appended to Claude Code's own prompt
    time_limit_s: float
    session_id: str | None = None       # a new session with this id
    resume: str | None = None           # or carry on this session
    # The sheet reading only: no CLAUDE.md, hooks, plugins, memory or MCP servers, and the key
    # alone signs in (--bare); and only these tools exist at all (--tools).
    bare: bool = False
    tools: list[str] | None = None


def build_args(call: Call, launcher: Launcher) -> list[str]:
    errs = check_allow_list(call.allowed)
    if errs:
        raise CallError(" ".join(errs))
    if not call.model:
        raise CallError("No model is set (runner_model).")
    if call.max_budget_usd <= 0:
        raise CallError("A call needs a cost cap above zero.")
    if (call.session_id is None) == (call.resume is None):
        raise CallError("A call is either a new session or a resumed one.")
    sid = call.resume or call.session_id
    if not UUID.match(sid or ""):
        raise CallError("A session id must be a UUID.")
    args = ["-p", call.prompt, "--output-format", "json",
            "--json-schema", json.dumps(call.schema, separators=(",", ":")),
            "--permission-mode", PERMISSION_MODE,
            "--allowedTools", ",".join(call.allowed),
            "--disallowedTools", ",".join(ALWAYS_DENIED),
            "--max-budget-usd", f"{call.max_budget_usd:.2f}",
            "--max-turns", str(int(call.max_turns)),
            "--model", call.model,
            "--append-system-prompt-file", launcher.path_arg(call.instructions)]
    if call.bare:
        args += ["--bare", "--strict-mcp-config"]
    if call.tools is not None:
        if not call.tools or set(call.tools) - BARE_OK:
            raise CallError("--tools here may only name read tools.")
        args += ["--tools", ",".join(call.tools)]
    args += ["--resume", call.resume] if call.resume else ["--session-id", call.session_id]
    return args


def scrub(text: str, key: str | None) -> str:
    if key and text:
        text = text.replace(key, "[key]")
    return text


@dataclass
class Outcome:
    """What a call left behind. outcome is one of: ok, error, budget, turns, no_result,
    time_limit, stopped, could_not_start."""
    outcome: str
    exit_code: int | None = None
    session_id: str | None = None
    cost_reported_usd: float | None = None
    num_turns: int | None = None
    subtype: str = ""
    result_text: str = ""
    structured: dict | None = None
    denials: list = field(default_factory=list)
    output_tail: str = ""


def parse(stdout: str) -> dict | None:
    """The last JSON object on its own line that is a result (a login shell may print other
    lines first)."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "result":
            return d
    try:
        d = json.loads(stdout)
        return d if isinstance(d, dict) and d.get("type") == "result" else None
    except ValueError:
        return None


def outcome_of(stdout: str, stderr: str, code: int | None, key: str | None) -> Outcome:
    tail = scrub((stdout[-TAIL_CHARS // 2:] + ("\n--- stderr ---\n" + stderr[-TAIL_CHARS // 2:]
                                              if stderr.strip() else "")), key)
    d = parse(stdout)
    if d is None:
        return Outcome("no_result", code, output_tail=tail)
    subtype = str(d.get("subtype", ""))
    structured = d.get("structured_output")
    o = Outcome("ok", code, session_id=d.get("session_id"),
                cost_reported_usd=_num(d.get("total_cost_usd")),
                num_turns=d.get("num_turns") if isinstance(d.get("num_turns"), int) else None,
                subtype=subtype, result_text=scrub(str(d.get("result", "") or ""), key),
                structured=structured if isinstance(structured, dict) else None,
                denials=d.get("permission_denials") or [], output_tail=tail)
    if "budget" in subtype:
        o.outcome = "budget"
    elif "max_turns" in subtype:
        o.outcome = "turns"
    elif d.get("is_error") or (subtype and subtype != "success"):
        o.outcome = "error"
    return o


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ----- running -----

_job = None
_job_lock = threading.Lock()


def _kill_with_us(proc: subprocess.Popen) -> None:
    """Windows: put the call in a job that ends when Order Desk ends, so a crash never leaves
    a session working (and spending) unseen. Best effort elsewhere."""
    global _job
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        with _job_lock:
            if _job is None:
                class Basic(ctypes.Structure):
                    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64),
                                ("LimitFlags", wintypes.DWORD), ("c", ctypes.c_size_t),
                                ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                                ("f", ctypes.c_size_t), ("g", wintypes.DWORD),
                                ("h", wintypes.DWORD)]

                class Extended(ctypes.Structure):
                    _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6),
                                ("i", ctypes.c_size_t), ("j", ctypes.c_size_t),
                                ("k", ctypes.c_size_t), ("l", ctypes.c_size_t)]
                job = k32.CreateJobObjectW(None, None)
                info = Extended()
                info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info),
                                                       ctypes.sizeof(info)):
                    _job = job
            if _job:
                k32.AssignProcessToJobObject(_job, int(proc._handle))
    except Exception:
        pass


def _stop_gently(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGINT)
    except Exception:
        pass


def run(call: Call, launcher: Launcher, key: str | None, grace_s: float = 30.0,
        on_start=None, stop: threading.Event | None = None) -> Outcome:
    """Runs one call to its end, its time limit, or `stop`. Never raises for what the call
    does; a refusal to build it raises CallError before anything starts."""
    argv = launcher.argv(build_args(call, launcher))
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    try:
        proc = subprocess.Popen(argv, cwd=launcher.run_cwd(), env=launcher.env(key),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", creationflags=flags)
    except OSError as e:
        return Outcome("could_not_start", output_tail=scrub(f"{type(e).__name__}: {e}", key))
    _kill_with_us(proc)
    if on_start:
        on_start(proc.pid)
    out: list[str] = []
    err: list[str] = []
    readers = [threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True),
               threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)]
    for r in readers:
        r.start()
    end = time.monotonic() + call.time_limit_s
    why = None
    while proc.poll() is None:
        if time.monotonic() >= end:
            why = "time_limit"
        elif stop is not None and stop.is_set():
            why = "stopped"
        if why:
            _stop_gently(proc)
            try:
                proc.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            break
        time.sleep(0.1)
    for r in readers:
        r.join(timeout=10)
    o = outcome_of("".join(out), "".join(err), proc.returncode, key)
    if why:
        o.outcome = why
    return o


def version(launcher: Launcher, timeout_s: float = 60.0) -> str:
    """`claude --version`, recorded with every call; '' if it can't be read."""
    try:
        r = subprocess.run(launcher.argv(["--version"]), cwd=launcher.run_cwd(),
                           env=launcher.env(None), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s)
        return r.stdout.strip().splitlines()[-1][:120] if r.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""
