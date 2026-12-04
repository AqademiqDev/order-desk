"""Engine checks for a zone (step 2, stop 4).

A zone here is a set of stems, each with a role and an origin: factory stems from a factory
delivery's Zone folder, plus the order's accepted Gemini loops. Order Desk:

1. checks the zone against the engine's pool rules first, in plain words (every role has a
   factory stem, at most 4 stems a role, one length a role, one sample rate);
2. writes a trial scenes.json (manifest 1.1) in data/checks/<id>/, pointing at the stems
   where they are (a stem on another drive is copied in; nothing in the delivery changes);
3. runs prism_sweep.exe --stem-check (the readiness balance on every pool slice);
4. runs engine_runner.py in its own process: the level calibration through the engine's
   public C ABI, and the four check mixes.

Order Desk never changes the engine. The two binaries are release builds of prism-core,
kept outside the repo (settings: engine_dir).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import soundfile as sf

from .intake import REQUIRED_ROLES, ROLES

MAX_POOL = 4  # The engine's kMaxPoolSize.
SWEEP_EXE = "prism_sweep.exe" if os.name == "nt" else "prism_sweep"
CORE_LIB = {"nt": "prism_core.dll"}.get(os.name, "libprism_core.so")
STEM_CHECK_TIMEOUT_S = 1800.0
RUNNER_TIMEOUT_S = 1800.0

# The factory names its stems by a numbered role and a word (LNL_Z1_R1_pad_97s.wav). The
# default map to an engine role (decision 3: a default, changeable per stem) reads the word
# first, then the number: R1 to R6 mean the same in every LNL zone (R1 pad, R2 the moving line,
# R3 texture, R4 pulse, R6 foundation) while the words change (pedal, drone, canopy,
# rootdrone). Accents (R5) have no default: the lead already holds R2, and a role plays one
# length.
FACTORY_WORDS = {"pad": "bed", "foundation": "sub", "texture": "air", "pulse": "pulse",
                 "movement": "lead"}
FACTORY_NUMBERS = {"1": "bed", "2": "lead", "3": "air", "4": "pulse", "6": "sub"}
_FACTORY_NAME = re.compile(r"_R(?P<num>\d+)(?P<sub>[a-z]?)_(?P<word>[a-z]+)", re.IGNORECASE)


class CheckRefused(Exception):
    """The zone breaks an engine rule; the message says which, in plain words."""


@dataclass
class Member:
    role: str
    path: str            # absolute
    origin: str          # factory or gemini
    label: str           # what the person sees: the file name or the loop
    samples: int = 0
    sample_rate: int = 0
    channels: int = 0
    sha256: str = ""         # the file as checked: the package refuses it if it changed since
    ref: int | None = None   # the loop id, for a Gemini loop

    @property
    def seconds(self) -> float:
        return self.samples / self.sample_rate if self.sample_rate else 0.0


def describe(path: Path) -> tuple[int, int, int]:
    info = sf.info(str(path))
    return int(info.frames), int(info.samplerate), int(info.channels)


# ----- factory deliveries -----

def factory_zones(root: Path | None, depth: int = 3) -> list[Path]:
    """Folders named "Zone ..." holding WAV files, under a deliveries folder."""
    if root is None or not root.is_dir():
        return []
    found: list[Path] = []

    def walk(p: Path, d: int) -> None:
        try:
            kids = sorted(p.iterdir())
        except OSError:
            return
        for k in kids:
            if not k.is_dir():
                continue
            if k.name.lower().startswith("zone") and any(k.glob("*.wav")):
                found.append(k)
            elif d > 0:
                walk(k, d - 1)

    walk(root, depth)
    return found


def factory_word(name: str) -> str:
    m = _FACTORY_NAME.search(name)
    return m.group("word").lower() if m else ""


def default_role(name: str) -> str | None:
    m = _FACTORY_NAME.search(name)
    if not m:
        return None
    word = m.group("word").lower()
    if word == "accent" or m.group("num") == "5":
        return None
    return FACTORY_WORDS.get(word) or FACTORY_NUMBERS.get(m.group("num"))


def read_zone(zone_dir: Path) -> list[dict]:
    """The zone's stems with their default roles and lengths, for the check form."""
    out = []
    for p in sorted(zone_dir.glob("*.wav")):
        samples, rate, channels = describe(p)
        out.append({"file": str(p), "name": p.name, "word": factory_word(p.name),
                    "role": default_role(p.name), "samples": samples, "sample_rate": rate,
                    "channels": channels, "seconds": round(samples / rate, 3) if rate else 0})
    return out


# ----- the rules, before anything renders -----

