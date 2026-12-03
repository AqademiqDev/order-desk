"""Conform: turn a chosen stem into a seamless loop in house format, in an engine role.

House format (plan v0.5, section 01): WAV, 48 kHz, 24-bit, dry, true peak at or below
-1 dBTP, mono-compatible, the sub centred. The loop is exactly the role's length in samples,
because the engine repeats it sample for sample and needs one length per role (stem-spec
rows 1, 6).
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import asdict, dataclass, field
from math import gcd
from pathlib import Path

import numpy as np
import pyloudnorm
import soundfile as sf
from scipy.signal import butter, resample_poly, sosfilt

SAMPLE_RATE = 48_000
TRUE_PEAK_CEILING_DBTP = -1.0
# The crossfade that hides the join. Long enough to blur a mismatch in a sustained sound,
# short against a 10-30 s loop. Equal-power, like every crossfade in the engine.
JOIN_FADE_S = 0.5
# Start points are tried every quarter second; the best match across the join wins.
SEARCH_HOP_S = 0.25
# Skip the first and last seconds of a take: Lyria takes tend to swell in and fade out.
EDGE_SKIP_S = 2.0
# Below this a split stem is tucked away on the stem pick (it can still be opened and ticked).
# Raised from -50 after the stop 2 review: on real mixes, Demucs stems around -40 dBFS were
# bleed, not parts worth a loop.
NEAR_SILENT_DBFS = -35.0
# A stretch more than this far under the stem's typical level is a poor loop candidate.
QUIET_PENALTY_DB = 6.0
# Flags shown beside the player; the ear decides.
MONO_LOSS_FLAG_DB = -4.0  # 0 dB for identical channels, -3 dB for unrelated ones.
PLR_SPREAD_FLAG_DB = 3.0  # Peak-to-loudness ratio this far above the role's others.
LOUDNESS_SHORT_FLAG_LU = 0.5  # Held under target by the peak ceiling by more than this.
# A loop raised by more than this to reach its target is likely boosted noise or bleed: on
# the stop 2 run, the loops conform raised by 8-14 dB came from near-empty stems.
BOOST_FLAG_DB = 6.0


class ConformError(Exception):
    pass


# The tone shelf the Change tags move (brighter, darker, warmer, too noisy).
SHELF_HZ = 4000.0


@dataclass
class ConformSettings:
    """Everything conform may be told, from the order and from Change rounds.

    House format (handover, 3 Dec 2026): mono for venue stems unless the order says stereo,
    high-pass at 90 Hz 12 dB/oct unless the order says otherwise, optional speech pocket.
    """
    target_lufs: float
    channels: int = 1  # 1 or 2. The sub is always folded to one channel.
    highpass_hz: float | None = 90.0
    highpass_slope_db_oct: int = 12  # 12 (2nd order) or 24 (4th order)
    pocket: dict | None = None  # {"freq_hz": 2500, "gain_db": -3, "q": 0.7}
    shelf_db: float = 0.0  # high shelf at SHELF_HZ; 0 = off
    fade_s: float = JOIN_FADE_S
    avoid_source_s: list[float] = field(default_factory=list)  # never loop across these

    def as_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "ConformSettings":
        return ConformSettings(**d)


@dataclass
class Readings:
    lufs: float
    true_peak_dbtp: float
    plr_db: float
    mono_loss_db: float | None
    silence_frac: float
    rhythmic: bool
    attacks_per_s: float
    rhythm_bpm: float | None
    join_mismatch_db: float
    seam_step_ratio: float
    flags: list[str] = field(default_factory=list)


@dataclass
class Processing:
    source_rate: int
    resampled: bool
    start_s: float
    length_samples: int
    join_fade_s: float
    folded_to_mono: bool
    gain_db: float
    target_lufs: float
    peak_limited: bool
    channels: int = 2
    highpass_hz: float | None = None
    highpass_slope_db_oct: int | None = None
    pocket: dict | None = None
    shelf_db: float = 0.0
    avoid_source_s: list = field(default_factory=list)


@dataclass
class ConformResult:
    audio: np.ndarray  # (frames, channels) float64 at 48 kHz
    readings: Readings
    processing: Processing

    def as_dicts(self) -> tuple[dict, dict]:
        return asdict(self.readings), asdict(self.processing)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(path: Path) -> tuple[np.ndarray, int]:
    x, sr = sf.read(str(path), dtype="float64", always_2d=True)
    return x, sr


def resample(x: np.ndarray, sr: int, to: int = SAMPLE_RATE) -> np.ndarray:
    if sr == to:
        return x
    g = gcd(sr, to)
    return resample_poly(x, to // g, sr // g, axis=0)


def db(x: float) -> float:
    return 20.0 * np.log10(max(x, 1e-12))


def rms_dbfs(x: np.ndarray) -> float:
    return db(float(np.sqrt(np.mean(np.square(x))))) if x.size else -240.0


def true_peak_dbtp(x: np.ndarray) -> float:
    """True peak by 4x oversampling (ITU-R BS.1770 style)."""
    up = resample_poly(x, 4, 1, axis=0)
    return db(float(np.max(np.abs(up)))) if up.size else -240.0


def lufs(x: np.ndarray, sr: int = SAMPLE_RATE) -> float:
    meter = pyloudnorm.Meter(sr)
    v = meter.integrated_loudness(x if x.shape[1] > 1 else x[:, 0])
    return float(v) if np.isfinite(v) else -240.0


def mono_loss_db(x: np.ndarray) -> float | None:
    """Energy of the mono fold-down against the stereo average. None for a mono stem."""
    if x.shape[1] < 2:
        return None
    left, right = x[:, 0], x[:, 1]
    folded = np.mean(np.square((left + right) / 2.0))
    stereo = np.mean((np.square(left) + np.square(right)) / 2.0)
    return 10.0 * np.log10(max(folded, 1e-24) / max(stereo, 1e-24))


def silence_frac(x: np.ndarray, sr: int = SAMPLE_RATE, floor_dbfs: float = -60.0) -> float:
    hop = int(0.05 * sr)
    mono = np.mean(x, axis=1)
    n = len(mono) // hop
    if n == 0:
        return 1.0
    frames = mono[: n * hop].reshape(n, hop)
    levels = 20 * np.log10(np.sqrt(np.mean(np.square(frames), axis=1)) + 1e-12)
    return float(np.mean(levels < floor_dbfs))


_BAND_CACHE: dict[int, tuple[np.ndarray, np.ndarray]] = {}


def _bands(n: int) -> tuple[np.ndarray, np.ndarray]:
    """For an n-sample window: the band of each FFT bin (32 log-spaced bands from 30 Hz)."""
    if n not in _BAND_CACHE:
        freqs = np.fft.rfftfreq(n, 1.0 / SAMPLE_RATE)
        edges = np.geomspace(30.0, SAMPLE_RATE / 2, 33)
        idx = np.digitize(freqs, edges) - 1
        keep = (idx >= 0) & (idx < 32)
        _BAND_CACHE[n] = (idx[keep], keep)
    return _BAND_CACHE[n]


def _log_spectrum(seg: np.ndarray) -> np.ndarray:
    """Band energies in dB: robust to phase, sensitive to timbre and level."""
    mag2 = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
    idx, keep = _bands(len(seg))
    return 10 * np.log10(np.bincount(idx, weights=mag2[keep], minlength=32) + 1e-12)


def _join_mismatch(mono: np.ndarray, start: int, length: int, fade: int) -> float:
    """How different the two sounds being crossfaded at the join are, in dB per band.

    The loop's first `fade` samples become a crossfade from the material just after the
    loop's end (x[start+length:]) into the material at its start (x[start:]). The closer
    those two windows are in spectrum and level, the less the join is heard.
    """
    a = mono[start : start + fade]
    b = mono[start + length : start + length + fade]
    sa, sb = _log_spectrum(a), _log_spectrum(b)
    # Weight bands by how loud they are, so silence in a band doesn't dominate.
    w = np.maximum(sa, sb)
    w = np.clip(w - (w.max() - 60.0), 0.0, None)
    if w.sum() <= 0:
        return 0.0
    return float(np.sum(np.abs(sa - sb) * w) / np.sum(w))


def find_loop_start(x: np.ndarray, length: int, fade: int,
                    avoid: list[int] | None = None) -> tuple[int, float]:
    mono = np.mean(x, axis=1)
    n = len(mono)
    need = length + fade
    if n < need:
        raise ConformError(
            f"The stem is {n / SAMPLE_RATE:.1f} s, too short for a {length / SAMPLE_RATE:.2f} s "
            f"loop plus its {fade / SAMPLE_RATE:.2f} s join."
        )
    edge = int(EDGE_SKIP_S * SAMPLE_RATE)
    lo, hi = edge, n - need - edge
    if hi < lo:  # Short material: use all of it.
        lo, hi = 0, n - need
    hop = max(1, int(SEARCH_HOP_S * SAMPLE_RATE))
    typical = rms_dbfs(mono[:, None])
    energy = np.concatenate([[0.0], np.cumsum(np.square(mono))])  # Running sum for levels.
    best: tuple[float, int, float] | None = None
    avoid = avoid or []
    for s in range(lo, hi + 1, hop):
        # A Change round's time mark: never loop across that moment of the source.
        if any(s <= a < s + length + fade for a in avoid):
            continue
        mismatch = _join_mismatch(mono, s, length, fade)
        level = 10.0 * np.log10(max((energy[s + length] - energy[s]) / length, 1e-24))
        penalty = max(0.0, (typical - level) - QUIET_PENALTY_DB)
        score = mismatch + penalty
        if best is None or score < best[0]:
            best = (score, s, mismatch)
    if best is None:
        raise ConformError(
            "No stretch of the stem avoids the marked moments at this length; try another "
            "source or clear the time mark.")
    return best[1], best[2]


def make_loop(x: np.ndarray, start: int, length: int, fade: int) -> np.ndarray:
    """Exactly `length` samples that repeat with no step at the join.

    The head is an equal-power crossfade from the continuation after the loop's end into
    the loop's own start, so the last sample flows into the first as it did in the source.
    """
    loop = x[start : start + length].copy()
    tail = x[start + length : start + length + fade]
    t = (np.arange(fade) + 0.5) / fade
    fade_in = np.sin(0.5 * np.pi * t)[:, None]
    fade_out = np.cos(0.5 * np.pi * t)[:, None]
    loop[:fade] = loop[:fade] * fade_in + tail * fade_out
    return loop


def _peaking_sos(freq_hz: float, gain_db: float, q: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """A peaking EQ band (RBJ cookbook) as one second-order section."""
    a = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * freq_hz / sr
    alpha = np.sin(w0) / (2 * q)
    b = [1 + alpha * a, -2 * np.cos(w0), 1 - alpha * a]
    den = [1 + alpha / a, -2 * np.cos(w0), 1 - alpha / a]
    return np.array([[b[0] / den[0], b[1] / den[0], b[2] / den[0], 1.0, den[1] / den[0],
                      den[2] / den[0]]])


def _high_shelf_sos(freq_hz: float, gain_db: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """A high shelf (RBJ cookbook, slope 1) as one second-order section."""
    a = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * freq_hz / sr
    alpha = np.sin(w0) / 2 * np.sqrt(2)
    cw = np.cos(w0)
    sa = 2 * np.sqrt(a) * alpha
    b0 = a * ((a + 1) + (a - 1) * cw + sa)
    b1 = -2 * a * ((a - 1) + (a + 1) * cw)
    b2 = a * ((a + 1) + (a - 1) * cw - sa)
    a0 = (a + 1) - (a - 1) * cw + sa
    a1 = 2 * ((a - 1) - (a + 1) * cw)
    a2 = (a + 1) - (a - 1) * cw - sa
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])


def filter_round_the_loop(loop: np.ndarray, sos: np.ndarray, laps: int = 3) -> np.ndarray:
    """Filter a loop as it will play: round and round.

    The loop is run through the filter several laps in a row and the last lap is kept, so the
    filter has settled and its start is never heard at the join. The last sample still flows
    into the first, because both come from one continuous run.
    """
    if sos.size == 0:
        return loop
    y = sosfilt(sos, np.concatenate([loop] * laps, axis=0), axis=0)
    return y[-len(loop):]


def eq_sos(s: "ConformSettings") -> np.ndarray:
    parts = []
    if s.highpass_hz:
        order = 4 if s.highpass_slope_db_oct >= 24 else 2
        parts.append(butter(order, s.highpass_hz, btype="highpass", fs=SAMPLE_RATE,
                            output="sos"))
    if s.pocket:
        parts.append(_peaking_sos(float(s.pocket["freq_hz"]), float(s.pocket["gain_db"]),
                                  float(s.pocket.get("q", 0.7))))
    if s.shelf_db:
        parts.append(_high_shelf_sos(SHELF_HZ, float(s.shelf_db)))
    return np.concatenate(parts) if parts else np.zeros((0, 6))


def seam_step_ratio(loop: np.ndarray) -> float:
    """The sample step across the join against the loop's typical step (1.0 is typical)."""
    mono = np.mean(loop, axis=1)
    steps = np.abs(np.diff(mono))
    typical = float(np.percentile(steps, 99)) + 1e-12
    seam = abs(float(mono[0] - mono[-1]))
    return seam / typical


