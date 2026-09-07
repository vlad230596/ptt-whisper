"""The live level read on a running capture, and the continuous-silence window.

No microphone is opened: `Recorder._callback` is the seam a real stream would call, so
the blocks are handed to it directly, and `SilenceTracker` takes `now` as an argument
precisely so a five-second window can be tested without waiting five seconds.

The chooser meter's own maths lives in test_devices.py, next to the device list it is
part of; what is here is the pair of behaviours the REC OSD depends on.
"""

from __future__ import annotations

import numpy as np
import pytest

from pushtotalk import config as cfg, recorder

HOST_API_ORDER = ("Windows WASAPI", "Windows DirectSound", "MME")


def _rec() -> recorder.Recorder:
    return recorder.Recorder("nothing", 16000, HOST_API_ORDER)


def _block(value: float, frames: int = 100) -> np.ndarray:
    """What PortAudio hands the callback: (frames, channels) float32."""
    return np.full((frames, 1), value, dtype=np.float32)


def _feed(rec: recorder.Recorder, block: np.ndarray) -> None:
    rec._callback(block, len(block), None, None)


# ------------------------------------------------------- Recorder.read_level
def test_no_block_yet_is_none_not_silence() -> None:
    """The first ~100 ms of a recording delivers nothing. The OSD must show plain REC
    rather than an empty bar, and the silence warning must not start counting."""
    assert _rec().read_level() is None


def test_digital_silence_is_a_real_zero_reading() -> None:
    """The load-bearing half of the contract: a dead mic delivers blocks of zeros, and
    that is a measurement -- it has to feed the bar and the warning, not look like
    "nothing has arrived yet"."""
    rec = _rec()
    _feed(rec, _block(0.0))
    assert rec.read_level() == (0.0, 0.0)


def test_it_differs_from_the_chooser_meter_on_exactly_that_case() -> None:
    """LevelMonitor.read() flattens both cases to (0, 0) on purpose and must keep doing
    so -- micui.py and its tests depend on it."""
    assert recorder.LevelMonitor("nothing", 16000, HOST_API_ORDER).read() == (0.0, 0.0)
    assert _rec().read_level() is None


def test_rms_and_peak_over_the_window() -> None:
    rec = _rec()
    _feed(rec, np.array([[0.5], [-0.5], [0.5], [-0.5]], dtype=np.float32))
    level, peak = rec.read_level()
    assert level == pytest.approx(0.5)
    assert peak == pytest.approx(0.5)


def test_the_window_spans_every_block_since_the_last_read() -> None:
    """Sample-weighted, not an average of per-block averages: blocks are not all the
    same length once the device chooses its own period."""
    rec = _rec()
    _feed(rec, _block(0.0, frames=300))
    _feed(rec, _block(0.8, frames=100))
    level, peak = rec.read_level()
    assert level == pytest.approx(0.8 * np.sqrt(100 / 400), rel=1e-6)
    assert peak == pytest.approx(0.8)


def test_reading_starts_a_fresh_window() -> None:
    """Otherwise the bar would hold the loudest moment of the whole recording and never
    fall back, which is the one thing a live meter must not do."""
    rec = _rec()
    _feed(rec, _block(0.9))
    rec.read_level()
    _feed(rec, _block(0.0))
    assert rec.read_level() == (0.0, 0.0)
    assert rec.read_level() is None  # and the window is empty again after that read


def test_the_level_read_does_not_consume_the_audio() -> None:
    """Ticking the meter must not eat the utterance -- the blocks and the accumulator are
    two views of the same callback."""
    rec = _rec()
    _feed(rec, _block(0.25, frames=160))
    rec.read_level()
    audio = rec.stop()
    assert len(audio) == 160
    assert recorder.rms(audio) == pytest.approx(0.25, rel=1e-6)


def test_start_resets_the_window(monkeypatch) -> None:
    """A stale reading from the previous utterance would make the new recording's first
    tick draw a bar for sound that is no longer there."""
    rec = _rec()
    _feed(rec, _block(0.9))

    class FakeStream:
        def __init__(self, **kwargs) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(recorder.W, "ensure_com", lambda: None)
    monkeypatch.setattr(recorder, "resolve",
                        lambda mic, order: {"index": 0, "name": "fake", "api": "MME",
                                            "channels": 1, "default_samplerate": 16000.0})
    monkeypatch.setattr(recorder, "negotiate", lambda device, rate: (16000, 1))
    monkeypatch.setattr(recorder.sd, "InputStream", FakeStream)
    rec.start()
    assert rec.read_level() is None