def check_rules(members: list[Member]) -> None:
    """Refuse a zone the engine would refuse, or that would not survive Gemini switched off."""
    if not members:
        raise CheckRefused("The zone has no stems.")
    problems: list[str] = []
    for m in members:
        if m.role not in ROLES:
            problems.append(f"{m.label}: {m.role!r} is not an engine role "
                            f"({', '.join(ROLES)}).")
    if problems:
        raise CheckRefused(" ".join(problems))
    by_role: dict[str, list[Member]] = {}
    for m in members:
        by_role.setdefault(m.role, []).append(m)
    for role in REQUIRED_ROLES:
        if role not in by_role:
            problems.append(f"The zone has no {role}. Every scene needs a bed and a sub.")
    for role in ROLES:
        ms = by_role.get(role, [])
        if not ms:
            continue
        if not any(m.origin == "factory" for m in ms):
            problems.append(
                f"The {role} has only Gemini loops. Every role needs at least one factory "
                f"stem, so the zone still plays with Gemini switched off.")
        if len(ms) > MAX_POOL:
            problems.append(f"The {role} holds {len(ms)} stems; the engine takes {MAX_POOL} "
                            f"a role at most.")
        lengths = {m.samples for m in ms}
        if len(lengths) > 1:
            parts = ", ".join(f"{m.label} {m.seconds:.3f} s" for m in ms)
            problems.append(f"The {role} holds stems of different lengths ({parts}). A role "
                            f"plays one length, so keep stems of one length in it.")
    rates = {m.sample_rate for m in members}
    if len(rates) > 1:
        parts = ", ".join(f"{m.label} {m.sample_rate} Hz" for m in members)
        problems.append(f"The stems differ in sample rate ({parts}). The engine plays one rate "
                        f"a scene.")
    if problems:
        raise CheckRefused(" ".join(problems))


# ----- the trial manifest -----

def _stem_path(stem: str, base: Path) -> str:
    try:
        return Path(os.path.relpath(stem, base)).as_posix()
    except ValueError:
        # Another drive on Windows. The engine joins every stem path onto the manifest's
        # folder, so an absolute path does not load: copy the stem in beside it.
        src = Path(stem)
        dest = base / "stems" / f"{hashlib.sha256(str(src).encode()).hexdigest()[:8]}_{src.name}"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        return dest.relative_to(base).as_posix()


def write_scene(check_dir: Path, members: list[Member], scene_id: str, key: str = "",
                generative_on: bool = True) -> Path:
    """Write scenes.json (1.1) for one scene. Stems stay where they are."""
    check_rules(members)
    check_dir.mkdir(parents=True, exist_ok=True)
    stems = []
    for role in ROLES:
        ms = [m for m in members if m.role == role]
        if not ms:
            continue
        # Factory first: the engine plays a role's first member before any pool switch.
        ms.sort(key=lambda m: m.origin != "factory")
        stems.append({"role": role,
                      "files": [{"file": _stem_path(m.path, check_dir), "origin": m.origin}
                                for m in ms]})
    manifest: dict = {"schema_version": "1.1", "default_scene": scene_id,
                      "scenes": [{"id": scene_id, "key": key or "", "stems": stems}]}
    if not generative_on:
        manifest["exclude_origins"] = ["gemini"]
    path = check_dir / "scenes.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path


# ----- the stem check -----

@dataclass
class Slice:
    slice: str
    neutral: float
    low: float
    low_change: float
    high: float
    high_change: float
    passed: bool


@dataclass
class StemCheck:
    passed: bool
    slices: list[Slice] = field(default_factory=list)
    shares: list[dict] = field(default_factory=list)
    sentences: list[str] = field(default_factory=list)
    report: str = ""


_ROW = re.compile(r"^\|\s*(?P<slice>\d+|worst)\s*\|\s*(?P<n>-?[\d.]+)\s*\|\s*(?P<l>-?[\d.]+)\s*\|"
                  r"\s*(?P<lc>[+-]?[\d.]+)\s*\|\s*(?P<h>-?[\d.]+)\s*\|\s*(?P<hc>[+-]?[\d.]+)\s*\|"
                  r"\s*(?P<v>pass|FAIL)\s*\|\s*$")
_SHARE = re.compile(r"^\|\s*(?P<role>bed|sub|pulse|lead|air)\s*\|\s*(?P<open>[^|]+?)\s*\|"
                    r"\s*(?P<under>[^|]+?)\s*\|\s*$")


def parse_stem_check(text: str) -> StemCheck:
    slices, shares = [], []
    verdict = None
    for line in text.splitlines():
        line = line.strip()
        m = _ROW.match(line)
        if m:
            slices.append(Slice(m["slice"], float(m["n"]), float(m["l"]), float(m["lc"]),
                                float(m["h"]), float(m["hc"]), m["v"] == "pass"))
            continue
        m = _SHARE.match(line)
        if m:
            under = m["under"]
            shares.append({"role": m["role"], "open": m["open"],
                           "under_lu": float(under) if re.fullmatch(r"-?[\d.]+", under)
                           else None})
            continue
        if line.startswith("**PASS**"):
            verdict = True
        elif line.startswith("**FAIL**"):
            verdict = False
    if verdict is None or not slices:
        raise RuntimeError("The stem check printed no verdict. Its output is kept in the "
                           "check folder.")
    out = StemCheck(passed=verdict and all(s.passed for s in slices), slices=slices,
                    shares=shares, report=text)
    for s in slices:
        where = "The worst pool combination" if s.slice == "worst" else (
            "The scene" if len(slices) == 1 else f"Pool slice {s.slice}")
        if s.passed:
            continue
        out.sentences.append(
            f"{where}: readiness 0 is {s.low_change:.2f} LU louder than neutral "
            f"({s.low:.2f} against {s.neutral:.2f} LUFS). It must be no louder.")
    if not out.passed:
        loudest = max((x for x in shares if x["under_lu"] is not None),
                      key=lambda x: x["under_lu"], default=None)
        tip = "Lower the sub stem, or raise the bed (and pulse), until readiness 0 is no " \
              "louder than neutral."
        if loudest and loudest["role"] == "sub":
            tip = (f"The sub is the loudest layer at neutral ({loudest['under_lu']:.1f} LU "
                   f"under the whole mix). " + tip)
        out.sentences.append(tip)
    return out


