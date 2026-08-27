"""Dispatch rules that decide whether a key press turns into a dictation at all, and
where the app gets its microphone from."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from pushtotalk import app as app_module
from pushtotalk import archive
from pushtotalk import config as cfg
from pushtotalk import paste, service, settings
from pushtotalk.app import App, format_elapsed, level_fraction
from pushtotalk.hotkeys import HookListener


@pytest.fixture
def app() -> App:
    # App.__init__ only builds objects; nothing opens a device or a window until run().
    return App()


@pytest.fixture
def app_with_settings(tmp_path, monkeypatch) -> App:
    """An app whose settings.json is a scratch file -- the suite must never repoint the
    microphone this machine actually dictates with."""
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    return App()


def test_press_is_queued_when_idle(app: App) -> None:
    app._enqueue(HookListener.PTT_DOWN)
    assert app._actions.get_nowait() == HookListener.PTT_DOWN


def test_press_is_dropped_while_the_previous_utterance_finishes(app: App) -> None:
    """Queuing it instead would start recording after the words were already spoken."""
    app._busy.set()
    app._enqueue(HookListener.PTT_DOWN)
    assert app._actions.empty()


def test_release_is_never_dropped(app: App) -> None:
    """Dropping a release would strand the recording, running until the app is killed."""
    app._busy.set()
    app._enqueue(HookListener.PTT_UP)
    assert app._actions.get_nowait() == HookListener.PTT_UP


def test_commands_still_work_while_busy(app: App) -> None:
    app._busy.set()
    app._enqueue("quit")
    assert app._actions.get_nowait() == "quit"


def test_sequence_numbers_do_not_repeat(app: App) -> None:
    """Two utterances inside the same second must not share an archive name."""
    assert [app._next_seq() for _ in range(3)] == [1, 2, 3]


# ------------------------------------------------------------------ microphone
def test_the_microphone_starts_unconfigured_with_nothing_saved(
    app_with_settings: App,
) -> None:
    """No MIC in config.py any more and nothing in settings.json: a fresh machine
    waits for a choice instead of inheriting some other machine's device name."""
    app = app_with_settings
    assert (app._mic, app._mic_source) == (None, settings.UNCONFIGURED_SOURCE)
    assert app._recorder.mic is None


def test_the_microphone_starts_from_the_config_default_if_set(
    tmp_path, monkeypatch,
) -> None:
    """The escape hatch still works: hand-adding MIC back to config.py is honoured."""
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(cfg, "MIC", "Configured Default Microphone", raising=False)
    app = App()
    assert (app._mic, app._mic_source) == (cfg.MIC, settings.CONFIG_SOURCE)
    assert app._recorder.mic == cfg.MIC


def test_accepting_a_choice_saves_it_and_repoints_the_recorder(
    app_with_settings: App,
) -> None:
    app = app_with_settings
    app._apply_mic("Yeti Stereo Microphone")
    assert app._recorder.mic == "Yeti Stereo Microphone"
    assert app._mic_source == settings.SETTINGS_SOURCE
    assert settings.effective_mic()[0] == "Yeti Stereo Microphone"


def test_a_choice_made_in_another_process_is_picked_up_before_recording(
    app_with_settings: App,
) -> None:
    """`ptt mic` from a console writes settings.json in a process of its own; the
    running instance must not keep the old device until it is restarted."""
    app = app_with_settings
    settings.set_mic("Line 1 (Virtual Cable 1)")
    app._sync_mic()
    assert app._mic == "Line 1 (Virtual Cable 1)"
    assert app._recorder.mic == "Line 1 (Virtual Cable 1)"


def test_syncing_with_nothing_changed_leaves_the_recorder_alone(
    app_with_settings: App, monkeypatch
) -> None:
    """This runs on every key-down, so it must be a no-op in the normal case."""
    app = app_with_settings

    def fail(_name: str) -> None:
        raise AssertionError("the recorder was repointed for no reason")

    monkeypatch.setattr(app._recorder, "set_mic", fail)
    app._sync_mic()
    assert app._mic is None


def test_an_unwritable_settings_file_surfaces_as_an_error(
    app_with_settings: App, monkeypatch
) -> None:
    """The chooser shows what comes out of here in its own window, so it has to raise
    rather than report success on a save that did not happen."""
    app = app_with_settings
    monkeypatch.setattr(settings, "set_mic", lambda name: False)
    with pytest.raises(RuntimeError):
        app._apply_mic("Yeti Stereo Microphone")


# ------------------------------------------------------------------ hotkeys read at startup
def test_the_app_reads_both_hotkeys_at_startup(app_with_settings: App) -> None:
    """Startup-only read, no live rebind -- see settings.py / CLAUDE.md."""
    app = app_with_settings
    assert app._hotkey_rec == cfg.HOTKEY_REC
    assert app._hotkey_mark == cfg.HOTKEY_MARK


