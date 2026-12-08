"""Keep, Toss and Change, with the A and B listen (handover decision 12)."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from orderdesk import changes, ledger
from orderdesk import conform as cf
from orderdesk.desk import DeskError
from orderdesk.main import create_app

from .conftest import OPERATOR, PRODUCER
from .test_lane import one_ticket, run_to_review


def settings(**kw):
    return cf.ConformSettings(**{"target_lufs": -20.0, **kw})


def test_tags_become_a_plan_in_plain_words():
    p = changes.plan(settings(), ["louder", "darker"])
    assert p.settings.target_lufs == -18.0 and p.settings.shelf_db == -2.0
    assert p.steps == ["Level -20 to -18 LUFS", "Top end (above 4 kHz) +0 to -2 dB"]
    p = changes.plan(settings(), ["too noisy"])
    assert p.settings.highpass_hz == 120.0 and p.settings.shelf_db == -2.0
    assert "High-pass 90 Hz to 120 Hz" in p.steps
    p = changes.plan(settings(highpass_hz=None), ["too noisy"])
    assert "High-pass off to 120 Hz" in p.steps
    p = changes.plan(settings(), ["warmer", "brighter"])
    assert p.settings.shelf_db == 0.5
    p = changes.plan(settings(), [], time_s=3.0, loop_start_s=10.0, loop_length_s=13.0)
    assert p.settings.avoid_source_s == [13.0] and "3 s out of it" in p.steps[0]


def test_music_tags_need_a_new_take_and_conform_leaves_them():
    p = changes.plan(settings(), ["slower", "less busy"], text="more space between notes")
    assert not p.reconform and p.settings is None
    assert p.music == ["slower", "less busy"]
    assert changes.music_note(p.music, p.text) == (
        "Change from the last take: slower, less busy. more space between notes.")
    with pytest.raises(ValueError, match="Unknown change tags: shinier"):
        changes.plan(settings(), ["shinier"])


def change(lp_id, tags, text="", time_s=None):
    return {lp_id: {"change": {"tags": tags, "text": text, "time_s": time_s}}}


def bed_of(desk, review):
    return [lp for lp in desk.loops_for_take(review["ref_id"]) if lp["role"] == "bed"][0]


def decide_rest(desk, review, keep_id, decision):
    loops = [lp for lp in desk.loops_for_take(review["ref_id"]) if lp["status"] == "review"]
    out = {lp["id"]: "toss" for lp in loops}
    out.update(decision)
    return out


def test_a_change_keeps_a_and_brings_b_beside_it(desk, order_id, settings_):
    review, _ = run_to_review(desk, order_id)
    a = bed_of(desk, review)
    desk.review_loops(PRODUCER, review["id"],
                      decide_rest(desk, review, a["id"], change(a["id"], ["louder", "darker"])))
    assert desk.loop(a["id"])["status"] == "changed"
    assert [j["kind"] for j in desk.jobs() if j["kind"] != "set_aside"] == ["reconform"]
    desk.drain()
    review2 = one_ticket(desk, "loop_review")
    b = [lp for lp in desk.loops_for_take(review2["ref_id"]) if lp["status"] == "review"][0]
    assert b["parent_id"] == a["id"] and b["round"] == 1
    assert abs(b["readings"]["lufs"] - (a["readings"]["lufs"] + 2.0)) < 0.6
    assert b["processing"]["shelf_db"] == -2.0
    assert desk.abs(a["path"]).exists()  # The old version is kept for the A and B listen.
    rec = json.loads(b["change_json"])
    assert rec["steps"][0] == "Level -20 to -18 LUFS" and rec["by"] == "Producer"
    # Keep B: A goes to _to_delete, the ledger records the round.
    desk.review_loops(PRODUCER, review2["id"], {b["id"]: "keep"})
    desk.drain()
    assert desk.loop(a["id"])["status"] == "rejected" and not desk.abs(a["path"]).exists()
    assert (settings_.set_aside_dir / a["path"]).exists()
    row = ledger.entries(desk.db)[-1]
    assert row["loop_id"] == b["id"]
    assert [r["round"] for r in row["change_rounds"]] == [1]


def test_keep_a_takes_the_earlier_version(desk, order_id):
    review, _ = run_to_review(desk, order_id)
    a = bed_of(desk, review)
    desk.review_loops(PRODUCER, review["id"],
                      decide_rest(desk, review, a["id"], change(a["id"], ["softer"])))
    desk.drain()
    review2 = one_ticket(desk, "loop_review")
    b = [lp for lp in desk.loops_for_take(review2["ref_id"]) if lp["status"] == "review"][0]
    desk.review_loops(PRODUCER, review2["id"], {b["id"]: "keep_a"})
    assert desk.loop(a["id"])["status"] == "accepted"
    assert desk.loop(b["id"])["status"] == "rejected"
    assert ledger.entries(desk.db)[-1]["loop_id"] == a["id"]


def test_after_three_rounds_another_source_is_suggested(desk, order_id):
    review, _ = run_to_review(desk, order_id)
    cur = bed_of(desk, review)
    rt = review
    for rnd in range(1, changes.MAX_ROUNDS + 1):
        desk.review_loops(PRODUCER, rt["id"],
                          decide_rest(desk, rt, cur["id"], change(cur["id"], ["louder"])))
        desk.drain()
        rt = one_ticket(desk, "loop_review")
        cur = [lp for lp in desk.loops_for_take(rt["ref_id"]) if lp["status"] == "review"][0]
        assert cur["round"] == rnd
    with pytest.raises(DeskError, match="3 Change rounds"):
        desk.review_loops(PRODUCER, rt["id"], change(cur["id"], ["louder"]))
    # Keeping the third round drops every earlier version.
    desk.review_loops(PRODUCER, rt["id"], {cur["id"]: "keep"})
    statuses = [desk.loop(v["id"])["status"] for v in desk.versions(cur)]
    assert statuses == ["rejected", "rejected", "rejected"]
    assert len(ledger.entries(desk.db)[-1]["change_rounds"]) == 3


def test_a_music_only_change_tosses_the_loop_without_a_remake(desk, order_id):
    review, _ = run_to_review(desk, order_id)
    a = bed_of(desk, review)
    desk.review_loops(PRODUCER, review["id"],
                      decide_rest(desk, review, a["id"], change(a["id"], ["slower"])))
    assert desk.loop(a["id"])["status"] == "rejected"
    assert not [j for j in desk.jobs() if j["kind"] == "reconform"]


def test_only_a_producer_keeps_a_loop(desk, order_id):
    review, _ = run_to_review(desk, order_id)
    loops = [lp for lp in desk.loops_for_take(review["ref_id"]) if lp["status"] == "review"]
    with pytest.raises(DeskError, match="Only a producer can keep"):
        desk.review_loops(OPERATOR, review["id"], {lp["id"]: "keep" for lp in loops})
    assert one_ticket(desk, "loop_review")["id"] == review["id"]  # Nothing changed.
    # An operator may toss and change.
    out = {lp["id"]: "toss" for lp in loops}
    out.update(change(loops[0]["id"], ["louder"]))
    desk.review_loops(OPERATOR, review["id"], out)


def test_a_restart_during_a_remake_makes_it_once(desk, order_id, settings_):
    from orderdesk.desk import Desk
    review, _ = run_to_review(desk, order_id)
    a = bed_of(desk, review)
    desk.review_loops(PRODUCER, review["id"],
                      decide_rest(desk, review, a["id"], change(a["id"], ["louder"])))
    job = desk._claim(True)
    assert job["kind"] == "reconform"
    desk._run(job)  # Made once...
    desk.db.run("UPDATE jobs SET status='running' WHERE id=?", job["id"])
    del desk
    again = Desk(settings_)  # ...and the job runs again after a restart.
    again.drain()
    assert again.db.one("SELECT COUNT(*) n FROM loops WHERE parent_id=?", a["id"])["n"] == 1


def test_change_on_a_take_keeps_it_and_notes_the_prompt(desk, order_id):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = dict(desk.db.one("SELECT * FROM takes"))
    desk.decide_takes(OPERATOR, t["id"], {take["id"]: {"change": {
        "tags": ["less busy"], "text": "keep the piano, lose the shaker"}}})
    row = dict(desk.db.one("SELECT * FROM takes"))
    assert row["status"] == "change" and desk.abs(row["path"]).exists()
    note = json.loads(row["change_json"])["note"]
    assert note == "Change from the last take: less busy. keep the piano, lose the shaker."
    assert not desk.jobs()
    with pytest.raises(DeskError, match="no such|already done|No such"):
        desk.decide_takes(OPERATOR, t["id"], {take["id"]: "split"})


def test_the_browser_flow_of_a_change(settings_, desk, order_id):
    review, _ = run_to_review(desk, order_id)
    a = bed_of(desk, review)
    others = [lp["id"] for lp in desk.loops_for_take(review["ref_id"])
              if lp["status"] == "review" and lp["id"] != a["id"]]
    with TestClient(create_app(settings_, desk, start_workers=False)) as c:
        c.post("/person", data={"name": "Producer", "next": "/orders"})
        page = c.get(f"/listen/{review['id']}").text
        assert f'name="loop_{a["id"]}" value="change"' in page and "less busy" in page
        form = {f"loop_{a['id']}": "change", f"tags_{a['id']}": "louder", f"text_{a['id']}":
                "a touch more present", **{f"loop_{i}": "toss" for i in others}}
        confirm = c.post(f"/listen/{review['id']}", data=form)
        assert "What will change" in confirm.text and "Level -20 to -18 LUFS" in confirm.text
        assert desk.loop(a["id"])["status"] == "review"  # Nothing ran before Confirm.
        c.post(f"/listen/{review['id']}", data={**form, "confirmed": "1"})
        desk.drain()
        rt = one_ticket(desk, "loop_review")
        page = c.get(f"/listen/{rt['id']}").text
        b = [lp for lp in desk.loops_for_take(rt["ref_id"]) if lp["status"] == "review"][0]
        assert f"/audio/loop/{a['id']}?view=join" in page  # A
        assert f"/audio/loop/{b['id']}?view=join" in page  # B
        assert 'value="keep_a"' in page and "Change round 1" in page
        # A music change goes to the Gemini page, the note on the prompt.
        r = c.post(f"/listen/{rt['id']}", data={f"loop_{b['id']}": "change",
                                                 f"tags_{b['id']}": "slower",
                                                 "confirmed": "1"}, follow_redirects=False)
        assert re.search(r"/orders/\d+/gemini\?note=", r.headers["location"])
        g = c.get(r.headers["location"]).text
        assert "Change from the last take: slower." in g
