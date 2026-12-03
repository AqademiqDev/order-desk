"""Our Prism Stem Splitter, used as it is, through its HTTP API.

The splitter (R13_stem_splitter_code_20261203) runs on the same machine, by default at
http://127.0.0.1:8000: htdemucs_6s, 10 shifts, overlap 0.25, clip mode rescale. Its API:
- GET /health
- POST /split (multipart field "file") returns a job_id at once
- GET /status/{job_id}: status, progress, stems_done, error
- GET /download/{job_id}/{stem}: a 32-bit float WAV, 44.1 kHz stereo

It keeps its job table in memory, so a restart forgets every job while the stems stay in its
outputs/<job_id>/ folder. Order Desk saves the job id as soon as the split is submitted. After
a crash it asks for that job again; if the splitter forgot it, the stems are taken from that
folder; if they aren't there either, the take is sent again (splitting costs nothing).

Talks only to this machine: a splitter address that isn't local is refused at start.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

from .base import SIX_STEMS
from .demucs_splitter import SplitError

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def check_local(url: str) -> None:
    host = urlparse(url).hostname or ""
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"The splitter address {url} isn't on this machine. Order Desk only "
                         "talks to a local splitter.")


class HttpSplitter:
    resumable = True  # The desk passes a saved job id back after a restart.

    def __init__(self, url: str = "http://127.0.0.1:8000", outputs_dir: Path | None = None,
                 poll_s: float = 2.0, timeout_s: float = 7200.0,
                 transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        check_local(url)
        self.url = url.rstrip("/")
        self.outputs_dir = Path(outputs_dir) if outputs_dir else None
        self.poll_s = poll_s
        self.timeout_s = timeout_s
        self._transport = transport
        self._sleep = sleep
        self.last_info: dict = {}

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.url, timeout=60.0, transport=self._transport)

    def health(self) -> dict:
        try:
            with self._client() as c:
                r = c.get("/health")
                r.raise_for_status()
                return r.json()
        except httpx.HTTPError as e:
            raise SplitError(
                f"The splitter isn't answering at {self.url}. Start it (uvicorn main:app "
                f"--port 8000 in its folder), then retry this step. ({type(e).__name__})"
            ) from None

    def _submit(self, take_path: Path) -> str:
        with self._client() as c, open(take_path, "rb") as f:
            r = c.post("/split", files={"file": (take_path.name, f, "application/octet-stream")})
            r.raise_for_status()
            return r.json()["job_id"]

    def _recover(self, job_id: str, out_dir: Path) -> dict[str, Path] | None:
        """Stems a forgotten job left in the splitter's outputs folder, if all six are there."""
        if not self.outputs_dir:
            return None
        src = self.outputs_dir / job_id
        if not all((src / f"{s}.wav").is_file() for s in SIX_STEMS):
            return None
        out_dir.mkdir(parents=True, exist_ok=True)
        stems = {}
        for s in SIX_STEMS:
            dst = out_dir / f"{s}.wav"
            shutil.copyfile(src / f"{s}.wav", dst)
            stems[s] = dst
        return stems

    def _download(self, c: httpx.Client, job_id: str, out_dir: Path) -> dict[str, Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        stems = {}
        for s in SIX_STEMS:
            part = out_dir / f"{s}.wav.part"
            with c.stream("GET", f"/download/{job_id}/{s}") as r:
                if r.status_code != 200:
                    raise SplitError(f"The splitter gave no {s} stem (HTTP {r.status_code}).")
                with open(part, "wb") as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
            dst = out_dir / f"{s}.wav"
            part.replace(dst)
            stems[s] = dst
        return stems

    def split(self, take_path: Path, out_dir: Path, *, job_id: str | None = None,
              on_submit: Callable[[str], None] | None = None,
              on_progress: Callable[[float], None] | None = None) -> dict[str, Path]:
        health = self.health()
        t0 = time.monotonic()
        resent = False
        recovered = False
        if job_id is None:
            job_id = self._submit(take_path)
            if on_submit:
                on_submit(job_id)
        with self._client() as c:
            while True:
                if time.monotonic() - t0 > self.timeout_s:
                    raise SplitError(f"The split took longer than {self.timeout_s:.0f} s.")
                r = c.get(f"/status/{job_id}")
                if r.status_code == 404:
                    # The splitter restarted and forgot the job.
                    stems = self._recover(job_id, out_dir)
                    if stems is not None:
                        recovered = True
                        break
                    if resent:
                        raise SplitError("The splitter forgot the job twice; check it, then "
                                         "retry this step.")
                    job_id = self._submit(take_path)
                    resent = True
                    if on_submit:
                        on_submit(job_id)
                    continue
                r.raise_for_status()
                st = r.json()
                if on_progress and st.get("progress") is not None:
                    on_progress(float(st["progress"]))
                if st["status"] == "failed":
                    raise SplitError(f"The splitter failed: {st.get('error') or 'no reason given'}")
                if st["status"] == "complete":
                    stems = self._download(c, job_id, out_dir)
                    break
                self._sleep(self.poll_s)
        self.last_info = {
            "splitter": "HttpSplitter", "url": self.url, "job_id": job_id,
            "model": health.get("model"), "device": health.get("device"),
            # The splitter's own settings (config.py): stated, since its API doesn't report them.
            "shifts": 10, "overlap": 0.25, "clip_mode": "rescale",
            "split_s": round(time.monotonic() - t0, 2), "recovered_from_disk": recovered,
            "sent_again": resent,
        }
        return stems