def test_the_app_picks_up_a_hotkey_override_at_construction(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    settings.set_hotkeys(hotkey_mark="Ctrl+Alt+K")
    app = App()
    assert app._hotkey_mark == "Ctrl+Alt+K"


# ------------------------------------------------------------------ dataset review
def test_review_action_spawns_ptt_review_as_a_detached_subprocess(
    app: App, monkeypatch,
) -> None:
    """The tray item and the hotkey both land here. Must not run review.py in-process --
    Dear PyGui allows only one live context per process, and the chooser may already have
    one open (see app.py's _open_review docstring)."""
    import pushtotalk.app as app_module

    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)
    app._open_review()
    popen.assert_called_once()
    args, kwargs = popen.call_args
    argv = args[0]
    assert argv == [str(service.pythonw()), "-m", "pushtotalk", "review"]
    assert kwargs["cwd"] == str(service.PROJECT_ROOT)
    assert kwargs["creationflags"] == service.DETACHED_PROCESS | service.CREATE_NO_WINDOW
    assert kwargs["stdin"] is app_module.subprocess.DEVNULL
    assert kwargs["stdout"] is app_module.subprocess.DEVNULL
    assert kwargs["stderr"] is app_module.subprocess.DEVNULL
    assert kwargs["close_fds"] is True


def test_review_action_reports_a_spawn_failure_instead_of_raising(
    app: App, monkeypatch,
) -> None:
    import pushtotalk.app as app_module

    def fail(*a, **kw):
        raise OSError("no such interpreter")

    monkeypatch.setattr(app_module.subprocess, "Popen", fail)
    messages = []
    app._osd = None  # exercise the log-only path; _status() must not need a real OSD
    monkeypatch.setattr(app, "_status", lambda msg, *a, **kw: messages.append((msg, kw)))
    app._open_review()  # must not raise
    assert messages
    assert messages[0][1].get("error") is True


def test_review_action_brings_an_already_running_window_forward(
    app: App, monkeypatch,
) -> None:
    """A second click while the process this App spawned is still running must not
    start a duplicate -- it finds the window by its fixed title and fronts it."""
    import pushtotalk.app as app_module

    proc = MagicMock()
    proc.poll.return_value = None  # still running
    app._review_proc = proc
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)
    monkeypatch.setattr(app_module.W, "FindWindowW", lambda cls, title: 4242)
    monkeypatch.setattr(app_module.W, "IsIconic", lambda hwnd: False)
    shown = []
    monkeypatch.setattr(app_module.W, "ShowWindow",
                        lambda hwnd, cmd: shown.append((hwnd, cmd)))
    fronted = []
    monkeypatch.setattr(app_module.W, "SetForegroundWindow", fronted.append)

    app._open_review()

    popen.assert_not_called()
    assert fronted == [4242]
    assert shown == []  # not iconic -- no need to restore it first


def test_review_action_restores_a_minimized_window_before_foregrounding(
    app: App, monkeypatch,
) -> None:
    import pushtotalk.app as app_module

    proc = MagicMock()
    proc.poll.return_value = None
    app._review_proc = proc
    monkeypatch.setattr(app_module.subprocess, "Popen", MagicMock())
    monkeypatch.setattr(app_module.W, "FindWindowW", lambda cls, title: 4242)
    monkeypatch.setattr(app_module.W, "IsIconic", lambda hwnd: True)
    shown = []
    monkeypatch.setattr(app_module.W, "ShowWindow",
                        lambda hwnd, cmd: shown.append((hwnd, cmd)))
    monkeypatch.setattr(app_module.W, "SetForegroundWindow", lambda hwnd: None)

    app._open_review()

    assert shown == [(4242, app_module.W.SW_RESTORE)]


def test_review_action_spawns_again_if_the_tracked_process_already_exited(
    app: App, monkeypatch,
) -> None:
    import pushtotalk.app as app_module

    proc = MagicMock()
    proc.poll.return_value = 0  # already exited
    app._review_proc = proc
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)

    app._open_review()

    popen.assert_called_once()


def test_review_action_spawns_again_if_the_running_process_has_no_window(
    app: App, monkeypatch,
) -> None:
    """The process is alive (e.g. still shutting down) but its window is already gone --
    must fall through to spawning a fresh one rather than silently doing nothing."""
    import pushtotalk.app as app_module

    proc = MagicMock()
    proc.poll.return_value = None
    app._review_proc = proc
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)
    monkeypatch.setattr(app_module.W, "FindWindowW", lambda cls, title: 0)

    app._open_review()

    popen.assert_called_once()


# ------------------------------------------------------------------ review-IPC (shared engine)
def test_review_decode_declines_immediately_when_the_model_is_not_ready(app: App) -> None:
    result = app._handle_review_decode(np.zeros(10, dtype=np.float32), {})
    assert result == {"ok": False, "error": "model not loaded yet"}
    assert app._actions.empty()  # never even queued -- nothing to wait for


