"""Loads a zone in the Prism engine and renders its check mixes (step 2, stop 4).

Runs as its own process (python -I engine_runner.py ...), so a fault in the engine library
can't take Order Desk down. Uses only the engine's public C ABI (include/prism/prism_core.h)
through ctypes, the same door the Dart bindings use. No engine change.

Prints one JSON line: the level calibration and the check mixes it wrote.
"""

from __future__ import annotations

import argparse
import ctypes as C
import json
import sys
from pathlib import Path

import numpy as np
import pyloudnorm
import soundfile as sf

PRISM_VERTICAL_VENUES = 1
# The four check mixes (step 2 plan 4.4): neutral, and one dimension moved at a time.
MOODS = {
    "neutral": (0.5, 0.5, 0.5, 0.5),
    "arousal-1.0": (1.0, 0.5, 0.5, 0.5),
    "cognitive_load-1.0": (0.5, 0.5, 1.0, 0.5),
    "readiness-0.0": (0.5, 0.5, 0.5, 0.0),
}
# Layers enter at their loop boundary or after 8 s, moods ramp, and the engine's loudness
# glide moves at most 0.75 LU a second: on LNL zone 1 the neutral mood climbed 14 LU and held
# from about 15 s (measured 3 Dec 2026, 512 and 4800 frame blocks alike). Settle 25 s, then
# keep a listening clip. Render in blocks as a device would: one long call is not the same.
SETTLE_S = 25.0
CLIP_S = 30.0


class Config(C.Structure):
    _fields_ = [("tz_offset_min", C.c_int32), ("vertical", C.c_int32),
                ("cadence_ms", C.c_int64), ("check_interval_ms", C.c_int64),
                ("significant_delta", C.c_double)]


class Calibration(C.Structure):
    _fields_ = [("measured_lufs", C.c_double), ("gain_db", C.c_double),
                ("clamped", C.c_int32), ("silent", C.c_int32), ("peak_dbtp", C.c_double),
                ("headroom_limited", C.c_int32)]


class Profile(C.Structure):
    _fields_ = [("playback", C.c_int32), ("target_lufs", C.c_double)]


class Mood(C.Structure):
    _fields_ = [("mode_hint", C.c_char_p), ("arousal", C.c_double), ("valence", C.c_double),
                ("cognitive_load", C.c_double), ("readiness", C.c_double),
                ("confidence", C.c_double)]


def load(dll_path: str):
    lib = C.CDLL(dll_path)
    lib.prism_version.restype = C.c_char_p
    lib.prism_result_description.restype = C.c_char_p
    lib.prism_result_description.argtypes = [C.c_int]
    lib.prism_config_default.restype = Config
    lib.prism_create.argtypes = [C.POINTER(Config), C.POINTER(C.c_void_p)]
    lib.prism_destroy.argtypes = [C.c_void_p]
    lib.prism_load_scene.argtypes = [C.c_void_p, C.c_char_p]
    lib.prism_get_loudness_calibration.argtypes = [C.c_void_p, C.POINTER(Calibration)]
    lib.prism_get_output_profile.argtypes = [C.c_void_p, C.POINTER(Profile)]
    lib.prism_set_mood_override.argtypes = [C.c_void_p, C.POINTER(Mood)]
    lib.prism_sample_rate.argtypes = [C.c_void_p]
    lib.prism_sample_rate.restype = C.c_uint32
    lib.prism_output_channels.argtypes = [C.c_void_p]
    lib.prism_output_channels.restype = C.c_uint32
    lib.prism_render_interleaved.argtypes = [C.c_void_p, C.POINTER(C.c_float), C.c_uint32,
                                             C.c_uint32]
    return lib


def check(lib, rc: int, what: str) -> None:
    if rc != 0:
        raise RuntimeError(f"{what}: {lib.prism_result_description(rc).decode()}")


