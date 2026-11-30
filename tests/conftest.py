from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orderdesk import intake  # noqa: E402
from orderdesk.desk import Desk  # noqa: E402
from orderdesk.settings import Person, from_dict  # noqa: E402

PRODUCER = Person("Ridhwan", "producer")
OPERATOR = Person("Operator", "operator")


@pytest.fixture
def settings(tmp_path: Path):
    return from_dict(
        {
            "generator": "fake",
            "splitter": "fake",
            "fake_take_s": 40,
            "cap_order_usd": 0.40,
            "cap_day_usd": 0.60,
            "max_takes_per_request": 4,
            "people": [{"name": "Ridhwan", "role": "producer"},
                       {"name": "Operator", "role": "operator"}],
        },
        tmp_path / "data",
    )


@pytest.fixture
def desk(settings):
    return Desk(settings)


def lobby_order(**over) -> intake.OrderIn:
    base = dict(
        zone="Lobby",
        length_unit="s",
        tempo_bpm=80.0,
        target="venue",
        generative_on=True,
        musical_key="D major",
        vibe="Warm, unhurried hotel lobby in the late afternoon",
        client_name="Acme Hotels",
        venue_name="Grand Plaza",
        cards=[
            intake.CardIn("bed", 13, 3),
            intake.CardIn("sub", 11, 2),
            intake.CardIn("pulse", 7, 2),
            intake.CardIn("air", 5, 2),
        ],
    )
    base.update(over)
    return intake.OrderIn(**base)


@pytest.fixture
def order_id(desk):
    oid, result = desk.create_order(PRODUCER, lobby_order())
    assert oid is not None, result.errors
    return oid


@pytest.fixture(autouse=True)
def no_real_gemini_calls(monkeypatch):
    """No test may reach Google: the real client factory fails the test if called."""
    from orderdesk.lanes import lyria

    def refuse(api_key):
        raise AssertionError("A test tried to build a real Gemini client.")

    monkeypatch.setattr(lyria, "_sdk_client", refuse)
