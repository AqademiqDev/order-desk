"""The path of an order and its one next step (orderdesk/guide.py)."""
import pytest
from fastapi.testclient import TestClient

from orderdesk import guide
from orderdesk.desk import Desk
from orderdesk.main import create_app

from .test_web import new_order_form


@pytest.fixture
def client_with_order(settings):
    desk = Desk(settings)
    with TestClient(create_app(settings, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Operator", "next": "/orders"})
        r = c.post("/orders/new", data=new_order_form(), follow_redirects=False)
        yield c, int(r.headers["location"].rsplit("/", 1)[1])


def facts(**kw):
    f = {"oid": 7, "generative_on": True, "roles": 5, "places": 6, "accepted": 0, "takes": 0,
         "tickets": [], "running": [], "bundles": 0, "sounds": 0, "checks": 0,
         "checks_ready": 0, "check_waiting_ear": False, "packages_done": 0,
         "last_package": None}
    f.update(kw)
    return f


def states(f):
    steps, nxt = guide.path(f)
    return {s.key: s.state for s in steps}, nxt


def test_a_new_order_asks_for_takes():
    st, nxt = states(facts())
    assert [s.key for s in guide.path(facts())[0]] == [
        "order", "gemini", "listen", "sources", "check", "package"]
    assert st["order"] == "done" and st["gemini"] == "now" and st["package"] == "later"
    assert st["sources"] == "optional"
    assert nxt.title == "Ask Gemini for takes" and nxt.href == "/orders/7/gemini"


def test_a_waiting_ticket_comes_first():
    st, nxt = states(facts(takes=4, tickets=[{"id": 31, "kind": "take_audition"},
                                             {"id": 32, "kind": "loop_review"}]))
    assert st["listen"] == "now"
    assert nxt.title == "Listen" and nxt.href == "/listen/31"
    assert "2 listening tickets" in nxt.detail


def test_the_machine_working_has_no_button():
    st, nxt = states(facts(takes=2, running=["split"]))
    assert st["gemini"] == "wait"
    assert nxt.href == "" and nxt.title == "The machine is working"


def test_places_filled_moves_on_to_the_engine_check():
    st, nxt = states(facts(takes=5, accepted=6))
    assert st["gemini"] == "done" and st["check"] == "now"
    assert nxt.title == "Run an engine check" and nxt.href == "/orders/7/engine-check"


def test_check_mixes_not_heard_send_you_to_listen():
    _, nxt = states(facts(takes=5, accepted=6, checks=1, check_waiting_ear=True))
    assert nxt.title == "Hear the check mixes" and nxt.href == "/listen"


def test_a_heard_check_leads_to_the_package_then_done():
    st, nxt = states(facts(takes=5, accepted=6, checks=1, checks_ready=1))
    assert st["check"] == "done" and st["package"] == "now"
    assert nxt.title == "Build the package"
    st, nxt = states(facts(takes=5, accepted=6, checks=1, checks_ready=1, packages_done=1,
                           last_package=4))
    assert st["package"] == "done" and nxt.href == "/packages/4"


def test_generative_off_skips_the_gemini_lane():
    st, nxt = states(facts(generative_on=False))
    assert st["gemini"] == "skip" and st["check"] == "now"
    assert nxt.title == "Run an engine check"


def test_the_path_shows_on_the_order_and_its_screens(client_with_order):
    client, oid = client_with_order
    page = client.get(f"/orders/{oid}").text
    assert 'class="path"' in page and "Ask Gemini for takes" in page
    for sub in ("gemini", "sources", "engine-check", "package"):
        assert 'class="path compact"' in client.get(f"/orders/{oid}/{sub}").text, sub
    assert "Ask Gemini for takes" in client.get("/orders").text
