"""Claude Code with no chat window: one `claude -p` call per runner stage (step 3).

Builds the command, runs it with a time limit, and reads its messages. Facts this relies on
(Claude Code docs, read 5 Dec 2026):

- `--output-format stream-json --verbose` prints one JSON message a line: first the start
  message ("system"/"init": how it signed in, its tools, what it loaded), last one result
  object: result, session_id, total_cost_usd (an estimate, not the bill), num_turns,
  is_error, subtype, permission_denials and, with `--json-schema`, the answer in
  structured_output.
- In print mode a tool call that would need approval is refused, not left waiting. Every
  call here runs in dontAsk mode with the stage's allow list, so anything else is refused.
  The workshop's own deny rules and sandbox still win over the allow list.
- `--max-budget-usd` stops a call at a cap but can overshoot a little; there is no time-out
  flag, so the time limit is kept here.

No API key anywhere (decided 6 Dec 2026): every call signs in with its claude's own Claude
Code sign-in (R13's plan). No ANTHROPIC_ or CLAUDE variable reaches a call: they are dropped
from the child's environment and from WSLENV, and inside WSL the login shell unsets any its
profile set before claude starts. Every call's start message is kept and checked: a call that
signed in with a key (apiKeySource other than "none") waits for a person.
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
# The sheet reading (checked against `claude --help` of 2.1.258, 6 Dec 2026): safe mode turns off
# CLAUDE.md, skills, plugins, hooks, MCP servers, custom commands and agents, and auto-memory;
# only project settings load (the sheet's own folder has none), so the user's settings and
# hooks don't; no slash commands; no MCP servers from anywhere. Auth stays the normal sign-in.
ISOLATED = ["--safe-mode", "--setting-sources", "project", "--disable-slash-commands",
            "--strict-mcp-config"]
# A workshop call (checked against `claude --help` and free dry runs of 2.1.337, 6 Dec 2026)
# loads the workshop's own settings and CLAUDE.md, and nothing of the user's or the account's.
# --setting-sources project keeps the user's settings out, but not CLAUDE.md files: the
# --settings of workshop_settings() exclude every CLAUDE.md outside the workshop and turn
# auto-memory off. --strict-mcp-config keeps out every MCP server, the account's claude.ai
# connectors included. --disable-slash-commands keeps out skills and commands. --tools leaves
# only the tools a stage uses (no Cron, RemoteTrigger, SendMessage, Workflow, Task, ...).
WORKSHOP = ["--setting-sources", "project", "--strict-mcp-config", "--disable-slash-commands"]
WORKSHOP_TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "Bash"]
# Kept in a call's environment: where Claude Code keeps its sign-in, and git bash.
KEEP_ENV = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH"}
# Inside WSL: unset every ANTHROPIC_ and CLAUDE variable the login shell's profile set (but
# KEEP_ENV), then start claude with every argument as it is ("$@", no second quoting).
WSL_START = ('for v in ${!ANTHROPIC_@} ${!CLAUDE@}; do case $v in '
             + "|".join(sorted(KEEP_ENV)) + ') ;; *) unset "$v";; esac; done; '
             'exec "$0" "$@"')
# With --json-schema Claude Code adds this tool of its own; it only hands back the answer.
SCHEMA_TOOL = "StructuredOutput"
# From the start message ("system"/"init"), kept with the call.
INIT_KEYS = ("apiKeySource", "model", "permissionMode", "cwd", "tools", "mcp_servers",
             "plugins", "skills", "slash_commands", "memory_paths", "output_style",
             "claude_code_version")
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
            # A login shell finds claude on the user's PATH (WSL_START).
            return ["wsl.exe", "-d", self.distro, "--cd", self.wsl_cwd, "--exec", "bash",
                    "-lc", WSL_START, *self.command, *args]
        return [*self.command, *args]

    def argv_git(self, args: list[str]) -> list[str]:
        """git in the workshop (read-only uses only)."""
        if self.kind == "wsl":
            return ["wsl.exe", "-d", self.distro, "--cd", self.wsl_cwd, "--exec", "git", *args]
        return ["git", *args]

    def run_cwd(self) -> str | None:
        return None if self.kind == "wsl" else str(self.cwd)

    def where(self) -> str:
        """The workshop folder as claude sees it."""
        return self.wsl_cwd if self.kind == "wsl" else str(Path(self.cwd).resolve())

    def path_arg(self, p: Path) -> str:
        if self.kind == "wsl":
            w = to_wsl(p, self.distro)
            if w is None:
                raise CallError(f"{p} can't be reached from WSL.")
            return w
        return str(p)

    def env(self) -> dict[str, str]:
        """This process's environment with no ANTHROPIC_ or CLAUDE variable (so no key, proxy
        or parent session can sign a call in), and none named in WSLENV."""
        env = {k: v for k, v in os.environ.items() if not _signs_in(k)}
        if "WSLENV" in env:
            env["WSLENV"] = ":".join(w for w in env["WSLENV"].split(":")
                                     if w and not _signs_in(w.split("/")[0]))
        return env


def _signs_in(name: str) -> bool:
    n = name.upper()
    return n.startswith(("ANTHROPIC_", "CLAUDE")) and n not in KEEP_ENV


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
    # The sheet reading only: Claude Code's safe mode and no user settings (ISOLATED); and
    # only these tools exist at all (--tools). Other calls load the workshop's own (WORKSHOP).
    isolated: bool = False
    tools: list[str] | None = None
    # Workshop calls only: folders outside the workshop its sandbox may also write, as claude
    # sees them (the listening tickets folder). Added to the workshop's own sandbox, never
    # in place of it.
    write_dirs: list[str] = field(default_factory=list)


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
    args = ["-p", call.prompt, "--output-format", "stream-json", "--verbose",
            "--json-schema", json.dumps(call.schema, separators=(",", ":")),
            "--permission-mode", PERMISSION_MODE,
            "--allowedTools", ",".join(call.allowed),
            "--disallowedTools", ",".join(ALWAYS_DENIED),
            "--max-budget-usd", f"{call.max_budget_usd:.2f}",
            "--max-turns", str(int(call.max_turns)),
            "--model", call.model,
            "--append-system-prompt-file", launcher.path_arg(call.instructions)]
    if call.isolated:
        if call.write_dirs:
            raise CallError("A read-only call writes nowhere.")
        args += ISOLATED
        if call.tools is not None:
            if not call.tools or set(call.tools) - BARE_OK:
                raise CallError("--tools here may only name read tools.")
            args += ["--tools", ",".join(call.tools)]
    else:
        if call.tools is not None:
            raise CallError("A workshop call's tools are fixed (WORKSHOP_TOOLS).")
        args += WORKSHOP + ["--tools", ",".join(WORKSHOP_TOOLS), "--settings",
                            json.dumps(workshop_settings(launcher.where(), call.write_dirs),
                                       separators=(",", ":"))]
        # A Bash command that reads a path outside the working folders is refused in dontAsk
        # mode whatever the allow rule says (sha256sum on a ticket's copies, 7 Dec 2026), so
        # a folder it writes is a working folder too. Writes there still need an Edit rule.
        # Only folders it writes: an added folder may widen what the sandbox lets it write,
        # so the answers folder, which it only reads (with Read), is never added.
        for d in call.write_dirs:
            args += ["--add-dir", d]
    args += ["--resume", call.resume] if call.resume else ["--session-id", call.session_id]
    return args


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
    init: dict | None = None            # the start message's INIT_KEYS (stream-json only)
    failure: str = ""                   # why claude refused to start, in its own words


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


def parse_init(stdout: str) -> dict | None:
    """The start message of a stream-json run: how it signed in and what it loaded."""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "system" and d.get("subtype") == "init":
            return {k: d.get(k) for k in INIT_KEYS}
    return None


def workshop_settings(where: str, write_dirs: list[str] | tuple = ()) -> dict:
    """--settings for a workshop call: no auto-memory, and no CLAUDE.md from outside the
    workshop (`where`, the folder as claude sees it): not the user's (~/.claude of any user),
    and not one in a folder above the workshop. `write_dirs`: folders outside the workshop
    its sandbox may also write (sandbox.filesystem.allowWrite, which Claude Code adds to the
    workshop's own sandbox settings; checked on 2.1.337, 7 Dec 2026)."""
    parts = where.replace("\\", "/").rstrip("/").split("/")
    ex = ["/home/*/.claude/**", "/root/.claude/**"]
    for i in range(len(parts) - 1, 0, -1):
        up = "/".join(parts[:i])
        ex += [f"{up}/{n}" for n in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md",
                                     ".claude/rules/**")]
    out = {"autoMemoryEnabled": False, "claudeMdExcludes": ex}
    if write_dirs:
        errs = [e for d in write_dirs for e in check_write_dir(d, where)]
        if errs:
            raise CallError(" ".join(errs))
        # Claude Code reads each source's allowWrite on its own and adds them up (2.1.337).
        # The switches are said again, as strict as the factory's own, so the sandbox stays
        # on and fails closed however the sources are merged; they can only tighten.
        out["sandbox"] = dict(SANDBOX_STRICT, filesystem={"allowWrite": list(write_dirs)})
    return out


