"""Stop 2's stand-in generator: plays back local audio we already own, in place of Gemini.

Each requested take is the next file from a folder (in name order, wrapping round), copied
into the order. The source folder is only read. Nothing is sent anywhere and nothing is
charged; the batch is marked simulated.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .base import Take

AUDIO = {".wav", ".flac", ".mp3", ".ogg", ".aiff", ".aif"}


class LocalGenerator:
    simulated = True

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def files(self) -> list[Path]:
        if not self.folder.is_dir():
            raise RuntimeError(f"No stand-in folder at {self.folder}.")
        found = sorted(p for p in self.folder.iterdir() if p.suffix.lower() in AUDIO)
        if not found:
            raise RuntimeError(f"No audio files in {self.folder}.")
        return found

    def generate(self, *, prompt: str, model: str, n: int, out_dir: Path, first_index: int,
                 order: dict) -> list[Take]:
        files = self.files()
        out_dir.mkdir(parents=True, exist_ok=True)
        takes = []
        for i in range(n):
            index = first_index + i
            src = files[(index - 1) % len(files)]
            dst = out_dir / f"take-{index:03d}{src.suffix.lower()}"
            shutil.copyfile(src, dst)
            lossy = src.suffix.lower() in {".mp3", ".ogg"}
            fmt = f"{src.suffix.lower()[1:]}{' (lossy)' if lossy else ''} (stand-in: {src.name})"
            takes.append(Take(path=dst, source_format=fmt))
        return takes
