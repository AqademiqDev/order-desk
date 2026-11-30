"""Interfaces for the generator and the splitter, so test stand-ins and the real ones swap."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

# Demucs htdemucs_6s stem names, the six stems the splitter gives.
SIX_STEMS = ("drums", "bass", "other", "vocals", "guitar", "piano")

# A starting suggestion for the role picker. The person chooses; nothing is pre-ticked.
SUGGESTED_ROLE = {
    "piano": "bed",
    "bass": "sub",
    "drums": "pulse",
    "guitar": "lead",
    "other": "air",
    "vocals": None,
}


@dataclass
class Take:
    path: Path  # What the lane works from (decoded to WAV when the take came lossy).
    source_format: str  # for example "wav" or "mp3 (lossy)"
    raw_path: Path | None = None  # The bytes as they came, when different from `path`.


class Generator(Protocol):
    simulated: bool

    def generate(self, *, prompt: str, model: str, n: int, out_dir: Path, first_index: int,
                 order: dict) -> list[Take]: ...


class Splitter(Protocol):
    def split(self, take_path: Path, out_dir: Path) -> dict[str, Path]: ...
