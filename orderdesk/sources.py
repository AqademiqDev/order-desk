"""Recorded sounds for the factory lane: licence checks and trial bundles (step 2, stop 3).

Freesound's API is free for non-commercial use only, so there is no API here (step 2,
decision 5 C). The person searches freesound.org in their own browser and pastes the link
with the file they downloaded, or picks a file from a local sample library. Order Desk checks
the licence against the factory's own list, pins the file by SHA-256, and after the ear ticks
it, writes a trial bundle in the factory's exact format:

    <bundle>/files/<set>/<file>        unchanged bytes of the download
    <bundle>/licences/<file>           the saved licence page or text, where there is one
    <bundle>/MANIFEST.sha256           lines to append to assets/trial/MANIFEST.sha256
    <bundle>/ledger-rows.csv           rows to append to assets/trial/ledger-trial.csv
    <bundle>/copy-into-trial.sh        the guarded command the producer runs in the workshop

Order Desk never writes into the factory: the producer runs the command (factory
docs/09_WORKFLOWS.md; the factory's own T-B commands have the same shape).
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from pathlib import Path

# The factory's list (core/house_defaults.yaml, licences_allowed), and its delivery check C12.
ALLOWED_LICENCES = ("CC0", "CC0 1.0", "CC BY 3.0", "CC BY 4.0", "Iowa MIS terms")
NEEDS_CREDIT = ("CC BY 3.0", "CC BY 4.0")
# Refused, with the reason in plain words.
REFUSED_LICENCES = {
    "CC BY-NC": "non-commercial: not for paying venues",
    "CC BY-NC 3.0": "non-commercial: not for paying venues",
    "CC BY-NC 4.0": "non-commercial: not for paying venues",
    "CC Sampling+": "not on the factory's list",
    "CC BY-SA": "share-alike is the producer's call and not on the factory's list",
    "Other": "not on the factory's list",
}
AUDIO_EXT = (".wav", ".flac", ".aif", ".aiff")
SAFE = re.compile(r"[^A-Za-z0-9._-]+")
FREESOUND = re.compile(
    r"^https?://(?:www\.)?freesound\.org/(?:people/(?P<user>[^/]+)/sounds/(?P<id1>\d+)|s/(?P<id2>\d+))/?$")


class SourceError(Exception):
    pass


def safe_name(name: str) -> str:
    """An ASCII file or folder name (the handover: ASCII file names)."""
    out = SAFE.sub("_", name.strip()).strip("._")
    return out[:120] or "sound"


def parse_freesound(url: str) -> dict:
    m = FREESOUND.match(url.strip())
    if not m:
        raise SourceError("That isn't a Freesound sound link (https://freesound.org/people/<name>"
                          "/sounds/<number>/).")
    return {"freesound_id": int(m.group("id1") or m.group("id2")),
            "creator": m.group("user") or ""}


@dataclass
class SourceIn:
    set_name: str
    origin: str  # "freesound", "library" or "file"
    licence: str
    title: str = ""
    creator: str = ""
    url: str = ""
    terms_quote: str = ""  # Iowa MIS terms, word for word


def check_licence(s: SourceIn, has_licence_page: bool) -> list[str]:
    """Why a source can't be used, in plain words. Empty when it can."""
    errs = []
    if s.licence in REFUSED_LICENCES:
        errs.append(f"{s.licence}: {REFUSED_LICENCES[s.licence]}.")
    elif s.licence not in ALLOWED_LICENCES:
        errs.append(f"{s.licence or 'No licence'} is not on the factory's list "
                    f"({', '.join(ALLOWED_LICENCES)}).")
    if s.licence in NEEDS_CREDIT and not (s.creator.strip() and s.url.strip().startswith("http")):
        errs.append("A CC BY sound needs its creator and its link, for the credit.")
    if s.licence == "Iowa MIS terms":
        if "without restrictions" not in s.terms_quote:
            errs.append("Quote the Iowa terms word for word (they end \"used for any projects, "
                        "without restrictions\").")
        if not has_licence_page:
            errs.append("Save the Iowa terms page with the sound.")
    if s.origin == "freesound":
        try:
            parse_freesound(s.url)
        except SourceError as e:
            errs.append(str(e))
    if not SAFE.sub("", s.set_name) or safe_name(s.set_name) != s.set_name.strip():
        errs.append("Name the set with letters, digits, dot, dash or underscore, for example "
                    "freesound-rain or vcsl-grand.")
    return errs


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def source_text(row: dict) -> str:
    """The ledger's source column: title, creator and link, as the factory's rows read."""
    parts = [row.get("title") or row.get("original_name") or "sound"]
    if row.get("creator"):
        parts[0] += f" by {row['creator']}"
    if row.get("url"):
        parts.append(row["url"])
    text = ", ".join(parts)
    if row.get("terms_quote"):
        text += (f" (terms, word for word: '{row['terms_quote']}'; the page saved as "
                 f"assets/trial/licences/{row['licence_name']})")
    return text


def ledger_rows(rows: list[dict], who: str, day: str, order_label: str) -> str:
    """CSV rows in the factory's columns (file, source, licence, commercial_ok, added_by, date,
    notes), no header: appended to assets/trial/ledger-trial.csv."""
    buf = io.StringIO()
    out = csv.writer(buf, lineterminator="\n")
    for r in rows:
        out.writerow([
            f"assets/trial/{r['set_name']}/{r['file_name']}", source_text(r), r["licence"], "yes",
            who, day,
            f"Trial copy for listening and readings only, not for delivery; unchanged bytes of "
            f"the download ({order_label}, set {r['set_name']}). File SHA-256 {r['sha256']}.",
        ])
    return buf.getvalue()


