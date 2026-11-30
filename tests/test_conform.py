"""Conform on synthetic audio with known answers."""

import numpy as np
import pytest
import soundfile as sf

from orderdesk import conform as cf
from orderdesk.lanes.fake import FAKE_RATE, synth_parts

SR = 48000


@pytest.fixture(scope="module")
def parts():
    return synth_parts(seconds=40, key="D major", tempo=80, seed=7)


@pytest.fixture(scope="module")
def drifting():
    return synth_parts(seconds=40, key="D major", tempo=80, seed=8, drift=0.05)


def test_output_is_exact_length_at_48k_and_24_bit(parts, tmp_path):
    r = cf.conform(parts["piano"], FAKE_RATE, role="bed", length_samples=13 * SR,
                   target_lufs=-20)
    assert r.audio.shape == (13 * SR, 2)
    assert r.processing.resampled and r.processing.source_rate == FAKE_RATE
    path = tmp_path / "loop.wav"
    cf.write_wav(path, r.audio)
    info = sf.info(str(path))
    assert (info.samplerate, info.subtype, info.frames, info.channels) == (SR, "PCM_24",
                                                                          13 * SR, 2)


@pytest.mark.parametrize("stem,role", [("piano", "bed"), ("bass", "sub"), ("other", "air")])
def test_the_join_has_no_step(parts, stem, role):
    r = cf.conform(parts[stem], FAKE_RATE, role=role, length_samples=11 * SR, target_lufs=-22)
    loop = r.audio
    # Played round, the last sample flows into the first: the step across the join is no
    # bigger than the material's own largest steps.
    assert r.readings.seam_step_ratio <= 1.0
    # And the spectral flux across the join is within the loop's own frame-to-frame range.
    flux, seam = _flux_around_join(loop)
    assert seam <= np.max(flux), (seam, np.percentile(flux, [50, 99, 100]))


def _flux_around_join(loop, win=2048, hop=512):
    """Frame-to-frame change in band levels over the loop played twice round."""
    x = np.mean(np.concatenate([loop, loop]), axis=1)
    starts = np.arange(0, len(x) - win, hop)
    bands = np.array([cf._log_spectrum(x[s : s + win]) for s in starts])
    flux = np.mean(np.abs(np.diff(bands, axis=0)), axis=1)
    n = len(loop)
    # Pairs of frames that straddle the join at sample n.
    straddle = [i for i, s in enumerate(starts[:-1]) if s < n < s + win + hop]
    own = np.delete(flux, straddle)
    return own, float(np.max(flux[straddle]))


def test_a_hard_cut_would_have_stepped():
    """The seam check has teeth: a plain cut of a tone off its period steps at the join,
    and the crossfaded loop of the same stretch does not."""
    t = np.arange(20 * SR) / SR
    tone = np.sin(2 * np.pi * 441.3 * t)[:, None].repeat(2, axis=1) * 0.3
    length = 7 * SR
    raw = tone[SR : SR + length]
    made = cf.make_loop(tone, SR, length, int(0.5 * SR))
    assert cf.seam_step_ratio(raw) > 5.0
    assert cf.seam_step_ratio(made) <= 1.0


def test_level_and_true_peak(parts):
    r = cf.conform(parts["piano"], FAKE_RATE, role="bed", length_samples=13 * SR,
                   target_lufs=-20)
    assert abs(r.readings.lufs - (-20)) <= 0.5
    assert r.readings.true_peak_dbtp <= -1.0 + 1e-6


def test_peaky_material_is_held_at_the_ceiling_not_limited(parts):
    # Asking a pulse of thumps for -8 LUFS would put its peaks far above -1 dBTP.
    r = cf.conform(parts["drums"], FAKE_RATE, role="pulse", length_samples=7 * SR,
                   target_lufs=-8)
    assert r.processing.peak_limited
    assert r.readings.true_peak_dbtp <= -1.0 + 1e-6
    assert r.readings.lufs < -8.5
    assert any("ceiling" in f for f in r.readings.flags)