class _FakeReviewEngine:
    ready = True

    def effective_options(self, overrides=None, *, vad=True) -> dict:
        return {"compute_type": "float16", **(overrides or {})}

    def transcribe(self, audio, *, overrides=None, **kwargs):
        return ["hello", "world"]


def test_review_decode_is_served_from_the_worker_thread(app: App) -> None:
    """The safety property this all exists for: the socket-accept thread (simulated
    here by running _handle_review_decode on its own thread) never calls
    Engine.transcribe() itself -- it only stashes the request and waits. The actual
    decode happens wherever _run_review_decode is invoked from, exactly like every
    other queued action app.py already has."""
    app._engine = _FakeReviewEngine()
    audio = np.zeros(10, dtype=np.float32)
    outcome = {}

    def call_from_accept_thread():
        outcome["result"] = app._handle_review_decode(audio, {"speech_pad_ms": 600})

    caller = threading.Thread(target=call_from_accept_thread)
    caller.start()
    action = app._actions.get(timeout=5.0)
    assert action == app_module._ACTION_REVIEW_DECODE
    app._run_review_decode()  # the worker thread's side, run here synchronously
    caller.join(timeout=5.0)

    assert outcome["result"]["ok"] is True
    assert outcome["result"]["text"] == "hello world"
    assert outcome["result"]["effective_options"]["speech_pad_ms"] == 600


def test_review_decode_reports_a_transcribe_failure_without_raising(app: App) -> None:
    class _Boom(_FakeReviewEngine):
        def transcribe(self, audio, *, overrides=None, **kwargs):
            raise RuntimeError("cuda went away")

    app._engine = _Boom()
    app._pending_review_decode = (np.zeros(10, dtype=np.float32), {}, {}, threading.Event())
    result_holder = app._pending_review_decode[2]
    done = app._pending_review_decode[3]

    app._run_review_decode()  # must not raise

    assert done.is_set()
    assert result_holder["ok"] is False
    assert "cuda went away" in result_holder["error"]


# ------------------------------------------------------------------ rating (F2)
class _FakeEngine:
    """Just enough of asr.Engine's surface for _transcribe() to run without CUDA."""

    def transcribe(self, audio, on_start=None, on_progress=None):
        if on_start is not None:
            on_start(len(audio) / cfg.SAMPLE_RATE, len(audio) / cfg.SAMPLE_RATE)
        return ["hello world"]

    def effective_options(self, overrides=None, *, vad=True):
        """`_transcribe` records this next to every archived utterance, so the fake has
        to answer it -- see BACKLOG item 18 on why a decode without its settings is the
        thing this project stopped producing."""
        return {"compute_type": "float16", "speech_pad_ms": 400}


def test_last_entry_is_set_after_a_successful_transcribe(tmp_path, monkeypatch) -> None:
    """What F2 rates/corrects -- set at the end of _transcribe(), right after
    archive.store() succeeds, not by re-globbing dataset/ for the newest file."""
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    # Must not touch the real logs/raw_captures ring on this machine -- see
    # config.py's RAW_CAPTURE_DIR.
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(paste, "deliver", lambda text, target: paste.Outcome.OK)
    app = App()
    app._osd = None
    app._model_ready.set()
    app._engine = _FakeEngine()
    app._target_hwnd = 0

    assert app._last_entry is None
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)

    assert app._last_entry is not None
    assert app._last_entry.stem.startswith("ptt_")
    assert archive.entry_text(app._last_entry) == "hello world"
    # Two files per recording and no more -- the sidecars are gone (CLAUDE.md,
    # "Archiving"); the settings that produced this decode are in the record.
    assert not (tmp_path / f"{app._last_entry.stem}.txt").exists()
    record = archive.read_record(tmp_path, app._last_entry.stem)
    assert archive.iter_decodes(record)[0]["source"] == "live"
    assert archive.iter_decodes(record)[0]["settings"]["compute_type"]
    assert archive.iter_decodes(record)[0]["asr_ms"] is not None
    assert record["duration_s"] == 1.0


def test_mark_last_with_nothing_dictated_shows_nothing_to_rate(app: App) -> None:
    """No dictation this run yet -- F2 must not open the popup for a stem that does not
    exist."""
    messages = []
    app._status = lambda msg, *a, **kw: messages.append(msg)
    app._rating = MagicMock()
    app._mark_last()
    assert messages and "Nothing to rate yet" in messages[0]
    app._rating.show.assert_not_called()


