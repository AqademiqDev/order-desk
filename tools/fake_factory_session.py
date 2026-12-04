"""A stand-in for a factory session, for listening tickets (LISTENING_TICKETS.md, draft v0.1).

Does what a Claude Code session in the workshop will do with its own file tools:

  write  writes a ticket into <tickets>/.tmp-<id>/ (audio, MANIFEST.sha256, ticket.json) and
         renames it to <tickets>/<id>/ as its last step
  read   reads <answers>/<id>.json, refuses it as section 6.2 says (ticket_sha256, every
         heard SHA-256, every question answered), and prints the ear lines word for word

    python tools/fake_factory_session.py write --tickets ~/listening/tickets [--shape example]
    python tools/fake_factory_session.py read --tickets ~/listening/tickets \\
        --answers ~/listening/answers --id <ticket_id>

The audio is synthesized at the factory's house format (48 kHz, 24-bit). Shapes:
  example    section 8 word for word: a pick_one with play_with, then a pick_step
  all_types  one question of each type: pick_one, pick_any, pass_fail, keep_toss, pick_step,
             note
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 48_000
HEAD = "0000000000000000000000000000000000000000"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tone(freqs, seconds=6.0, level_db=-20.0, seed=0, channels=1):
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    x = sum(np.sin(2 * np.pi * f * t + rng.uniform(0, 6)) for f in freqs)
    x = x / (np.max(np.abs(x)) + 1e-12) * 10 ** (level_db / 20)
    return np.stack([x, x * 0.9], axis=1) if channels == 2 else x


def stepped(levels_db, step_s, seed=0):
    return np.concatenate([tone([220.0, 330.0], step_s, db, seed) for db in levels_db])


class Writer:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.manifest: list[tuple[str, str]] = []

    def wav(self, name: str, x) -> dict:
        path = self.tmp / "audio" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(path), x, SR, subtype="PCM_24")
        rel, sha = f"audio/{name}", sha256(path)
        self.manifest.append((rel, sha))
        return {"rel": rel, "sha256": sha}


def _file(w: dict, label: str, listen_at=(), play_with="") -> dict:
    return {"file": w["rel"], "label": label, "sha256": w["sha256"],
            "source_path": "renders/fake/" + w["rel"].split("/")[-1],
            "listen_at": list(listen_at), "play_with": play_with}


def example_questions(w: Writer) -> list[dict]:
    """Section 8: three pad seeds with the zone mix, then a level from a stepped file."""
    mix = w.wav("HOST_zone_mix.wav", tone([110.0, 165.0], 6.0, -24.0, 9))
    seeds = [w.wav(f"HOST_pad_seed{n}.wav", tone([261.6, 329.6], 6.0, -22.0, n))
             for n in range(3)]
    levels = w.wav("HOST_pad_levels.wav", stepped([-20, -22, -24], 2.0, 5))
    return [
        {"id": "q1", "type": "pick_one", "prompt": "Which pad sounds most even and real?",
         "files": [_file(s, f"seed {n}", ["0:04 join"], mix["rel"])
                   for n, s in enumerate(seeds)],
         "options": ["seed 0", "seed 1", "seed 2"], "default": "seed 0", "allow_change": True,
         "readings": {"seed 0": "-22.0 LUFS, -3.4 dBTP, worst join -0.8 dB",
                      "seed 1": "-22.0 LUFS, -3.1 dBTP, worst join -1.2 dB",
                      "seed 2": "-22.0 LUFS, -3.6 dBTP, worst join -0.6 dB"}},
        {"id": "q2", "type": "pick_step", "prompt": "Which level sits best under the zone mix?",
         "files": [_file(levels, "stepped file")],
         "options": [{"label": "-20 LUFS", "start": "0:00", "end": "0:02"},
                     {"label": "-22 LUFS", "start": "0:02", "end": "0:04"},
                     {"label": "-24 LUFS", "start": "0:04", "end": "0:06"}],
         "default": "-22 LUFS", "allow_change": False, "readings": {}},
    ]


def all_type_questions(w: Writer) -> list[dict]:
    q = example_questions(w)
    pad = w.wav("pad_R1.wav", tone([196.0, 293.7], 4.0, -22.0, 3, channels=2))
    pulse = w.wav("pulse_R4.wav", tone([110.0], 4.0, -24.0, 4))
    q += [
        {"id": "q3", "type": "pick_any", "prompt": "Which of these may go in the pool?",
         "files": [_file(pad, "pad"), _file(pulse, "pulse")], "options": ["pad", "pulse"],
         "default": ["pad"], "readings": {"pad": "-22.0 LUFS", "pulse": "-24.0 LUFS"}},
        {"id": "q4", "type": "pass_fail", "prompt": "No join can be heard.",
         "files": [_file(pad, "pad", ["0:02 join"])], "default": "pass"},
        {"id": "q5", "type": "keep_toss", "prompt": "The pulse as a whole.",
         "files": [_file(pulse, "pulse")], "allow_change": True},
        {"id": "q6", "type": "note", "prompt": "Anything else you heard?", "files": []},
    ]
    return q


def write(tickets: Path, tid: str | None = None, shape: str = "example") -> str:
    stamp = datetime.now().astimezone()
    tid = tid or f"lnl-brio-b7-{stamp:%Y%m%d-%H%M}-1"
    final, tmp = tickets / tid, tickets / f".tmp-{tid}"
    if final.exists():
        sys.exit(f"{tid} already exists; a ticket is never rewritten.")
    tmp.mkdir(parents=True)
    w = Writer(tmp)
    questions = example_questions(w) if shape == "example" else all_type_questions(w)
    ticket = {
        "schema": "r13.listening-ticket/1",
        "ticket_id": tid,
        "created": stamp.isoformat(timespec="seconds"),
        "source": {"lane": "factory", "project": "lobo-listone", "step": "B7",
                   "plan_section": "notes/plan-brio.md section 31", "workshop_head": HEAD,
                   "mode": "make"},
        "title": "Brio Host pad: pick the seed, then its level",
        "kind": "order_picks",
        "waiting": ["LNL_Z3_HOST_pad"],
        "notes": "Headphones. Play q1 alone first, then with the zone mix.",
        "questions": questions,
    }
    (tmp / "MANIFEST.sha256").write_text(
        "".join(f"{sha}  {rel}\n" for rel, sha in w.manifest), encoding="utf-8")
    (tmp / "ticket.json").write_text(json.dumps(ticket, indent=2) + "\n", encoding="utf-8")
    os.rename(tmp, final)  # The last step: the ticket appears whole.
    return tid


def read(tickets: Path, answers: Path, tid: str) -> dict:
    """Section 6.2: refuse, changing nothing, unless the answers fit this exact ticket."""
    record = json.loads((answers / f"{tid}.json").read_text(encoding="utf-8"))
    folder = tickets / tid
    ticket = json.loads((folder / "ticket.json").read_text(encoding="utf-8"))
    if record.get("schema") != "r13.listening-answers/1":
        sys.exit("Not an r13.listening-answers/1 file; not used.")
    if record.get("ticket_sha256") != sha256(folder / "ticket.json"):
        sys.exit("The answers belong to a different ticket.json; not used.")
    by_id = {a["id"]: a for a in record["answers"]}
    for q in ticket["questions"]:
        a = by_id.get(q["id"])
        if a is None or a.get("answer") in (None, ""):
            sys.exit(f"{q['id']} has no answer; not used.")
        for h in a.get("heard", []):
            if sha256(folder / h["file"]) != h["sha256"]:
                sys.exit(f"{q['id']}: {h['file']} heard differs from the ticket's; not used.")
    date = record["answered_at"][:10]
    print(f"ANSWERS for {tid}, word for word:")
    for a in record["answers"]:
        answer = a["answer"] if isinstance(a["answer"], str) else ", ".join(a["answer"])
        line = f"  {a['id']} ear ({record['answered_by']}, {date}): {answer}; {a['note']}"
        if a.get("change"):
            line += "  change: " + json.dumps(a["change"], ensure_ascii=False)
        print(line)
    return record


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["write", "read"])
    ap.add_argument("--tickets", required=True, type=Path)
    ap.add_argument("--answers", type=Path)
    ap.add_argument("--id")
    ap.add_argument("--shape", choices=["example", "all_types"], default="example")
    args = ap.parse_args()
    tickets = args.tickets.expanduser()
    if args.command == "write":
        print(write(tickets, args.id, args.shape))
    else:
        if not args.answers or not args.id:
            ap.error("read needs --answers and --id")
        read(tickets, args.answers.expanduser(), args.id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
