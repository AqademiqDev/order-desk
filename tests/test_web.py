"""The screens, driven the way a person drives them in the browser."""

import re

import pytest
from fastapi.testclient import TestClient

from orderdesk.desk import Desk
from orderdesk.main import COOKIE, create_app


@pytest.fixture
def client(settings):
    desk = Desk(settings)
    app = create_app(settings, desk, start_workers=False)
    with TestClient(app) as c:
        c.desk = desk
        yield c


def new_order_form(**over):
    f = {
        "zone": "Lobby", "musical_key": "D major", "tempo_bpm": "80", "length_unit": "s",
        "vibe": "Warm lobby", "target": "venue", "generative_on": "1",
        "client_name": "Acme Hotels", "venue_name": "Grand Plaza",
        "bed_length": "13", "bed_pool": "3", "bed_lufs": "-20",
        "sub_length": "11", "sub_pool": "2", "sub_lufs": "-24",
        "air_on": "1", "air_length": "5", "air_pool": "2", "air_lufs": "-25",
    }
    f.update(over)
    return f


def test_pages_need_a_person(client):
    r = client.get("/orders", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/?next=")
    r = client.post("/person", data={"name": "Nobody"}, follow_redirects=False)
    assert COOKIE not in r.cookies


def test_a_full_order_in_the_browser(client):
    client.post("/person", data={"name": "Operator", "next": "/orders"})
    r = client.get("/orders")
    assert "No orders yet" in r.text and "Test data" in r.text

    bad = client.post("/orders/new", data=new_order_form(sub_length="26", bed_length="13",
                                                         air_length="13"))
    assert "Not saved yet" in bad.text and "share a factor of 13" in bad.text

    r = client.post("/orders/new", data=new_order_form(), follow_redirects=False)
    oid = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/orders/{oid}").text
    assert "Lobby" in page and "624000" in page  # 13 s x 48 kHz

    g = client.get(f"/orders/{oid}/gemini").text
    assert "Instrumental only, no vocals." in g
    refused = client.post(f"/orders/{oid}/gemini",
                          data={"prompt": "Lobby music for Grand Plaza", "model": "lyria-3-pro-preview",
                                "n": "1"})
    assert "Not sent." in refused.text
    client.post(f"/orders/{oid}/gemini",
                data={"prompt": "Warm lobby pads. Instrumental only, no vocals.",
                      "model": "lyria-3-pro-preview", "n": "2"})
    client.desk.drain()

    listen = client.get("/listen").text
    tid = int(re.search(r'href="/listen/(\d+)"><strong>Take audition', listen).group(1))
    page = client.get(f"/listen/{tid}").text
    take_ids = re.findall(r'name="take_(\d+)" value="keep"', page)
    assert len(re.findall(r'value="whole"', page)) == 2  # "Keep whole": no split
    assert len(take_ids) == 2
    audio = client.get(f"/audio/take/{take_ids[0]}")
    assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
    client.post(f"/listen/{tid}", data={f"take_{take_ids[0]}": "keep",
                                        f"take_{take_ids[1]}": "toss"})
    client.desk.drain()

    listen = client.get("/listen").text
    tid = int(re.search(r'href="/listen/(\d+)"><strong>Stem pick', listen).group(1))
    page = client.get(f"/listen/{tid}").text
    assert "Quiet stems, under -35 dBFS: vocals" in page
    # The order has no lead card, so the guitar stem starts on "choose a role", not on bed.
    guitar = re.search(r'<strong>guitar</strong>.*?</select>', page, re.S).group(0)
    assert re.search(r'<option value="bed"\s*>', guitar) and "selected" not in guitar
    ids = dict(re.findall(r'<strong>(\w+)</strong></td>\s*<td><audio controls preload="none" '
                          r'src="/audio/split/(\d+)"', page))
    form = {f"split_{i}": "1" for i in re.findall(r'name="split_(\d+)"', page)}
    form.update({f"use_{ids['piano']}": "1", f"role_{ids['piano']}": "bed",
                 f"use_{ids['bass']}": "1", f"role_{ids['bass']}": "sub"})
    client.post(f"/listen/{tid}", data=form)
    client.desk.drain()

    # Keeping a loop puts it in the pool: a producer listens.
    client.post("/person/clear")
    client.post("/person", data={"name": "Producer", "next": "/orders"})
    listen = client.get("/listen").text
    tid = int(re.search(r'href="/listen/(\d+)"><strong>Loop review', listen).group(1))
    page = client.get(f"/listen/{tid}").text
    loop_ids = re.findall(r'name="loop_(\d+)" value="keep"', page)
    assert len(loop_ids) == 2 and "Three times round" in page
    assert 'class="submitbar"' in page and 'data-marks="' in page and ':join' in page
    join = client.get(f"/audio/loop/{loop_ids[0]}?view=join")
    assert join.status_code == 200 and join.content[:4] == b"RIFF"
    # The player asks in byte ranges, so it can seek before it has the whole view.
    part = client.get(f"/audio/loop/{loop_ids[0]}?view=join", headers={"Range": "bytes=4-11"})
    assert part.status_code == 206 and part.content == join.content[4:12]
    assert part.headers["content-range"] == f"bytes 4-11/{len(join.content)}"
    # Submitting with one loop undecided is refused and nothing is accepted.
    r = client.post(f"/listen/{tid}", data={f"loop_{loop_ids[0]}": "accept"},
                    follow_redirects=False)
    assert "error=" in r.headers["location"]
    client.post(f"/listen/{tid}", data={f"loop_{i}": "accept" for i in loop_ids})

    lib = client.get("/library").text
    assert lib.count("<strong>bed · loop") == 1 and lib.count("<strong>sub · loop") == 1
    assert "gemini" in lib and "Producer" in lib
    ledger = client.get("/library/ledger.jsonl")
    assert len(ledger.text.strip().splitlines()) == 2
    board = client.get("/orders").text
    assert ">nothing<" in board


def test_status_endpoint(client):
    s = client.get("/api/status").json()
    assert s["open_tickets"] == 0 and s["jobs"] == []
    assert isinstance(s["runner"], str)  # changes with every runner stage, so pages reload
