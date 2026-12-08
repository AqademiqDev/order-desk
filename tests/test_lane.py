"""The Gemini lane end to end on test data: order, takes, keep or toss, split, pick, conform,
review, ledger."""

import json

import pytest

from orderdesk import conform as cf
from orderdesk import ledger
from orderdesk.desk import Desk, DeskError

from .conftest import OPERATOR, PRODUCER, lobby_order


def one_ticket(desk, kind):
    ts = [t for t in desk.open_tickets() if t["kind"] == kind]
    assert len(ts) == 1, desk.jobs(active_only=False)
    return ts[0]


def run_to_review(desk, oid, n=2):
    desk.request_takes(OPERATOR, oid, "lyria-3-pro-preview", n, desk.draft_prompt(oid))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    takes = desk.db.all("SELECT id FROM takes WHERE batch_id=? ORDER BY id", t["ref_id"])
    keep = {takes[0]["id"]: True, **{r["id"]: False for r in takes[1:]}}
    desk.decide_takes(OPERATOR, t["id"], keep)
    desk.drain()
    pick = one_ticket(desk, "stem_pick")
    splits = {r["stem_name"]: r for r in desk.db.all(
        "SELECT * FROM splits WHERE take_id=?", pick["ref_id"])}
    picks = {r["id"]: None for r in splits.values()}
    picks[splits["piano"]["id"]] = "bed"
    picks[splits["bass"]["id"]] = "sub"
    picks[splits["other"]["id"]] = "air"
    desk.pick_stems(OPERATOR, pick["id"], picks)
    desk.drain()
    return one_ticket(desk, "loop_review"), splits


def test_new_order_to_accepted_loops(desk, order_id):
    review, splits = run_to_review(desk, order_id)
    assert splits["vocals"]["hidden"] == 1  # The empty vocals stem of an instrumental take.
    loops = desk.loops_for_take(review["ref_id"])
    assert {lp["role"] for lp in loops} == {"bed", "sub", "air"}
    for lp in loops:
        assert lp["status"] == "review"
        card = desk.card(order_id, lp["role"])
        assert lp["length_samples"] == card["length_samples"]
        assert lp["sample_rate"] == 48000
        assert lp["origin"] == "gemini"
        info = cf.sf.info(str(desk.abs(lp["path"])))
        assert info.frames == card["length_samples"] and info.subtype == "PCM_24"
    decisions = {lp["id"]: lp["role"] != "air" for lp in loops}
    desk.review_loops(PRODUCER, review["id"], decisions)
    desk.drain()  # Set-aside moves run as a job after the decision.

    accepted = desk.accepted_loops(order_id)
    assert {lp["role"] for lp in accepted} == {"bed", "sub"}
    rejected = [lp for lp in desk.loops_for_take(review["ref_id"]) if lp["status"] == "rejected"]
    assert len(rejected) == 1 and not desk.abs(rejected[0]["path"]).exists()
    assert not desk.open_tickets()


def test_ledger_rows_are_complete_and_match_the_files(desk, order_id, settings):
    review, _ = run_to_review(desk, order_id)
    loops = desk.loops_for_take(review["ref_id"])
    desk.review_loops(PRODUCER, review["id"], {lp["id"]: True for lp in loops})
    rows = ledger.entries(desk.db)
    assert len(rows) == 3
    for row in rows:
        assert row["origin"] == "gemini"
        assert row["model"] == "lyria-3-pro-preview"
        assert row["prompt"] and row["generated_at"] and row["simulated"] is True
        assert row["approved_by"] == "Producer" and row["approver_role"] == "producer"
        assert row["sha256"] == cf.sha256_file(desk.abs(row["file"]))
        assert row["take"]["sha256"] == cf.sha256_file(desk.abs(row["take"]["file"]))
        assert row["processing"]["length_samples"] == row["length_samples"]
    # The JSONL mirror holds the same rows, readable without the app.
    mirror = [json.loads(line) for line in settings.ledger_jsonl.read_text().splitlines()]
    assert [r["loop_id"] for r in mirror] == [r["loop_id"] for r in rows]


