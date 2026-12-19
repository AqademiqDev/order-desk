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


def test_house_format_defaults_and_checks():
    o = lobby_order()
    assert (o.channels, o.highpass_hz, o.highpass_slope_db_oct, o.pocket) == (1, 90.0, 12, None)
    assert any("Channels" in x for x in errors(channels=3))
    assert any("high-pass between" in x for x in errors(highpass_hz=5))
    assert any("slope" in x for x in errors(highpass_slope_db_oct=18))
    assert any("speech pocket" in x for x in errors(pocket={"freq_hz": 2500, "gain_db": 3,
                                                             "q": 0.7}))
    assert intake.check(lobby_order(highpass_hz=None, pocket=intake.SPEECH_POCKET)).ok


def test_a_factory_matched_length_may_pass_30_s_with_a_warning():
    r = intake.check(lobby_order(factory_lengths=[97, 113],
                                 cards=[CardIn("bed", 97, 3, matches_factory=True),
                                        CardIn("sub", 23, 2)]))
    assert r.ok, r.errors
    assert any("matches the factory stem" in w for w in r.warnings)
    # Without the tick it is refused, with a hint.
    e = errors(cards=[CardIn("bed", 97, 3), CardIn("sub", 23, 2)])
    assert any("matches a factory stem" in x for x in e)
    # And there is still a ceiling a take can loop.
    e = errors(cards=[CardIn("bed", 181, 3, matches_factory=True), CardIn("sub", 23, 2)])
    assert any("180 s at most" in x for x in e)
    # Unless generated audio is off: then no Lyria take is ever made for it.
    r = intake.check(lobby_order(generative_on=False,
                                 cards=[CardIn("bed", 181, 3, matches_factory=True),
                                        CardIn("sub", 23, 2)]))
    assert r.ok, r.errors
    assert any("only because generated audio is off" in w for w in r.warnings)
    # Or a pool of 1, which has no Gemini place (R11, the Aster sheet: bed 311 s, sub 281 s).
    r = intake.check(lobby_order(cards=[CardIn("bed", 311, 1, matches_factory=True),
                                        CardIn("sub", 281, 1, matches_factory=True)]))
    assert r.ok, r.errors
    assert any("pool of 1 leaves no place for a Gemini loop" in w for w in r.warnings)
    # A pool of 2 has a Gemini place, so the ceiling holds.
    e = errors(cards=[CardIn("bed", 311, 2, matches_factory=True), CardIn("sub", 23, 2)])
    assert any("bed: 311.00 s is longer than a Lyria take" in x for x in e)


def test_factory_lengths_in_the_zone_are_respected():
    e = errors(factory_lengths=[23, 29], cards=[CardIn("bed", 13, 2), CardIn("sub", 23, 2)])
    assert any("already used by a factory stem" in x for x in e)
    r = intake.check(lobby_order(factory_lengths=[26],
                                 cards=[CardIn("bed", 13, 2), CardIn("sub", 11, 2)]))
    assert r.ok and any("shares a factor with the factory's 26" in w for w in r.warnings)
    # A matched pair that isn't coprime (the factory's own choice) only warns.
    r = intake.check(lobby_order(factory_lengths=[124, 62], length_unit="s",
                                 cards=[CardIn("bed", 124, 2, matches_factory=True),
                                        CardIn("sub", 62, 2, matches_factory=True)]))
    assert r.ok and any("share a factor of 62" in w for w in r.warnings)