def test_mark_last_captures_a_selection_and_shows_the_popup(app: App, monkeypatch) -> None:
    import pushtotalk.app as app_module

    entry = archive.Entry(stem="ptt_x", mp3=Path("ptt_x.mp3"), txt=Path("ptt_x.txt"),
                          raw_txt=None, fixed_txt=None, timestamp=None)
    app._last_entry = entry
    monkeypatch.setattr(app, "_capture_selection", lambda: "captured text")
    fake_popup = MagicMock()
    app._rating = fake_popup

    app._mark_last()

    fake_popup.show.assert_called_once()
    callback = fake_popup.show.call_args[0][0]
    callback("ideal")  # what rating.py invokes once a button is actually clicked
    assert app._pending_rating == (entry, "captured text", "ideal")
    assert app._actions.get_nowait() == app_module._ACTION_RATING_RESULT


def _rateable_entry(tmp_path):
    """An archived recording with a record, the way store() leaves one -- what F2 rates.
    No .mp3 bytes are needed: nothing on this path decodes the audio."""
    (tmp_path / "ptt_x.mp3").write_bytes(b"x")
    archive.append_decode(tmp_path, "ptt_x", archive.make_decode("original text"))
    return archive.entry_for(tmp_path, "ptt_x")


def test_apply_rating_writes_the_rating_and_a_differing_correction(tmp_path) -> None:
    entry = _rateable_entry(tmp_path)
    app = App()
    app._osd = None
    app._pending_rating = (entry, "corrected text", "bad")

    app._apply_rating()

    record = archive.read_record(tmp_path, "ptt_x")
    assert record["rating"] == "bad"
    assert record["correction"] == "corrected text"
    assert app._pending_rating is None


def test_apply_rating_does_not_write_a_correction_when_nothing_was_captured(
    tmp_path,
) -> None:
    entry = _rateable_entry(tmp_path)
    app = App()
    app._osd = None
    app._pending_rating = (entry, None, "ideal")

    app._apply_rating()

    record = archive.read_record(tmp_path, "ptt_x")
    assert record["rating"] == "ideal"
    assert record["correction"] is None


def test_apply_rating_does_not_write_a_correction_identical_to_the_original(
    tmp_path,
) -> None:
    entry = _rateable_entry(tmp_path)
    app = App()
    app._osd = None
    app._pending_rating = (entry, "original text", "normal")

    app._apply_rating()

    assert archive.read_record(tmp_path, "ptt_x")["correction"] is None


# ------------------------------------------------------------------ OSD RTF calibration
# `App._current_asr_rtf()` feeds the "Transcribing ... N%" bar's realtime-factor estimate
# (see _ProgressTicker in app.py). Backtested against all 386 dataset/*.mp3 files replayed
# chronologically (CLAUDE.md, BACKLOG item 15): a single-scalar EMA (alpha 0.5, the
# previous algorithm) was 53% mean absolute error with a systematic +31% bias, because an
# EMA never fully forgets a single utterance whose decode ran far slower than its length
# predicted -- it only fades that sample by half each subsequent dictation. A median of the
# last cfg.RTF_HISTORY_LEN per-utterance samples measured 27.9% MAE / +1.7% bias on the same
# replay, because a lone outlier stays a minority of the window instead of dragging a
# running average. These tests bake a small fixture with the same shape (a handful of
# ordinary utterances around one outlier ~5x slower than its length predicts) rather than
# replaying the full 386-file dataset.
def test_current_asr_rtf_is_none_before_any_dictation(app: App) -> None:
    """No calibration sample yet -- _ProgressTicker must fall back to a plain
    elapsed-time counter instead of a fabricated bar (see its docstring)."""
    assert app._current_asr_rtf() is None


def test_current_asr_rtf_is_the_lone_sample_after_one_dictation(app: App) -> None:
    app._asr_rtf_history.append(0.05)
    assert app._current_asr_rtf() == 0.05


def test_current_asr_rtf_is_the_median_of_the_window(app: App) -> None:
    # Median of [0.04, 0.05, 0.06, 5.0] is 0.055 -- a single wild sample does not move
    # the estimate anywhere near as far as it would move a mean or an EMA.
    for sample in (0.04, 0.05, 0.06, 5.0):
        app._asr_rtf_history.append(sample)
    assert app._current_asr_rtf() == 0.055


def test_asr_rtf_history_is_capped_at_rtf_history_len(app: App) -> None:
    for i in range(cfg.RTF_HISTORY_LEN + 5):
        app._asr_rtf_history.append(float(i))
    assert len(app._asr_rtf_history) == cfg.RTF_HISTORY_LEN
    # The oldest samples (0..4) must have fallen off the front, not the newest.
    assert list(app._asr_rtf_history) == [
        float(i) for i in range(5, cfg.RTF_HISTORY_LEN + 5)
    ]


def _naive_ema(history, alpha=0.5):
    """The algorithm _current_asr_rtf() replaced -- kept here only so the regression
    test below can show the new logic doing better on the same fixture, not to
    reintroduce it anywhere real."""
    rtf = None
    for sample in history:
        rtf = sample if rtf is None else alpha * rtf + (1 - alpha) * sample
    return rtf


