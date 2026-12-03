"""Change: "not this, but close" (handover decision 12, 3 Dec 2026).

A Change carries quick tags, free text and an optional time mark. Tags that conform can act
on become a plan in plain words, which the person confirms before anything re-runs; the old
version is kept and the new one comes back beside it for an A and B listen. Tags that change
the music itself need a new take: they become a note on the prompt, and new takes are paid,
with the cost shown first. Free text is kept word for word; turning it into settings is step 3.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .conform import ConformSettings

# Conform can act on these, at no cost.
LEVEL_STEP_LU = 2.0
SHELF_STEP_DB = 2.0
WARMER_SHELF_DB = -1.5
NOISY_HIGHPASS_STEP_HZ = 30.0
NOISY_HIGHPASS_FROM_OFF_HZ = 120.0
MAX_HIGHPASS_HZ = 200.0
MAX_SHELF_DB = 6.0
CONFORM_TAGS = ("brighter", "darker", "softer", "louder", "warmer", "too noisy")
# These change the music itself: a new prompt and new paid takes.
MUSIC_TAGS = ("slower", "less busy", "longer", "shorter")
ALL_TAGS = ("brighter", "darker", "softer", "louder", "slower", "less busy", "longer",
            "shorter", "warmer", "too noisy")
# After this many Change rounds on one sound, the ticket suggests another source.
MAX_ROUNDS = 3


@dataclass
class ChangePlan:
    settings: ConformSettings | None  # None: nothing conform can do
    steps: list[str] = field(default_factory=list)  # what conform will change, in plain words
    music: list[str] = field(default_factory=list)  # tags that need a new take
    text: str = ""
    time_s: float | None = None

    @property
    def reconform(self) -> bool:
        return self.settings is not None and bool(self.steps)

    def as_dict(self) -> dict:
        return {"steps": self.steps, "music": self.music, "text": self.text,
                "time_s": self.time_s,
                "settings": self.settings.as_dict() if self.settings else None}


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def plan(settings: ConformSettings, tags: list[str], *, text: str = "",
         time_s: float | None = None, loop_start_s: float = 0.0,
         loop_length_s: float = 0.0) -> ChangePlan:
    """What a Change will do to a conformed loop, before anything runs."""
    unknown = [t for t in tags if t not in ALL_TAGS]
    if unknown:
        raise ValueError(f"Unknown change tags: {', '.join(unknown)}")
    new = replace(settings, avoid_source_s=list(settings.avoid_source_s))
    steps: list[str] = []

    level = new.target_lufs
    if "louder" in tags:
        level += LEVEL_STEP_LU
    if "softer" in tags:
        level -= LEVEL_STEP_LU
    if level != new.target_lufs:
        steps.append(f"Level {new.target_lufs:g} to {level:g} LUFS")
        new.target_lufs = level

    shelf = new.shelf_db
    if "brighter" in tags:
        shelf += SHELF_STEP_DB
    if "darker" in tags:
        shelf -= SHELF_STEP_DB
    if "warmer" in tags:
        shelf += WARMER_SHELF_DB
    if "too noisy" in tags:
        shelf -= SHELF_STEP_DB
        hp = (NOISY_HIGHPASS_FROM_OFF_HZ if not new.highpass_hz
              else min(new.highpass_hz + NOISY_HIGHPASS_STEP_HZ, MAX_HIGHPASS_HZ))
        if hp != new.highpass_hz:
            before = f"{new.highpass_hz:g} Hz" if new.highpass_hz else "off"
            steps.append(f"High-pass {before} to {hp:g} Hz")
            new.highpass_hz = hp
    shelf = _clamp(shelf, -MAX_SHELF_DB, MAX_SHELF_DB)
    if shelf != new.shelf_db:
        steps.append(f"Top end (above 4 kHz) {new.shelf_db:+g} to {shelf:+g} dB")
        new.shelf_db = shelf

    if time_s is not None:
        # A moment in the loop, as heard: keep that moment of the stem out of the next loop.
        at = loop_start_s + (time_s % loop_length_s if loop_length_s else time_s)
        new.avoid_source_s.append(round(at, 3))
        steps.append(f"Loop another stretch of the stem, keeping the moment heard at "
                     f"{time_s:g} s out of it")

    music = [t for t in tags if t in MUSIC_TAGS]
    return ChangePlan(settings=new if steps else None, steps=steps, music=music,
                      text=text.strip(), time_s=time_s)


def music_note(music: list[str], text: str) -> str:
    """The note added to a prompt when a Change asks for different music."""
    parts = []
    if music:
        parts.append("Change from the last take: " + ", ".join(music) + ".")
    if text:
        parts.append(text.strip().rstrip(".") + ".")
    return " ".join(parts)
