from orderdesk import intake
from orderdesk.intake import CardIn

from .conftest import lobby_order


def errors(**over):
    return intake.check(lobby_order(**over)).errors


def test_a_good_order_passes_and_lengths_are_exact_samples():
    r = intake.check(lobby_order())
    assert r.ok, r.errors
    assert {c.role: c.length_samples for c in r.cards} == {
        "bed": 13 * 48000, "sub": 11 * 48000, "pulse": 7 * 48000, "air": 5 * 48000}


def test_the_30_second_cap():
    e = errors(cards=[CardIn("bed", 31, 2), CardIn("sub", 29, 2)])
    assert any("30 s loop cap" in x for x in e)
    assert intake.check(lobby_order(cards=[CardIn("bed", 30, 2), CardIn("sub", 29, 2)])).ok


def test_lengths_must_be_coprime_in_seconds():
    e = errors(cards=[CardIn("bed", 20, 2), CardIn("sub", 15, 2)])
    assert any("share a factor of 5" in x for x in e)


def test_lengths_must_be_coprime_in_beats():
    e = errors(length_unit="beats", tempo_bpm=72,
               cards=[CardIn("bed", 16, 2), CardIn("sub", 12, 2)])
    assert any("share a factor of 4" in x for x in e)
    ok = intake.check(lobby_order(length_unit="beats", tempo_bpm=72,
                                  cards=[CardIn("bed", 29, 2), CardIn("sub", 23, 2)]))
    assert ok.ok, ok.errors
    # A beat at 72 BPM is 40,000 samples at 48 kHz.
    assert ok.cards[0].length_samples == 29 * 40000


def test_a_tempo_whose_beat_is_not_whole_samples_is_refused():
    e = errors(length_unit="beats", tempo_bpm=70,
               cards=[CardIn("bed", 29, 2), CardIn("sub", 23, 2)])
    assert any("not a whole number" in x for x in e)


def test_fractional_seconds_are_refused():
    e = errors(cards=[CardIn("bed", 12.5, 2), CardIn("sub", 23, 2)])
    assert any("whole seconds" in x for x in e)


def test_pool_size_is_one_to_four():
    assert any("1 to 4" in x for x in errors(cards=[CardIn("bed", 13, 5), CardIn("sub", 11, 2)]))
    assert any("1 to 4" in x for x in errors(cards=[CardIn("bed", 13, 0), CardIn("sub", 11, 2)]))


def test_bed_and_sub_are_required_and_roles_are_the_engines():
    e = errors(cards=[CardIn("bed", 13, 2), CardIn("pad2", 11, 2)])
    assert any("needs a sub card" in x for x in e)
    assert any("not an engine role" in x for x in e)


def test_old_role_names_map_to_engine_roles():
    r = intake.check(lobby_order(cards=[CardIn("pad", 13, 2), CardIn("foundation", 11, 2),
                                        CardIn("texture", 7, 2), CardIn("accent", 5, 2)]))
    assert r.ok, r.errors
    assert [c.role for c in r.cards] == ["bed", "sub", "air", "lead"]


def test_a_role_twice_is_refused():
    e = errors(cards=[CardIn("bed", 13, 2), CardIn("pad", 7, 2), CardIn("sub", 11, 2)])
    assert any("appears twice" in x for x in e)


def test_memory_warning_for_a_phone_app():
    big = [CardIn("bed", 29, 3), CardIn("sub", 23, 3), CardIn("pulse", 19, 3)]
    r = intake.check(lobby_order(target="phone", cards=big))
    assert r.ok
    assert any("phone budget" in w for w in r.warnings)
    # 71 s of loops x 3 x 48000 x 4 bytes, doubled for stereo.
    assert abs(r.decoded_mb_stereo - 71 * 3 * 48000 * 4 * 2 / 1e6) < 1e-9
    venue = intake.check(lobby_order(target="venue", cards=big))
    assert not any("phone budget" in w for w in venue.warnings)


def test_a_pool_of_one_leaves_no_gemini_place():
    r = intake.check(lobby_order(cards=[CardIn("bed", 13, 1), CardIn("sub", 11, 2)]))
    assert any("no room for a Gemini stem" in w for w in r.warnings)
    assert intake.gemini_slots(1) == 0 and intake.gemini_slots(4) == 3
