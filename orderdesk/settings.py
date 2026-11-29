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

    @property
    def db_path(self) -> Path:
        return self.data_dir / "orderdesk.sqlite"

    @property
    def ledger_jsonl(self) -> Path:
        return self.data_dir / "ledger.jsonl"

    @property
    def set_aside_dir(self) -> Path:
        return self.data_dir / "set-aside"

    def order_dir(self, order_id: int) -> Path:
        return self.data_dir / "orders" / f"order-{order_id:04d}"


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
    return from_dict(raw, data_dir)


def from_dict(raw: dict, data_dir: Path) -> Settings:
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
    )
    for role in [p.role for p in people]:
        if role not in ("producer", "operator"):
            raise SystemExit(f"Unknown person role {role!r}: use producer or operator.")
    return s