def copy_script(set_name: str, files: list[tuple[str, str]], licences: list[tuple[str, str]],
                n_rows: int, made: str) -> str:
    """The guarded command, in the factory's T-B form. Run by the producer in the workshop.

    It refuses production, checks every file against its SHA-256 before copying, refuses a set
    that is there already, keeps a backup of the manifest and the trial ledger and puts them
    back on any failure, checks the copies byte for byte, and reads the new rows back with the
    factory's own blocks.takes. Nothing is committed: assets/trial/ is not tracked.
    """
    pairs = " ".join(f'"{n} {s}"' for n, s in files)
    lic_pairs = " ".join(f'"{n} {s}"' for n, s in licences)
    return f'''#!/usr/bin/env bash
# Made by Order Desk on {made}. Copies the trial set "{set_name}" into the stem factory's
# assets/trial/. Review it, then run it yourself in the workshop:  bash <this file>
# Run it once. It refuses production, a set already there, or any file that differs from its pin.
set -u
HERE="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
W="${{FACTORY_WORKSHOP:-$HOME/stem-factory-dev}}"
PY="${{PY:-.venv/bin/python}}"
( cd "$W" || {{ echo "No workshop at $W. Nothing done."; exit 1; }}
  [ "$(cat .factory-mode 2>/dev/null)" != production ] || {{ echo "This is production. Nothing done."; exit 1; }}
  SET={set_name}
  D=assets/trial/$SET; LD=assets/trial/licences; M=assets/trial/MANIFEST.sha256; L=assets/trial/ledger-trial.csv
  [ -f "$L" ] || {{ echo "No $L here. Nothing copied."; exit 1; }}
  for pair in {pairs}; do set -- $pair
    [ "$(sha256sum < "$HERE/files/$SET/$1" | cut -d' ' -f1)" = "$2" ] || {{ echo "$1 is not SHA-256 $2: nothing copied."; exit 1; }}
  done
  for pair in {lic_pairs}; do set -- $pair
    [ "$(sha256sum < "$HERE/licences/$1" | cut -d' ' -f1)" = "$2" ] || {{ echo "licence $1 is not SHA-256 $2: nothing copied."; exit 1; }}
    [ -e "$LD/$1" ] && {{ echo "$LD/$1 exists already: nothing copied."; exit 1; }}
  done
  [ -e "$D" ] && {{ echo "$D exists already: nothing copied."; exit 1; }}
  grep -q "assets/trial/$SET/" "$L" "$M" 2>/dev/null && {{ echo "The manifest or the ledger names $SET already: nothing copied."; exit 1; }}
  B=$(mktemp -d) && cp -p "$L" "$B/" && {{ [ ! -f "$M" ] || cp -p "$M" "$B/"; }} || {{ echo "No backup of the manifest and the ledger: nothing copied."; exit 1; }}
  undo() {{ msg="$1"; rm -rf "$D"; for pair in {lic_pairs}; do set -- $pair; rm -f "$LD/$1"; done
           if [ -f "$B/MANIFEST.sha256" ]; then cp -p "$B/MANIFEST.sha256" "$M"; else rm -f "$M"; fi
           cp -p "$B/ledger-trial.csv" "$L"; rm -rf "$B"; echo "$msg: everything put back, nothing copied."; exit 1; }}
  mkdir -p "$D" "$LD" && cp "$HERE/files/$SET/"* "$D/" || undo "A copy failed"
  for pair in {lic_pairs}; do set -- $pair; cp "$HERE/licences/$1" "$LD/$1" || undo "A licence copy failed"; done
  for pair in {pairs}; do set -- $pair; cmp -s "$HERE/files/$SET/$1" "$D/$1" || undo "$1 differs from its source"; done
  cat "$HERE/MANIFEST.sha256" >> "$M" || undo "The manifest was not written"
  grep -E "assets/trial/(licences/)?$SET" "$M" | sha256sum -c - || undo "The manifest's new lines do not check"
  cat "$HERE/ledger-rows.csv" >> "$L" || undo "The trial ledger rows were not written"
  "$PY" -B - "$SET" {n_rows} <<'PY' || undo "The trial ledger rows did not read back"
import sys
sys.path.insert(0, ".")
from blocks import takes
set_name, n = sys.argv[1], int(sys.argv[2])
rows = {{f: r for f, r in takes.trial_ledger(".").items() if f.startswith(f"assets/trial/{{set_name}}/")}}
bad = []
for f, r in rows.items():
    try:
        import soundfile as sf
        ch = "mono" if sf.info(f).channels == 1 else "left"
        takes.read_trial(f, r["file_sha256"], ch, ".")
    except Exception as exc:
        bad.append(f"{{f}}: {{exc}}")
print("trial ledger rows:", len(rows), "of", n, "read back by blocks.takes" if not bad and len(rows) == n else "NOT as written")
for b in bad:
    print(" ", b)
sys.exit(0 if not bad and len(rows) == n else 1)
PY
  rm -rf "$B"; ls -la "$D"; echo "TRIAL: set $SET copied and checked; manifest $(grep -c '' "$M") lines; trial ledger $(grep -c '' "$L") lines" )
'''