# ------------------------------------------------------------ SilenceTracker
THRESHOLD = 0.0002  # cfg.MIN_RMS, passed in rather than read, as the class requires
WINDOW_MS = 5000.0  # cfg.SILENCE_WARNING_MS


def _tracker() -> recorder.SilenceTracker:
    return recorder.SilenceTracker(THRESHOLD, WINDOW_MS)


def test_silence_has_to_last_the_whole_window() -> None:
    tracker = _tracker()
    assert tracker.update(0.0, 100.0) is False
    assert tracker.update(0.0, 104.9) is False
    assert tracker.update(0.0, 105.0) is True
    assert tracker.update(0.0, 110.0) is True


def test_the_run_starts_at_the_first_tick_not_at_construction() -> None:
    """The tracker is built in App.__init__ and reset in _start_recording, both of which
    can precede the first tick by any amount; a clock started at either would warn early
    by that much. Nothing counts until something is fed in."""
    tracker = _tracker()
    assert tracker.update(0.0, 1000.0) is False  # long after construction
    assert tracker.update(0.0, 1004.9) is False
    assert tracker.update(0.0, 1005.0) is True


def test_sound_breaks_the_run_and_clears_the_warning() -> None:
    """A brief dead patch followed by real speech must not leave a stale warning on
    screen, and the run has to start over from the moment sound stopped."""
    tracker = _tracker()
    tracker.update(0.0, 100.0)
    assert tracker.update(0.0, 106.0) is True
    assert tracker.update(0.5, 107.0) is False
    # The new run starts at the first silent sample after the sound, not at the sound.
    assert tracker.update(0.0, 108.0) is False
    assert tracker.update(0.0, 112.0) is False  # only 4 s into it
    assert tracker.update(0.0, 113.0) is True


def test_a_level_exactly_at_the_threshold_counts_as_sound() -> None:
    """MIN_RMS is where app.py's own end-of-recording check draws the line; the early
    warning must not disagree with the authoritative one at the boundary itself."""
    tracker = _tracker()
    tracker.update(0.0, 100.0)
    assert tracker.update(THRESHOLD, 101.0) is False
    assert tracker.update(0.0, 105.5) is False


def test_a_stream_that_delivers_nothing_at_all_still_warns() -> None:
    """The most complete form of "nothing is being captured" must not be the one case
    that stays silent -- see update()'s docstring on the asymmetry."""
    tracker = _tracker()
    assert tracker.update(None, 100.0) is False
    assert tracker.update(None, 104.9) is False
    assert tracker.update(None, 105.0) is True


def test_one_missed_window_between_real_blocks_cannot_raise_the_warning() -> None:
    """The other half of that asymmetry: a None starts a run, but any above-threshold
    sample clears it again, so the tick every recording opens with -- the stream really
    does deliver nothing for its first ~40 ms -- can never reach the end of the window on
    a live microphone."""
    tracker = _tracker()
    now = 100.0
    for _ in range(200):  # 20 s at a 100 ms tick, far past the 5 s window
        assert tracker.update(None, now) is False
        now += 0.05
        assert tracker.update(THRESHOLD * 10, now) is False
        now += 0.05


def test_no_measurement_holds_a_run_in_progress() -> None:
    """Held, not cleared: a gap in delivery is the opposite of evidence that sound came
    back, so the run's start stays where it was."""
    tracker = _tracker()
    tracker.update(0.0, 100.0)
    assert tracker.update(None, 102.0) is False
    assert tracker.update(0.0, 105.0) is True


def test_no_measurement_does_not_clear_a_warning_already_raised() -> None:
    tracker = _tracker()
    tracker.update(0.0, 100.0)
    assert tracker.update(0.0, 105.0) is True
    assert tracker.update(None, 106.0) is True


def test_reset_disarms_it_for_the_next_recording() -> None:
    tracker = _tracker()
    tracker.update(0.0, 100.0)
    assert tracker.update(0.0, 105.0) is True
    tracker.reset()
    assert tracker.update(0.0, 106.0) is False
    assert tracker.update(0.0, 111.0) is True


def test_it_only_reports_and_never_cancels() -> None:
    """app.py's `_finish()` MIN_RMS check remains the authoritative word, so this class
    deliberately has no surface for stopping a recording: update/reset, nothing else."""
    public = {name for name in vars(recorder.SilenceTracker) if not name.startswith("_")}
    assert public == {"update", "reset"}


