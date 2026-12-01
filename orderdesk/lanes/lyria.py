"""The real generator: Google's Lyria models through the Gemini API (google-genai SDK).

The only module in Order Desk that talks to the network (tests/test_rules.py checks).

- Two models: lyria-3-pro-preview (a full song) and lyria-3-clip-preview (a 30 s clip). They
  are the two Lyria models our Google Cloud project lists (Model Garden, 1 Dec 2026), so the
  full take uses Pro, not lyria-3.5.
- One API call per take: a Lyria request returns one track. A call is single-turn: the
  prompt goes in, one audio track comes back (Gemini API music docs, read 29 Nov 2026).
- WAV is asked for from the full-take model. The docs confirm WAV only for lyria-3.5, so the
  first real Pro take checks it. Anything else (MP3 by default) is kept as the raw take, and
  decoded to WAV for the rest of the lane; its source format says lossy.
- Every raw take is kept: a take can't be made again, since Lyria has no seed.
- The API key is read from a file outside the repo. It is never written, logged or shown,
  and is scrubbed from any error message.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any, Callable

import soundfile as sf

from .base import Take

# Models and what they return. Prices live in prompts.MODELS.
FULL_TAKE = "lyria-3-pro-preview"
CLIP = "lyria-3-clip-preview"
MODELS = (FULL_TAKE, CLIP)
# The full-take model is asked for WAV. The clip model is left on its default (MP3).
WAV_MODELS = {FULL_TAKE}
# A full song takes "a couple of minutes" to make; allow well over that.
DEFAULT_TIMEOUT_S = 600.0

LOSSY_EXT = {"audio/mp3": "mp3", "audio/mpeg": "mp3", "audio/ogg": "ogg", "audio/opus": "ogg",
             "audio/ogg_opus": "ogg", "audio/aac": "aac", "audio/m4a": "m4a",
             "audio/webm": "webm"}
LOSSLESS_EXT = {"audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
                "audio/flac": "flac", "audio/aiff": "aiff"}


class LyriaError(RuntimeError):
    """A failed batch. `completed` counts calls that returned audio (and were likely
    charged); `saved` lists the raw files kept from them."""

    def __init__(self, message: str, completed: int = 0, saved: list[Path] | None = None):
        super().__init__(message)
        self.completed = completed
        self.saved = saved or []


class KeyFileError(SystemExit):
    pass


def read_key(path: Path) -> str:
    """The key file holds the API key on its first non-empty line, and nothing else."""
    if not path.is_file():
        raise KeyFileError(f"No Gemini key file at {path}.")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            return line.strip()
    raise KeyFileError(f"The Gemini key file at {path} is empty.")


def _sdk_client(api_key: str) -> Any:
    from google import genai  # Imported here so the app runs without it in the fake lanes.

    return genai.Client(api_key=api_key)


class LyriaGenerator:
    simulated = False

    def __init__(self, key_file: Path, timeout_s: float = DEFAULT_TIMEOUT_S,
                 client_factory: Callable[[str], Any] = _sdk_client):
        self.key_file = Path(key_file)
        self._key = read_key(self.key_file)  # Fails at start if missing or empty.
        self.timeout_s = timeout_s
        self._client_factory = client_factory
        self._client: Any = None

    def __repr__(self) -> str:  # Never show the key.
        return f"LyriaGenerator(key_file={str(self.key_file)!r})"

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "[api key]") if self._key else text

    def _call(self, model: str, prompt: str) -> tuple[bytes, str]:
        if self._client is None:
            self._client = self._client_factory(self._key)
        fmt: dict = {"type": "audio"}
        if model in WAV_MODELS:
            fmt["mime_type"] = "audio/wav"
        interaction = self._client.interactions.create(
            model=model, input=prompt, response_format=fmt, timeout=self.timeout_s)
        status = getattr(interaction, "status", None)
        if status != "completed":
            raise LyriaError(f"Lyria returned status {status!r}, not 'completed'.")
        audio = getattr(interaction, "output_audio", None)
        data = getattr(audio, "data", None) if audio is not None else None
        if not data:
            raise LyriaError("Lyria returned no audio.")
        raw = base64.b64decode(data) if isinstance(data, str) else bytes(data)
        return raw, (getattr(audio, "mime_type", None) or "audio/mp3").lower()

    def generate(self, *, prompt: str, model: str, n: int, out_dir: Path, first_index: int,
                 order: dict) -> list[Take]:
        if model not in MODELS:
            raise LyriaError(f"Unknown Lyria model {model!r}.")
        out_dir.mkdir(parents=True, exist_ok=True)
        takes: list[Take] = []
        saved: list[Path] = []
        for i in range(n):
            index = first_index + i
            try:
                raw, mime = self._call(model, prompt)
            except LyriaError as e:
                raise LyriaError(self._scrub(str(e)), completed=len(takes), saved=saved) from None
            except Exception as e:  # The SDK's API, network and timeout errors.
                msg = self._scrub(f"{type(e).__name__}: {e}")
                raise LyriaError(f"Take {i + 1} of {n} failed. {msg}", completed=len(takes),
                                 saved=saved) from None
            stem = out_dir / f"take-{index:03d}"
            try:
                take, kept = self._write(raw, mime, stem)
            except Exception as e:
                # Paid for and unreadable: whatever was written is kept for a person to see.
                written = sorted(out_dir.glob(stem.name + ".*"))
                raise LyriaError(f"Take {i + 1} of {n} came back unreadable ({mime}): {e}",
                                 completed=len(takes) + 1, saved=saved + written) from None
            saved += kept
            takes.append(take)
        return takes

    def _write(self, raw: bytes, mime: str, stem: Path) -> tuple[Take, list[Path]]:
        """Keep the raw bytes as they came. A lossy take is also decoded to WAV."""
        if mime in LOSSLESS_EXT:
            path = stem.with_suffix("." + LOSSLESS_EXT[mime])
            path.write_bytes(raw)
            sf.info(str(path))  # Readable, or this take fails.
            return Take(path=path, source_format=LOSSLESS_EXT[mime]), [path]
        ext = LOSSY_EXT.get(mime, mime.split("/")[-1] or "bin")
        raw_path = stem.with_suffix("." + ext)
        raw_path.write_bytes(raw)
        x, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        wav = stem.with_suffix(".wav")
        # 32-bit float: a decoded lossy take can go past full scale; conform levels it.
        sf.write(str(wav), x, sr, subtype="FLOAT")
        return (Take(path=wav, source_format=f"{ext} (lossy)", raw_path=raw_path),
                [raw_path, wav])
