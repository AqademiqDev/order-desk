"""The real generator: Google's Lyria models, through Vertex AI or the Gemini API.

The only module in Order Desk that talks to the network (tests/test_rules.py checks).

- Two ways in, both through the google-genai SDK's interactions API:
  - "vertex" (the default for R13): Vertex AI in our Google Cloud project, signed in with
    Google Cloud Application Default Credentials (`gcloud auth application-default login`).
    No API key. Lyria 3 is served at the "global" location.
  - "gemini_api": the Gemini API (Google AI Studio), with an API key read from a file
    outside the repo. The key is never written, logged or shown, and is scrubbed from any
    error message.
- Two models: lyria-3-pro-preview (a full song) and lyria-3-clip-preview (a 30 s clip). They
  are the two Lyria models our Google Cloud project lists (Model Garden, 1 Dec 2026).
- One API call per take: a Lyria request returns one track. A call is single-turn: the
  prompt goes in, one audio track comes back.
- Output format. On Vertex no format is asked for: Vertex refuses an audio format without a
  bit rate (seen 2 Dec 2026), and Google's Vertex example sends none and gets MP3. On the
  Gemini API the full-take model is asked for WAV. A lossy take (MP3) is kept as the raw
  take and decoded to WAV for the rest of the lane; its source format says lossy.
- Every raw take is kept: a take can't be made again, since Lyria has no seed.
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
# On the Gemini API the full-take model is asked for WAV. The clip model, and everything on
# Vertex, is left on its default (MP3).
WAV_MODELS = {FULL_TAKE}
VERTEX = "vertex"
GEMINI_API = "gemini_api"
BACKENDS = (VERTEX, GEMINI_API)
# Lyria 3 on Vertex is served at the global location (Vertex music docs, read 2 Dec 2026).
DEFAULT_VERTEX_LOCATION = "global"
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


# Lyria's copyright check: a 400 whose error code is "recitation" ("Request blocked due to
# copyright/recitation content"). Seen 10 Dec 2026 on a drafted prompt with no instruments;
# the producer's edit naming an instrument for each layer then went through.
def is_recitation_block(e: BaseException) -> bool:
    text = f"{type(e).__name__}: {e}".lower()
    return "recitation" in text


def blocked_words(blocked: int, n: int) -> str:
    """The plain words for takes Lyria's copyright check stopped."""
    which = "Every take" if blocked == n else f"{blocked} of {n} takes"
    return (f"{which} stopped by Lyria's copyright check: what it was making came too close "
            "to existing music. The order is fine. Change the prompt and send again, for "
            "example name an instrument for each layer and give it a texture or mood of its "
            "own.")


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
    """The Gemini API client, signed in with an API key."""
    from google import genai  # Imported here so the app runs without it in the fake lanes.

    return genai.Client(api_key=api_key)


def _vertex_client(project: str, location: str) -> Any:
    """The Vertex AI client, signed in with Application Default Credentials."""
    from google import genai

    return genai.Client(vertexai=True, project=project, location=location)


def check_google_sign_in() -> None:
    """Refuse to start without Application Default Credentials on this machine.

    Reads the local credentials file only: no token is fetched and nothing is printed.
    """
    import google.auth
    from google.auth.exceptions import DefaultCredentialsError

    try:
        google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    except DefaultCredentialsError as e:
        raise SystemExit(
            "No Google Cloud sign-in on this machine. Run: gcloud auth application-default "
            f"login (then set-quota-project). ({type(e).__name__})") from None


class LyriaGenerator:
    simulated = False

    def __init__(self, key_file: Path | None = None, timeout_s: float = DEFAULT_TIMEOUT_S,
                 client_factory: Callable[..., Any] | None = None, *,
                 backend: str = GEMINI_API, project: str | None = None,
                 location: str = DEFAULT_VERTEX_LOCATION):
        if backend not in BACKENDS:
            raise SystemExit(f"Unknown Lyria backend {backend!r}; use one of {BACKENDS}.")
        self.backend = backend
        self.timeout_s = timeout_s
        self.last_blocked = 0  # Takes the copyright check stopped in the last generate().
        self._client: Any = None
        self._key = ""
        self.key_file: Path | None = None
        if backend == GEMINI_API:
            if key_file is None:
                raise SystemExit("The Gemini API needs gemini_key_file in the settings.")
            self.key_file = Path(key_file)
            self._key = read_key(self.key_file)  # Fails at start if missing or empty.
            factory = client_factory or _sdk_client
            self._make_client = lambda: factory(self._key)
        else:
            if not project:
                raise SystemExit("Vertex AI needs gcp_project in the settings.")
            self.project, self.location = str(project), location
            factory = client_factory or _vertex_client
            self._make_client = lambda: factory(self.project, self.location)

    def __repr__(self) -> str:  # Never show the key.
        if self.backend == VERTEX:
            return f"LyriaGenerator(vertex, project={self.project!r}, location={self.location!r})"
        return f"LyriaGenerator(gemini_api, key_file={str(self.key_file)!r})"

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "[api key]") if self._key else text

    def request(self, model: str, prompt: str) -> dict:
        """The arguments of one call, as sent."""
        kw: dict = {"model": model, "input": prompt}
        if self.backend == GEMINI_API and model in WAV_MODELS:
            kw["response_format"] = {"type": "audio", "mime_type": "audio/wav"}
        elif self.backend == GEMINI_API:
            kw["response_format"] = {"type": "audio"}
        return kw

    def _call(self, model: str, prompt: str) -> tuple[bytes, str]:
        if self._client is None:
            self._client = self._make_client()
        interaction = self._client.interactions.create(**self.request(model, prompt),
                                                       timeout=self.timeout_s)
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
        self.last_blocked = 0
        last_msg = ""
        for i in range(n):
            index = first_index + i
            try:
                raw, mime = self._call(model, prompt)
            except LyriaError as e:
                raise LyriaError(self._scrub(str(e)), completed=len(takes), saved=saved) from None
            except Exception as e:  # The SDK's API, network and timeout errors.
                msg = self._scrub(f"{type(e).__name__}: {e}")
                if is_recitation_block(e):
                    # Blocked, not cut off: nothing came back, and the next take is its own
                    # request the person already confirmed, so the batch carries on.
                    self.last_blocked += 1
                    last_msg = msg
                    continue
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
        if not takes and self.last_blocked:
            raise LyriaError(blocked_words(self.last_blocked, n) + f" ({last_msg})",
                             completed=0, saved=saved)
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