# An attack is a rise of at least this much in short-time level over about 43 ms. A steady
# bed or sub rises far less; a pulse hit or a plucked note rises far more.
ATTACK_RISE_DB = 6.0
# Regular attacks at least this often make a stem rhythmic (one every ~3 s or more).
RHYTHMIC_ATTACKS_PER_S = 0.33


def rhythm(x: np.ndarray, sr: int = SAMPLE_RATE) -> tuple[float, float | None]:
    """Attacks per second, and the most common spacing between them as a tempo.

    Lyria's tempo is only prompted, so a stem with regular attacks may drift against the loop
    and be heard at every join (plan section 10). A sustained bed has none.
    """
    mono = np.mean(x, axis=1)
    hop, win, lag = 512, 2048, 4
    n = (len(mono) - win) // hop
    if n <= lag + 1:
        return 0.0, None
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    energy = np.mean(np.square(mono[idx] * np.hanning(win)), axis=1)
    level = 10 * np.log10(energy + 1e-12)
    floor = np.percentile(level, 95) - 50.0  # Ignore rises out of near silence noise.
    level = np.maximum(level, floor)
    rise = level[lag:] - level[:-lag]
    fps = sr / hop
    attacks: list[int] = []
    min_gap = int(0.1 * fps)
    for i in np.flatnonzero(rise >= ATTACK_RISE_DB):
        if not attacks or i - attacks[-1] > min_gap:
            attacks.append(int(i))
    rate = len(attacks) / (len(mono) / sr)
    bpm = None
    if len(attacks) >= 3:
        gaps = np.diff(attacks) / fps
        bpm = 60.0 / float(np.median(gaps))
    return rate, bpm




