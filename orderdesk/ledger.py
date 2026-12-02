"""The ledger: where each accepted sound came from and who approved it.

Append-only. Each row goes to the SQLite ledger table, inside the transaction that accepts
the loop, and then to a JSONL mirror that can be read without the app. Plan v0.5 section 09,
rule 03: model, date, prompt, fingerprints, processing and who approved it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .db import Db, now


def append(c: sqlite3.Connection, loop_id: int, entry: dict) -> str:
    """Insert the row in an open transaction; returns its JSON text for the mirror."""
    row = {"at": now(), "loop_id": loop_id, **entry}
    text = json.dumps(row, sort_keys=True, ensure_ascii=False)
    c.execute("INSERT INTO ledger(at, loop_id, entry_json) VALUES (?,?,?)", (row["at"], loop_id,
                                                                            text))
    return text


def correct(c: sqlite3.Connection, ledger_row_id: int, note: str, recorded_by: str) -> str:
    """Append a correction to an earlier row. Rows are never changed, so a wrong row is
    answered by a later one that names it. Returns its JSON text for the mirror."""
    row = c.execute("SELECT loop_id FROM ledger WHERE id=?", (ledger_row_id,)).fetchone()
    if row is None:
        raise ValueError(f"No ledger row {ledger_row_id}.")
    return append(c, row[0], {"kind": "correction", "corrects_row": ledger_row_id,
                              "note": note, "recorded_by": recorded_by})


def is_correction(entry: dict) -> bool:
    return entry.get("kind") == "correction"


def mirror(jsonl: Path, texts: list[str]) -> None:
    """Append committed rows to the JSONL mirror."""
    if not texts:
        return
    jsonl.parent.mkdir(parents=True, exist_ok=True)
    with open(jsonl, "a", encoding="utf-8") as f:
        for text in texts:
            f.write(text + "\n")


def entries(db: Db) -> list[dict]:
    return [json.loads(r["entry_json"]) for r in db.all("SELECT entry_json FROM ledger ORDER BY id")]