def test_median_recovers_from_an_outlier_faster_than_a_naive_ema(app: App) -> None:
    """Regression fixture shaped like the real one (BACKLOG item 15): ordinary
    utterances around ~0.05 realtime factor, one outlier at ~5x that -- the same
    decode-ran-much-slower-than-length-predicted shape measured on this machine's
    dataset. After the outlier, the median-based estimate should be back to predicting
    accurately, while a plain EMA is still visibly dragged toward the outlier."""
    normal_durations_and_actuals = [
        (3.0, 0.15),   # rtf 0.05
        (5.0, 0.25),   # rtf 0.05
        (2.0, 0.10),   # rtf 0.05
    ]
    outlier = (50.0, 12.5)  # rtf 0.25 -- 5x the surrounding files
    tail = [
        (4.0, 0.20),   # rtf 0.05
        (6.0, 0.30),   # rtf 0.05
        (3.0, 0.15),   # rtf 0.05
    ]
    sequence = normal_durations_and_actuals + [outlier] + tail

    for duration, actual_s in sequence:
        app._asr_rtf_history.append(actual_s / duration)

    # Predict the next (unseen) ordinary utterance, dict=4s at the true 0.05 rtf --
    # actual would be 0.2s.
    next_duration, next_actual = 4.0, 0.20

    median_rtf = app._current_asr_rtf()
    median_pred = next_duration * median_rtf
    median_err = abs(median_pred - next_actual) / next_actual * 100

    samples = [actual_s / duration for duration, actual_s in sequence]
    ema_rtf = _naive_ema(samples)
    ema_pred = next_duration * ema_rtf
    ema_err = abs(ema_pred - next_actual) / next_actual * 100

    assert median_err < ema_err
    # The median has essentially fully recovered (well under 10% error); the EMA is
    # still meaningfully off from having blended in the outlier three dictations ago.
    assert median_err < 10.0
    assert ema_err > 20.0


# ------------------------------------------------------------------ the live REC line
# The OSD line while recording: an elapsed counter, a level bar and the "nothing is
# arriving" warning (BACKLOG items 2, 12, 13). The pure halves -- the format and the
# rms->fraction curve -- are module-level functions precisely so they can be checked
# without a window or a microphone; the provider itself is checked against a scripted
# recorder, since the one thing that cannot be faked away is *when* read_level() returns
# None. What a real StatusWindow does with the frames (frozen geometry, the repeating
# tick, cancel-on-show) is tests/test_osd.py's half, and a second real window cannot be
# built here anyway: the OSD's window class is registered once per process and never
# unregistered, so test_osd.py's module fixture owns the only one there is.
def test_elapsed_starts_at_the_template() -> None:
    assert format_elapsed(0.0) == app_module._ELAPSED_TEMPLATE == "00:00.0"


def test_elapsed_shows_tenths_within_the_first_minute() -> None:
    assert format_elapsed(4.25) == "00:04.2"
    assert format_elapsed(0.7) == "00:00.7"


def test_elapsed_keeps_the_minute_field_past_a_minute() -> None:
    """Minutes are always present, so the string cannot change shape at 60 s -- which is
    exactly the jitter the fixed-width slot exists to prevent (BACKLOG item 2)."""
    assert format_elapsed(65.0) == "01:05.0"
    assert format_elapsed(600.0) == "10:00.0"


def test_elapsed_truncates_instead_of_rounding_into_a_minute_that_does_not_exist() -> None:
    assert format_elapsed(59.98) == "00:59.9"
    assert format_elapsed(59.999) == "00:59.9"
    assert format_elapsed(60.0) == "01:00.0"


def test_elapsed_never_outgrows_the_template() -> None:
    """The OSD measures the window once against the template and never resizes, so a
    wider string would simply be clipped. Character count is an exact test here rather
    than a proxy: the value is drawn in cfg.OSD_FONT_MONO, one advance per glyph."""
    width = len(app_module._ELAPSED_TEMPLATE)
    for seconds in (-1e9, -0.1, 0.0, 9.9, 59.9, 60.0, 3599.9, 3600.0, 86400.0, 1e12):
        assert len(format_elapsed(seconds)) == width, seconds


def test_elapsed_clamps_a_negative_reading_to_zero() -> None:
    """Cannot happen (_rec_started is set before the line goes up), but "-1:-1.-8" would
    be both wrong and too wide if it ever did."""
    assert format_elapsed(-3.0) == "00:00.0"


def test_level_fraction_is_empty_at_digital_silence() -> None:
    assert level_fraction(0.0) == 0.0


def test_level_fraction_is_empty_at_the_floor() -> None:
    """cfg.METER_FLOOR_DB is -60 dBFS, i.e. rms 0.001: the bottom of the bar."""
    assert level_fraction(10 ** (cfg.METER_FLOOR_DB / 20)) == pytest.approx(0.0, abs=1e-9)