# ------------------------------------------------------------ QuietInputTracker
# The other half of the warning, added 2026-08-31: an input whose noise floor sits *above*
# MIN_RMS clears SilenceTracker on every tick and can be dictated into indefinitely. This
# one asks whether anything in the recording has ever reached speech level, and latches.
# Deliberately an explicit number rather than cfg.MIN_SPEECH_RMS: these exercise the
# class, and pinning them to the config would make them re-pass whatever the config was
# edited to. The *config's* own value is guarded separately, at the bottom of this file,
# against the measured level of real speech. 0.01 was the config's value until
# 2026-09-07, when it turned out to be a unit-mismatch away from the truth -- see
# MIN_SPEECH_RMS -- so it survives here only as a round number to test the mechanism at.
SPEECH_THRESHOLD = 0.01


def _quiet() -> recorder.QuietInputTracker:
    return recorder.QuietInputTracker(SPEECH_THRESHOLD, WINDOW_MS)


def test_a_quiet_input_warns_once_the_window_has_passed() -> None:
    tracker = _quiet()
    assert tracker.update(0.004, 100.0) is False   # anything under the threshold
    assert tracker.update(0.004, 104.9) is False
    assert tracker.update(0.004, 105.0) is True


def test_the_window_is_timed_from_the_first_sample_not_from_zero() -> None:
    """`now` is a monotonic clock whose origin is arbitrary, so the first update is what
    starts the clock -- not the value of `now` itself."""
    tracker = _quiet()
    tracker.update(0.0, 8_000_000.0)
    assert tracker.update(0.0, 8_000_004.9) is False
    assert tracker.update(0.0, 8_000_005.0) is True


def test_one_loud_sample_clears_it_for_the_rest_of_the_recording() -> None:
    """The whole reason this latches instead of sliding. A pause mid-sentence must not
    raise a warning: the speech before it already proved the input is alive. Four sliding
    candidates were backtested and all of them failed exactly here -- see BACKLOG item
    12."""
    tracker = _quiet()
    tracker.update(0.05, 100.0)
    assert tracker.update(0.0, 106.0) is False, "a pause after real speech warned"
    assert tracker.update(0.0, 200.0) is False, "a long pause after real speech warned"


def test_a_loud_sample_after_the_warning_clears_it() -> None:
    """Someone who thinks for eight seconds before the first word sees the warning and
    then sees it go -- it costs a spurious banner, never a lost dictation."""
    tracker = _quiet()
    assert tracker.update(0.001, 100.0) is False
    assert tracker.update(0.001, 106.0) is True
    assert tracker.update(0.08, 107.0) is False


def test_a_level_exactly_at_the_threshold_counts_as_loud() -> None:
    tracker = _quiet()
    tracker.update(SPEECH_THRESHOLD, 100.0)
    assert tracker.update(0.0, 106.0) is False


def test_no_samples_at_all_still_warns() -> None:
    """A stream that opens and delivers nothing never reaches the threshold either, so it
    needs no special case the way SilenceTracker's `None` asymmetry did."""
    tracker = _quiet()
    assert tracker.update(None, 100.0) is False
    assert tracker.update(None, 105.0) is True


def test_a_missed_window_cannot_make_a_dead_input_look_live() -> None:
    tracker = _quiet()
    for tick in range(60):
        loud = tracker.update(None if tick % 3 else 0.004, 100.0 + tick * 0.1)
    assert loud is True


def test_reset_forgets_both_the_clock_and_the_latch() -> None:
    tracker = _quiet()
    tracker.update(0.05, 100.0)          # this recording had speech
    tracker.reset()
    assert tracker.update(0.0, 106.0) is False, "the window restarted at the reset"
    assert tracker.update(0.0, 111.0) is True, "the latch survived the reset"


def test_it_only_reports_and_never_cancels_either() -> None:
    public = {name for name in vars(recorder.QuietInputTracker)
              if not name.startswith("_")}
    assert public == {"update", "reset"}


def test_the_two_thresholds_are_far_enough_apart_to_mean_different_things() -> None:
    """A guard on the config, not on the class: if MIN_SPEECH_RMS were ever edited down
    to MIN_RMS's neighbourhood the two trackers would collapse into one and each would
    stop answering its own question.

    Since the 2026-09-07 correction the two are 0.0002 and 0.002 -- exactly 20 dB apart,
    and exactly on this guard's boundary, which is worth knowing rather than loosening:
    "did any audio arrive at all" and "was it ever as loud as speech" are still two
    different questions at 20 dB, but there is no room left to lower MIN_SPEECH_RMS
    without merging them.
    """
    assert cfg.MIN_SPEECH_RMS >= cfg.MIN_RMS * 10