def test_tossed_takes_are_set_aside_not_deleted(desk, order_id, settings):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    takes = desk.db.all("SELECT * FROM takes WHERE batch_id=?", t["ref_id"])
    desk.decide_takes(OPERATOR, t["id"], {r["id"]: False for r in takes})
    desk.drain()
    for r in takes:
        assert not desk.abs(r["path"]).exists()
        moved = settings.set_aside_dir / r["path"]
        assert moved.exists() and cf.sha256_file(moved) == r["sha256"]
    assert not desk.jobs()  # Nothing to split.


def test_every_take_must_be_decided(desk, order_id):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    first = desk.db.one("SELECT id FROM takes WHERE batch_id=?", t["ref_id"])["id"]
    with pytest.raises(DeskError, match="every take"):
        desk.decide_takes(OPERATOR, t["id"], {first: True})


def test_the_gemini_lane_is_closed_when_generative_audio_is_off(desk):
    oid, _ = desk.create_order(PRODUCER, lobby_order(generative_on=False))
    with pytest.raises(DeskError, match="lane is closed"):
        desk.request_takes(OPERATOR, oid, "lyria-3-pro-preview", 1, "Calm pads. Instrumental only.")


def test_a_prompt_naming_the_client_or_venue_is_refused(desk, order_id):
    for prompt in ["Music for acme hotels lobby", "The GRAND   plaza at dusk"]:
        with pytest.raises(DeskError, match="No client or venue name"):
            desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, prompt)
    assert desk.db.one("SELECT COUNT(*) n FROM batches")["n"] == 0
    # The drafted prompt never contains them.
    assert not desk.check_request(order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))


def test_caps_refuse_before_any_call(desk, order_id):
    # Order cap 0.40: five full takes (0.40) fit, a sixth does not.
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 4, desk.draft_prompt(order_id))
    desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 2, desk.draft_prompt(order_id))
    with pytest.raises(DeskError, match="over its cap"):
        desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 1,
                           desk.draft_prompt(order_id))
    # Day cap 0.60 across orders.
    other, _ = desk.create_order(PRODUCER, lobby_order(zone="Lounge"))
    desk.request_takes(OPERATOR, other, "lyria-3-pro-preview", 2, desk.draft_prompt(other))
    with pytest.raises(DeskError, match="daily cap"):
        desk.request_takes(OPERATOR, other, "lyria-3-pro-preview", 1, desk.draft_prompt(other))
    assert desk.db.one("SELECT COUNT(*) n FROM batches")["n"] == 3


def test_takes_per_request_limit(desk, order_id):
    with pytest.raises(DeskError, match="1 to 4 takes"):
        desk.request_takes(OPERATOR, order_id, "lyria-3-clip-preview", 5, "Calm. Instrumental.")


def test_two_heavy_jobs_never_run_at_once(desk, order_id):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 3, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    takes = desk.db.all("SELECT id FROM takes WHERE batch_id=?", t["ref_id"])
    desk.decide_takes(OPERATOR, t["id"], {r["id"]: True for r in takes})
    assert len([j for j in desk.jobs() if j["kind"] == "split"]) == 3
    desk.start_workers()
    # A second heavy worker, as if two were started by mistake: the lock still holds.
    import threading
    extra = threading.Thread(target=desk.drain)
    extra.start()
    extra.join(120)
    from orderdesk.desk import wait_idle
    wait_idle(desk, 120)
    desk.stop_workers()
    assert desk.heavy_max_seen == 1
    assert len([t for t in desk.open_tickets() if t["kind"] == "stem_pick"]) == 3