def test_level_fraction_is_full_at_full_scale() -> None:
    assert level_fraction(1.0) == pytest.approx(1.0)


def test_level_fraction_clamps_past_both_ends() -> None:
    assert level_fraction(1e-9) == 0.0  # far below the floor
    assert level_fraction(4.0) == 1.0   # louder than full scale, if that ever happened


def test_level_fraction_is_the_db_curve_not_a_linear_rms() -> None:
    """The point of copying micui's curve: ordinary speech (~-25 dBFS, rms 0.056) has to
    move the bar visibly. Linearly that is 5% of full scale; on the dB curve it is more
    than half (BACKLOG item 13)."""
    speech = 10 ** (-25.0 / 20)
    assert speech < 0.06
    assert level_fraction(speech) == pytest.approx(
        (cfg.METER_FLOOR_DB + 25) / cfg.METER_FLOOR_DB
    )
    assert level_fraction(speech) > 0.5


def test_level_fraction_is_halfway_at_half_the_floor() -> None:
    assert level_fraction(10 ** (cfg.METER_FLOOR_DB / 2 / 20)) == pytest.approx(0.5)


class _ScriptedLevels:
    """The two methods the live line touches on a Recorder, scripted.

    `read_level()` returning None -- no capture block arrived in that tick's window at
    all -- is the case that matters and the one a real microphone will not produce on
    demand, though it really happens for the first ~40 ms of every recording. The script
    runs out into None, which is also what a stream that stopped delivering looks like.
    """

    def __init__(self, script=()) -> None:
        self.script = list(script)
        self.reads = 0
        self.started = 0

    def start(self) -> None:
        self.started += 1

    def read_level(self):
        self.reads += 1
        return self.script.pop(0) if self.script else None


_SILENT = (0.0, 0.0)   # a real block of digital silence, not a missing one
_SPEECH = (0.05, 0.2)  # about -26 dBFS: ordinary speech on this machine


def test_rec_frame_draws_no_bar_until_the_first_real_sample(app: App) -> None:
    """BACKLOG item 13: plain REC for the opening ticks, then the bar once real data
    exists -- a fake empty bar reads as a dead microphone."""
    app._recorder = _ScriptedLevels([None, None, _SPEECH])
    app._rec_started = 0.0

    assert app._rec_frame(now=0.0) == ("REC", "00:00.0", None, False)
    assert app._rec_frame(now=0.1)[2] is None
    fraction = app._rec_frame(now=0.2)[2]
    assert fraction == pytest.approx(level_fraction(_SPEECH[0]))
    assert fraction > 0.5


def test_rec_frame_holds_the_last_bar_through_a_missed_window(app: App) -> None:
    """A None *after* samples have arrived is "no measurement", not "silence": dropping
    the bar and putting it back would be exactly the flicker the frozen geometry exists
    to prevent."""
    app._recorder = _ScriptedLevels([_SPEECH, None, None])
    app._rec_started = 0.0

    first = app._rec_frame(now=0.1)[2]
    assert first is not None
    assert app._rec_frame(now=0.2)[2] == first
    assert app._rec_frame(now=0.3)[2] == first


def test_rec_frame_bar_follows_the_level(app: App) -> None:
    app._recorder = _ScriptedLevels([_SPEECH, _SILENT])
    app._rec_started = 0.0

    loud = app._rec_frame(now=0.1)[2]
    quiet = app._rec_frame(now=0.2)[2]
    assert quiet == 0.0 < loud


def test_rec_frame_counts_elapsed_from_the_start_of_the_recording(app: App) -> None:
    app._recorder = _ScriptedLevels([_SPEECH] * 3)
    app._rec_started = 1000.0

    assert app._rec_frame(now=1000.0)[1] == "00:00.0"
    assert app._rec_frame(now=1004.25)[1] == "00:04.2"
    assert app._rec_frame(now=1065.0)[1] == "01:05.0"


def test_rec_frame_warns_only_after_the_whole_silence_window(app: App) -> None:
    """Long enough that a breath or a pause before speaking does not trip it -- see
    cfg.SILENCE_WARNING_MS and BACKLOG item 12."""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_SILENT] * 20)
    app._rec_started = 0.0

    assert app._rec_frame(now=0.0)[3] is False
    assert app._rec_frame(now=window - 0.1)[3] is False
    label, _value, _progress, alert = app._rec_frame(now=window)
    assert alert is True
    assert label == app_module._REC_LABEL_SILENT


def test_rec_frame_never_returns_a_label_the_template_did_not_allow_for(app: App) -> None:
    """The window is measured once against _REC_LABEL_SILENT, so a third, wider label
    would be silently clipped. (Pixel width needs GDI and belongs to test_osd.py; what
    is checkable here is that there is no third string at all.)"""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_SILENT] * 3 + [_SPEECH])
    app._rec_started = 0.0

    labels = {app._rec_frame(now=t)[0] for t in (0.0, window, window + 1, window + 2)}
    assert labels == {app_module._REC_LABEL, app_module._REC_LABEL_SILENT}
    assert app_module._REC_LABEL_SILENT.startswith(app_module._REC_LABEL)


