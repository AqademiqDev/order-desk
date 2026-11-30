"""The real splitter: Demucs htdemucs_6s, run as a separate process in its own environment."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .base import SIX_STEMS

RUNNER = Path(__file__).with_name("demucs_runner.py")


class SplitError(RuntimeError):
    pass


class DemucsSplitter:
    def __init__(self, python: Path, models_dir: Path, model: str = "htdemucs_6s",
                 shifts: int = 1, timeout_s: float = 1800.0, runner: Path = RUNNER):
        self.python = Path(python)
        self.models_dir = Path(models_dir)
        self.model = model
        self.shifts = shifts
        self.timeout_s = timeout_s
        self.runner = runner
        self.last_info: dict = {}

    def check(self) -> None:
        if not self.python.exists():
            raise SplitError(f"No Demucs environment at {self.python}. See the README.")

    def split(self, take_path: Path, out_dir: Path) -> dict[str, Path]:
        self.check()
        out_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        # Model weights live beside the app's data, not in the user's home cache.
        env["TORCH_HOME"] = str(self.models_dir)
        # -I: isolated mode. The runner's own folder stays off the import path (so `demucs`
        # is the package, not a file beside it), and no user site-packages leak in.
        cmd = [str(self.python), "-I", str(self.runner), str(take_path), str(out_dir),
               "--model", self.model, "--shifts", str(self.shifts)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, env=env,
                                  timeout=self.timeout_s, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as e:
            raise SplitError(f"Demucs took longer than {self.timeout_s:.0f} s.") from e
        if proc.returncode != 0:
            tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-8:])
            raise SplitError(f"Demucs failed (exit {proc.returncode}):\n{tail}")
        lines = [ln for ln in proc.stdout.strip().splitlines() if ln.startswith("{")]
        if not lines:
            raise SplitError("Demucs printed no result.")
        info = json.loads(lines[-1])
        stems = {name: Path(p) for name, p in info["stems"].items()}
        missing = [s for s in SIX_STEMS if s not in stems or not stems[s].exists()]
        if missing:
            raise SplitError(f"Demucs gave no {', '.join(missing)} stem.")
        self.last_info = {k: v for k, v in info.items() if k != "stems"}
        return stems