def to_wav_bytes(x: np.ndarray, sr: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, x, sr, subtype="PCM_24", format="WAV")
    return buf.getvalue()


def write_wav(path: Path, x: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), x, sr, subtype="PCM_24", format="WAV")


def conform(
    x: np.ndarray,
    sr: int,
    *,
    role: str,
    length_samples: int,
    target_lufs: float | None = None,
    settings: ConformSettings | None = None,
) -> ConformResult:
    """Turn a stem into a loop. Pass `settings` (or just `target_lufs`, with the house
    defaults: mono, 90 Hz high-pass)."""
    if settings is None:
        if target_lufs is None:
            raise ValueError("conform needs settings or a target_lufs")
        settings = ConformSettings(target_lufs=target_lufs)
    target_lufs = settings.target_lufs
    if x.ndim != 2 or x.shape[0] == 0:
        raise ConformError("The stem has no audio.")
    y = resample(x, sr)
    if y.shape[1] > 2:
        y = y[:, :2]
    fade = min(int(settings.fade_s * SAMPLE_RATE), length_samples // 4)
    avoid = [int(a * SAMPLE_RATE) for a in settings.avoid_source_s]
    start, mismatch = find_loop_start(y, length_samples, fade, avoid)
    loop = make_loop(y, start, length_samples, fade)

    # Mono loss is read on the stereo loop before any fold, so a mono file still shows what
    # folding cost.
    source_mono_loss = mono_loss_db(loop)
    folded = False
    channels = 1 if role == "sub" else settings.channels
    if channels == 1 and loop.shape[1] > 1:
        # Mono by averaging (house format; the sub always stays centred).
        loop = np.mean(loop, axis=1, keepdims=True)
        folded = True

    # Tone before level, as in the factory: high-pass, pocket, shelf, round the loop.
    loop = filter_round_the_loop(loop, eq_sos(settings))

    measured = lufs(loop)
    if measured <= -70.0:
        raise ConformError("The chosen stretch is near silent; nothing to level.")
    gain_db = target_lufs - measured
    peak = true_peak_dbtp(loop) + gain_db
    limited = False
    if peak > TRUE_PEAK_CEILING_DBTP:
        # Lower the gain rather than limit: a limiter would change the sound's character.
        gain_db -= peak - TRUE_PEAK_CEILING_DBTP
        limited = True
    loop = loop * (10.0 ** (gain_db / 20.0))

    out_lufs = lufs(loop)
    out_tp = true_peak_dbtp(loop)
    rate, bpm = rhythm(loop)
    readings = Readings(
        lufs=round(out_lufs, 2),
        true_peak_dbtp=round(out_tp, 2),
        plr_db=round(out_tp - out_lufs, 2),
        mono_loss_db=None if source_mono_loss is None else round(source_mono_loss, 2),
        silence_frac=round(silence_frac(loop), 3),
        rhythmic=rate >= RHYTHMIC_ATTACKS_PER_S,
        attacks_per_s=round(rate, 2),
        rhythm_bpm=None if bpm is None else round(bpm, 1),
        join_mismatch_db=round(mismatch, 2),
        seam_step_ratio=round(seam_step_ratio(loop), 3),
    )
    if readings.rhythmic:
        readings.flags.append(
            "Rhythmic: regular attacks, and Lyria's tempo is only prompted, so listen for "
            "drift at the join."
        )
    if gain_db > BOOST_FLAG_DB:
        readings.flags.append(
            f"Raised {gain_db:.1f} dB to reach its target: likely boosted noise or bleed "
            "from the split, so listen closely."
        )
    if limited and target_lufs - out_lufs > LOUDNESS_SHORT_FLAG_LU:
        readings.flags.append(
            f"Held {target_lufs - out_lufs:.1f} LU under target by the -1 dBTP ceiling: "
            "peaky material."
        )
    if readings.mono_loss_db is not None and readings.mono_loss_db < MONO_LOSS_FLAG_DB:
        readings.flags.append(
            f"Loses {-readings.mono_loss_db:.1f} dB folded to mono"
            + ("; this loop was folded." if folded else "; venue playback is mono by default.")
        )
    if readings.silence_frac > 0.2:
        readings.flags.append(f"{readings.silence_frac:.0%} of the loop is near silent.")

    processing = Processing(
        source_rate=sr,
        resampled=sr != SAMPLE_RATE,
        start_s=round(start / SAMPLE_RATE, 3),
        length_samples=length_samples,
        join_fade_s=round(fade / SAMPLE_RATE, 3),
        folded_to_mono=folded,
        gain_db=round(gain_db, 2),
        target_lufs=target_lufs,
        peak_limited=limited,
        channels=loop.shape[1],
        highpass_hz=settings.highpass_hz,
        highpass_slope_db_oct=settings.highpass_slope_db_oct if settings.highpass_hz else None,
        pocket=settings.pocket,
        shelf_db=settings.shelf_db,
        avoid_source_s=list(settings.avoid_source_s),
    )
    return ConformResult(loop, readings, processing)


def plr_spread_flag(plr: float, others: list[float]) -> str | None:
    """Flag a loop whose peaks stand out from the role's other loops.

    The engine's headroom cap measures every pool slice, so one peaky stem lowers the whole
    scene's level (stem-spec row 8).
    """
    if not others:
        return None
    ref = float(np.median(others))
    if plr - ref > PLR_SPREAD_FLAG_DB:
        return (
            f"Peaks stand {plr - ref:.1f} dB above this role's other loops; one peaky stem "
            "lowers the whole zone's level in the engine."
        )
    return None


def join_preview(loop: np.ndarray, seconds: float = 4.0) -> np.ndarray:
    """The last few seconds into the first few: the join as the engine plays it."""
    n = min(len(loop) // 2, int(seconds * SAMPLE_RATE))
    return np.concatenate([loop[-n:], loop[:n]], axis=0)


def tiled(loop: np.ndarray, times: int = 3) -> np.ndarray:
    return np.concatenate([loop] * times, axis=0)
