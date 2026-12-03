"""A stand-in for a factory session, for the ticket bridge (step 2, stop 2).

Does what a Claude Code session in the workshop will do with its own file tools, following
the proposed factory doc (docs/factory/11_LISTENING_DESK.md):

  drop  writes the audio into inbox/<id>/audio/, then ticket.json last
  read  waits for answers/<id>.json, checks it answers this exact ticket, prints the answers
        word for word, and moves inbox/<id> to done/<id>

    python tools/fake_factory_session.py drop --desk <workshop>/renders/_desk --id hotel-ear-1
    python tools/fake_factory_session.py read --desk <workshop>/renders/_desk --id hotel-ear-1

The audio is synthesized, at the factory's house format (48 kHz, 24-bit, mono).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 48_000


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tone(freqs, seconds=6.0, level_db=-20.0, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    x = sum(np.sin(2 * np.pi * f * t + rng.uniform(0, 6)) * np.exp(-t * 0.3) for f in freqs)
    x = x / (np.max(np.abs(x)) + 1e-12)
    return x * 10 ** (level_db / 20)


def write(folder: Path, name: str, x) -> tuple[str, str]:
    path = folder / "audio" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), x, SR, subtype="PCM_24")
    return f"audio/{name}", sha256(path)


def drop(desk: Path, tid: str) -> Path:
    folder = desk / "inbox" / tid
    if (folder / "ticket.json").exists():
        sys.exit(f"{tid} already exists; a ticket is never rewritten.")
    folder.mkdir(parents=True, exist_ok=True)
    a, a_sha = write(folder, "grand_felt.wav", tone([261.6, 329.6, 392.0], seed=1))
    b, b_sha = write(folder, "upright_soft.wav", tone([261.6, 311.1, 392.0], seed=2))
    stem, stem_sha = write(folder, "HTL_Z1_R1_seed_1.wav", tone([196.0, 293.7], 8.0, -22, 3))
    levels = []
    for db in (-6, -3, 0):
        rel, sha = write(folder, f"pulse_{-db}dB_down.wav", tone([110.0], 4.0, -24 + db, 4))
        levels.append({"id": f"m{-db}", "label": f"{db} dB" if db else "As made",
                       "audio": rel, "sha256": sha})
    ticket = {
        "schema": "orderdesk.ticket/1",
        "id": tid,
        "from": "factory",
        "project": "hotel-lobby",
        "kind": "instrument_check",
        "title": "Recorded piano: which take set, and the pad's listening lines",
        "context": "Demos at the stem's real length, alone. Rendered by the fake session.",
        "session": "fake_factory_session.py",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "questions": [
            {"id": "q1", "type": "pick_one",
             "text": "Which set sounds most like a soft felt piano?",
             "options": [{"id": "grand", "label": "Grand, felt", "audio": a, "sha256": a_sha},
                         {"id": "upright", "label": "Upright, soft", "audio": b,
                          "sha256": b_sha}]},
            {"id": "q2", "type": "tick_lines", "audio": stem, "sha256": stem_sha,
             "text": "LISTEN FOR, on the pad",
             "lines": ["Must not sound like rain, wind, sea, hiss or static",
                       "No join can be heard"],
             "listen_at_s": [0, 7.5]},
            {"id": "q3", "type": "keep_toss_change", "audio": stem, "sha256": stem_sha,
             "text": "The pad as a whole"},
            {"id": "q4", "type": "pass_fail", "audio": stem, "sha256": stem_sha,
             "text": "Any join you can hear?", "default": "pass"},
            {"id": "q5", "type": "pick_level", "text": "Which level for the pulse?",
             "options": levels, "default": "m3"},
        ],
    }
    # ticket.json last, written whole: its presence tells the desk the ticket is ready.
    part = folder / "ticket.json.part"
    part.write_text(json.dumps(ticket, indent=2) + "\n", encoding="utf-8")
    os.replace(part, folder / "ticket.json")
    return folder


def read(desk: Path, tid: str, wait_s: float = 0.0) -> dict:
    answers = desk / "answers" / f"{tid}.json"
    end = time.time() + wait_s
    while not answers.exists():
        if time.time() >= end:
            sys.exit(f"No answers yet for {tid}.")
        time.sleep(1.0)
    record = json.loads(answers.read_text(encoding="utf-8"))
    ticket = desk / "inbox" / tid / "ticket.json"
    if record.get("ticket_sha256") != sha256(ticket):
        sys.exit("The answers belong to a different ticket.json; not used.")
    print(f"ANSWERS for {tid}, by {record['by']} ({record['role']}) at {record['at']}, "
          "word for word:")
    for a in record["answers"]:
        print(f"  {a['question']} [{a['type']}]: {json.dumps(a['value'], ensure_ascii=False)}"
              + (f"  change: {json.dumps(a['change'], ensure_ascii=False)}" if a.get("change")
                 else "")
              + (f"  note: {a['note']}" if a.get("note") else ""))
    done = desk / "done" / tid
    done.parent.mkdir(parents=True, exist_ok=True)
    os.replace(desk / "inbox" / tid, done)
    return record


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["drop", "read"])
    ap.add_argument("--desk", required=True, type=Path)
    ap.add_argument("--id", required=True)
    ap.add_argument("--wait", type=float, default=0.0)
    args = ap.parse_args()
    if args.command == "drop":
        print(drop(args.desk, args.id))
    else:
        read(args.desk, args.id, args.wait)
    return 0


if __name__ == "__main__":
    sys.exit(main())
