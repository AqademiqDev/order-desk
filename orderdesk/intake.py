"""Order intake checks against the Prism engine's stem rules.

Sources: prism-core docs/gate2/stem-spec-requirements.md rows 1-9 and pgae/src/scene.cpp
(manifest 1.1.0, built 29 Nov 2026). Order Desk keeps to these so a set loads and plays as
designed; the engine's own tools check the finished set in step 2.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

SAMPLE_RATE = 48_000  # House format. The engine refuses a scene whose stems differ.

# The engine's five roles, in its own order (pgae kStemRoleNames).
ROLES = ("bed", "sub", "pulse", "lead", "air")
REQUIRED_ROLES = ("bed", "sub")  # Always playing; needed in every scene.

MAX_LOOP_S = 30  # Stem-spec row 1: gated layers enter at a loop boundary or after 8 s.
MAX_POOL = 4  # Stem-spec row 5: the loader refuses more than 4 stems in a role.
# A Gemini loop matching a factory stem's length may run longer (decision 1 B). A Lyria full
# take is about 2 to 3 minutes, so a loop much past this leaves too little to choose from.
MAX_FACTORY_MATCH_S = 180
HOUSE_HIGHPASS_HZ = 90.0
SPEECH_POCKET = {"freq_hz": 2500.0, "gain_db": -3.0, "q": 0.7}
PHONE_BUDGET_MB = 50.0  # Slice 02 mobile budget, resident including stems.

# Provisional loudness targets per role at the neutral state, in LUFS. The engine sets the
# scene's overall level itself; what matters is the balance between roles. These keep the
# sub well under bed and pulse together (stem-spec row 4: about 1.5 LU or more), so readiness
# 0 is no louder than neutral. The engine's stem check (step 2) decides, not these numbers.
DEFAULT_TARGET_LUFS = {"bed": -20.0, "sub": -24.0, "pulse": -23.0, "lead": -22.0, "air": -25.0}

# Old role names in briefs (plan v0.5 section 11, confirmed 29 Nov 2026).
OLD_ROLE_NAMES = {
    "pad": "bed",
    "foundation": "sub",
    "texture": "air",
    "movement": "lead",
    "accent": "lead",
}


@dataclass
class CardIn:
    role: str
    length_value: float
    pool_size: int
    target_lufs: float | None = None
    instruments: str = ""
    notes: str = ""
    # The role's length is the factory stem's own (decision 1 B, 3 Dec 2026): a Gemini loop
    # joins that pool at the same length, so it may run past 30 s.
    matches_factory: bool = False


@dataclass
class OrderIn:
    zone: str
    length_unit: str  # 's' or 'beats'
    tempo_bpm: float | None
    target: str  # 'venue' or 'phone'
    generative_on: bool
    cards: list[CardIn]
    vibe: str = ""
    musical_key: str = ""
    client_name: str = ""
    venue_name: str = ""
    notes: str = ""
    # House format (handover, 3 Dec 2026): mono for venues unless the order says stereo,
    # high-pass at 90 Hz 12 dB/oct unless the order says otherwise, optional speech pocket.
    channels: int = 1
    highpass_hz: float | None = HOUSE_HIGHPASS_HZ
    highpass_slope_db_oct: int = 12
    pocket: dict | None = None
    # The factory zone this order adds to, and the lengths its stems already use there.
    factory_project: str = ""
    factory_zone: str = ""
    factory_lengths: list[float] = field(default_factory=list)


@dataclass
class CardOut:
    role: str
    length_value: float
    length_samples: int
    pool_size: int
    target_lufs: float
    instruments: str
    notes: str
    matches_factory: bool = False


@dataclass
class IntakeResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cards: list[CardOut] = field(default_factory=list)
    decoded_mb_mono: float = 0.0
    decoded_mb_stereo: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.errors


def normalise_role(name: str) -> str:
    n = name.strip().lower()
    return OLD_ROLE_NAMES.get(n, n)


def beat_samples(tempo_bpm: float) -> float:
    return SAMPLE_RATE * 60.0 / tempo_bpm


def _is_whole(x: float) -> bool:
    return abs(x - round(x)) < 1e-9


def decoded_mb(cards: list[CardOut]) -> tuple[float, float]:
    """Decoded size the engine holds for the full pools, in MB (float samples).

    Mono output keeps one channel per stem; the stereo profile keeps mid and side.
    """
    frames = sum(c.length_samples * c.pool_size for c in cards)
    mono = frames * 4 / 1e6
    return mono, mono * 2


def check(order: OrderIn) -> IntakeResult:
    r = IntakeResult()
    if not order.zone.strip():
        r.errors.append("Give the zone a name.")
    if order.length_unit not in ("s", "beats"):
        r.errors.append("Loop lengths are given in seconds or in beats, one unit per order.")
        return r
    if order.target not in ("venue", "phone"):
        r.errors.append("The target is a venue or a phone app.")
    if order.length_unit == "beats":
        if not order.tempo_bpm or order.tempo_bpm <= 0:
            r.errors.append("Lengths in beats need the order's tempo.")
            return r
        if not _is_whole(beat_samples(order.tempo_bpm)):
            r.errors.append(
                f"At {order.tempo_bpm:g} BPM a beat is {beat_samples(order.tempo_bpm):.3f} "
                "samples at 48 kHz, not a whole number, so a loop can't be exact in samples. "
                "Choose a tempo where 2,880,000 / BPM is whole (for example 60, 64, 72, 75, 80, "
                "90, 96 or 120), or give lengths in seconds."
            )
            return r

    seen: set[str] = set()
    for c in order.cards:
        role = normalise_role(c.role)
        if role not in ROLES:
            r.errors.append(f"{c.role!r} is not an engine role ({', '.join(ROLES)}).")
            continue
        if role in seen:
            r.errors.append(f"The {role} role appears twice. One card per role.")
            continue
        seen.add(role)
        if not 1 <= c.pool_size <= MAX_POOL:
            r.errors.append(f"{role}: pool size must be 1 to {MAX_POOL} (the engine's cap).")
        if c.length_value <= 0:
            r.errors.append(f"{role}: give a loop length.")
            continue
        if order.length_unit == "s":
            if not _is_whole(c.length_value):
                r.errors.append(
                    f"{role}: give the length in whole seconds, so lengths can be checked "
                    "for coprimality."
                )
                continue
            samples = int(round(c.length_value)) * SAMPLE_RATE
        else:
            if not _is_whole(c.length_value):
                r.errors.append(f"{role}: give the length in whole beats.")
                continue
            samples = int(round(c.length_value * beat_samples(order.tempo_bpm or 0)))
        if samples > MAX_LOOP_S * SAMPLE_RATE:
            if c.matches_factory and (samples <= MAX_FACTORY_MATCH_S * SAMPLE_RATE
                                      or not order.generative_on
                                      or gemini_slots(c.pool_size) == 0):
                # Over 180 s only when no Lyria take is ever made for it: generated audio
                # off (decided 6 Dec 2026, after step c), or a pool of 1 with no Gemini
                # place (R11, the producer's finding on the Aster sheet, 15 Dec 2026).
                r.warnings.append(
                    f"{role}: {samples / SAMPLE_RATE:.2f} s is longer than the engine's "
                    f"{MAX_LOOP_S} s rule. Allowed because it matches the factory stem's "
                    "length; the engine brings such a layer in after 8 s with a slower fade."
                    + ("" if samples <= MAX_FACTORY_MATCH_S * SAMPLE_RATE else
                       f" Longer than a Lyria take can loop ({MAX_FACTORY_MATCH_S} s), which "
                       "is allowed only because "
                       + ("generated audio is off." if not order.generative_on else
                          "the pool of 1 leaves no place for a Gemini loop."))
                )
            elif c.matches_factory:
                r.errors.append(
                    f"{role}: {samples / SAMPLE_RATE:.2f} s is longer than a Lyria take can "
                    f"loop well ({MAX_FACTORY_MATCH_S} s at most)."
                )
            else:
                r.errors.append(
                    f"{role}: {samples / SAMPLE_RATE:.2f} s is longer than the engine's "
                    f"{MAX_LOOP_S} s loop cap. If this role joins a factory stem of that "
                    "length, tick \"matches a factory stem\"."
                )
        r.cards.append(
            CardOut(
                role=role,
                length_value=float(c.length_value),
                length_samples=samples,
                pool_size=c.pool_size,
                target_lufs=(
                    c.target_lufs if c.target_lufs is not None else DEFAULT_TARGET_LUFS[role]
                ),
                instruments=c.instruments.strip(),
                notes=c.notes.strip(),
                matches_factory=bool(c.matches_factory),
            )
        )

    for role in REQUIRED_ROLES:
        if role not in seen:
            r.errors.append(f"Every scene needs a {role} card (it always plays).")

    # Stem-spec row 2: coprime lengths, so the mix repeats only after their LCM. A pair that
    # involves a factory-matched length only warns: the factory's own lengths are set there.
    unit = "s" if order.length_unit == "s" else " beats"
    vals = [(c.role, int(round(c.length_value)), c.matches_factory) for c in r.cards]
    for i in range(len(vals)):
        for j in range(i + 1, len(vals)):
            (ra, a, fa), (rb, b, fb) = vals[i], vals[j]
            g = math.gcd(a, b)
            if g != 1:
                msg = (f"{ra} ({a}{unit}) and {rb} ({b}{unit}) share a factor of {g}. Lengths "
                       "should be coprime across a zone, for example distinct primes.")
                (r.warnings if (fa or fb) else r.errors).append(msg)

    # The factory's lengths in this zone: a role that isn't joining a factory pool must not
    # reuse one, and should be coprime with them.
    for c in r.cards:
        if c.matches_factory:
            if order.factory_lengths and not any(
                    abs(c.length_value - f) < 1e-9 for f in order.factory_lengths):
                r.warnings.append(
                    f"{c.role}: marked as matching a factory stem, but "
                    f"{c.length_value:g}{unit} isn't among the factory's lengths for this zone.")
            continue
        for f in order.factory_lengths:
            if abs(c.length_value - f) < 1e-9:
                r.errors.append(
                    f"{c.role}: {c.length_value:g}{unit} is already used by a factory stem in "
                    "this zone. Choose another length, or tick \"matches a factory stem\" if "
                    "this loop joins that stem's pool.")
            elif _is_whole(f) and math.gcd(int(round(c.length_value)), int(round(f))) != 1:
                r.warnings.append(
                    f"{c.role}: {c.length_value:g}{unit} shares a factor with the factory's "
                    f"{f:g}{unit} in this zone.")

    # House format fields.
    if order.channels not in (1, 2):
        r.errors.append("Channels are 1 (mono) or 2 (stereo).")
    if order.highpass_hz is not None and not 20 <= order.highpass_hz <= 500:
        r.errors.append("Give the high-pass between 20 and 500 Hz, or turn it off.")
    if order.highpass_slope_db_oct not in (12, 24):
        r.errors.append("The high-pass slope is 12 or 24 dB/oct.")
    if order.pocket is not None:
        pk = order.pocket
        if not (200 <= float(pk.get("freq_hz", 0)) <= 8000 and
                -12 <= float(pk.get("gain_db", 0)) <= 0 and
                0.3 <= float(pk.get("q", 0)) <= 4):
            r.errors.append("The speech pocket needs 200 to 8000 Hz, -12 to 0 dB and Q 0.3 to 4.")

    # Stem-spec rows 5 and 7: every role needs a factory stem, so Gemini fills the rest.
    for c in r.cards:
        if order.generative_on and c.pool_size == 1:
            r.warnings.append(
                f"{c.role}: a pool of 1 leaves no room for a Gemini stem, because every role "
                "needs at least one factory stem."
            )

    r.decoded_mb_mono, r.decoded_mb_stereo = decoded_mb(r.cards)
    if order.target == "phone" and r.decoded_mb_stereo > PHONE_BUDGET_MB:
        r.warnings.append(
            f"Full pools decode to {r.decoded_mb_mono:.1f} MB mono, {r.decoded_mb_stereo:.1f} MB "
            f"stereo, against the {PHONE_BUDGET_MB:.0f} MB phone budget. Use smaller pools or "
            "shorter loops."
        )
    if order.target == "phone" and order.generative_on:
        r.warnings.append(
            "Generative audio is on for a phone-app order. The Aqademiq spec bans it; check "
            "this order's spec."
        )
    return r


def gemini_slots(pool_size: int) -> int:
    """Gemini stems a role can hold: one place is always kept for a factory stem."""
    return max(0, pool_size - 1)
