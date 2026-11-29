"""The ledger: where each accepted sound came from and who approved it.

Append-only. Each row goes to the SQLite ledger table and to a JSONL mirror that can be read
without the app. Plan v0.5 section 09, rule 03: model, date, prompt, fingerprints,
processing and who approved it.
"""

from __future__ import annotations

import json
from pathlib import Path

from .db import Db, now


def append(db: Db, jsonl: Path, loop_id: int, entry: dict) -> dict:
    row = {"at": now(), "loop_id": loop_id, **entry}
    text = json.dumps(row, sort_keys=True, ensure_ascii=False)
    db.run("INSERT INTO ledger(at, loop_id, entry_json) VALUES (?,?,?)", row["at"], loop_id, text)
    jsonl.parent.mkdir(parents=True, exist_ok=True)
    with open(jsonl, "a", encoding="utf-8") as f:
        f.write(text + "\n")
    return row


def entries(db: Db) -> list[dict]:
    return [json.loads(r["entry_json"]) for r in db.all("SELECT entry_json FROM ledger ORDER BY id")]