def test_resume_after_a_stop_keeps_every_decision(settings, order_id, desk):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    takes = desk.db.all("SELECT id FROM takes WHERE batch_id=? ORDER BY id", t["ref_id"])
    desk.decide_takes(OPERATOR, t["id"], {takes[0]["id"]: True, takes[1]["id"]: False})
    # The app stops while the split is running.
    job = desk._claim(True)
    assert job["kind"] == "split"
    del desk

    again = Desk(settings)
    # The interrupted split runs again, beside the tossed take's set-aside move.
    assert sorted((j["kind"], j["status"]) for j in again.jobs()) == [
        ("set_aside", "queued"), ("split", "queued")]
    again.drain()
    assert one_ticket(again, "stem_pick")["ref_id"] == takes[0]["id"]
    statuses = {r["id"]: r["status"] for r in again.db.all("SELECT * FROM takes")}
    assert statuses == {takes[0]["id"]: "kept", takes[1]["id"]: "tossed"}
    assert again.db.one("SELECT COUNT(*) n FROM events WHERE what='takes decided'")["n"] == 1


def test_role_flags_tell_when_the_gemini_places_are_full(desk):
    from orderdesk.intake import CardIn
    oid, _ = desk.create_order(PRODUCER, lobby_order(cards=[CardIn("bed", 13, 2),
                                                            CardIn("sub", 11, 2),
                                                            CardIn("air", 5, 2)]))
    review, _ = run_to_review(desk, oid)
    bed = [lp for lp in desk.loops_for_take(review["ref_id"]) if lp["role"] == "bed"][0]
    assert not [f for f in desk.role_flags(bed) if "Gemini loop" in f]
    desk.review_loops(PRODUCER, review["id"],
                      {lp["id"]: True for lp in desk.loops_for_take(review["ref_id"])})
    review2, _ = run_to_review(desk, oid)
    bed2 = [lp for lp in desk.loops_for_take(review2["ref_id"]) if lp["role"] == "bed"][0]
    assert any("1 Gemini loop at most" in f for f in desk.role_flags(bed2))


def test_a_changed_loop_file_is_not_accepted(desk, order_id):
    review, _ = run_to_review(desk, order_id)
    loops = desk.loops_for_take(review["ref_id"])
    with open(desk.abs(loops[0]["path"]), "ab") as f:
        f.write(b"\0")
    with pytest.raises(DeskError, match="changed on disk"):
        desk.review_loops(PRODUCER, review["id"], {lp["id"]: True for lp in loops})


def test_a_ticked_stem_needs_a_role_on_the_order(desk, order_id):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = desk.db.one("SELECT id FROM takes WHERE batch_id=?", t["ref_id"])["id"]
    desk.decide_takes(OPERATOR, t["id"], {take: True})
    desk.drain()
    pick = one_ticket(desk, "stem_pick")
    sid = desk.db.one("SELECT id FROM splits WHERE take_id=? AND stem_name='guitar'", take)["id"]
    with pytest.raises(DeskError, match="Choose a role"):
        desk.pick_stems(OPERATOR, pick["id"], {sid: ""})
    with pytest.raises(DeskError, match="no lead card"):
        desk.pick_stems(OPERATOR, pick["id"], {sid: "lead"})
    assert desk.db.one("SELECT COUNT(*) n FROM splits WHERE status!='new'")["n"] == 0


def test_a_file_in_use_is_set_aside_later_and_never_copied(desk, order_id, settings):
    """Windows can't rename a file another handle holds open (the browser streaming a stem).
    The decision still saves at once; the move waits and is tried again."""
    import sys
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = dict(desk.db.one("SELECT * FROM takes WHERE batch_id=?", t["ref_id"]))
    src = desk.abs(take["path"])
    with open(src, "rb"):
        desk.decide_takes(OPERATOR, t["id"], {take["id"]: False})
        assert desk.db.one("SELECT status FROM takes WHERE id=?", take["id"])["status"] == "tossed"
        assert not desk.open_tickets()
        desk.drain()
        if sys.platform == "win32":
            # Still open: left in place, no copy made, and a retry is waiting.
            assert src.exists()
            assert not (settings.set_aside_dir / take["path"]).exists()
            retry = desk.db.one("SELECT * FROM jobs WHERE kind='set_aside' AND status='queued'")
            assert retry is not None and retry["not_before"] is not None
    # The handle is closed: the retry, once due, moves it.
    desk.db.run("UPDATE jobs SET not_before=NULL WHERE kind='set_aside' AND status='queued'")
    desk.drain()
    assert not src.exists()
    assert cf.sha256_file(settings.set_aside_dir / take["path"]) == take["sha256"]
    assert not desk.jobs()


