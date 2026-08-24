"""Dispatch rules that decide whether a key press turns into a dictation at all, and
where the app gets its microphone from."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from pushtotalk import archive
from pushtotalk import config as cfg
from pushtotalk import paste, service, settings
from pushtotalk.app import App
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


# ------------------------------------------------------------------ rating (F2)
class _FakeEngine:
    """Just enough of asr.Engine's surface for _transcribe() to run without CUDA."""

    def transcribe(self, audio, on_start=None, on_progress=None):
        if on_start is not None:
            on_start(len(audio) / cfg.SAMPLE_RATE, len(audio) / cfg.SAMPLE_RATE)
        return ["hello world"]


def test_last_entry_is_set_after_a_successful_transcribe(tmp_path, monkeypatch) -> None:
    """What F2 rates/corrects -- set at the end of _transcribe(), right after
    archive.store() succeeds, not by re-globbing dataset/ for the newest file."""
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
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
    assert app._last_entry.txt.read_text(encoding="utf-8").strip() == "hello world"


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


def test_apply_rating_writes_the_rating_and_a_differing_correction(tmp_path) -> None:
    txt = tmp_path / "ptt_x.txt"
    txt.write_text("original text\n", encoding="utf-8")
    entry = archive.Entry(stem="ptt_x", mp3=tmp_path / "ptt_x.mp3", txt=txt,
                          raw_txt=None, fixed_txt=None, timestamp=None)
    app = App()
    app._osd = None
    app._pending_rating = (entry, "corrected text", "bad")

    app._apply_rating()

    assert (tmp_path / "ptt_x.rating.txt").read_text(encoding="utf-8").strip() == "bad"
    assert (tmp_path / "ptt_x.fixed.txt").read_text(encoding="utf-8").strip() == "corrected text"
    assert app._pending_rating is None


def test_apply_rating_does_not_write_a_correction_when_nothing_was_captured(
    tmp_path,
) -> None:
    txt = tmp_path / "ptt_x.txt"
    txt.write_text("original text\n", encoding="utf-8")
    entry = archive.Entry(stem="ptt_x", mp3=tmp_path / "ptt_x.mp3", txt=txt,
                          raw_txt=None, fixed_txt=None, timestamp=None)
    app = App()
    app._osd = None
    app._pending_rating = (entry, None, "ideal")

    app._apply_rating()

    assert (tmp_path / "ptt_x.rating.txt").read_text(encoding="utf-8").strip() == "ideal"
    assert not (tmp_path / "ptt_x.fixed.txt").exists()


def test_apply_rating_does_not_write_a_correction_identical_to_the_original(
    tmp_path,
) -> None:
    txt = tmp_path / "ptt_x.txt"
    txt.write_text("original text\n", encoding="utf-8")
    entry = archive.Entry(stem="ptt_x", mp3=tmp_path / "ptt_x.mp3", txt=txt,
                          raw_txt=None, fixed_txt=None, timestamp=None)
    app = App()
    app._osd = None
    app._pending_rating = (entry, "original text", "normal")

    app._apply_rating()

    assert not (tmp_path / "ptt_x.fixed.txt").exists()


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