# ------------------------------------------------- the threshold, against real speech
# Reported from ordinary use on 2026-09-07: the "REC -- no sound" warning fired on two
# consecutive dictations that both transcribed perfectly (210 and 276 characters of
# continuous speech, with no five-second gap anywhere in either). Replaying the real
# captures through the real tracker reproduced it, and the cause was a unit mismatch in
# the calibration rather than anything wrong with the class: MIN_SPEECH_RMS was derived
# from *peak* levels and is compared against 100 ms *window RMS*, which for speech are
# 10-15 dB apart. Measured over the 384 archived dictations long enough to warn: 0 of 384
# fall under 0.01 by window peak, 137 of 384 raise the warning by window RMS.
#
# These guard the config value against the measurement, so a future edit that reopens the
# gap fails here instead of on the owner's next dictation. The numbers are the measured
# loudest-window RMS of the real recordings, not invented levels.
_REPORTED = {
    # stem: (loudest 100 ms window RMS, the floor between phrases, seconds)
    "ptt_20260907_162020_1": (0.00888, 0.00251, 19.7),   # -41.0 dBFS, 210 chars
    "ptt_20260907_162055_2": (0.01014, 0.00222, 30.9),   # -39.9 dBFS, 276 chars
}
# The quietest real dictation in the whole permanent archive, by the same metric.
_QUIETEST_ARCHIVED_RMS = 0.00346  # -49.2 dBFS, ptt_20260731_142431_47


def _replay(levels, tick_s: float = 0.1) -> bool:
    """Feed a level series into the real tracker at the real tick, config threshold and
    window, and report whether it would ever have warned."""
    tracker = recorder.QuietInputTracker(cfg.MIN_SPEECH_RMS, cfg.SILENCE_WARNING_MS)
    warned = False
    for i, level in enumerate(levels):
        warned = tracker.update(level, (i + 1) * tick_s) or warned
    return warned


@pytest.mark.parametrize("stem", sorted(_REPORTED))
def test_a_real_dictation_does_not_raise_the_no_sound_warning(stem) -> None:
    """The reported bug. Speech in every phrase, a pause between phrases, nothing near
    five seconds of quiet -- and the warning fired anyway because the whole recording sat
    below the threshold."""
    loud, floor, duration = _REPORTED[stem]
    ticks = int(duration / 0.1)
    # Alternating phrases and gaps: two seconds of speech, half a second of pause.
    levels = [loud if (tick // 20) % 2 == 0 else floor for tick in range(ticks)]

    assert _replay(levels) is False, (
        f"{stem} transcribed correctly but would be reported as no sound"
    )


def test_the_threshold_sits_below_the_quietest_real_dictation_on_file() -> None:
    """The calibration in one line. 0.002 against 0.00346 is 4.8 dB of headroom; the old
    0.01 was 9.2 dB the *wrong* side of it, which is the whole bug."""
    assert cfg.MIN_SPEECH_RMS < _QUIETEST_ARCHIVED_RMS


def test_the_reported_dictations_clear_the_threshold_with_room_to_spare() -> None:
    """Not merely above it: 12.9 and 14.1 dB above, so ordinary variation between
    microphones cannot walk this back over the line."""
    for stem, (loud, _floor, _duration) in _REPORTED.items():
        assert loud > cfg.MIN_SPEECH_RMS * 3, f"{stem} is too close to the threshold"


def test_a_dictation_that_never_reaches_speech_level_still_warns() -> None:
    """The correction lowered the threshold; it must not have disabled the check. An
    input two orders of magnitude below speech -- the shape of the five raw captures that
    still warn, every one of which produced no transcript at all -- is still caught."""
    assert _replay([0.0006] * 200) is True


def test_the_threshold_is_compared_against_rms_not_peak() -> None:
    """The mismatch that caused this, pinned so it cannot come back by renaming. The
    tracker is fed `Recorder.read_level()[0]`, which is the window's RMS; its `[1]` is the
    peak and no caller of this class may quietly switch to it without redoing the
    calibration above."""
    import inspect

    source = inspect.getsource(recorder.QuietInputTracker.update)
    assert "peak" not in source.lower()
