"""Rules checked by reading the code, like the engine's real-time audit.

- The app never deletes a file (plan v0.5 section 08): unused files are set aside.
- The ledger is append-only.
- Nothing but the Gemini lane talks to the network, and the app never sends to a client.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "orderdesk"
CODE = {p: p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}

DELETE_CALLS = [r"os\.remove\(", r"os\.unlink\(", r"\.unlink\(", r"shutil\.rmtree\(",
                r"os\.rmdir\(", r"\.rmdir\(", r"send2trash"]


def test_no_module_deletes_files():
    hits = [(p.name, pat) for p, text in CODE.items() for pat in DELETE_CALLS
            if re.search(pat, text)]
    assert not hits


def test_the_ledger_is_append_only():
    for p, text in CODE.items():
        assert not re.search(r"UPDATE\s+ledger", text, re.I), p
        assert not re.search(r"DELETE\s+FROM\s+ledger", text, re.I), p
    assert "open(jsonl, \"a\"" in CODE[SRC / "ledger.py"]


def test_no_network_code_outside_the_gemini_lane():
    net = [r"\bimport requests\b", r"\burllib\.request\b", r"\bhttp\.client\b", r"\bsmtplib\b",
           r"\bsocket\b", r"\bhttpx\b", r"from google import genai"]
    # Lyria (the only outside call) and our own splitter, which must be on this machine.
    allowed = {SRC / "lanes" / "lyria.py", SRC / "lanes" / "splitter_http.py"}
    hits = [(p.name, pat) for p, text in CODE.items() if p not in allowed for pat in net
            if re.search(pat, text)]
    assert not hits


def test_no_code_path_skips_permission_checks():
    """The runner never asks Claude Code for a mode that skips its permission checks
    (step 3, decision 2)."""
    for p, text in CODE.items():
        assert "dangerously-skip-permissions" not in text, p
        assert "bypassPermissions" not in text, p
        assert "allow-dangerously" not in text, p
    cli = CODE[SRC / "claude_cli.py"]
    assert 'PERMISSION_MODE = "dontAsk"' in cli
    assert '"--permission-mode", PERMISSION_MODE' in cli


def test_order_desk_only_reads_the_workshop():
    """Sessions the runner starts work in the workshop; Order Desk itself only reads it."""
    import inspect
    from orderdesk.runner import Workshop
    src = inspect.getsource(Workshop)
    for pat in (r"write_text", r"write_bytes", r"open\([^)]*['\"][wa]", r"mkdir", r"rename",
                r"replace\(", r"shutil", r"touch",
                r"[\"'](add|commit|checkout|reset|push|rm|mv|stash|clean)[\"']"):
        assert not re.search(pat, src), pat