def run_stem_check(engine_dir: Path, scene: Path, out_dir: Path,
                   timeout: float = STEM_CHECK_TIMEOUT_S) -> StemCheck:
    exe = engine_dir / SWEEP_EXE
    if not exe.is_file():
        raise RuntimeError(f"{SWEEP_EXE} is not in {engine_dir}. Set engine_dir in the "
                           f"settings to the folder with the release build.")
    out_dir.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([str(exe), "--stem-check", "--scene", str(scene), "--out", str(out_dir)],
                       capture_output=True, timeout=timeout, cwd=str(out_dir))
    text = p.stdout.decode("utf-8", errors="replace")
    err = p.stderr.decode("utf-8", errors="replace").strip()
    (out_dir / "stem-check.out.txt").write_text(text + ("\n" + err if err else ""),
                                                encoding="utf-8")
    if p.returncode not in (0, 2):
        last = err.splitlines()[-1] if err else f"exit code {p.returncode}"
        raise CheckRefused("The engine refused the zone: " +
                           last.removeprefix("prism_sweep: ") + ".")
    result = parse_stem_check(text)
    if result.passed != (p.returncode == 0):
        raise RuntimeError("The stem check's verdict and its exit code disagree.")
    return result


# ----- calibration and check mixes, in their own process -----

def run_mixes(engine_dir: Path, scene: Path, out_dir: Path,
              timeout: float = RUNNER_TIMEOUT_S) -> dict:
    lib = engine_dir / CORE_LIB
    if not lib.is_file():
        raise RuntimeError(f"{CORE_LIB} is not in {engine_dir}. Set engine_dir in the "
                           f"settings to the folder with the release build.")
    runner = Path(__file__).with_name("engine_runner.py")
    p = subprocess.run([sys.executable, "-I", str(runner), "--dll", str(lib), "--scene",
                        str(scene), "--out", str(out_dir)], capture_output=True,
                       timeout=timeout)
    err = p.stderr.decode("utf-8", errors="replace").strip()
    if p.returncode != 0:
        last = err.splitlines()[-1] if err else f"exit code {p.returncode}"
        raise RuntimeError("The engine library could not render the check mixes: " + last)
    return json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])


def load_scene(engine_dir: Path, scene: Path, timeout: float = RUNNER_TIMEOUT_S) -> dict:
    """Load a manifest's default scene in the engine library (its own process). Raises
    CheckRefused with the engine's reason when the engine refuses it."""
    lib = engine_dir / CORE_LIB
    if not lib.is_file():
        raise RuntimeError(f"{CORE_LIB} is not in {engine_dir}.")
    runner = Path(__file__).with_name("engine_runner.py")
    p = subprocess.run([sys.executable, "-I", str(runner), "--dll", str(lib), "--scene",
                        str(scene), "--load-only"], capture_output=True, timeout=timeout)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", errors="replace").strip()
        raise CheckRefused("The engine did not load it: " +
                           (err.splitlines()[-1] if err else f"exit code {p.returncode}"))
    return json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])


def calibration_sentences(cal: dict, target: float) -> list[str]:
    """The engine's calibration flags, as the engine states them. Not a heard level: the
    calibration is taken with the loudness glide off, and the clips are what is heard."""
    out = []
    if cal.get("silent"):
        out.append("The engine measured nothing at the neutral mood: the zone is silent.")
    if cal.get("clamped"):
        out.append(f"The engine's level calibration hit its 30 dB limit ({cal['measured_lufs']:.1f}"
                   f" LUFS at neutral before its gain). Check the stems' level.")
    if cal.get("headroom_limited"):
        out.append(f"The engine's level calibration was set by peaks, not by the {target:g} LUFS "
                   f"target: the loudest mood peaks at {cal['peak_dbtp']:.1f} dBTP. Check the "
                   f"level of the check mixes by ear.")
    return out


__all__ = ["Member", "CheckRefused", "StemCheck", "Slice", "factory_zones", "read_zone",
           "default_role", "check_rules", "write_scene", "parse_stem_check", "run_stem_check",
           "run_mixes", "calibration_sentences", "asdict"]