# The factory workshop's own sandbox switches (its .claude/settings.json, export d146756).
SANDBOX_STRICT = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                  "autoAllowBashIfSandboxed": False}


def check_write_dir(d: str, where: str) -> list[str]:
    """What is wrong with an extra folder a workshop call's sandbox may write: it must be one
    plain absolute folder, deep enough to be a folder of its own, and must not hold the
    workshop (that would lift the workshop's own write rules)."""
    p = str(d).replace("\\", "/").rstrip("/")
    w = str(where).replace("\\", "/").rstrip("/")
    absolute = p.startswith("/") or bool(re.match(r"^[A-Za-z]:/", p))
    if not absolute or re.search(r"[*?\[\]{}]", p) or "/../" in p + "/" or "/./" in p + "/":
        return [f"{d!r} is not one plain absolute folder."]
    if len([x for x in p.split("/") if x and not x.endswith(":")]) < 3:
        return [f"{d!r} is too near the top of the disk to open for writing."]
    if (w.lower() + "/").startswith(p.lower() + "/"):
        return [f"{d!r} holds the workshop; its write rules stay the workshop's own."]
    return []


def check_init(init: dict | None, tools: list[str] | None = None) -> list[str]:
    """What is wrong with a call's start message, in plain words. Every call: signed in with
    no key, dontAsk, no plugin but Claude Code's own, only its tools (`tools`; a workshop
    call's are WORKSHOP_TOOLS), and no MCP servers, skills, slash commands or memory."""
    tools = WORKSHOP_TOOLS if tools is None else tools
    if init is None:
        return ["Its start message was not seen, so how it signed in and what it loaded "
                "can't be checked."]
    errs = []
    if init.get("apiKeySource") != "none":
        errs.append(f"It signed in with {init.get('apiKeySource')!r}, not this machine's "
                    "Claude sign-in.")
    have = set(init.get("tools") or [])
    if not set(tools) <= have or have - set(tools) - {SCHEMA_TOOL}:
        errs.append(f"It had the tools {init.get('tools')}, not only {tools}.")
    if init.get("permissionMode") != PERMISSION_MODE:
        errs.append(f"It ran in permission mode {init.get('permissionMode')!r}.")
    # Plugins that ship inside Claude Code (path "builtin") load even in safe mode, and no flag
    # turns them off (2.1.334: telemetry, privacy, verbs); accepted, as decided 6 Dec 2026.
    # Any other plugin, installed by someone, is refused.
    plugins = [p for p in init.get("plugins") or [] if not _builtin(p)]
    if plugins:
        errs.append(f"It loaded plugins: {plugins}.")
    mem = init.get("memory_paths")
    if isinstance(mem, dict) and mem.get("auto"):
        errs.append(f"It loaded the user's auto-memory: {mem.get('auto')}.")
    elif mem:
        errs.append(f"It loaded memory: {mem}.")
    for k, what in (("mcp_servers", "MCP servers"), ("skills", "skills"),
                    ("slash_commands", "slash commands")):
        if init.get(k):
            errs.append(f"It loaded {what}: {_short(init.get(k))}.")
    return errs