def test_the_sub_is_folded_to_mono(parts):
    r = cf.conform(parts["bass"], FAKE_RATE, role="sub", length_samples=11 * SR,
                   target_lufs=-24)
    assert r.audio.shape == (11 * SR, 1)
    assert r.processing.folded_to_mono
    assert r.readings.mono_loss_db is None


def test_sustained_stems_are_not_rhythmic(parts):
    for stem, role in [("piano", "bed"), ("bass", "sub"), ("other", "air")]:
        r = cf.conform(parts[stem], FAKE_RATE, role=role, length_samples=11 * SR,
                       target_lufs=-22)
        assert not r.readings.rhythmic, (stem, r.readings.attacks_per_s)


def test_a_drifting_pulse_is_flagged_rhythmic(drifting):
    r = cf.conform(drifting["drums"], FAKE_RATE, role="pulse", length_samples=7 * SR,
                   target_lufs=-23)
    assert r.readings.rhythmic
    assert any("drift" in f for f in r.readings.flags)


def test_the_steady_pulse_reports_its_tempo(parts):
    r = cf.conform(parts["drums"], FAKE_RATE, role="pulse", length_samples=12 * SR,
                   target_lufs=-23)
    assert r.readings.rhythm_bpm is not None and abs(r.readings.rhythm_bpm - 80) < 3


def test_a_near_silent_stem_measures_below_the_hide_level(parts):
    assert cf.NEAR_SILENT_DBFS == -35.0
    assert cf.rms_dbfs(parts["vocals"]) < cf.NEAR_SILENT_DBFS
    # Bleed around -40 dBFS, like the stop 2 Demucs stems, is tucked away too.
    assert cf.rms_dbfs(parts["piano"] * 10 ** (-17 / 20)) < cf.NEAR_SILENT_DBFS
    for stem in ("piano", "bass", "drums", "other", "guitar"):
        assert cf.rms_dbfs(parts[stem]) > cf.NEAR_SILENT_DBFS, stem


def test_a_big_boost_is_flagged_as_likely_noise(parts):
    quiet = parts["piano"] * 10 ** (-20 / 20)
    r = cf.conform(quiet, FAKE_RATE, role="bed", length_samples=13 * SR, target_lufs=-20)
    assert r.processing.gain_db > cf.BOOST_FLAG_DB
    assert any("boosted noise" in f for f in r.readings.flags)
    # A stem that needs little gain is not flagged.
    r = cf.conform(parts["piano"], FAKE_RATE, role="bed", length_samples=13 * SR,
                   target_lufs=-20)
    assert r.processing.gain_db < cf.BOOST_FLAG_DB
    assert not any("boosted noise" in f for f in r.readings.flags)


def test_a_stem_too_short_for_the_loop_is_refused(parts):
    with pytest.raises(cf.ConformError, match="too short"):
        cf.conform(parts["piano"][: 5 * FAKE_RATE], FAKE_RATE, role="bed",
                   length_samples=13 * SR, target_lufs=-20)


def test_mono_fold_down_reading():
    rng = np.random.default_rng(0)
    same = rng.standard_normal((SR, 1)).repeat(2, axis=1)
    assert abs(cf.mono_loss_db(same)) < 1e-9
    unrelated = rng.standard_normal((SR * 4, 2))
    assert abs(cf.mono_loss_db(unrelated) + 3.0) < 0.1
    opposed = np.concatenate([same[:, :1], -same[:, :1]], axis=1)
    assert cf.mono_loss_db(opposed) < -100


def test_plr_spread_flag():
    assert cf.plr_spread_flag(14.0, [9.0, 10.0]) is not None
    assert cf.plr_spread_flag(11.0, [9.0, 10.0]) is None
    assert cf.plr_spread_flag(20.0, []) is None


def test_join_preview_and_tiling(parts):
    r = cf.conform(parts["piano"], FAKE_RATE, role="bed", length_samples=13 * SR,
                   target_lufs=-20)
    j = cf.join_preview(r.audio)
    assert j.shape[0] == 8 * SR
    assert np.array_equal(j[: 4 * SR], r.audio[-4 * SR :])
    assert np.array_equal(j[4 * SR :], r.audio[: 4 * SR])
    assert cf.tiled(r.audio, 3).shape[0] == 39 * SR
