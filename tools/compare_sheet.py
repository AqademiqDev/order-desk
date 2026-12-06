"""A sheet's reading against a factory project's approved specs (step 3, stop 2's measure).

    python tools/compare_sheet.py --sheet 1 --project <workshop>/projects/hotel-lobby
        [--settings ../settings.toml] [--out compare.md]

Reads the sheet's answer from Order Desk's database and the project's project.yaml and
stems/*.yaml, both read only. Prints a Markdown table, row by row: key, tempo, high-pass,
channels, and for each approved stem its role, length and level, then the cost of the call.
Every difference is listed as it is; explaining each one is a person's job.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orderdesk import sheets as sh  # noqa: E402
from orderdesk.settings import load  # noqa: E402


def signed_in(c) -> str:
    keys = c.keys() if hasattr(c, "keys") else []
    init = json.loads(c["init_json"]) if "init_json" in keys and c["init_json"] else None
    if init is None:
        return "not known"
    src = init.get("apiKeySource")
    return "machine sign-in (no key)" if src == "none" else str(src)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sheet", type=int, required=True)
    ap.add_argument("--project", type=Path, required=True)
    ap.add_argument("--settings", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    s = load(a.settings) if a.settings else load()
    db = sqlite3.connect(f"file:{s.db_path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT * FROM sheets WHERE id=?", (a.sheet,)).fetchone()
    if row is None or not row["answer_json"]:
        print(f"Sheet {a.sheet} has no answer.", file=sys.stderr)
        return 1
    answer = json.loads(row["answer_json"])
    rows = sh.compare(answer, sh.load_project(a.project))
    calls = db.execute("SELECT * FROM sheet_calls WHERE sheet_id=? ORDER BY id",
                       (a.sheet,)).fetchall()
    out = [f"# Sheet {a.sheet} against {a.project.name}", "",
           f"Sheet SHA-256 {row['sha256']}", "",
           "| What | The sheet's reading | Approved | Same |", "|---|---|---|---|"]
    out += [f"| {r['what']} | {r['sheet']} | {r['approved']} | {'yes' if r['same'] else 'NO'} |"
            for r in rows]
    same = sum(r["same"] for r in rows)
    out += ["", f"{same} of {len(rows)} rows the same, {len(rows) - same} different.", "",
            "| Call | Session | Model | Claude Code | Signed in with | Cap USD |"
            " Cost USD (reported) | Turns | Outcome |", "|---|---|---|---|---|---|---|---|---|"]
    out += [f"| {c['id']} | {c['session_id']} | {c['model']} | {c['claude_version']} | "
            f"{signed_in(c)} | {c['cap_usd']:.2f} | "
            f"{'' if c['cost_reported_usd'] is None else format(c['cost_reported_usd'], '.4f')}"
            f" | {c['num_turns'] if c['num_turns'] is not None else ''} | {c['outcome']} |"
            for c in calls]
    text = "\n".join(out) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
