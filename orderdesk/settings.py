"""Settings live outside the repo (../settings.toml by default, or $ORDERDESK_SETTINGS).

Code, settings and data are kept apart so moving to another machine is a copy of the repo
plus this one file (plan v0.5, section 08).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Person:
    name: str
    role: str  # "producer" or "operator"


@dataclass
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8765
    generator: str = "fake"
    splitter: str = "fake"
    fake_take_s: float = 75.0
    cap_order_usd: float = 2.0
    cap_day_usd: float = 5.0
    max_takes_per_request: int = 4
    people: list[Person] = field(default_factory=list)
    # Stop 2: the stand-in generator's folder, and the Demucs environment.
    stand_in_dir: Path | None = None
    demucs_python: Path | None = None
    demucs_models_dir: Path | None = None
    demucs_model: str = "htdemucs_6s"
    demucs_shifts: int = 1
    demucs_timeout_s: float = 1800.0
    # Our Prism Stem Splitter over HTTP (step 2, decision 4).
    splitter_url: str = "http://127.0.0.1:8000"
    splitter_outputs_dir: Path | None = None  # its outputs/ folder, to recover forgotten jobs
    split_timeout_s: float = 7200.0
    # Disk guard: a split is refused when the data drive has less than this free.
    min_free_gb: float = 5.0
    # Listening tickets (the producer's LISTENING_TICKETS.md): factory sessions write tickets
    # in the first folder, Order Desk writes answers in the second and nowhere else. His
    # default is ~/listening in WSL; his fallback is <workshop>/renders/_tickets.
    listening_tickets_dir: Path = field(
        default_factory=lambda: Path("~/listening/tickets").expanduser())
    listening_answers_dir: Path = field(
        default_factory=lambda: Path("~/listening/answers").expanduser())
    listening_configured: bool = False  # named in the settings file: say so if unreachable
    # The workshop itself, read only, for the catalogue (step 2, stop 3).
    factory_workshop_dir: Path | None = None
    # Local sample libraries: name, path, licence, and the source text the ledger needs.
    libraries: list[dict] = field(default_factory=list)
    # Engine checks (step 2, stop 4): the folder with the release prism_sweep and the engine
    # library, outside the repo; and the folder the factory's deliveries are copied into.
    engine_dir: Path = REPO_ROOT.parent / "engine"
    factory_deliveries_dir: Path | None = None
    # Stop 3: the paid Lyria generator. The key lives in a file outside the repo.
    gemini_key_file: Path | None = None
    gemini_timeout_s: float = 600.0
    # How Lyria is reached: "vertex" (Google Cloud sign-in, no key) or "gemini_api" (key file).
    lyria_backend: str = "gemini_api"
    gcp_project: str | None = None
    gcp_location: str = "global"
    # Step 3: the runner, which drives Claude Code in the workshop with no chat window.
    # "off", "wsl" (Windows, the workshop in WSL; decision 3) or "direct" (the command runs
    # here, in factory_workshop_dir: tests and a fake claude).
    runner: str = "off"
    runner_wsl_distro: str = "Ubuntu"
    runner_workshop_wsl: str = ""        # the workshop inside WSL: /home/<user>/stem-factory-dev
    runner_production_dir: str = ""      # production, refused (a WSL path in "wsl" mode)
    runner_claude: list[str] = field(default_factory=lambda: ["claude"])
    # The command that reads spec sheets here, when it is not runner_claude (for example
    # claude on Windows while the factory's sessions run in WSL). Empty: runner_claude.
    runner_sheet_claude: list[str] = field(default_factory=list)
    runner_model: str = ""               # one model, pinned by its full name (decision 7)
    runner_caps_usd: dict = field(default_factory=dict)          # per call, by stage kind
    runner_cap_order_usd: float = 30.0
    runner_cap_day_usd: float = 40.0
    runner_max_turns: dict = field(default_factory=dict)
    runner_time_limits_min: dict = field(default_factory=dict)
    runner_stop_grace_s: float = 30.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "orderdesk.sqlite"

    @property
    def ledger_jsonl(self) -> Path:
        return self.data_dir / "ledger.jsonl"

    @property
    def set_aside_dir(self) -> Path:
        # Files no longer needed move here for a person to remove (handover, 3 Dec 2026).
        return self.data_dir / "_to_delete"

    def order_dir(self, order_id: int) -> Path:
        return self.data_dir / "orders" / f"order-{order_id:04d}"


def _command(v) -> list[str]:
    """A command as a list of words; a plain string is one word (a path with spaces stays whole)."""
    if isinstance(v, str):
        return [v]
    return [str(x) for x in v]


def default_settings_path() -> Path:
    env = os.environ.get("ORDERDESK_SETTINGS")
    if env:
        return Path(env)
    return REPO_ROOT.parent / "settings.toml"


def load(path: Path | None = None) -> Settings:
    path = path or default_settings_path()
    if not path.exists():
        raise SystemExit(
            f"No settings file at {path}. Copy settings.example.toml there and edit it."
        )
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    data_dir = Path(raw.get("data_dir", "data"))
    if not data_dir.is_absolute():
        # Relative to the settings file, which sits beside the repo, not in it.
        data_dir = (path.parent / data_dir).resolve()
    return from_dict(raw, data_dir, base=path.parent)


def from_dict(raw: dict, data_dir: Path, base: Path | None = None) -> Settings:
    base = base or Path(data_dir).parent

    def path_or_none(key: str) -> Path | None:
        v = raw.get(key)
        if not v:
            return None
        p = Path(v).expanduser()
        return p if p.is_absolute() else (base / p).resolve()

    if raw.get("factory_desk_dir"):
        raise SystemExit("factory_desk_dir is retired: Order Desk now reads the producer's "
                         "listening tickets. Set listening_tickets_dir and "
                         "listening_answers_dir instead (see settings.example.toml).")
    if raw.get("runner_key_file"):
        raise SystemExit("runner_key_file is retired: no runner call uses an API key. Every "
                         "call signs in with its claude's own Claude Code sign-in. Remove "
                         "runner_key_file from the settings.")
    people = [Person(p["name"], p.get("role", "operator")) for p in raw.get("people", [])]
    s = Settings(
        data_dir=Path(data_dir),
        host=raw.get("host", "127.0.0.1"),
        port=int(raw.get("port", 8765)),
        generator=raw.get("generator", "fake"),
        splitter=raw.get("splitter", "fake"),
        fake_take_s=float(raw.get("fake_take_s", 75)),
        cap_order_usd=float(raw.get("cap_order_usd", 2.0)),
        cap_day_usd=float(raw.get("cap_day_usd", 5.0)),
        max_takes_per_request=int(raw.get("max_takes_per_request", 4)),
        people=people,
        stand_in_dir=path_or_none("stand_in_dir"),
        demucs_python=path_or_none("demucs_python"),
        demucs_models_dir=path_or_none("demucs_models_dir"),
        demucs_model=raw.get("demucs_model", "htdemucs_6s"),
        demucs_shifts=int(raw.get("demucs_shifts", 1)),
        demucs_timeout_s=float(raw.get("demucs_timeout_s", 1800)),
        splitter_url=raw.get("splitter_url", "http://127.0.0.1:8000"),
        splitter_outputs_dir=path_or_none("splitter_outputs_dir"),
        split_timeout_s=float(raw.get("split_timeout_s", 7200)),
        min_free_gb=float(raw.get("min_free_gb", 5.0)),
        listening_tickets_dir=(path_or_none("listening_tickets_dir")
                               or Path("~/listening/tickets").expanduser()),
        listening_answers_dir=(path_or_none("listening_answers_dir")
                               or Path("~/listening/answers").expanduser()),
        listening_configured=bool(raw.get("listening_tickets_dir")),
        factory_workshop_dir=path_or_none("factory_workshop_dir"),
        libraries=[{**lib, "path": str((Path(lib["path"]) if Path(lib["path"]).is_absolute()
                                         else base / lib["path"]).resolve()),
                    "terms_page": (str((Path(lib["terms_page"]) if Path(lib["terms_page"])
                                        .is_absolute() else base / lib["terms_page"]).resolve())
                                   if lib.get("terms_page") else "")}
                   for lib in raw.get("libraries", [])],
        engine_dir=path_or_none("engine_dir") or REPO_ROOT.parent / "engine",
        factory_deliveries_dir=path_or_none("factory_deliveries_dir"),
        gemini_key_file=path_or_none("gemini_key_file"),
        gemini_timeout_s=float(raw.get("gemini_timeout_s", 600)),
        lyria_backend=raw.get("lyria_backend", "gemini_api"),
        gcp_project=(str(raw["gcp_project"]) if raw.get("gcp_project") else None),
        gcp_location=raw.get("gcp_location", "global"),
        runner=raw.get("runner", "off"),
        runner_wsl_distro=raw.get("runner_wsl_distro", "Ubuntu"),
        runner_workshop_wsl=str(raw.get("runner_workshop_wsl", "")).rstrip("/"),
        runner_production_dir=str(raw.get("runner_production_dir", "")).rstrip("/\\"),
        runner_claude=_command(raw.get("runner_claude", ["claude"])),
        runner_sheet_claude=(_command(raw["runner_sheet_claude"])
                             if raw.get("runner_sheet_claude") else []),
        runner_model=str(raw.get("runner_model", "")),
        runner_caps_usd={k: float(v) for k, v in raw.get("runner_caps_usd", {}).items()},
        runner_cap_order_usd=float(raw.get("runner_cap_order_usd", 30.0)),
        runner_cap_day_usd=float(raw.get("runner_cap_day_usd", 40.0)),
        runner_max_turns={k: int(v) for k, v in raw.get("runner_max_turns", {}).items()},
        runner_time_limits_min={k: float(v)
                                for k, v in raw.get("runner_time_limits_min", {}).items()},
        runner_stop_grace_s=float(raw.get("runner_stop_grace_s", 30.0)),
    )
    if s.runner not in ("off", "wsl", "direct"):
        raise SystemExit(f"Unknown runner {s.runner!r}; use 'off', 'wsl' or 'direct'.")
    for role in [p.role for p in people]:
        if role not in ("producer", "operator"):
            raise SystemExit(f"Unknown person role {role!r}: use producer or operator.")
    return s