def test_a_file_still_busy_after_every_try_fails_with_a_clear_message(desk, monkeypatch):
    from orderdesk import desk as desk_mod
    from orderdesk import files

    def busy(path, *a):
        raise files.SetAsideBusy(str(path))

    monkeypatch.setattr(files, "set_aside", busy)
    with pytest.raises(RuntimeError, match="set them aside by hand"):
        desk._set_aside(["orders/x.wav"], attempt=desk_mod.SET_ASIDE_ATTEMPTS)


def test_a_ticket_can_be_decided_once(desk, order_id):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = desk.db.one("SELECT id FROM takes WHERE batch_id=?", t["ref_id"])["id"]
    desk.decide_takes(OPERATOR, t["id"], {take: True})
    with pytest.raises(DeskError, match="already done"):
        desk.decide_takes(PRODUCER, t["id"], {take: False})
    assert len([j for j in desk.jobs() if j["kind"] == "split"]) == 1


def test_a_decision_that_fails_part_way_changes_nothing(desk, order_id, monkeypatch):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = desk.db.one("SELECT id FROM takes WHERE batch_id=?", t["ref_id"])["id"]
    desk.decide_takes(OPERATOR, t["id"], {take: True})
    desk.drain()
    pick = one_ticket(desk, "stem_pick")
    splits = desk.db.all("SELECT id, stem_name FROM splits WHERE take_id=?", take)
    picks = {r["id"]: ("bed" if r["stem_name"] == "piano" else None) for r in splits}

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(desk, "_event", boom)
    with pytest.raises(RuntimeError, match="disk full"):
        desk.pick_stems(OPERATOR, pick["id"], picks)
    assert {r["status"] for r in desk.db.all("SELECT status FROM splits")} == {"new"}
    assert one_ticket(desk, "stem_pick")["id"] == pick["id"]
    assert not desk.jobs()


class NoSplitter:
    """Fails if anything asks it to split: a whole take must skip Demucs."""

    def split(self, *a, **k):
        raise AssertionError("the splitter ran")


def test_a_take_kept_whole_skips_the_split(settings, order_id):
    desk = Desk(settings, splitter=NoSplitter())
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 2, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    takes = [dict(r) for r in desk.db.all("SELECT * FROM takes WHERE batch_id=? ORDER BY id",
                                          t["ref_id"])]
    desk.decide_takes(OPERATOR, t["id"], {takes[0]["id"]: "whole", takes[1]["id"]: "toss"})
    assert [j["kind"] for j in desk.jobs()] == ["use_whole", "set_aside"]
    desk.drain()
    assert desk.db.one("SELECT status FROM takes WHERE id=?", takes[0]["id"])["status"] == \
        "kept_whole"
    pick = one_ticket(desk, "stem_pick")
    splits = desk.db.all("SELECT * FROM splits WHERE take_id=?", takes[0]["id"])
    assert [(r["stem_name"], r["hidden"]) for r in splits] == [("whole", 0)]
    assert splits[0]["sha256"] == takes[0]["sha256"]
    desk.pick_stems(OPERATOR, pick["id"], {splits[0]["id"]: "bed"})
    desk.drain()
    review = one_ticket(desk, "loop_review")
    loops = desk.loops_for_take(takes[0]["id"])
    assert [(lp["role"], lp["status"]) for lp in loops] == [("bed", "review")]
    desk.review_loops(PRODUCER, review["id"], {loops[0]["id"]: True})
    row = ledger.entries(desk.db)[0]
    assert row["split"]["splitter"] == "none: whole take used"
    assert row["split"]["sha256"] == row["take"]["sha256"]