def test_rec_frame_clears_the_alert_when_sound_comes_back(app: App) -> None:
    """A brief dead patch followed by real speech must not leave a stale warning up."""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_SILENT, _SILENT, _SPEECH, _SILENT])
    app._rec_started = 0.0

    assert app._rec_frame(now=0.0)[3] is False
    assert app._rec_frame(now=window)[3] is True
    label, _value, _progress, alert = app._rec_frame(now=window + 0.1)
    assert alert is False
    assert label == app_module._REC_LABEL
    # ... and the run starts again from there: one silent tick does not re-trip it.
    assert app._rec_frame(now=window + 0.2)[3] is False


def test_rec_frame_warns_about_a_stream_that_delivers_nothing_at_all(app: App) -> None:
    """The most complete form of "nothing is being captured" must not be the one case
    that stays quiet. Note the bar stays None throughout -- there has never been a level
    to draw -- so this is the warning label on a bar-less line."""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([])  # every read_level() returns None
    app._rec_started = 0.0

    assert app._rec_frame(now=0.0)[3] is False
    label, _, progress, alert = app._rec_frame(now=window)
    assert alert is True
    assert label == app_module._REC_LABEL_SILENT
    assert progress is None


def test_the_silence_warning_is_logged_once_per_recording(app: App, caplog) -> None:
    """At 10 Hz one line per tick would bury the log; one line is what makes a
    post-mortem possible at all."""
    window = cfg.SILENCE_WARNING_MS / 1000
    ticks = int(window / 0.1) * 3  # three times the window, at the real cfg.REC_TICK_MS
    app._recorder = _ScriptedLevels([_SILENT] * ticks)
    app._rec_started = 0.0

    with caplog.at_level(logging.WARNING, logger="pushtotalk"):
        frames = [app._rec_frame(now=tick * 0.1) for tick in range(ticks)]

    assert sum(frame[3] for frame in frames) > 50, "the warning never came up at all"

    warnings = [r for r in caplog.records if "muted, unplugged" in r.getMessage()]
    assert len(warnings) == 1


def _quiet_start(app: App, monkeypatch, recorder_stub: _ScriptedLevels) -> None:
    """_start_recording with nothing real behind it: no device, no media control, no
    foreground window to remember, no settings.json read."""
    monkeypatch.setattr(cfg, "PAUSE_MEDIA", False)
    monkeypatch.setattr(paste, "foreground_window", lambda: 0)
    monkeypatch.setattr(app, "_sync_mic", lambda: None)
    app._recorder = recorder_stub
    app._tray = None


def test_start_recording_puts_up_the_live_line_with_the_right_templates(
    app: App, monkeypatch,
) -> None:
    _quiet_start(app, monkeypatch, _ScriptedLevels([_SPEECH]))
    app._osd = MagicMock()

    app._start_recording()

    app._osd.show.assert_not_called()  # the static "REC ..." line is gone
    app._osd.show_live.assert_called_once()
    args, kwargs = app._osd.show_live.call_args
    assert args[0] == app._rec_frame
    assert kwargs["label_template"] == app_module._REC_LABEL_SILENT
    assert kwargs["value_template"] == app_module._ELAPSED_TEMPLATE


def test_start_recording_resets_the_live_line_state(app: App, monkeypatch) -> None:
    """A silence run, a warning already logged, or a level left over from the previous
    dictation would all be wrong for this one."""
    window = cfg.SILENCE_WARNING_MS / 1000
    # Opening with a None, the way a real recording does for its first ~40 ms, so the
    # "no bar yet" state is the one being checked rather than a bar that happens to be 0.
    _quiet_start(app, monkeypatch, _ScriptedLevels([None] + [_SILENT] * 5))
    app._osd = None
    app._rec_level = 0.9
    app._silence_warned = True
    app._silence.update(0.0, 0.0)  # a silence run already a whole window old
    assert app._silence.update(0.0, window) is True

    app._start_recording()

    assert app._rec_level is None
    assert app._silence_warned is False
    # The clock starts again with the recording: a silent first tick a long way into
    # monotonic time must not arrive already in alert.
    label, _value, progress, alert = app._rec_frame(now=app._rec_started)
    assert (alert, progress, label) == (False, None, app_module._REC_LABEL)


