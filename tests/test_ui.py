"""The look: local fonts and logo, the light theme, the capsule and the bar that holds Submit."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from orderdesk import main
from orderdesk.desk import Desk
from orderdesk.main import create_app

STATIC = Path(main.__file__).parent / "static"
TEMPLATES = Path(main.__file__).parent / "templates"


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings, Desk(settings), start_workers=False)) as c:
        yield c


def test_fonts_and_logo_are_served_from_here(client):
    css = (STATIC / "od.css").read_text(encoding="utf-8")
    fonts = re.findall(r'url\("?/static/fonts/([^")]+)"?\)', css)
    assert fonts, "od.css names no local fonts"
    for f in fonts:
        r = client.get(f"/static/fonts/{f}")
        assert r.status_code == 200 and r.headers["content-type"] == "font/woff2", f
    assert "https://" not in css and "http://" not in css  # nothing fetched from outside
    assert (STATIC / "fonts" / "IBM-Plex-LICENSE.txt").exists()
    assert (STATIC / "fonts" / "Newsreader-OFL.txt").exists()
    svg = client.get("/static/r13-mark.svg")
    assert svg.status_code == 200 and svg.headers["content-type"].startswith("image/svg+xml")
    assert 'id="lockup"' in svg.text and 'id="mark"' in svg.text and "<script" not in svg.text


def test_every_page_has_the_logo_theme_toggle_and_capsule(client):
    page = client.get("/").text
    assert 'href="/static/r13-mark.svg#lockup"' in page and 'id="theme-toggle"' in page
    assert 'localStorage.getItem("od-theme")' in page
    assert re.search(r'/static/od\.js\?v=[0-9a-f]+"', page)
    client.post("/person", data={"name": "Operator", "next": "/orders"})
    page = client.get("/orders").text
    assert '<span class="cap" aria-hidden="true"></span>' in page
    assert 'aria-current="page">Orders' in page


@pytest.mark.parametrize("name", ["ticket_loop_review.html", "ticket_take_audition.html",
                                  "ticket_stem_pick.html", "ticket_source_audition.html",
                                  "ticket_check_mix.html", "ticket_factory.html"])
def test_ticket_pages_submit_from_the_bar(name):
    html = (TEMPLATES / name).read_text(encoding="utf-8")
    assert '<div class="submitbar"><span class="count"' in html
    # radios sit in a .choice of their own, so the page can show them as one control
    assert '<td class="choice">' not in html


def _req(rng=None):
    headers = [(b"range", rng.encode())] if rng else []
    return Request({"type": "http", "method": "GET", "headers": headers})


def test_in_memory_audio_answers_byte_ranges():
    data = bytes(range(100))
    assert main._wav(_req(), data).body == data
    r = main._wav(_req("bytes=10-19"), data)
    assert r.status_code == 206 and r.body == data[10:20]
    assert r.headers["content-range"] == "bytes 10-19/100"
    assert main._wav(_req("bytes=90-"), data).body == data[90:]
    assert main._wav(_req("bytes=-5"), data).body == data[95:]
    assert main._wav(_req("bytes=200-300"), data).status_code == 416