def open_scene(lib, manifest: str):
    cfg = lib.prism_config_default()
    cfg.vertical = PRISM_VERTICAL_VENUES  # Venue playback: mono, as heard in the room.
    core = C.c_void_p()
    check(lib, lib.prism_create(C.byref(cfg), C.byref(core)), "create")
    try:
        check(lib, lib.prism_load_scene(core, manifest.encode("utf-8")), "load the scene")
    except Exception:
        lib.prism_destroy(core)
        raise
    return core


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll", required=True)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--out")
    ap.add_argument("--load-only", action="store_true",
                    help="load the default scene and print its calibration; render nothing")
    args = ap.parse_args()
    lib = load(args.dll)
    if args.load_only:
        core = open_scene(lib, args.scene)
        try:
            cal = Calibration()
            check(lib, lib.prism_get_loudness_calibration(core, C.byref(cal)), "calibration")
            print(json.dumps({"engine_version": lib.prism_version().decode(),
                              "sample_rate": lib.prism_sample_rate(core),
                              "measured_lufs": cal.measured_lufs, "gain_db": cal.gain_db,
                              "silent": bool(cal.silent), "clamped": bool(cal.clamped),
                              "peak_dbtp": cal.peak_dbtp,
                              "headroom_limited": bool(cal.headroom_limited)}))
        finally:
            lib.prism_destroy(core)
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    core = open_scene(lib, args.scene)
    try:
        cal = Calibration()
        check(lib, lib.prism_get_loudness_calibration(core, C.byref(cal)), "calibration")
        prof = Profile()
        check(lib, lib.prism_get_output_profile(core, C.byref(prof)), "output profile")
        rate = lib.prism_sample_rate(core)
        channels = lib.prism_output_channels(core)
    finally:
        lib.prism_destroy(core)

    mixes = {}
    for name, (a, v, cl, r) in MOODS.items():
        # A fresh engine per mood, so each mix starts from the same place.
        core = open_scene(lib, args.scene)
        try:
            mood = Mood(b"check_mix", a, v, cl, r, 1.0)
            check(lib, lib.prism_set_mood_override(core, C.byref(mood)), "pin the mood")
            block = 4800
            total = int((SETTLE_S + CLIP_S) * rate)
            buf = (C.c_float * (block * channels))()
            frames = []
            done = 0
            while done < total:
                n = min(block, total - done)
                rc = lib.prism_render_interleaved(core, buf, n, channels)
                check(lib, rc, "render")
                frames.append(np.frombuffer(buf, dtype=np.float32,
                                            count=n * channels).copy())
                done += n
            x = np.concatenate(frames).reshape(-1, channels)[int(SETTLE_S * rate):]
        finally:
            lib.prism_destroy(core)
        path = out / f"check-{name}.wav"
        sf.write(str(path), x, rate, subtype="PCM_24")
        # Integrated loudness of the clip as heard (BS.1770, one channel in mono), and its
        # sample peak. Readings for the ticket, not a verdict: the stem check is the verdict.
        lufs = pyloudnorm.Meter(rate).integrated_loudness(x.astype(np.float64))
        mixes[name] = {"file": str(path), "seconds": round(len(x) / rate, 2),
                       "lufs": round(float(lufs), 2) if np.isfinite(lufs) else None,
                       "peak_dbfs": round(20 * np.log10(float(np.max(np.abs(x))) + 1e-12), 2)}
    print(json.dumps({
        "engine_version": lib.prism_version().decode(),
        "sample_rate": rate, "channels": channels,
        "profile": {"playback": prof.playback, "target_lufs": prof.target_lufs},
        "calibration": {"measured_lufs": cal.measured_lufs, "gain_db": cal.gain_db,
                        "clamped": bool(cal.clamped), "silent": bool(cal.silent),
                        "peak_dbtp": cal.peak_dbtp,
                        "headroom_limited": bool(cal.headroom_limited)},
        "mixes": mixes,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