def test_a_failed_start_shows_an_ordinary_error_and_no_live_line(
    app: App, monkeypatch,
) -> None:
    """The one path out of _start_recording that never reaches show_live at all."""
    failing = _ScriptedLevels()
    failing.start = MagicMock(side_effect=OSError("device is gone"))
    _quiet_start(app, monkeypatch, failing)
    app._osd = MagicMock()

    app._start_recording()

    assert app._recording is False
    app._osd.show_live.assert_not_called()
    app._osd.show.assert_called_once()
    assert "Recording failed to start" in app._osd.show.call_args[0][0]


# ------------------------------------------------------- the tray tooltip ticker
class _RecordingTray:
    """Records what reached Tray.set_status, with the wall-clock order preserved -- the
    ordering is the point of two of these tests, not just the values."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, bool]] = []
        self._fail = fail
        self._lock = threading.Lock()

    def set_status(self, text: str, *, active: bool = False) -> None:
        if self._fail:
            raise OSError("explorer is having a bad day")
        with self._lock:
            self.calls.append((text, active))


def _fast_ticks(monkeypatch, ms: int = 10) -> None:
    monkeypatch.setattr(cfg, "TRAY_TICK_MS", ms)


def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_the_tray_ticker_counts_while_a_recording_runs(monkeypatch) -> None:
    _fast_ticks(monkeypatch)
    tray = _RecordingTray()
    ticker = app_module._TrayTicker(tray, time.monotonic())
    try:
        assert _wait_for(lambda: len(tray.calls) >= 3), "the ticker never ticked"
    finally:
        ticker.stop()
    text, active = tray.calls[0]
    assert text.startswith("PushToTalk — recording ")
    assert active is True
    # The same formatter the OSD line uses, so the two never disagree about the number.
    assert text.rsplit(" ", 1)[1] == app_module.format_elapsed(0.0) or ":" in text


def test_stopping_the_tray_ticker_joins_it_rather_than_only_signalling(
    monkeypatch,
) -> None:
    """The caller writes the idle tooltip straight afterwards. If stop() merely set the
    event, a tick already in flight could land after that write and freeze a finished
    recording's time in the tooltip."""
    _fast_ticks(monkeypatch)
    tray = _RecordingTray()
    ticker = app_module._TrayTicker(tray, time.monotonic())
    assert _wait_for(lambda: tray.calls)
    ticker.stop()
    settled = len(tray.calls)
    tray.set_status("PushToTalk — idle")
    time.sleep(0.05)  # several tick intervals
    assert tray.calls[-1] == ("PushToTalk — idle", False)
    assert len(tray.calls) == settled + 1


def test_the_tray_ticker_survives_a_tray_that_is_not_there_yet(monkeypatch) -> None:
    """App builds the ticker from self._tray, which is None until run() -- and in every
    test that never calls run()."""
    _fast_ticks(monkeypatch)
    ticker = app_module._TrayTicker(None, time.monotonic())
    time.sleep(0.05)
    ticker.stop()  # would hang or raise if the thread had died on the None


def test_a_failing_tooltip_update_is_logged_and_gives_up_quietly(
    monkeypatch, caplog,
) -> None:
    """explorer.exe is not worth losing a recording over."""
    _fast_ticks(monkeypatch)
    tray = _RecordingTray(fail=True)
    with caplog.at_level(logging.ERROR, logger="pushtotalk"):
        ticker = app_module._TrayTicker(tray, time.monotonic())
        time.sleep(0.08)  # many tick intervals
        ticker.stop()
    errors = [r for r in caplog.records
              if "tray tooltip" in r.getMessage()]
    assert len(errors) == 1, "one line, not one per tick"
    assert errors[0].exc_info is not None


def test_start_recording_starts_the_ticker_and_finish_stops_it(
    app: App, monkeypatch,
) -> None:
    _fast_ticks(monkeypatch)
    monkeypatch.setattr(app, "_sync_mic", lambda: None)
    monkeypatch.setattr(app._recorder, "start", lambda: None)
    monkeypatch.setattr(paste, "foreground_window", lambda: 0)
    monkeypatch.setattr(cfg, "PAUSE_MEDIA", False)
    app._osd = MagicMock()
    app._tray = _RecordingTray()

    app._start_recording()
    assert app._tray_ticker is not None
    assert _wait_for(lambda: len(app._tray.calls) >= 2)

    monkeypatch.setattr(app, "_finish", lambda _ms: None)
    app._finish_recording()
    assert app._tray_ticker is None
    # _finish_recording's own finally writes the idle state last, and it stays last.
    time.sleep(0.05)
    assert app._tray.calls[-1] == ("PushToTalk — idle", False)


def test_shutdown_stops_the_ticker_before_destroying_the_tray(
    app: App, monkeypatch,
) -> None:
    """Ordering, not politeness: the ticker writes into the Tray that _shutdown then
    destroys."""
    _fast_ticks(monkeypatch)
    app._tray_ticker = app_module._TrayTicker(_RecordingTray(), time.monotonic())
    app._tray = MagicMock()
    app._osd = None
    app._shutdown()
    assert app._tray_ticker is None