def _short(v) -> str:
    if isinstance(v, list) and len(v) > 8:
        names = [x.get("name", x) if isinstance(x, dict) else x for x in v]
        return f"{len(v)}, among them {names[:8]}"
    return str(v)


def record_slug(where: str) -> str:
    """The folder name Claude Code keeps a project's session records under."""
    return re.sub(r"[^A-Za-z0-9]", "-", where)


def claude_md_loaded(launcher: Launcher, session_id: str) -> list[str] | None:
    """The CLAUDE.md files a workshop session loaded, from its own session record (the start
    message does not list them). None if the record can't be read. Only its "instructions"
    entries are read; nothing else of the record is kept."""
    slug = record_slug(launcher.where())
    if launcher.kind == "wsl":
        script = ('f="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/$1/$2.jsonl"; '
                  '[ -f "$f" ] || exit 3; grep -F \'"type":"instructions"\' "$f"; exit 0')
        try:
            r = subprocess.run(["wsl.exe", "-d", launcher.distro, "--exec", "bash", "-lc",
                                script, "_", slug, session_id], env=launcher.env(),
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0:
            return None
        lines = r.stdout.splitlines()
    else:
        base = Path(launcher.env().get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        try:
            text = (base / "projects" / slug / f"{session_id}.jsonl").read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            return None
        lines = [x for x in text.splitlines() if '"instructions"' in x]
    files = []
    for line in lines:
        try:
            a = json.loads(line).get("attachment") or {}
        except (ValueError, AttributeError):
            continue
        if isinstance(a, dict) and a.get("type") == "instructions":
            files += [str(x.get("path")) for x in a.get("files") or [] if isinstance(x, dict)]
    return sorted(set(files))


def check_claude_md(files: list[str] | None, where: str) -> list[str]:
    """What is wrong with the CLAUDE.md files a workshop session loaded: none from outside
    the workshop, and the workshop's own among them."""
    if files is None:
        return ["Its session record was not found, so the CLAUDE.md files it loaded can't be "
                "checked."]
    def norm(p: str) -> str:
        return p.replace("\\", "/").rstrip("/").lower()
    w = norm(where)
    errs = []
    outside = [f for f in files if not norm(f).startswith(w + "/")]
    if outside:
        errs.append(f"It loaded CLAUDE.md files from outside the workshop: {outside}.")
    if w + "/claude.md" not in [norm(f) for f in files]:
        errs.append("The workshop's own CLAUDE.md did not load.")
    return errs


def _builtin(p) -> bool:
    return (isinstance(p, dict) and p.get("path") == "builtin"
            and str(p.get("source", "")).endswith("@builtin"))


def init_matters(o: Outcome) -> bool:
    """Whether a call's start message is checked: not when it never started, nor when it was
    cut off before printing one (it waits for a person as "interrupted" all the same)."""
    if o.outcome == "could_not_start":
        return False
    return not (o.init is None and o.outcome in ("stopped", "interrupted", "time_limit"))


def outcome_of(stdout: str, stderr: str, code: int | None) -> Outcome:
    tail = stdout[-TAIL_CHARS // 2:] + ("\n--- stderr ---\n" + stderr[-TAIL_CHARS // 2:]
                                        if stderr.strip() else "")
    init = parse_init(stdout)
    d = parse(stdout)
    if d is None:
        return Outcome("no_result", code, output_tail=tail, init=init)
    subtype = str(d.get("subtype", ""))
    if d.get("startup_failure_reason"):
        # claude refused to start (a sandbox the settings require is missing, say): it never
        # began, so it is "could_not_start", with its reason in its own words.
        errors = [str(e) for e in d.get("errors") or [] if e]
        why = str(d["startup_failure_reason"]) + (": " + errors[0] if errors else "")
        return Outcome("could_not_start", code, session_id=d.get("session_id"),
                       cost_reported_usd=_num(d.get("total_cost_usd")),
                       num_turns=d.get("num_turns") if isinstance(d.get("num_turns"), int)
                       else None, subtype=subtype, output_tail=tail, init=init,
                       failure=why[:400])
    structured = d.get("structured_output")
    o = Outcome("ok", code, session_id=d.get("session_id"),
                cost_reported_usd=_num(d.get("total_cost_usd")),
                num_turns=d.get("num_turns") if isinstance(d.get("num_turns"), int) else None,
                subtype=subtype, result_text=str(d.get("result", "") or ""),
                structured=structured if isinstance(structured, dict) else None,
                denials=d.get("permission_denials") or [], output_tail=tail, init=init)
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


def run(call: Call, launcher: Launcher, grace_s: float = 30.0,
        on_start=None, stop: threading.Event | None = None) -> Outcome:
    """Runs one call to its end, its time limit, or `stop`. Never raises for what the call
    does; a refusal to build it raises CallError before anything starts."""
    argv = launcher.argv(build_args(call, launcher))
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    try:
        proc = subprocess.Popen(argv, cwd=launcher.run_cwd(), env=launcher.env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", creationflags=flags)
    except OSError as e:
        return Outcome("could_not_start", output_tail=f"{type(e).__name__}: {e}")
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
    o = outcome_of("".join(out), "".join(err), proc.returncode)
    if why:
        o.outcome = why
    return o


def version(launcher: Launcher, timeout_s: float = 60.0) -> str:
    """`claude --version`, recorded with every call; '' if it can't be read."""
    try:
        r = subprocess.run(launcher.argv(["--version"]), cwd=launcher.run_cwd(),
                           env=launcher.env(), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s)
        return r.stdout.strip().splitlines()[-1][:120] if r.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""