def test_setting_aside_an_unused_whole_stem_leaves_the_take(settings, order_id):
    desk = Desk(settings, splitter=NoSplitter())
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = dict(desk.db.one("SELECT * FROM takes WHERE batch_id=?", t["ref_id"]))
    desk.decide_takes(OPERATOR, t["id"], {take["id"]: "whole"})
    desk.drain()
    pick = one_ticket(desk, "stem_pick")
    split = desk.db.one("SELECT * FROM splits WHERE take_id=?", take["id"])
    desk.pick_stems(OPERATOR, pick["id"], {split["id"]: None})
    desk.drain()
    assert not desk.abs(split["path"]).exists()
    assert cf.sha256_file(desk.abs(take["path"])) == take["sha256"]


def test_an_unknown_take_choice_is_refused(desk, order_id):
    desk.request_takes(OPERATOR, order_id, "lyria-3-pro-preview", 1, desk.draft_prompt(order_id))
    desk.drain()
    t = one_ticket(desk, "take_audition")
    take = desk.db.one("SELECT id FROM takes WHERE batch_id=?", t["ref_id"])["id"]
    with pytest.raises(DeskError, match="split, used whole, changed or tossed"):
        desk.decide_takes(OPERATOR, t["id"], {take: "maybe"})
    assert one_ticket(desk, "take_audition")["id"] == t["id"]


def test_a_wrong_ledger_row_is_corrected_by_a_later_row(desk, order_id, settings):
    from fastapi.testclient import TestClient

    from orderdesk.main import create_app

    review, _ = run_to_review(desk, order_id)
    loops = desk.loops_for_take(review["ref_id"])
    desk.review_loops(PRODUCER, review["id"], {lp["id"]: True for lp in loops})
    first = desk.db.one("SELECT * FROM ledger ORDER BY id LIMIT 1")
    before = [tuple(r) for r in desk.db.all("SELECT * FROM ledger")]
    with desk.db.conn() as c:
        text = ledger.correct(c, first["id"], "Accepted by a tester, not the producer.", "QA")
    ledger.mirror(settings.ledger_jsonl, [text])
    after = [tuple(r) for r in desk.db.all("SELECT * FROM ledger")]
    assert after[:len(before)] == before  # Nothing earlier changed.
    row = ledger.entries(desk.db)[-1]
    assert ledger.is_correction(row) and row["corrects_row"] == first["id"]
    assert row["loop_id"] == first["loop_id"] and row["recorded_by"] == "QA"
    assert settings.ledger_jsonl.read_text(encoding="utf-8").splitlines()[-1] == text
    with pytest.raises(ValueError, match="No ledger row"):
        with desk.db.conn() as c:
            ledger.correct(c, 9999, "x", "QA")
    with TestClient(create_app(settings, desk, start_workers=False)) as client:
        client.post("/person", data={"name": "Producer", "next": "/orders"})
        page = client.get("/library").text
        assert "Ledger correction" in page and "Accepted by a tester, not the producer." in page
        assert page.count("Ledger correction") == 1


def test_loops_follow_the_orders_house_format(desk, order_id):
    review, _ = run_to_review(desk, order_id)
    for lp in desk.loops_for_take(review["ref_id"]):
        p = lp["processing"]
        assert (p["channels"], p["highpass_hz"], p["highpass_slope_db_oct"]) == (1, 90.0, 12)
        assert lp["channels"] == 1
    desk.review_loops(PRODUCER, review["id"],
                      {lp["id"]: False for lp in desk.loops_for_take(review["ref_id"])})
    stereo, _ = desk.create_order(PRODUCER, lobby_order(zone="Stereo room", channels=2,
                                                        highpass_hz=None,
                                                        pocket={"freq_hz": 2500,
                                                                "gain_db": -3, "q": 0.7}))
    review, _ = run_to_review(desk, stereo)
    by_role = {lp["role"]: lp for lp in desk.loops_for_take(review["ref_id"])}
    assert by_role["bed"]["channels"] == 2 and by_role["air"]["channels"] == 2
    assert by_role["sub"]["channels"] == 1  # The sub stays centred.
    assert by_role["bed"]["processing"]["highpass_hz"] is None
    assert by_role["bed"]["processing"]["pocket"] == {"freq_hz": 2500, "gain_db": -3, "q": 0.7}
