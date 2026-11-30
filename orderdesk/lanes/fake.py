"""Stand-ins for stop 1: synthetic takes and a splitter that returns their parts.

No network, no PyTorch. The takes imitate what the real lane sees: 44.1 kHz stereo, about
a minute or more, a swell in and a fade out, six stems of which one is empty (the vocals of
an instrumental take). The audio is generated, so tests know the right answers.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import numpy as np
import soundfile as sf

from .base import SIX_STEMS, Take

FAKE_RATE = 44_100  # What Lyria returns (Gemini API music docs, read 29 Nov 2026).
NOTE_NAMES = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}


def parse_key(key: str) -> tuple[int, bool]:
    """'D major' -> (62, False); 'F# minor' -> (66, True). Defaults to C major."""
    m = re.match(r"\s*([A-Ga-g])\s*([#b♯♭]?)\s*(major|minor|maj|min|m)?", key or "")
    if not m:
        return 60, False
    pc = NOTE_NAMES[m.group(1).lower()]
    if m.group(2) in ("#", "♯"):
        pc += 1
    elif m.group(2) in ("b", "♭"):
        pc -= 1
    minor = (m.group(3) or "").lower() in ("minor", "min", "m")
    return 60 + pc % 12, minor


def hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def synth_parts(*, seconds: float, key: str, tempo: float, seed: int,
                drift: float = 0.0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    n = int(seconds * FAKE_RATE)
    t = np.arange(n) / FAKE_RATE
    root, minor = parse_key(key)
    third = 3 if minor else 4

    def stereo(left: np.ndarray, right: np.ndarray) -> np.ndarray:
        return np.stack([left, right], axis=1)

    # piano -> bed: a sustained triad, gently detuned between channels, slow swell.
    lfo = 0.8 + 0.2 * np.sin(2 * np.pi * t / 9.0 + rng.uniform(0, 6))
    chord = [root, root + third, root + 7, root + 12]
    left = sum(np.sin(2 * np.pi * hz(m) * t + rng.uniform(0, 6)) for m in chord)
    right = sum(np.sin(2 * np.pi * hz(m) * 1.001 * t + rng.uniform(0, 6)) for m in chord)
    bed = stereo(left, right) * lfo[:, None] * 0.05

    # bass -> sub: the root two octaves down, a little second harmonic, centred.
    f0 = hz(root - 24)
    sub_m = (np.sin(2 * np.pi * f0 * t) + 0.15 * np.sin(4 * np.pi * f0 * t)) * 0.12
    sub = stereo(sub_m, sub_m)

    # drums -> pulse: soft low thumps on each beat (optionally drifting against the tempo).
    pulse_m = np.zeros(n)
    beat = 60.0 / tempo
    k = 0
    while True:
        onset = k * beat * (1.0 + drift * k / 100.0)
        i = int(onset * FAKE_RATE)
        if i >= n:
            break
        length = min(n - i, int(0.25 * FAKE_RATE))
        tt = np.arange(length) / FAKE_RATE
        pulse_m[i : i + length] += np.sin(2 * np.pi * 90 * tt) * np.exp(-tt * 18) * 0.3
        k += 1
    pulse = stereo(pulse_m, pulse_m)

    # other -> air: high noise, uncorrelated between channels (wide but folds to mono fine).
    def hiss() -> np.ndarray:
        w = rng.standard_normal(n)
        spec = np.fft.rfft(w)
        f = np.fft.rfftfreq(n, 1 / FAKE_RATE)
        spec[(f < 4000) | (f > 11000)] = 0
        return np.fft.irfft(spec, n)

    air_lfo = 0.7 + 0.3 * np.sin(2 * np.pi * t / 13.0)
    air = stereo(hiss(), hiss()) * air_lfo[:, None] * 0.08

    # guitar -> lead: a slow pentatonic line with soft attacks.
    scale = [0, 3, 5, 7, 10] if minor else [0, 2, 4, 7, 9]
    lead_m = np.zeros(n)
    note_s = 1.5
    for j in range(int(seconds / note_s)):
        i = int(j * note_s * FAKE_RATE)
        length = min(n - i, int(note_s * FAKE_RATE))
        tt = np.arange(length) / FAKE_RATE
        env = (1 - np.exp(-tt * 12)) * np.exp(-tt * 1.5)
        m = root + 12 + scale[int(rng.integers(0, len(scale)))]
        lead_m[i : i + length] += np.sin(2 * np.pi * hz(m) * tt) * env * 0.12
    lead = stereo(lead_m, lead_m * 0.9)

    # vocals: an instrumental take, so this stem is all but empty.
    vocals = stereo(rng.standard_normal(n), rng.standard_normal(n)) * 10 ** (-80 / 20)

    # The whole take swells in and fades out, as Lyria takes tend to.
    env = np.ones(n)
    ramp = int(1.5 * FAKE_RATE)
    env[:ramp] = np.linspace(0, 1, ramp)
    env[-ramp:] = np.linspace(1, 0, ramp)
    parts = {"piano": bed, "bass": sub, "drums": pulse, "other": air, "guitar": lead,
             "vocals": vocals}
    return {k: v * env[:, None] for k, v in parts.items()}


class FakeGenerator:
    simulated = True

    def __init__(self, seconds: float = 75.0):
        self.seconds = seconds

    def generate(self, *, prompt: str, model: str, n: int, out_dir: Path, first_index: int,
                 order: dict) -> list[Take]:
        out_dir.mkdir(parents=True, exist_ok=True)
        seconds = 30.0 if model == "lyria-3-clip-preview" else self.seconds
        takes = []
        for i in range(n):
            index = first_index + i
            seed = int(order["id"]) * 1000 + index
            parts = synth_parts(
                seconds=seconds,
                key=order.get("musical_key") or "",
                tempo=float(order.get("tempo_bpm") or 80.0),
                seed=seed,
                drift=0.05 if index % 2 else 0.0,
            )
            path = out_dir / f"take-{index:03d}.wav"
            parts_dir = out_dir / f"take-{index:03d}.parts"
            parts_dir.mkdir(exist_ok=True)
            for name in SIX_STEMS:
                sf.write(str(parts_dir / f"{name}.wav"), parts[name], FAKE_RATE,
                         subtype="PCM_24")
            mix = sum(parts.values())
            sf.write(str(path), mix, FAKE_RATE, subtype="PCM_24")
            takes.append(Take(path=path, source_format="wav (simulated)"))
        return takes


class FakeSplitter:
    """Returns the fake generator's own parts as the six split stems."""

    def split(self, take_path: Path, out_dir: Path) -> dict[str, Path]:
        parts_dir = take_path.with_suffix(".parts")
        if not parts_dir.is_dir():
            raise RuntimeError(
                f"The fake splitter only splits fake takes; no parts beside {take_path.name}."
            )
        out_dir.mkdir(parents=True, exist_ok=True)
        out = {}
        for name in SIX_STEMS:
            dst = out_dir / f"{name}.wav"
            shutil.copyfile(parts_dir / f"{name}.wav", dst)
            out[name] = dst
        return out
