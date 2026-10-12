"""Dispatch rules that decide whether a key press turns into a dictation at all, and
where the app gets its microphone from."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from pushtotalk import app as app_module
from pushtotalk import archive, asr
from pushtotalk import config as cfg
from pushtotalk import paste, service, settings, updater
from pushtotalk.app import App, format_elapsed, level_fraction
from pushtotalk.hotkeys import HookListener


@pytest.fixture(autouse=True)
def no_real_child_processes(monkeypatch):
    """Nothing in this file may launch a real process unless it says so.

    Written after one did. A change to `App._reach_review`'s ordering made two tests that
    mocked only `send_command` fall through to the real `_spawn_review()`, which opened an
    actual review window on the owner's screen mid-test-run -- exactly what CLAUDE.md's
    "ask before taking the screen" rule exists to prevent, and silent, because a spawn
    that succeeds looks like a test that passed.

    A test that means to exercise a spawn overrides this with its own `monkeypatch.setattr`
    in the usual way; anything else gets a loud failure instead of a window.
    """
    real = app_module.subprocess.Popen

    def guarded(*args, **kwargs):
        # Narrow on purpose: `version.describe()` shells out to git on nearly every test
        # through this same attribute, and blocking that would be a guard nobody could
        # live with. What must never happen is starting *this program* -- a windowed
        # interpreter, or `-m pushtotalk` in any form.
        spec = repr(args[0] if args else kwargs.get("args"))
        if "pushtotalk" in spec or "pythonw" in spec:
            raise AssertionError(
                f"this test tried to start a real PushToTalk process: {spec}. Mock "
                "subprocess.Popen, or stub whatever decides to spawn (see "
                "_no_review_process / _review_process_running)."
            )
        return real(*args, **kwargs)

    monkeypatch.setattr(app_module.subprocess, "Popen", guarded)


@pytest.fixture(autouse=True)
def no_real_settings_file(tmp_path_factory, monkeypatch):
    """No test in this file reads the machine it is running on.

    Written after three did. `settings.json` on the owner's own machine sets
    `paste_engine: "gigaam-v3"`, and three tests that build a real `App` without
    repointing `cfg.SETTINGS_FILE` therefore took the *companion* engine's answer as the
    pasted text -- a companion that never ran, because the engine was stubbed -- so a
    dictation the test had just fed real audio to came out as "Nothing heard". Green on a
    fresh clone, red on the machine this project is written on, which is the worst
    possible way round.

    Points at a path that does not exist rather than an empty file, because "no settings
    at all" is the state `settings.py` is built to answer for (every `effective_*`
    accessor falls back to `config.py` and says so); a test that wants its own settings
    still overrides this the usual way, and several do.
    """
    absent = tmp_path_factory.mktemp("no-settings") / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(absent))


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
    assert app._hotkey_review == cfg.HOTKEY_REVIEW


def test_the_app_picks_up_a_hotkey_override_at_construction(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    settings.set_hotkeys(hotkey_review="Ctrl+Alt+K")
    app = App()
    assert app._hotkey_review == "Ctrl+Alt+K"


# ------------------------------------------------------------------ dataset review
# The window is built once and then hidden rather than closed (review.py), so the common
# path here is a loopback command to a process that is already up -- not a spawn. A
# refused connection is what tells this App there is no review process yet.
def _no_review_process(monkeypatch, module) -> None:
    """No review process anywhere: the mutex is unclaimed and nothing answers the port.

    Both halves, because they are asked in that order -- `_reach_review` only reaches the
    socket once the mutex says somebody is there (see winapi.mutex_exists for why the
    mutex is asked first)."""
    monkeypatch.setattr(module.W, "mutex_exists", lambda name: False)
    monkeypatch.setattr(module.reviewipc, "send_command", lambda *a, **kw: None)


def _review_process_running(monkeypatch, module) -> None:
    """A review process holds the mutex -- whether this App spawned it or a console did."""
    monkeypatch.setattr(module.W, "mutex_exists", lambda name: True)


def test_review_is_spawned_as_a_separate_console_free_process_when_none_answers(
    app: App, monkeypatch,
) -> None:
    """Must not run review.py in-process -- Dear PyGui allows only one live context per
    process, and the chooser may already have one open (see app.py's _spawn_review).

    The flags are pinned too, and `DETACHED_PROCESS` must stay out of them: with it, the
    console-subsystem trampoline that `service.pythonw()` really points at ends up
    re-execing a console interpreter with no console to inherit, and Windows puts a
    visible console window on screen for as long as the review window lives. See the
    flag note at the top of service.py.
    """
    import pushtotalk.app as app_module

    _no_review_process(monkeypatch, app_module)
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)
    app._open_review()
    popen.assert_called_once()
    args, kwargs = popen.call_args
    argv = args[0]
    assert argv == [str(service.pythonw()), "-m", "pushtotalk", "review"]
    assert kwargs["cwd"] == str(service.PROJECT_ROOT)
    assert kwargs["creationflags"] == service.CREATE_NO_WINDOW
    assert not kwargs["creationflags"] & service.DETACHED_PROCESS
    assert kwargs["stdin"] is app_module.subprocess.DEVNULL
    assert kwargs["stdout"] is app_module.subprocess.DEVNULL
    assert kwargs["stderr"] is app_module.subprocess.DEVNULL
    assert kwargs["close_fds"] is True


def test_review_reports_a_spawn_failure_instead_of_raising(app: App, monkeypatch) -> None:
    import pushtotalk.app as app_module

    _no_review_process(monkeypatch, app_module)

    def fail(*a, **kw):
        raise OSError("no such interpreter")

    monkeypatch.setattr(app_module.subprocess, "Popen", fail)
    messages = []
    app._osd = None  # exercise the log-only path; _status() must not need a real OSD
    monkeypatch.setattr(app, "_status", lambda msg, *a, **kw: messages.append((msg, kw)))
    app._open_review()  # must not raise
    assert messages
    assert messages[0][1].get("error") is True


def test_a_running_review_window_is_messaged_rather_than_respawned(
    app: App, monkeypatch,
) -> None:
    """The whole point of keeping the process alive: an answered command means the window
    is already built, so nothing is spawned and no model that process loaded is lost."""
    import pushtotalk.app as app_module

    sent = []

    def send_command(command, **kwargs):
        sent.append((command, kwargs))
        return {"ok": True}

    _review_process_running(monkeypatch, app_module)
    monkeypatch.setattr(app_module.reviewipc, "send_command", send_command)
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)

    app._open_review()

    popen.assert_not_called()
    assert sent[0][0] == "show"
    assert sent[0][1]["port"] == cfg.REVIEW_UI_PORT


# ------------------------------------------------------ telling the review window
# A dictation that has just been archived is pushed to a review process that is up, so a
# window somebody has open lists it seconds after it was spoken rather than at its next
# show. See App._notify_review, and review.py's `_on_archived` for what it does with it.
def _sent_commands(monkeypatch, app_module) -> list:
    sent = []

    def send_command(command, **kwargs):
        sent.append((command, kwargs))
        return {"ok": True}

    monkeypatch.setattr(app_module.reviewipc, "send_command", send_command)
    return sent


def test_a_new_dictation_is_pushed_to_a_review_process_that_is_up(
    app: App, monkeypatch,
) -> None:
    import pushtotalk.app as app_module

    sent = _sent_commands(monkeypatch, app_module)
    _review_process_running(monkeypatch, app_module)

    app._notify_review("ptt_20260913_120000_1")
    for thread in threading.enumerate():
        if thread.name == "review-notify":
            thread.join(timeout=5)

    assert sent == [("archived", {"host": cfg.REVIEW_IPC_HOST,
                                  "port": cfg.REVIEW_UI_PORT,
                                  "timeout": cfg.REVIEW_UI_TIMEOUT_SEC,
                                  "stem": "ptt_20260913_120000_1"})]


def test_nothing_is_pushed_when_no_review_window_has_ever_answered(
    app: App, monkeypatch,
) -> None:
    """A machine that has not opened the review window this run must not open a socket
    per dictation to rediscover that, and must never have a process started for it by
    dictating -- nobody asked for a window."""
    import pushtotalk.app as app_module

    sent = _sent_commands(monkeypatch, app_module)
    _no_review_process(monkeypatch, app_module)
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)
    app._review_proc = None

    app._notify_review("ptt_20260913_120000_1")

    assert sent == []
    popen.assert_not_called()


def test_a_review_window_this_app_did_not_spawn_is_told_too(
    app: App, monkeypatch,
) -> None:
    """A `ptt review` started from a console is a process this App has no handle to --
    `_review_proc` is None for it. The mutex is what closes that blind spot: it is the
    process itself that claims it, so who started it does not matter."""
    import pushtotalk.app as app_module

    sent = _sent_commands(monkeypatch, app_module)
    _review_process_running(monkeypatch, app_module)
    app._review_proc = None

    app._notify_review("ptt_20260913_120000_1")
    for thread in threading.enumerate():
        if thread.name == "review-notify":
            thread.join(timeout=5)

    assert [command for command, _kwargs in sent] == ["archived"]


def test_the_push_never_blocks_the_worker_thread(app: App, monkeypatch) -> None:
    """It runs on a thread of its own, and that is the load-bearing part: `send_command`
    blocks for up to REVIEW_UI_TIMEOUT_SEC, and this is the thread the next dictation
    queues behind. A wedged review process must cost the dictation nothing."""
    import pushtotalk.app as app_module

    released = threading.Event()
    entered = threading.Event()

    def send_command(command, **kwargs):
        entered.set()
        released.wait(5)
        return {"ok": True}

    monkeypatch.setattr(app_module.reviewipc, "send_command", send_command)
    _review_process_running(monkeypatch, app_module)

    app._notify_review("ptt_20260913_120000_1")  # must return with the call still in it
    assert entered.wait(5)
    released.set()


def test_f2_sends_toggle_while_the_tray_item_sends_show(app: App, monkeypatch) -> None:
    """Only the review process can see whether its window is in front, so F2's
    show-or-hide decision is made there, not here."""
    import pushtotalk.app as app_module

    sent = []
    _review_process_running(monkeypatch, app_module)
    monkeypatch.setattr(app_module.reviewipc, "send_command",
                        lambda command, **kw: sent.append(command) or {"ok": True})

    app._toggle_review()
    app._open_review()

    assert sent == ["toggle", "show"]


def test_a_spawned_but_not_yet_listening_process_is_not_duplicated(
    app: App, monkeypatch,
) -> None:
    """It is still starting up: its command server is not bound yet. Spawning a second
    would leave two processes and one reachable window."""
    import pushtotalk.app as app_module

    _review_process_running(monkeypatch, app_module)   # it holds the mutex already
    monkeypatch.setattr(app_module.reviewipc, "send_command", lambda *a, **kw: None)
    proc = MagicMock()
    proc.poll.return_value = None  # alive
    app._review_proc = proc
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)

    app._open_review()

    popen.assert_not_called()


def test_review_is_spawned_again_once_the_tracked_process_has_exited(
    app: App, monkeypatch,
) -> None:
    import pushtotalk.app as app_module

    _no_review_process(monkeypatch, app_module)
    proc = MagicMock()
    proc.poll.return_value = 0  # already exited
    app._review_proc = proc
    popen = MagicMock()
    monkeypatch.setattr(app_module.subprocess, "Popen", popen)

    app._open_review()

    popen.assert_called_once()


def test_quitting_ends_the_review_process_this_app_spawned(app: App) -> None:
    """It hides rather than closes, so nothing else would ever stop it and it would
    outlive the app whose hotkey reaches it."""
    proc = MagicMock()
    proc.poll.return_value = None
    app._review_proc = proc

    app._stop_review_process()

    proc.terminate.assert_called_once()
    assert app._review_proc is None


def test_stopping_an_already_dead_review_process_does_nothing(app: App) -> None:
    proc = MagicMock()
    proc.poll.return_value = 0
    app._review_proc = proc

    app._stop_review_process()

    proc.terminate.assert_not_called()


def test_a_review_process_that_will_not_stop_does_not_break_shutdown(app: App) -> None:
    proc = MagicMock()
    proc.poll.return_value = None
    proc.wait.side_effect = OSError("still going")
    app._review_proc = proc

    app._stop_review_process()  # must not raise


# ------------------------------------------------------------------ review-IPC (shared engine)
def test_review_decode_declines_while_the_startup_preload_is_still_running(app: App) -> None:
    """The only case that still declines: the app is about to have the model anyway, so
    the review window is better off with its own than queued behind a cold load."""
    app._preloading.set()
    app._startup_preloading.set()
    result = app._handle_review_decode(np.zeros(10, dtype=np.float32), {})
    assert result == {"ok": False, "error": "model not loaded yet"}
    assert app._actions.empty()  # never even queued -- nothing to wait for


def test_review_decode_is_queued_rather_than_declined_under_a_lazy_policy(
    app: App, monkeypatch,
) -> None:
    """Declining because the engine is merely unloaded would send the review window off
    to load a *second* copy of large-v3 into VRAM -- exactly what model_policy=
    "cached"/"per_dictation" exists to avoid. With no preload in flight the request is
    queued instead, and _run_review_decode's own _ensure_model() loads it on the worker
    thread."""
    app._engine = _FakeReviewEngine()
    app._engine.ready = False  # unloaded, not still loading
    outcome = {}

    def call_from_accept_thread():
        outcome["result"] = app._handle_review_decode(np.zeros(10, dtype=np.float32), {})

    caller = threading.Thread(target=call_from_accept_thread)
    caller.start()
    try:
        assert app._actions.get(timeout=5.0) == app_module._ACTION_REVIEW_DECODE
        app._run_review_decode()  # the worker thread's side, run here synchronously
        caller.join(timeout=5.0)
    finally:
        caller.join(timeout=5.0)

    assert outcome["result"]["ok"] is True
    assert app._engine.loads == 1, "the worker loaded it, on demand, exactly once"


class _FakeReviewEngine:
    def __init__(self) -> None:
        self.ready = True
        self.loads = 0
        self.unloads = 0

    def load(self) -> float:
        self.loads += 1
        self.ready = True
        return 0.0

    def unload(self) -> bool:
        was, self.ready = self.ready, False
        self.unloads += was
        return was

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


# ------------------------------------------------------------------ archiving a dictation
class _FakeEngine:
    """Just enough of asr.Engine's surface for _transcribe() to run without CUDA."""

    def __init__(self) -> None:
        self.ready = True
        self.loads = 0
        self.unloads = 0

    def load(self) -> float:
        """`_ensure_model` calls this under a lazy model_policy -- see the model-lifetime
        tests below."""
        self.loads += 1
        self.ready = True
        return 0.0

    def unload(self) -> bool:
        was, self.ready = self.ready, False
        self.unloads += was
        return was

    def transcribe(self, audio, on_start=None, on_progress=None):
        if on_start is not None:
            on_start(len(audio) / cfg.SAMPLE_RATE, len(audio) / cfg.SAMPLE_RATE)
        return ["hello world"]

    def effective_options(self, overrides=None, *, vad=True):
        """`_transcribe` records this next to every archived utterance, so the fake has
        to answer it -- see BACKLOG item 18 on why a decode without its settings is the
        thing this project stopped producing."""
        return {"compute_type": "float16", "speech_pad_ms": 400}


def test_a_dictation_is_archived_as_exactly_two_files(tmp_path, monkeypatch) -> None:
    """What the review window then finds when F2 shows it: an mp3 and one record with the
    live decode and the settings that produced it. Nothing in app.py holds on to the
    entry any more -- the review process rescans dataset/ and takes the newest, which is
    also correct after a `ptt review` session in between."""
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

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)

    entries = archive.list_entries(tmp_path)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.stem.startswith("ptt_")
    assert archive.entry_text(entry) == "hello world"
    # Two files per recording and no more -- the sidecars are gone (CLAUDE.md,
    # "Archiving"); the settings that produced this decode are in the record.
    assert not (tmp_path / f"{entry.stem}.txt").exists()
    record = archive.read_record(tmp_path, entry.stem)
    assert archive.iter_decodes(record)[0]["source"] == "live"
    assert archive.iter_decodes(record)[0]["settings"]["compute_type"]
    assert archive.iter_decodes(record)[0]["asr_ms"] is not None
    assert record["duration_s"] == 1.0


class _SilentEngine(_FakeEngine):
    """Decodes to nothing -- the whole recording was thrown away."""

    def transcribe(self, audio, on_start=None, on_progress=None):
        super().transcribe(audio, on_start, on_progress)
        return []


def test_a_recording_that_recognised_nothing_puts_up_the_red_banner(
        tmp_path, monkeypatch) -> None:
    """BACKLOG item 12's other half, and the case the 2026-08-29 incident actually hit:
    the input cleared MIN_RMS, so neither the live "no sound" warning nor _finish's
    end-of-recording check said a word, and VAD still discarded every millisecond. The
    old line was grey and 1.8 s; three of them in a row went unread and minutes of
    dictation went with them. `error=True` is what makes the OSD paint a banner rather
    than a status line (see osd.StatusWindow._on_paint), so it is the assertion here."""
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    shown = []
    app = App()
    app._osd = None
    app._model_ready.set()
    app._engine = _SilentEngine()
    monkeypatch.setattr(app, "_status",
                        lambda msg, timeout=1500, **kw: shown.append((msg, timeout, kw)))

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=34_000.0)

    message, timeout, kwargs = shown[-1]
    assert kwargs["error"] is True, "a discarded utterance must be a banner, not a status"
    assert timeout == cfg.NOTHING_HEARD_MS
    # How much was just lost, and what to do about it -- the two things the old string
    # said neither of.
    assert "34s" in message
    assert "Settings" in message
    # Nothing was archived: there is no transcript to keep.
    assert archive.list_entries(tmp_path) == []


# --------------------------------------------- a dictation that could not be transcribed
# The 2026-09-09 loss, and the three separate things that had to be wrong for 57 seconds
# of speech to leave no trace at all: the raw capture was written *after* the model load
# (so a failed load skipped it), the failing key-down load said nothing (so the dictation
# ran on for another 55 s), and the tray went on reading "idle" afterwards. See
# asr.CudaContextLost and App._keep_failed_capture.
class _UnloadableEngine(_FakeEngine):
    """A model that will not load, the way one will not after the machine has slept."""

    def __init__(self, exc: Exception | None = None) -> None:
        super().__init__()
        self.ready = False
        self.exc = exc or asr.CudaContextLost(asr.CUDA_LOST_MESSAGE)

    def load(self) -> float:
        self.loads += 1
        raise self.exc


def _failing_app(tmp_path, monkeypatch, engine) -> tuple[App, list]:
    # A scratch settings.json, like `lazy_app`'s: `raw_capture_keep` is one of the keys a
    # real machine overrides (the owner's own is 256), and a test that asserted anything
    # about ring depth against whatever this machine happens to prefer would pass or fail
    # for reasons that have nothing to do with the code.
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(cfg, "FAILED_CAPTURE_DIR", str(tmp_path / "failed_captures"))
    shown: list = []
    app = App()
    app._osd = None
    app._engine = engine
    monkeypatch.setattr(app, "_status",
                        lambda msg, timeout=1500, **kw: shown.append((msg, timeout, kw)))
    return app, shown


def test_a_dictation_whose_model_would_not_load_keeps_its_audio(
        tmp_path, monkeypatch) -> None:
    """The heart of the fix. `_ensure_model()` used to be the first statement of
    `_transcribe`, ahead of the raw-capture write, so a load that raised left the function
    before a single byte reached the disk -- no dataset entry (there is no transcript to
    build one from), no raw capture, nothing to re-decode after the restart that fixed the
    GPU. 57 seconds of dictation, unrecoverable.

    Audio is the one thing on this path that cannot be recomputed, so it is written before
    anything that can fail -- into both rings, for the reasons in `_keep_failed_capture`.
    """
    app, _shown = _failing_app(tmp_path, monkeypatch, _UnloadableEngine())

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=57_000.0)

    kept = archive.list_raw_captures(tmp_path / "failed_captures")
    assert len(kept) == 1, "the audio of a failed dictation must survive it"
    assert archive.list_raw_captures(tmp_path / "raw_captures") == kept
    # And it is the real thing, not a placeholder: exactly what would have been decoded.
    assert len(archive.read_raw_capture(tmp_path / "failed_captures", kept[0])) == 16000
    assert archive.list_entries(tmp_path) == [], "there is no transcript to archive"


def test_the_kept_audio_outlives_the_retries_that_follow_it(
        tmp_path, monkeypatch) -> None:
    """Why a ring of its own, and not simply the raw-capture ring now that the write has
    moved earlier. `raw_capture_keep` defaults to **2**, and the first thing anybody does
    when a dictation fails is dictate it again -- so two retries prune the recording that
    was actually lost out from under them. The failed ring is five deep and only another
    failure can displace anything in it."""
    monkeypatch.setattr(paste, "deliver", lambda text, target: paste.Outcome.OK)
    monkeypatch.setattr(cfg, "RAW_CAPTURE_KEEP", 2)  # the default, stated not assumed
    app, _shown = _failing_app(tmp_path, monkeypatch, _UnloadableEngine())

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=57_000.0)
    lost = archive.list_raw_captures(tmp_path / "failed_captures")[0]

    # Two dictations that worked, which is what the retries look like.
    app._cuda_lost = None
    app._engine = _FakeEngine()
    app._model_ready.set()
    for _ in range(2):
        app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)

    assert lost not in archive.list_raw_captures(tmp_path / "raw_captures"), (
        "this is the pruning the second ring exists because of")
    assert lost in archive.list_raw_captures(tmp_path / "failed_captures")


def test_the_banner_names_the_stem_and_how_to_get_the_text_back(
        tmp_path, monkeypatch) -> None:
    """"Error: CUDA failed with error unknown error" was true, useless, and read as "your
    words are gone" -- because they were. A recoverable failure has to say so on it."""
    app, shown = _failing_app(tmp_path, monkeypatch, _UnloadableEngine())

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=57_000.0)

    message, timeout, kwargs = shown[-1]
    stem = archive.list_raw_captures(tmp_path / "failed_captures")[0]
    assert kwargs["error"] is True
    assert timeout == cfg.TRANSCRIBE_FAILED_MS
    assert stem in message, "which recording, or `ptt recover` has nothing to act on"
    assert "ptt recover" in message
    assert "57s" in message


def test_the_banner_only_asks_for_a_restart_when_one_would_help(
        tmp_path, monkeypatch) -> None:
    """Caught by running the real thing: the first version said "run `ptt recover` after
    the restart" for every failure, which tells somebody whose `model_dir` is simply
    wrong to restart for nothing. A restart is the fix for a lost context and nothing
    else, and that message already carries the advice itself."""
    ordinary = _UnloadableEngine(RuntimeError("Unable to open file 'model.bin'"))
    app, shown = _failing_app(tmp_path, monkeypatch, ordinary)

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=4000.0)

    assert "restart" not in shown[-1][0].lower()
    assert "ptt recover" in shown[-1][0]


def test_a_lost_cuda_context_latches_and_stops_retrying(tmp_path, monkeypatch) -> None:
    """A destroyed CUDA context cannot be rebuilt in this process, so every later load
    fails identically. Rediscovering that costs ~2 s in front of a dictation and a banner
    naming a library error instead of the one action that helps."""
    engine = _UnloadableEngine()
    app, shown = _failing_app(tmp_path, monkeypatch, engine)

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=57_000.0)
    assert app._cuda_lost is not None
    assert engine.loads == 1
    assert "restart" in shown[-1][0].lower()

    # The next dictation must not spend a load finding out the same thing.
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=2000.0)
    assert engine.loads == 1, "a latched CUDA loss must not be retried"
    assert "restart" in shown[-1][0].lower()
    # ... and neither must a key-down load.
    app._begin_model_load()
    assert engine.loads == 1
    assert not app._preloading.is_set()


def test_an_ordinary_load_failure_does_not_latch(tmp_path, monkeypatch) -> None:
    """The narrowness that makes the latch safe. An out-of-memory failure is genuinely
    transient -- another process freeing VRAM fixes it -- so it must stay retryable, and
    the CUBLAS_STATUS_NOT_SUPPORTED of the sm_120 int8 gap is a configuration problem a
    restart reproduces exactly. Neither may claim a restart is the answer."""
    engine = _UnloadableEngine(RuntimeError("CUDA failed with error out of memory"))
    app, shown = _failing_app(tmp_path, monkeypatch, engine)

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=5000.0)

    assert app._cuda_lost is None
    assert "out of memory" in shown[-1][0]
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=5000.0)
    assert engine.loads == 2, "a transient failure must still be retried"


def test_the_tray_stops_claiming_idle_once_the_context_is_gone(app: App) -> None:
    """The third part of the loss: the app looked completely alive -- tray icon, tooltip
    and all -- and only dictating into it revealed otherwise. "idle" is a claim that the
    next F1 will work, and it is written by `_finish_recording`'s `finally`, i.e. right
    after the failure."""
    assert "idle" in app._tooltip("idle")

    app._cuda_lost = asr.CUDA_LOST_MESSAGE

    assert "idle" not in app._tooltip("idle")
    assert "restart" in app._tooltip("idle").lower()


def test_the_restart_line_says_when_a_restart_is_the_fix(app: App) -> None:
    """A line reading "Restart" beside one reading "Quit" does not, on its own, look like
    the answer to anything. This is the menu somebody opens after the banner told them
    to."""
    assert app._restart_line() == "Restart"

    app._cuda_lost = asr.CUDA_LOST_MESSAGE

    assert "GPU context lost" in app._restart_line()


def test_a_restart_is_refused_over_a_dictation(app: App, monkeypatch) -> None:
    """Same rule as the update action, and the same reason: the `stop()` this spawns would
    end a recording mid-word, and losing an utterance is what this change is about not
    doing."""
    monkeypatch.setattr(service, "spawn_restart",
                        lambda: pytest.fail("nothing may be spawned over a dictation"))
    app._osd = None
    app._busy.set()

    app._restart_app()  # must not raise, must not spawn


def test_a_restart_is_allowed_over_a_dictation_once_cuda_is_lost(
        app: App, monkeypatch) -> None:
    """The exception, and it is the case that matters: the failure surfaces *inside* a
    dictation, so the click that follows the banner arrives while the worker is still
    finishing that dictation off. There is nothing left to protect -- no dictation in this
    process can produce a transcript -- so refusing would be refusing the only action that
    helps."""
    spawned: list = []

    def spawn_restart() -> tuple[bool, str]:
        spawned.append(True)
        return True, "restarting PushToTalk ..."

    monkeypatch.setattr(service, "spawn_restart", spawn_restart)
    app._osd = None
    app._busy.set()
    app._cuda_lost = asr.CUDA_LOST_MESSAGE

    app._restart_app()

    assert spawned == [True]


# ------------------------------------------------------------------ model lifetime
# The policy (config.py's MODEL_POLICY, settings.json's `model_policy`) decides how long
# the model stays in VRAM: "always" preloads and keeps it, "cached" loads on demand and
# drops it after `model_idle_min`, "per_dictation" drops it as soon as the text is
# pasted. What a load and an unload actually cost was measured before any of this was
# built -- 2.4-2.7 s and 0.04 s on the reference RTX 5080, giving 3104 of 3239 MiB back;
# see asr.Engine.unload()'s docstring and CLAUDE.md's "The model does not have to stay in
# VRAM".
@pytest.fixture
def lazy_app(tmp_path, monkeypatch) -> App:
    """An app with a scratch settings.json and a fake engine that counts loads and
    unloads -- nothing here touches CUDA."""
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    app = App()
    app._osd = None
    app._engine = _FakeEngine()
    return app


def test_a_resident_model_is_not_loaded_again(lazy_app: App) -> None:
    assert lazy_app._ensure_model() is True
    assert lazy_app._engine.loads == 0


def test_a_dictation_loads_the_model_on_demand(lazy_app: App) -> None:
    """"cached"/"per_dictation" have no startup preload at all, so the worker thread is
    where the load happens -- and it must happen, or the audio has nothing to decode
    with."""
    lazy_app._engine.ready = False
    assert lazy_app._ensure_model() is True
    assert lazy_app._engine.loads == 1
    assert lazy_app._model_ready.is_set()


def test_a_dictation_during_the_startup_preload_waits_instead_of_loading_a_second_copy(
    lazy_app: App,
) -> None:
    """Two copies of large-v3 in VRAM to answer one dictation is the failure this
    branch exists to prevent."""
    lazy_app._engine.ready = False
    lazy_app._preloading.set()

    def finish_the_preload() -> None:
        lazy_app._engine.ready = True
        lazy_app._model_ready.set()

    threading.Timer(0.05, finish_the_preload).start()
    assert lazy_app._ensure_model() is True
    assert lazy_app._engine.loads == 0, "it waited for the loader thread, it did not load"


def test_a_lazy_load_does_not_warm_up(lazy_app: App) -> None:
    """Measured, not assumed: on a fresh process load + warm-up + decode of a 36.7 s clip
    was 2.74 + 0.50 + 2.61 s against 2.72 + 2.73 s for load + decode alone -- the warm-up
    does not make the first decode cheaper, it only moves the cost in front of someone
    who is waiting for their own words. See WARMUP in config.py."""
    lazy_app._engine.ready = False
    lazy_app._engine.warm_up = lambda: pytest.fail("a lazy load must not warm up")
    lazy_app._ensure_model()


# The load moved from key-up to key-down (2026-09-07): a load is 2.4-2.7 s and a typical
# dictation is longer, so overlapping the two takes the wait out of the common case
# instead of shortening it. What these pin is that the overlap costs nothing else -- the
# OSD live line, the recorder stopping on release, and the review window fallback all
# have to behave exactly as they did.
def _settled(app: App, timeout: float = 5.0) -> bool:
    """Wait for whichever loader thread is running to reach its `finally`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not app._preloading.is_set():
            return True
        time.sleep(0.01)
    return False


def test_key_down_starts_the_load_before_the_key_is_released(lazy_app: App) -> None:
    lazy_app._engine.ready = False

    lazy_app._begin_model_load()

    assert lazy_app._model_ready.wait(5.0), "the loader thread never finished"
    assert lazy_app._engine.loads == 1
    assert lazy_app._engine.ready is True


def test_key_down_does_not_reload_a_model_that_is_already_resident(lazy_app: App) -> None:
    lazy_app._begin_model_load()
    assert lazy_app._engine.loads == 0


def test_key_down_does_not_start_a_second_load_alongside_one_in_flight(
    lazy_app: App,
) -> None:
    """Two copies of large-v3 in VRAM for one dictation, which is what the guard in
    `_ensure_model` already exists to prevent -- the key-down path needs the same one."""
    lazy_app._engine.ready = False
    lazy_app._preloading.set()

    lazy_app._begin_model_load()

    assert lazy_app._engine.loads == 0


def test_the_key_down_load_says_nothing_on_the_osd(lazy_app: App) -> None:
    """The regression this would be: `_status()` is an ordinary `show()`, and an ordinary
    show cancels live mode -- so a chatty loader would replace the elapsed counter and
    level bar with a line about an internal detail, mid-dictation."""
    lazy_app._engine.ready = False
    lazy_app._osd = MagicMock()

    lazy_app._begin_model_load()
    assert lazy_app._model_ready.wait(5.0)

    lazy_app._osd.show.assert_not_called()


def test_the_key_down_load_does_not_warm_up(lazy_app: App) -> None:
    """Same measurement as the on-demand load: the warm-up does not make the first decode
    cheaper, it only moves the cost in front of someone. Here it would also delay
    `_model_ready` for a dictation that may end at any moment."""
    lazy_app._engine.ready = False
    lazy_app._engine.warm_up = lambda: pytest.fail("the key-down load must not warm up")

    lazy_app._begin_model_load()

    assert lazy_app._model_ready.wait(5.0)


def test_a_failed_key_down_load_says_so_at_once(lazy_app: App) -> None:
    """The inverse of the test this replaced, and the reason it was replaced is a real
    loss on 2026-09-09.

    This used to assert *silence*, on the reasoning that `_ensure_model` reports the same
    failure at key-up and two banners for one problem is one too many. What that missed:
    the two are as far apart as the rest of the recording. The load failed 1.9 s in, the
    app said nothing, and the owner went on dictating for 55 more seconds into a process
    that already knew it could not transcribe a word. The first banner is the only one
    that can stop somebody talking.

    `timeout_ms=0` is part of the contract, not incidental: the news stays true for the
    rest of the recording, so it has to stay on screen for the rest of the recording.
    """
    lazy_app._engine.ready = False

    def boom() -> float:
        raise RuntimeError("no CUDA")

    lazy_app._engine.load = boom
    lazy_app._osd = MagicMock()

    lazy_app._begin_model_load()

    assert _settled(lazy_app), "the loader thread never cleared _preloading"
    lazy_app._osd.show.assert_called_once()
    message, timeout = lazy_app._osd.show.call_args.args
    assert "no CUDA" in message
    assert timeout == 0, "the banner must outlive the rest of the recording"
    assert lazy_app._osd.show.call_args.kwargs["error"] is True


def test_the_live_recording_line_goes_up_before_the_load_can_fail(
    lazy_app: App, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ordering that makes the banner above reliable. `_status()` is an ordinary
    `show()` and an ordinary show cancels live mode, so a load that failed before
    `show_live()` had its banner painted over by the recording line. Both calls are
    non-blocking, so putting `_begin_model_load()` second costs microseconds of overlap
    and removes the race entirely.

    Asserted on the order of the OSD calls rather than by trying to win a race.
    """
    calls: list[str] = []
    osd = MagicMock()
    osd.show_live.side_effect = lambda *a, **k: calls.append("show_live")
    osd.show.side_effect = lambda *a, **k: calls.append("show")
    lazy_app._osd = osd
    lazy_app._engine.ready = False
    monkeypatch.setattr(lazy_app._recorder, "start", lambda: None)
    monkeypatch.setattr(lazy_app, "_sync_mic", lambda: None)

    def boom() -> float:
        raise RuntimeError("no CUDA")

    lazy_app._engine.load = boom
    lazy_app._start_recording()

    assert _settled(lazy_app), "the loader thread never cleared _preloading"
    assert calls[0] == "show_live", f"the recording line must be up first, got {calls}"
    assert "show" in calls, "the failed load must still report itself"


def test_a_failed_load_releases_a_dictation_already_waiting_on_it(lazy_app: App) -> None:
    """The deadlock this replaced, and the reason the wait polls `_preloading` instead of
    blocking on `_model_ready` alone: `_model_ready` is only set on *success*, so a failed
    load left a worker already inside that wait blocked for the life of the process. It
    was near-unreachable while the only load was at startup; a key-down load makes it a
    plain race on every dictation.

    Run in a thread with a deadline, so the bug shows up as a failure rather than as a
    hung test run.
    """
    lazy_app._engine.ready = False
    started = threading.Event()

    def slow_and_doomed() -> float:
        started.set()
        time.sleep(0.2)
        raise RuntimeError("no CUDA")

    lazy_app._engine.load = slow_and_doomed
    lazy_app._begin_model_load()
    assert started.wait(5.0)

    outcome: list[bool] = []
    waiter = threading.Thread(target=lambda: outcome.append(lazy_app._ensure_model()))
    waiter.start()
    waiter.join(10.0)

    assert not waiter.is_alive(), "the worker is stuck waiting for a load that failed"
    assert outcome == [False], "a failed load has to come back as no-model, not as True"


def test_a_dictation_that_outlives_the_load_never_waits_at_all(lazy_app: App) -> None:
    """The whole point of moving the load to key-down: by key-up it is already resident,
    so `_ensure_model` returns on its first line and loads nothing itself."""
    lazy_app._engine.ready = False
    lazy_app._begin_model_load()
    assert lazy_app._model_ready.wait(5.0)
    loads_after_the_keydown = lazy_app._engine.loads

    assert lazy_app._ensure_model() is True
    assert lazy_app._engine.loads == loads_after_the_keydown


def test_start_recording_begins_the_load(app: App, monkeypatch) -> None:
    """Wired into the real key-down path, not merely callable on its own."""
    _quiet_start(app, monkeypatch, _ScriptedLevels([_SPEECH]))
    app._osd = MagicMock()
    began = []
    monkeypatch.setattr(app, "_begin_model_load", lambda: began.append(True))

    app._start_recording()

    assert began == [True]


def test_start_recording_does_not_load_when_the_device_failed_to_open(
    app: App, monkeypatch,
) -> None:
    """3 GB into VRAM for a dictation that is not happening."""
    _quiet_start(app, monkeypatch, _ScriptedLevels([_SPEECH]))
    app._osd = MagicMock()

    def no_device() -> None:
        raise RuntimeError("no device")

    app._recorder.start = no_device
    began = []
    monkeypatch.setattr(app, "_begin_model_load", lambda: began.append(True))

    app._start_recording()

    assert began == []


def test_a_key_down_load_does_not_make_the_review_window_load_its_own_copy(
    app: App,
) -> None:
    """`_preloading` is now set for 2.4-2.7 s of every dictation, so the review-IPC
    decline had to narrow to the startup preload specifically. Declining here would send
    the review window off to load the second copy of large-v3 this path avoids."""
    app._engine = _FakeReviewEngine()
    app._engine.ready = False
    app._preloading.set()  # a key-down load, not the startup one

    outcome = {}

    def call_from_accept_thread() -> None:
        outcome["r"] = app._handle_review_decode(np.zeros(10, dtype=np.float32), {})

    caller = threading.Thread(target=call_from_accept_thread)
    caller.start()
    try:
        assert app._actions.get(timeout=5.0) == app_module._ACTION_REVIEW_DECODE
    finally:
        app._engine.ready = True
        app._run_review_decode()
        caller.join(5.0)

    assert outcome["r"]["ok"] is True


def test_the_idle_clock_starts_at_now_not_at_zero(lazy_app: App) -> None:
    """time.monotonic() is time since boot on Windows, so a 0.0 here would read as
    "idle for days" the instant a model appeared and unload it immediately."""
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    assert lazy_app._model_is_idle() is False


@pytest.mark.parametrize("elapsed_min,expected", [
    (0, False), (14.9, False), (15.0, True), (60, True),
])
def test_the_idle_watchdog_waits_the_configured_minutes(
    lazy_app: App, elapsed_min, expected,
) -> None:
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    lazy_app._model_used = 1000.0
    assert lazy_app._model_is_idle(1000.0 + elapsed_min * 60) is expected


def test_a_shorter_idle_timeout_is_honoured_live(lazy_app: App) -> None:
    """Read fresh on every tick, so editing settings.json does not need a restart."""
    settings.set_model_override(model_policy="cached", model_idle_min=1)
    lazy_app._model_used = 1000.0
    assert lazy_app._model_is_idle(1000.0 + 90) is True


@pytest.mark.parametrize("policy", ["always", "per_dictation"])
def test_only_cached_has_an_idle_timeout(lazy_app: App, policy) -> None:
    """"always" never drops it, and "per_dictation" has already dropped it by the time
    any idle stretch could begin -- so neither has anything for the watchdog to do."""
    settings.set_model_override(model_policy=policy)
    lazy_app._model_used = 1000.0
    assert lazy_app._model_is_idle(1000.0 + 86400) is False


def test_an_unloaded_model_is_never_idle(lazy_app: App) -> None:
    """The cheap check, and the one that keeps the usual tick from opening settings.json
    at all on a machine that is not dictating."""
    lazy_app._engine.ready = False
    lazy_app._model_used = 1000.0
    assert lazy_app._model_is_idle(1000.0 + 86400) is False


@pytest.mark.parametrize("state", ["_recording", "_busy"])
def test_a_dictation_in_progress_is_never_idle(lazy_app: App, state) -> None:
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    lazy_app._model_used = 1000.0
    if state == "_recording":
        lazy_app._recording = True
    else:
        lazy_app._busy.set()
    assert lazy_app._model_is_idle(1000.0 + 86400) is False


def test_unloading_drops_the_model_and_clears_ready(lazy_app: App) -> None:
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    lazy_app._model_used = time.monotonic() - 86400
    lazy_app._model_ready.set()
    lazy_app._unload_model()
    assert lazy_app._engine.unloads == 1
    assert lazy_app._engine.ready is False
    assert not lazy_app._model_ready.is_set()


def test_a_policy_changed_to_always_wins_over_a_queued_unload(lazy_app: App) -> None:
    """Minutes pass between the watchdog tick that queued the unload and the worker
    reaching it, and an "always" that arrived in settings.json meanwhile has to win."""
    settings.set_model_override(model_policy="always")
    lazy_app._model_used = time.monotonic() - 86400
    lazy_app._unload_model()
    assert lazy_app._engine.unloads == 0
    assert lazy_app._engine.ready is True


def test_a_model_used_since_the_tick_survives_the_queued_unload(lazy_app: App) -> None:
    """The worker re-asks the whole idle question, not just the policy. The old version
    only re-read the policy, so an unload queued a moment before a key-down landed
    *between* key-down and key-up -- the worker is idle there, the recorder is not -- and
    dropped a model that key-up then reloaded."""
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    lazy_app._model_used = time.monotonic() - 86400
    lazy_app._touch_model()  # a dictation, between the tick and the worker
    lazy_app._unload_model()
    assert lazy_app._engine.unloads == 0


@pytest.mark.parametrize("state", ["_recording", "_busy"])
def test_a_queued_unload_is_dropped_if_a_dictation_started(lazy_app: App, state) -> None:
    """The half the clock cannot see: a key-down that finds Whisper already loaded never
    touches its idle clock, so only `_recording`/`_busy` can say that the model is about
    to be needed."""
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    lazy_app._model_used = time.monotonic() - 86400
    if state == "_recording":
        lazy_app._recording = True
    else:
        lazy_app._busy.set()
    lazy_app._unload_model()
    assert lazy_app._engine.unloads == 0


def test_unloading_an_already_unloaded_model_does_nothing(lazy_app: App) -> None:
    lazy_app._engine.ready = False
    lazy_app._unload_model()
    assert lazy_app._engine.unloads == 0


def test_the_worker_thread_is_what_performs_the_unload(lazy_app: App) -> None:
    """The safety property: the watchdog only *queues* `_ACTION_UNLOAD_MODEL`, and the
    worker -- the one thread that ever calls Engine.transcribe() -- is what runs it, so
    an unload cannot land in the middle of a decode."""
    settings.set_model_override(model_policy="cached", model_idle_min=15)
    lazy_app._model_used = time.monotonic() - 86400
    threading.Thread(target=lazy_app._worker, name="worker", daemon=True).start()
    lazy_app._actions.put_nowait(app_module._ACTION_UNLOAD_MODEL)
    deadline = time.monotonic() + 5.0
    while lazy_app._engine.unloads == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert lazy_app._engine.unloads == 1


@pytest.mark.parametrize("policy,unloads", [
    ("always", 0), ("cached", 0), ("per_dictation", 1),
])
def test_only_per_dictation_releases_the_model_after_a_dictation(
    lazy_app: App, policy, unloads,
) -> None:
    settings.set_model_override(model_policy=policy)
    lazy_app._release_model_if_per_dictation()
    assert lazy_app._engine.unloads == unloads


def test_a_failed_unload_never_costs_a_dictation(lazy_app: App) -> None:
    """`Engine.unload()` does not raise, but the wrapper does not rely on that: the text
    is already in the target window by the time this runs."""
    settings.set_model_override(model_policy="per_dictation")

    def boom() -> bool:
        raise RuntimeError("cuda went away")

    lazy_app._engine.unload = boom
    lazy_app._release_model_if_per_dictation()  # must not raise


def test_the_model_is_released_after_the_paste_not_before_it(
    tmp_path, monkeypatch,
) -> None:
    """The ordering that matters under "per_dictation": the paste is the only part of a
    dictation anyone is waiting on, so even 0.04 s does not belong in front of it."""
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(cfg, "TAIL_MS", 0)
    monkeypatch.setattr(cfg, "PAUSE_MEDIA", False)
    order = []
    monkeypatch.setattr(paste, "deliver",
                        lambda text, target: (order.append("paste"), paste.Outcome.OK)[1])
    app = App()
    app._osd = None
    app._engine = _FakeEngine()
    unload = app._engine.unload
    app._engine.unload = lambda: (order.append("unload"), unload())[1]
    settings.set_model_override(model_policy="per_dictation")
    recorder_stub = MagicMock()
    recorder_stub.stop.return_value = np.ones(16000, dtype=np.float32)
    app._recorder = recorder_stub
    app._recording = True
    app._rec_started = time.monotonic() - 1.0

    app._finish_recording()

    assert order == ["paste", "unload"]


# ------------------------------------------------------------------ the idle watchdog thread
def test_the_watchdog_calls_back_when_it_sees_an_idle_model() -> None:
    fired = threading.Event()
    watchdog = app_module._IdleUnloader(0.01, lambda: True, fired.set)
    try:
        assert fired.wait(5.0)
    finally:
        watchdog.stop()


def test_the_watchdog_does_not_call_back_while_the_model_is_in_use() -> None:
    calls = []
    watchdog = app_module._IdleUnloader(0.01, lambda: False, lambda: calls.append(1))
    try:
        time.sleep(0.1)
    finally:
        watchdog.stop()
    assert calls == []


def test_a_tick_that_raises_does_not_kill_the_watchdog(caplog) -> None:
    """An idle model left resident costs VRAM; a dead watchdog thread costs it for the
    rest of the session."""
    ticks = []

    def flaky() -> bool:
        ticks.append(1)
        if len(ticks) == 1:
            raise RuntimeError("settings.json vanished")
        return False

    with caplog.at_level(logging.ERROR):
        watchdog = app_module._IdleUnloader(0.01, flaky, lambda: None)
        try:
            deadline = time.monotonic() + 5.0
            while len(ticks) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            watchdog.stop()
    assert len(ticks) >= 3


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


# --------------------------------------------- the input that is quiet but not silent
# 2026-08-31. `_HUM` is the measured shape of logs/raw_captures/ptt_20260831_100154_1: a
# Bluetooth speaker's microphone endpoint delivering a flat 59 Hz mains floor and no voice
# at all, twelve seconds of it. rms 0.004 is 20x cfg.MIN_RMS, so every one of those ticks
# cleared SilenceTracker's run and the recording drew no warning whatsoever.
_HUM = (0.004, 0.044)

# `_DEAD_QUIET` is the measured shape of logs/raw_captures/ptt_20260903_101314_8 -- 5.5 s
# that produced no transcript at all, loudest 100 ms window rms 0.00191, peak 0.00650. It
# replaced `_HUM` in the tests below on 2026-09-07, when MIN_SPEECH_RMS was corrected
# from 0.01 to 0.002 (a unit mismatch -- see that constant, and
# tests/test_recorder_level.py for the measurement). `_HUM`'s own rms of 0.004 now reads
# as *loud*, so the hum case is no longer covered; that loss is deliberate and has a test
# of its own below rather than being hidden by lowering this fixture to suit.
_DEAD_QUIET = (0.0019, 0.0065)


def test_rec_frame_warns_about_an_input_that_never_reaches_speech_level(app: App) -> None:
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_DEAD_QUIET] * 200)
    app._rec_started = 0.0

    assert app._rec_frame(now=0.0)[3] is False, "it must not fire before the window"
    assert app._rec_frame(now=window - 0.1)[3] is False
    label, _value, progress, alert = app._rec_frame(now=window)
    assert alert is True
    assert label == app_module._REC_LABEL_SILENT
    # The bar is drawn and non-zero -- that is exactly why this case needed a warning of
    # its own: there *is* a level, it is just not a level anybody is talking at.
    assert 0.0 < progress < 0.5
    assert app._rec_frame(now=window + 7.0)[3] is True, "it must stay up while it lasts"


def test_rec_frame_does_not_warn_about_a_pause_after_real_speech(app: App) -> None:
    """The reason the second tracker latches instead of sliding. Four sliding-window
    candidates were backtested over the archive and every one of them tripped here,
    because a pause in a real dictation *is* just the noise floor -- see BACKLOG item
    12."""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_SPEECH] + [_DEAD_QUIET] * 400)
    app._rec_started = 0.0

    app._rec_frame(now=0.0)                       # one loud tick, then quiet for a minute
    assert app._rec_frame(now=window + 1)[3] is False
    assert app._rec_frame(now=60.0)[3] is False


def test_rec_frame_still_warns_when_the_input_dies_mid_recording(app: App) -> None:
    """What the latching rule alone cannot see, and why SilenceTracker is kept rather
    than replaced: speech has already cleared the latch, so only the sliding
    below-MIN_RMS rule is left to notice the device going away."""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_SPEECH] + [_SILENT] * 400)
    app._rec_started = 0.0

    app._rec_frame(now=0.0)
    assert app._rec_frame(now=1.0)[3] is False
    assert app._rec_frame(now=1.0 + window)[3] is True


def test_the_log_says_which_of_the_two_rules_fired(app: App, caplog) -> None:
    """They mean different things about the device -- "it went quiet" against "it was
    never carrying you" -- and the log line is the whole post-mortem trail."""
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_DEAD_QUIET] * 200)
    app._rec_started = 0.0

    with caplog.at_level(logging.WARNING, logger="pushtotalk"):
        app._rec_frame(now=0.0)
        app._rec_frame(now=window)

    line = " | ".join(r.getMessage() for r in caplog.records)
    assert "speech level" in line
    assert str(cfg.MIN_SPEECH_RMS) in line


def test_a_new_recording_forgets_the_previous_one_s_speech(app: App, monkeypatch) -> None:
    """The latch is per recording. If it survived into the next one, a session that had
    ever produced speech would never warn again."""
    window = cfg.SILENCE_WARNING_MS / 1000
    _quiet_start(app, monkeypatch, _ScriptedLevels([_SPEECH] + [_DEAD_QUIET] * 400))
    app._osd = MagicMock()
    app._start_recording()
    app._rec_started = 0.0
    app._rec_frame(now=0.0)
    assert app._rec_frame(now=window + 1)[3] is False, "the first recording had speech"

    _quiet_start(app, monkeypatch, _ScriptedLevels([_DEAD_QUIET] * 400))
    app._recording = False
    app._start_recording()
    app._rec_started = 0.0
    app._rec_frame(now=0.0)
    assert app._rec_frame(now=window)[3] is True


def test_the_mains_hum_case_is_no_longer_covered_and_that_is_on_the_record(
    app: App,
) -> None:
    """Ground lost by the 2026-09-07 threshold correction, written down rather than
    quietly dropped.

    `_HUM` is the input this whole check was built for, and at the corrected threshold it
    reads as loud: its loudest window RMS is -48 dBFS against real speech that goes down
    to -49.2 dBFS in the archive. No RMS threshold separates the two -- at the 0.007 that
    would catch it, 13% of real archived dictations false-positive. A spectral rule could
    (that capture had nine times as much energy below 300 Hz as in the whole speech band)
    and is not built; see BACKLOG item 12.

    If this test ever starts failing because the hum *is* warned about again, the
    false-positive sweep in tests/test_recorder_level.py is the thing to re-run.
    """
    window = cfg.SILENCE_WARNING_MS / 1000
    app._recorder = _ScriptedLevels([_HUM] * 200)
    app._rec_started = 0.0

    app._rec_frame(now=0.0)

    assert app._rec_frame(now=window + 7.0)[3] is False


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


# ------------------------------------------------------------------ the tray build line
# Built with `App.__new__`, not `App()`: `_build_line` needs two attributes and nothing
# else, while a real App holds a thread pool, a recorder and a media controller. Three
# more of those in one session was enough to make the paste tests' own window creation
# fall over.
def _line_for(age_seconds: float) -> str:
    app = App.__new__(App)
    app._app_started = time.time() - age_seconds
    return app._build_line()


def test_build_line_reports_the_version_and_how_long_this_run_has_been_up() -> None:
    """The half that answers "is this the instance I restarted a minute ago?". The build
    alone cannot: it is identical across every restart of the same commit, which is how
    it first read as a stamp that never updates."""
    from pushtotalk.version import describe

    line = _line_for(11520)
    assert describe().short() in line
    assert "running 3h 12m" in line
    assert "(since " in line


def test_build_line_moves_as_the_run_ages() -> None:
    """It is passed to the tray as a callable for exactly this reason -- the menu is
    built once and shown for the life of the app."""
    assert _line_for(60) != _line_for(7200)


def test_app_started_is_wall_clock_so_the_line_can_print_a_time_of_day(app: App) -> None:
    assert abs(app._app_started - time.time()) < 5


# ------------------------------------------------------------------ the update check
# Detection lives in updater.py and is tested there (tests/test_updater.py). What is
# tested here is only the app's half: the indications built from one immutable Status,
# the tray action's refusals, and a watchdog thread that in this suite never runs git and
# never opens a socket.
#
# Everything here speaks the *commit* vocabulary, because that is what a checkout gets --
# "3 commits behind origin/main", not "v1.3.0 is out". The release wording is only
# reachable by an install with no `.git`, and has one test of its own below.
def _git_state(**kwargs) -> updater.GitState:
    defaults = dict(repo=True, branch="main", upstream="origin/main")
    defaults.update(kwargs)
    return updater.GitState(**defaults)


def _status(verdict: str = updater.UPDATE_AVAILABLE, behind: int = 3,
            build: str = "b417c76-dirty", oid: str = "1a2b3c4"):
    return updater.Status(verdict, build, f"{behind} commits behind origin/main",
                          updater.FROM_GIT, behind=behind, branch="main",
                          upstream="origin/main", upstream_oid=oid)


def test_the_tooltip_says_nothing_about_updates_when_there_are_none(app: App) -> None:
    assert app._tooltip("idle") == "PushToTalk — idle"
    for verdict in (updater.UP_TO_DATE, updater.AHEAD, updater.DIVERGED,
                    updater.UNKNOWN):
        app._update = _status(verdict)
        assert app._tooltip("idle") == "PushToTalk — idle", verdict


def test_the_tooltip_carries_the_news_without_displacing_the_state(app: App) -> None:
    """The state is what someone hovering the icon mid-dictation is looking for, so the
    news is a suffix and never a replacement."""
    app._update = _status()
    tooltip = app._tooltip("recording")
    assert tooltip.startswith("PushToTalk — recording")
    assert "3 commits behind origin/main" in tooltip
    # Windows truncates the tooltip at 127 characters; the whole line fits with room.
    assert len(tooltip) < 127


def test_the_menu_line_is_neutral_until_there_is_news(app: App) -> None:
    """It cannot be absent -- the menu is built once for the life of the app -- so what
    changes is the text and whether it is clickable. And the three states a development
    machine is normally in are all "no new version" here: ahead, diverged and up to date
    with local edits."""
    assert app._update_line() == "No new version"
    assert app._update_available() is False
    for verdict in (updater.UP_TO_DATE, updater.AHEAD, updater.DIVERGED,
                    updater.UNKNOWN):
        app._update = _status(verdict)
        assert app._update_line() == "No new version", verdict
        assert app._update_available() is False, verdict


def test_the_menu_line_says_how_far_behind_when_there_is_news(app: App) -> None:
    """And it reads as an action, because clicking it is one."""
    app._update = _status()
    assert app._update_line() == "Update — 3 commits behind origin/main"
    assert app._update_available() is True
    app._update = _status(behind=1)
    assert app._update_line() == "Update — 1 commit behind origin/main"


def test_publishing_an_answer_badges_the_tray_and_rewrites_the_tooltip(app: App) -> None:
    app._tray = MagicMock()
    app._tray_status = "idle"
    app._publish_update(_status())
    app._tray.set_update.assert_called_once_with(True)
    tooltip = app._tray.set_status.call_args.args[0]
    assert "3 commits behind origin/main" in tooltip


def test_publishing_leaves_the_tooltip_alone_while_recording(app: App) -> None:
    """`_TrayTicker` owns the tooltip for those seconds and rewrites it every second;
    writing "PushToTalk - recording" from here, without the elapsed time, would make it
    flicker backwards."""
    app._tray = MagicMock()
    app._recording = True
    app._publish_update(_status())
    app._tray.set_update.assert_called_once_with(True)
    app._tray.set_status.assert_not_called()


def test_publishing_with_no_tray_yet_does_not_raise(app: App) -> None:
    app._tray = None
    app._publish_update(_status())
    assert app._update is not None


def test_the_banner_goes_up_once_when_nothing_is_in_flight(app: App, monkeypatch) -> None:
    shown = []
    monkeypatch.setattr(app, "_status",
                        lambda msg, timeout=1500, **kw: shown.append((msg, timeout, kw)))
    assert app._announce_update(_status()) is True
    message, timeout, kwargs = shown[0]
    assert "3 commits behind origin/main" in message
    # And it says where the button is, since the news is only useful with the action.
    assert "tray menu" in message
    assert timeout == cfg.UPDATE_BANNER_MS
    # Not the red banner: that is measured to be loud for failures, and a newer commit
    # existing is not one -- spending it here would make it mean less the next time
    # capture dies (CLAUDE.md's alert decision).
    assert not kwargs.get("error")


@pytest.mark.parametrize("state", ["_recording", "_busy"])
def test_the_banner_never_lands_on_top_of_a_dictation(app: App, monkeypatch,
                                                      state) -> None:
    """The OSD is the recording line, then the progress bar, then the paste result. None
    of them may be replaced by news that will still be true in ten minutes."""
    shown = []
    monkeypatch.setattr(app, "_status", lambda *a, **kw: shown.append(a))
    if state == "_recording":
        app._recording = True
    else:
        app._busy.set()
    assert app._announce_update(_status()) is False
    assert shown == []


# ---------------------------------------------------------- the Update action (the click)
@pytest.fixture
def clicking(app: App, monkeypatch):
    """The tray click, with everything it could reach faked out.

    `spawn_apply` is the one that matters: a test that let it through would start a real
    update of the owner's checkout. It is replaced by a recorder, and several tests below
    assert it was *not* called.
    """
    shown: list[tuple[str, dict]] = []
    spawns: list[bool] = []
    opened: list[str] = []
    monkeypatch.setattr(app, "_status",
                        lambda msg, timeout=1500, **kw: shown.append((msg, kw)))
    monkeypatch.setattr(updater, "spawn_apply",
                        lambda **kw: (spawns.append(True), (True, "updating in a new "
                                                            "window"))[1])
    monkeypatch.setattr(app_module.os, "startfile", opened.append)
    monkeypatch.setattr(updater, "is_git_checkout", lambda root=None: True)
    return shown, spawns, opened


def test_the_click_spawns_a_separate_process_and_returns(app: App, monkeypatch,
                                                          clicking) -> None:
    """The running instance cannot update itself: its own venv is in use and it is about
    to be stopped by the updater. So the click starts a process and comes straight back
    to the action loop."""
    shown, spawns, _opened = clicking
    monkeypatch.setattr(updater, "git_state", lambda root=None: _git_state(behind=3))
    monkeypatch.setattr(updater, "blockers", lambda state, which=None: [])
    app._show_update()
    assert spawns == [True]
    assert "updating in a new window" in shown[0][0]
    assert not shown[0][1].get("error")


@pytest.mark.parametrize("state", ["_recording", "_busy"])
def test_the_click_is_refused_while_a_dictation_is_in_flight(app: App, clicking,
                                                             state) -> None:
    """An update stops the app. Doing that mid-word would lose the dictation, and
    queueing it would mean the app vanishing some seconds later for a reason the person
    had stopped connecting to their click."""
    shown, spawns, _opened = clicking
    if state == "_recording":
        app._recording = True
    else:
        app._busy.set()
    app._show_update()
    assert spawns == []
    assert "Not while dictating" in shown[0][0]
    assert shown[0][1]["error"] is True


@pytest.mark.parametrize(("state", "expected"), [
    (_git_state(behind=3, dirty=True), "uncommitted"),
    (_git_state(behind=3, ahead=2), "diverged"),
    (updater.GitState(repo=True, detached=True, oid="abc1234"), "detached"),
    (_git_state(branch="wip", upstream="", behind=0), "no upstream"),
])
def test_the_click_reports_the_blocker_and_stops_nothing(app: App, monkeypatch,
                                                          clicking, state,
                                                          expected) -> None:
    """The refusal is worked out **in this process** -- one 42 ms `git status` on the
    worker thread -- rather than by spawning a console that then refuses. On the owner's
    own machine a dirty tree is the common case, and a window appearing and closing is
    not an answer."""
    import shutil

    shown, spawns, _opened = clicking
    monkeypatch.setattr(updater, "git_state", lambda root=None: state)
    # So the answer is the git state's own and does not depend on whether the machine
    # running the suite happens to have uv on its PATH.
    monkeypatch.setattr(shutil, "which", lambda name: "C:/uv/uv.exe")
    app._show_update()
    assert spawns == [], "nothing may be started, so nothing can be stopped"
    message, kwargs = shown[0]
    assert message.startswith("Cannot update:")
    assert expected in message
    assert kwargs["error"] is True


def test_the_click_with_nothing_to_pull_says_which_way_round_it_is(app: App, monkeypatch,
                                                                    clicking) -> None:
    """Up to date, or ahead of the remote: a sentence rather than a spawn, and the
    sentence is `compare_commits`' own so the two cannot drift apart."""
    shown, spawns, _opened = clicking
    monkeypatch.setattr(updater, "git_state", lambda root=None: _git_state(ahead=2))
    monkeypatch.setattr(updater, "blockers", lambda state, which=None: [])
    app._show_update()
    assert spawns == []
    assert "nothing to pull" in shown[0][0]


def test_an_install_with_no_dot_git_opens_the_releases_page(app: App, monkeypatch,
                                                             clicking) -> None:
    """The owner's own call: an unpacked release zip has nothing to pull, so the honest
    action is a browser rather than a spawn that would refuse."""
    shown, spawns, opened = clicking
    monkeypatch.setattr(updater, "is_git_checkout", lambda root=None: False)
    app._show_update()
    assert spawns == []
    assert opened == [updater.releases_page()]
    assert cfg.UPDATE_REPO in shown[0][0]


def test_a_browser_that_will_not_open_is_logged_not_raised(app: App, monkeypatch,
                                                            clicking) -> None:
    shown, _spawns, _opened = clicking
    monkeypatch.setattr(updater, "is_git_checkout", lambda root=None: False)

    def explode(page):
        raise OSError("no association")

    monkeypatch.setattr(app_module.os, "startfile", explode)
    app._show_update()  # must not raise out of the worker thread's action loop
    assert shown


def test_a_spawn_that_fails_is_shown_as_an_error(app: App, monkeypatch,
                                                  clicking) -> None:
    shown, _spawns, _opened = clicking
    monkeypatch.setattr(updater, "git_state", lambda root=None: _git_state(behind=3))
    monkeypatch.setattr(updater, "blockers", lambda state, which=None: [])
    monkeypatch.setattr(updater, "spawn_apply",
                        lambda **kw: (False, "could not start the updater: nope"))
    app._show_update()
    assert shown[0][1]["error"] is True


def test_the_update_action_has_a_handler(app: App) -> None:
    """The tray item queues a string; an action with no handler is only a log warning at
    runtime, which is exactly the kind of thing a test should catch instead."""
    assert app_module._ACTION_UPDATE not in (HookListener.PTT_DOWN, HookListener.PTT_UP)
    app._actions.put(app_module._ACTION_UPDATE)
    assert app._actions.get_nowait() == app_module._ACTION_UPDATE


# ------------------------------------------------------- the update watchdog thread
class _FixedBuild:
    def __init__(self, version: str) -> None:
        self._version = version

    def short(self) -> str:
        return self._version


class _Remote:
    """A stand-in for the remote and for git, so the watchdog can be driven end to end.

    `git_state` and `fetch` are the module's only two impure entry points on this path,
    so replacing exactly those two lets `updater.check()` itself run for real -- state
    file, `is_due`, comparison, announcement bookkeeping and all -- with nothing at all
    reaching the network or the owner's repository.
    """

    def __init__(self) -> None:
        self.state = updater.GitState(repo=True, branch="main", upstream="origin/main",
                                      behind=3, upstream_oid="1a2b3c4")
        self.ok: tuple[bool, str] = (True, "")
        self.fetches = 0

    def fetch(self, root=None) -> tuple[bool, str]:
        self.fetches += 1
        return self.ok


@pytest.fixture
def watcher_env(tmp_path, monkeypatch):
    """A scratch state file and a scratch settings file -- neither the real
    logs/update_state.json nor the real settings.json may be touched -- plus a guarantee
    that nothing here opens a socket or runs git against this checkout."""
    monkeypatch.setattr(cfg, "UPDATE_STATE_FILE", str(tmp_path / "update_state.json"))
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(updater, "latest_release",
                        lambda *a, **kw: pytest.fail("the watchdog opened a socket"))
    monkeypatch.setattr(updater, "run_git",
                        lambda *a, **kw: pytest.fail("the watchdog ran real git"))
    monkeypatch.setattr(updater, "describe", lambda: _FixedBuild("b417c76-dirty"))
    remote = _Remote()
    monkeypatch.setattr(updater, "git_state", lambda root=None: remote.state)
    monkeypatch.setattr(updater, "fetch", remote.fetch)
    return remote


def _watcher(on_status, on_news, last=None):
    """A `_UpdateWatcher` with no thread and no sleeping.

    Built with `__new__` for the same reason `_build_line`'s tests are: starting the real
    thread would mean waiting out `UPDATE_FIRST_CHECK_SEC`, and the loop around the tick
    is the same `threading.Event`-as-sleep three other tickers here already use.
    """
    watcher = app_module._UpdateWatcher.__new__(app_module._UpdateWatcher)
    watcher._on_status = on_status
    watcher._on_news = on_news
    watcher._last = last
    return watcher


def test_a_due_check_fetches_publishes_and_announces(watcher_env, monkeypatch) -> None:
    statuses, news = [], []
    _watcher(statuses.append,
             lambda status: (news.append(status), True)[1])._tick_once()
    assert watcher_env.fetches == 1
    assert [s.behind for s in statuses] == [3]
    assert [s.news() for s in news] == ["3 commits behind origin/main"]
    # And it is recorded against the *commit*, so a restart does not announce it again.
    assert updater.read_state().announced == "1a2b3c4"


def test_a_check_that_is_not_due_fetches_nobody(watcher_env) -> None:
    """The reason the state file exists: an instance restarted six times in an afternoon
    fetches once (updater.is_due) -- a fetch is a network round trip and a write into
    `.git`."""
    updater.write_state(updater.State(checked_at=time.time()))
    _watcher(lambda status: None, lambda status: True)._tick_once()
    assert watcher_env.fetches == 0


def test_a_tick_that_is_not_due_still_re_reads_the_counts(watcher_env) -> None:
    """The half of the change that makes the four-hour clock affordable: counting is a
    local 42 ms `git status`, so a tick inside the window still shows the truth if the
    checkout was pulled or committed to by hand meanwhile."""
    updater.write_state(updater.State(checked_at=time.time()))
    statuses = []
    _watcher(statuses.append, lambda status: True)._tick_once()
    assert watcher_env.fetches == 0
    assert [s.behind for s in statuses] == [3]
    # Somebody pulls by hand; the next tick says so without fetching anything.
    watcher_env.state = updater.GitState(repo=True, branch="main",
                                         upstream="origin/main")
    _watcher(statuses.append, lambda status: True)._tick_once()
    assert statuses[-1].verdict == updater.UP_TO_DATE
    assert watcher_env.fetches == 0


def test_a_deferred_banner_is_offered_again_on_a_later_tick(watcher_env) -> None:
    """A banner refused because a dictation was in flight must not wait four hours for
    the next check to come round."""
    updater.write_state(updater.State(checked_at=time.time()))
    news = []
    _watcher(lambda status: None, lambda status: (news.append(status), True)[1],
             last=updater.cached_status())._tick_once()
    assert [s.news() for s in news] == ["3 commits behind origin/main"]
    assert watcher_env.fetches == 0


def test_a_refused_banner_is_not_recorded_as_announced(watcher_env) -> None:
    _watcher(lambda status: None, lambda status: False)._tick_once()
    assert updater.read_state().announced == ""


def test_an_announced_commit_is_not_announced_again(watcher_env) -> None:
    news = []
    watcher = _watcher(lambda status: None,
                       lambda status: (news.append(status), True)[1])
    watcher._tick_once()
    # A second due check, same answer -- one banner, not two.
    updater.write_state(replace(updater.read_state(), checked_at=0.0))
    watcher._tick_once()
    assert len(news) == 1
    # ...but newer commits are news again.
    watcher_env.state = replace(watcher_env.state, behind=5, upstream_oid="9f8e7d6")
    updater.write_state(replace(updater.read_state(), checked_at=0.0))
    watcher._tick_once()
    assert len(news) == 2


def test_a_failed_fetch_does_not_lose_what_is_already_known(watcher_env) -> None:
    """An offline machine keeps the badge it earned: the counts are still read out of
    `.git`, from whatever the last successful fetch left there."""
    watcher_env.ok = (False, "could not resolve host")
    statuses = []
    _watcher(statuses.append, lambda status: True)._tick_once()
    assert watcher_env.fetches == 1
    assert [s.behind for s in statuses] == [3]


def test_switching_the_check_off_clears_the_badge(watcher_env) -> None:
    """Off means off, including the indication: leaving a badge up would be indicating
    something the app is no longer allowed to verify."""
    settings.set_update_override(update_check=False)
    statuses = []
    _watcher(statuses.append, lambda status: True, last=_status())._tick_once()
    assert len(statuses) == 1 and not statuses[0].available
    assert watcher_env.fetches == 0


def test_switching_the_check_off_with_no_badge_up_publishes_nothing(
        watcher_env) -> None:
    settings.set_update_override(update_check=False)
    statuses = []
    _watcher(statuses.append, lambda status: True)._tick_once()
    assert statuses == []
    assert watcher_env.fetches == 0


def test_a_shorter_interval_makes_a_check_due_sooner(watcher_env) -> None:
    settings.set_update_override(update_check_hours=0.25)
    updater.write_state(updater.State(checked_at=time.time() - 20 * 60))
    statuses = []
    _watcher(statuses.append, lambda status: True)._tick_once()
    assert watcher_env.fetches == 1
    assert [s.behind for s in statuses] == [3]


def test_the_watchdog_publishes_before_any_network(watcher_env) -> None:
    """A restart must not lose the badge for up to four hours -- and on a checkout this
    first answer is not a cached guess but the current truth, read out of `.git`."""
    updater.write_state(updater.State(checked_at=time.time(), announced="1a2b3c4"))
    statuses, news = [], []
    watcher = _watcher(statuses.append,
                       lambda status: (news.append(status), True)[1])
    watcher._first_delay = 0.0
    watcher._tick = 3600.0
    watcher._stop = threading.Event()
    watcher._stop.set()  # so the loop returns straight after the initial publish
    watcher._run()
    assert [s.behind for s in statuses] == [3]
    assert watcher_env.fetches == 0
    # ...and it is memory rather than a discovery, so nothing is announced at startup.
    assert news == []


def test_a_tick_that_raises_does_not_kill_the_watchdog(caplog) -> None:
    """Same rule as the model-idle watchdog: a dead thread costs the badge forever, a tick
    that failed once costs nothing."""
    ticks = []

    def explode() -> None:
        ticks.append(1)
        raise RuntimeError("no network stack at all")

    watcher = _watcher(lambda status: None, lambda status: True)
    watcher._first_delay = 0.0
    watcher._tick = 0.01
    watcher._stop = threading.Event()
    watcher._tick_once = explode
    with caplog.at_level(logging.ERROR):
        thread = threading.Thread(target=watcher._run, daemon=True)
        thread.start()
        for _ in range(200):
            if len(ticks) >= 2:
                break
            time.sleep(0.01)
        watcher.stop()
        thread.join(timeout=2)
    assert len(ticks) >= 2, "the loop stopped after the first failure"
    assert "update check tick failed" in caplog.text


# ------------------------------------------------------------------ F2 arms the paste
# The repair loop: a dictation lands wrong, F2 re-selects exactly what was pasted in the
# window it went into and verifies it byte for byte, and the review window's Apply pastes
# a corrected version back over that selection. Everything here is the decision half --
# the keystrokes themselves are tests/test_paste.py's, against a real window.
def _arm_env(monkeypatch, *, foreground: int, alive: bool = True,
             copied: object = "", title: str = "Untitled - Notepad") -> dict:
    """Stub out everything `_arm_paste_target` touches on the far side of the fence, and
    record what it did. `copied` is what the verification Ctrl+C brings back."""
    calls: dict = {"select_back": [], "collapsed": 0, "copy_timeouts": []}
    monkeypatch.setattr(app_module.paste, "foreground_window", lambda: foreground)
    monkeypatch.setattr(app_module.W, "IsWindow", lambda hwnd: alive)
    monkeypatch.setattr(app_module.W, "window_title", lambda hwnd: title)
    monkeypatch.setattr(app_module.paste, "select_back",
                        lambda n: calls["select_back"].append(n))
    monkeypatch.setattr(app_module.paste, "copy_selection",
                        lambda timeout: (calls["copy_timeouts"].append(timeout), copied)[1])
    monkeypatch.setattr(app_module.paste, "collapse_selection",
                        lambda: calls.__setitem__("collapsed", calls["collapsed"] + 1))
    return calls


def _pasted(app: App, text: str = "продиктованный текст", hwnd: int = 4242,
            stem: str = "ptt_20260907_120000_1") -> None:
    app._remember_paste(text, hwnd, stem)


# ---- the pure decision
def test_nothing_pasted_yet_is_not_armed() -> None:
    assert app_module.arm_refusal(None, foreground=1, target_alive=True,
                                 max_chars=500) is not None


def test_an_empty_paste_is_not_armed() -> None:
    """There is nothing to select, and Shift+Left x 0 would verify against "" -- which
    an empty selection would match."""
    empty = app_module._Pasted(text="", hwnd=7, stem=None, at=0.0)
    assert app_module.arm_refusal(empty, foreground=7, target_alive=True,
                                 max_chars=500) is not None


def test_a_gone_target_window_is_not_armed() -> None:
    """Checked before a key is injected: that handle may belong to something else now."""
    last = app_module._Pasted(text="abc", hwnd=7, stem=None, at=0.0)
    reason = app_module.arm_refusal(last, foreground=7, target_alive=False,
                                    max_chars=500)
    assert reason is not None and "gone" in reason


def test_moved_focus_is_not_armed_because_the_keys_would_go_there_instead() -> None:
    """This is also what makes F2's *hide* safe: with the review window in front, the
    foreground window is not the paste target, so nothing is injected into "My text"."""
    last = app_module._Pasted(text="abc", hwnd=7, stem=None, at=0.0)
    reason = app_module.arm_refusal(last, foreground=9, target_alive=True,
                                    max_chars=500)
    assert reason is not None and "focus" in reason


def test_a_paste_over_the_ceiling_is_not_armed_and_the_reason_says_the_numbers() -> None:
    """A latency limit, not a correctness one -- see config.py's SELECT_BACK_MAX_CHARS."""
    last = app_module._Pasted(text="x" * 501, hwnd=7, stem=None, at=0.0)
    reason = app_module.arm_refusal(last, foreground=7, target_alive=True, max_chars=500)
    assert reason is not None and "501" in reason and "500" in reason


def test_a_fresh_paste_in_the_focused_target_may_be_armed() -> None:
    last = app_module._Pasted(text="x" * 500, hwnd=7, stem=None, at=0.0)
    assert app_module.arm_refusal(last, foreground=7, target_alive=True,
                                 max_chars=500) is None


def test_the_armed_payload_describes_what_apply_would_overwrite() -> None:
    """The review window has to be able to say *which* document and how much of it."""
    last = app_module._Pasted(text="hello", hwnd=7, stem="ptt_1", at=0.0)
    assert app_module.armed_payload(last, "Untitled - Notepad") == {
        "armed": True, "target_hwnd": 7, "target_title": "Untitled - Notepad",
        "chars": 5, "stem": "ptt_1"}


def test_the_unarmed_payload_carries_the_reason() -> None:
    assert app_module.unarmed_payload("focus has moved") == {
        "armed": False, "reason": "focus has moved"}


def test_the_copy_timeout_grows_with_the_selection() -> None:
    """The copy is queued behind 2N arrow keys, so a fixed timeout would report "nothing
    selected" for a long paste that was simply still being selected."""
    assert app_module.copy_timeout_for(0) == pytest.approx(
        cfg.SELECT_BACK_COPY_TIMEOUT_SEC)
    assert app_module.copy_timeout_for(500) > app_module.copy_timeout_for(100)


# ---- remembering the paste
def test_a_successful_dictation_becomes_the_thing_f2_goes_back_to(
        tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(paste, "deliver", lambda text, target: paste.Outcome.OK)
    app = App()
    app._osd = None
    app._model_ready.set()
    app._engine = _FakeEngine()
    app._target_hwnd = 4242

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)

    assert app._last_paste is not None
    assert app._last_paste.text == "hello world"
    assert app._last_paste.hwnd == 4242
    assert app._last_paste.stem.startswith("ptt_")
    # Nothing is armed until F2 has actually verified the selection.
    assert app._armed is None
    assert app._selection_standing is False


def test_a_dictation_left_on_the_clipboard_is_not_remembered(tmp_path, monkeypatch) -> None:
    """TARGET_GONE means the text is on the clipboard and in no window at all, so there
    is nothing for a later F2 to select."""
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(paste, "deliver",
                        lambda text, target: paste.Outcome.TARGET_GONE)
    app = App()
    app._osd = None
    app._model_ready.set()
    app._engine = _FakeEngine()

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)

    assert app._last_paste is None


def test_a_new_dictation_drops_whatever_f2_had_armed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(paste, "deliver", lambda text, target: paste.Outcome.OK)
    app = App()
    app._osd = None
    app._model_ready.set()
    app._engine = _FakeEngine()
    _pasted(app, "старый текст")
    app._armed = app._last_paste
    app._selection_standing = True

    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)

    assert app._armed is None and app._selection_standing is False


# ---- arming, and refusing to arm
def test_arming_leaves_the_selection_standing_when_it_matches(app: App, monkeypatch) -> None:
    """The owner's own description: press F2 and what was pasted is already selected."""
    _pasted(app, "продиктованный текст", hwnd=4242, stem="ptt_1")
    calls = _arm_env(monkeypatch, foreground=4242, copied="продиктованный текст")

    payload = app._arm_paste_target()

    assert payload["armed"] is True
    assert payload["chars"] == len("продиктованный текст")
    assert payload["target_hwnd"] == 4242
    assert payload["stem"] == "ptt_1"
    assert calls["select_back"] == [len("продиктованный текст")]
    assert calls["collapsed"] == 0, "a matching selection must be left standing"
    assert app._armed is app._last_paste
    assert app._selection_standing is True


def test_a_changed_target_collapses_the_selection_and_arms_nothing(
        app: App, monkeypatch) -> None:
    """The owner typed since, or a different control has focus. Guessing would mean Apply
    overwriting whatever happened to be selected."""
    _pasted(app, "продиктованный текст", hwnd=4242)
    calls = _arm_env(monkeypatch, foreground=4242, copied="что-то другое")
    shown = []
    monkeypatch.setattr(app, "_status", lambda msg, *a, **kw: shown.append(msg))

    payload = app._arm_paste_target()

    assert payload["armed"] is False
    assert calls["collapsed"] == 1
    assert app._armed is None and app._selection_standing is False
    assert shown, "a mismatch has to say so somewhere"


def test_nothing_selected_at_all_does_not_press_right_afterwards(
        app: App, monkeypatch) -> None:
    """`copy_selection` returning None means the caret is not in a text field, so there
    is no selection to collapse -- and a plain Right there would *move* the caret."""
    _pasted(app, "текст", hwnd=4242)
    calls = _arm_env(monkeypatch, foreground=4242, copied=None)
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    payload = app._arm_paste_target()

    assert payload == {"armed": False, "reason": "nothing was selected"}
    assert calls["collapsed"] == 0
    assert app._armed is None


def test_a_refusal_injects_no_keystrokes_at_all(app: App, monkeypatch) -> None:
    """Focus has moved: the keys would go to the wrong window, so none are sent."""
    _pasted(app, "текст", hwnd=4242)
    calls = _arm_env(monkeypatch, foreground=99, copied="текст")

    payload = app._arm_paste_target()

    assert payload["armed"] is False
    assert calls["select_back"] == []
    assert calls["copy_timeouts"] == []


def test_a_paste_over_the_ceiling_injects_nothing(app: App, monkeypatch) -> None:
    _pasted(app, "x" * (cfg.SELECT_BACK_MAX_CHARS + 1), hwnd=4242)
    calls = _arm_env(monkeypatch, foreground=4242, copied="x")

    payload = app._arm_paste_target()

    assert payload["armed"] is False
    assert calls["select_back"] == []


def test_a_failed_injection_is_reported_not_raised(app: App, monkeypatch) -> None:
    """SendInput can refuse (a UIPI boundary, a full input queue). F2 must still show the
    window."""
    _pasted(app, "текст", hwnd=4242)
    _arm_env(monkeypatch, foreground=4242, copied="текст")

    def refuse(_n):
        raise OSError("SendInput sent 0 of 12 events")

    monkeypatch.setattr(app_module.paste, "select_back", refuse)

    payload = app._arm_paste_target()  # must not raise

    assert payload["armed"] is False
    assert "SendInput" in payload["reason"]


def test_a_collapsed_selection_is_re_selected_rather_than_reported_as_missing(
        app: App, monkeypatch) -> None:
    """One click in the target window collapses the selection without telling us. F2
    should still find the paste, not make the owner press it twice."""
    _pasted(app, "продиктованный текст", hwnd=4242)
    app._armed = app._last_paste
    app._selection_standing = True          # ...but a click has since collapsed it
    calls = {"select_back": [], "collapsed": 0, "copy_timeouts": []}
    monkeypatch.setattr(app_module.paste, "foreground_window", lambda: 4242)
    monkeypatch.setattr(app_module.W, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(app_module.W, "window_title", lambda hwnd: "Notepad")
    monkeypatch.setattr(app_module.paste, "select_back",
                        lambda n: calls["select_back"].append(n))
    # Nothing selected on the first (copy-only) attempt; the real text on the second.
    answers = [None, "продиктованный текст"]
    monkeypatch.setattr(app_module.paste, "copy_selection",
                        lambda timeout: answers.pop(0))
    monkeypatch.setattr(app_module.paste, "collapse_selection",
                        lambda: calls.__setitem__("collapsed", calls["collapsed"] + 1))

    payload = app._arm_paste_target()

    assert payload["armed"] is True
    assert calls["select_back"] == [len("продиктованный текст")]
    assert calls["collapsed"] == 0
    assert app._selection_standing is True


def test_the_retry_does_not_run_twice(app: App, monkeypatch) -> None:
    """With nothing standing to begin with, a mismatch is a mismatch -- re-selecting
    again from the same caret would only select the same characters."""
    _pasted(app, "текст", hwnd=4242)
    calls = _arm_env(monkeypatch, foreground=4242, copied="совсем другое")
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    payload = app._arm_paste_target()

    assert payload["armed"] is False
    assert calls["select_back"] == [len("текст")]
    assert calls["collapsed"] == 1


def test_a_clipboard_held_by_another_app_does_not_stop_f2(app: App, monkeypatch) -> None:
    """`paste.ClipboardBusy` is a RuntimeError, not an OSError -- and F2 still has a
    window to show, so it must not escape into the worker's "Error: ..." banner."""
    _pasted(app, "текст", hwnd=4242)
    _arm_env(monkeypatch, foreground=4242, copied="текст")

    def busy(_timeout):
        raise app_module.paste.ClipboardBusy("another application is holding it")

    monkeypatch.setattr(app_module.paste, "copy_selection", busy)

    payload = app._arm_paste_target()  # must not raise

    assert payload["armed"] is False
    assert "holding it" in payload["reason"]


def test_the_verification_copy_timeout_matches_the_selection_length(
        app: App, monkeypatch) -> None:
    _pasted(app, "x" * 300, hwnd=4242)
    calls = _arm_env(monkeypatch, foreground=4242, copied="x" * 300)

    app._arm_paste_target()

    assert calls["copy_timeouts"] == [app_module.copy_timeout_for(300)]


def test_f2_sends_the_armed_target_along_with_the_toggle(app: App, monkeypatch) -> None:
    """The payload rides the existing show/toggle command -- no third port."""
    sent = []
    _review_process_running(monkeypatch, app_module)
    monkeypatch.setattr(app_module.reviewipc, "send_command",
                        lambda command, **kw: sent.append((command, kw)) or {"ok": True})
    _pasted(app, "текст", hwnd=4242, stem="ptt_9")
    _arm_env(monkeypatch, foreground=4242, copied="текст")

    app._toggle_review()

    command, kwargs = sent[0]
    assert command == "toggle"
    assert kwargs["armed"] is True and kwargs["stem"] == "ptt_9"


def test_the_tray_item_sends_no_armed_key_at_all(app: App, monkeypatch) -> None:
    """Clicking the tray means the taskbar has the foreground, so there is nothing to
    arm -- and saying nothing leaves whatever the review window already knew intact."""
    sent = []
    _review_process_running(monkeypatch, app_module)
    monkeypatch.setattr(app_module.reviewipc, "send_command",
                        lambda command, **kw: sent.append((command, kw)) or {"ok": True})

    app._open_review()

    assert sent[0][0] == "show"
    assert "armed" not in sent[0][1]


# ------------------------------------------------------------------ Apply, review -> app
def test_the_apply_call_is_offered_alongside_the_decode_one(app: App, monkeypatch) -> None:
    """One port, two ops (reviewipc.OP_DECODE/OP_APPLY) -- not a third listener."""
    captured = {}

    def serve(engine_call, host, port, apply_call=None):
        captured.update(engine_call=engine_call, apply_call=apply_call, port=port)
        return MagicMock()

    monkeypatch.setattr(app_module.reviewipc, "serve", serve)
    app._start_review_ipc()
    assert captured["apply_call"] == app._handle_review_apply
    assert captured["port"] == cfg.REVIEW_IPC_PORT


def test_apply_is_refused_while_a_recording_is_in_flight(app: App) -> None:
    """Refused rather than queued: by the time the worker got to it, the next dictation
    would have pasted over the very text it was going to replace."""
    _pasted(app)
    app._armed = app._last_paste
    app._recording = True
    result = app._handle_review_apply("исправленный текст")
    assert result["ok"] is False and "dictation" in result["error"]
    assert app._actions.empty()


def test_apply_is_refused_while_a_transcription_is_in_flight(app: App) -> None:
    _pasted(app)
    app._armed = app._last_paste
    app._busy.set()
    result = app._handle_review_apply("исправленный текст")
    assert result["ok"] is False
    assert app._actions.empty()


def test_apply_is_refused_with_nothing_armed(app: App) -> None:
    assert app._handle_review_apply("текст")["ok"] is False


def test_apply_is_refused_for_empty_text(app: App) -> None:
    _pasted(app)
    app._armed = app._last_paste
    assert app._handle_review_apply("   ")["ok"] is False


def test_apply_queues_the_work_for_the_worker_thread(app: App, monkeypatch) -> None:
    """The accept thread only stashes and queues -- the same contract the review decode
    keeps, so every paste and every transcribe is serialised on the one worker."""
    _pasted(app)
    app._armed = app._last_paste
    monkeypatch.setattr(cfg, "REVIEW_APPLY_TIMEOUT_SEC", 0.1)

    result = app._handle_review_apply("новый текст")  # nothing running the queue

    assert app._actions.get_nowait() == app_module._ACTION_REVIEW_APPLY
    assert result["ok"] is False and "timed out" in result["error"]
    # The stashed request is still there for the worker; it is cleared by the handler.
    assert app._pending_review_apply is not None


def test_apply_reaches_the_worker_and_answers_the_accept_thread(app: App, monkeypatch) -> None:
    _pasted(app, "старый", hwnd=4242)
    app._armed = app._last_paste
    monkeypatch.setattr(app, "_apply_text", lambda text: {"ok": True, "chars": len(text)})

    outcome: dict = {}

    def caller():
        outcome["result"] = app._handle_review_apply("новый")

    thread = threading.Thread(target=caller)
    thread.start()
    deadline = time.monotonic() + 5.0
    while app._actions.empty() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert app._actions.get_nowait() == app_module._ACTION_REVIEW_APPLY
    app._run_review_apply()
    thread.join(timeout=5.0)

    assert outcome["result"] == {"ok": True, "chars": 5}


def test_an_apply_that_raises_is_reported_over_the_socket(app: App) -> None:
    _pasted(app)
    app._armed = app._last_paste
    result: dict = {}
    done = threading.Event()
    app._pending_review_apply = ("новый", result, done)

    app._run_review_apply()  # must not raise out of the worker's action loop

    assert done.is_set()
    assert result["ok"] is False


# ---- the paste itself
def _apply_env(monkeypatch, *, activate: bool = True, copied: object = "",
               outcome=None, alive: bool = True, title: str = "Code") -> dict:
    calls: dict = {"select_back": [], "collapsed": 0, "delivered": [], "activated": []}
    monkeypatch.setattr(app_module.W, "IsWindow", lambda hwnd: alive)
    monkeypatch.setattr(app_module.W, "window_title", lambda hwnd: title)
    monkeypatch.setattr(app_module.paste, "foreground_window", lambda: 777)
    monkeypatch.setattr(app_module.paste, "activate",
                        lambda hwnd, timeout=2.0: (calls["activated"].append(hwnd),
                                                   activate)[1])
    monkeypatch.setattr(app_module.paste, "select_back",
                        lambda n: calls["select_back"].append(n))
    monkeypatch.setattr(app_module.paste, "copy_selection", lambda timeout: copied)
    monkeypatch.setattr(app_module.paste, "collapse_selection",
                        lambda: calls.__setitem__("collapsed", calls["collapsed"] + 1))
    monkeypatch.setattr(
        app_module.paste, "deliver",
        lambda text, target: (calls["delivered"].append((text, target)),
                              outcome or paste.Outcome.OK)[1])
    monkeypatch.setattr(cfg, "FOCUS_SETTLE", 0)
    return calls


def test_apply_pastes_over_a_selection_that_still_matches(app: App, monkeypatch) -> None:
    _pasted(app, "плохой текст", hwnd=4242, stem="ptt_7")
    app._armed = app._last_paste
    app._selection_standing = True
    calls = _apply_env(monkeypatch, copied="плохой текст")
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    result = app._apply_text("хороший текст")

    assert result["ok"] is True and result["chars"] == len("хороший текст")
    assert calls["delivered"] == [("хороший текст", 4242)]
    # A standing selection is verified by the copy alone: Shift+Left from an existing
    # selection would *extend* it and select twice as much.
    assert calls["select_back"] == []
    assert calls["activated"][0] == 4242


def test_apply_re_arms_itself_so_a_second_round_needs_no_second_f2(
        app: App, monkeypatch) -> None:
    _pasted(app, "плохой", hwnd=4242, stem="ptt_7")
    app._armed = app._last_paste
    app._selection_standing = True
    _apply_env(monkeypatch, copied="плохой")
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    result = app._apply_text("получше")

    assert app._last_paste.text == "получше"
    assert app._armed is app._last_paste
    # The paste replaced the selection and collapsed it: the next round has to select
    # again, and does so over the *new* length.
    assert app._selection_standing is False
    assert result["target"] == {"armed": True, "target_hwnd": 4242,
                                "target_title": "Code", "chars": len("получше"),
                                "stem": "ptt_7"}


def test_a_second_apply_selects_the_text_the_first_one_pasted(app: App, monkeypatch) -> None:
    _pasted(app, "второй заход", hwnd=4242, stem="ptt_7")
    app._armed = app._last_paste
    app._selection_standing = False  # a paste collapsed it
    calls = _apply_env(monkeypatch, copied="второй заход")
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    app._apply_text("третий заход")

    assert calls["select_back"] == [len("второй заход")]


def test_apply_refuses_and_disarms_when_the_text_has_changed(app: App, monkeypatch) -> None:
    """Re-verified every time, even though F2 verified the same selection a minute ago:
    the owner may have typed in that window since."""
    _pasted(app, "плохой текст", hwnd=4242)
    app._armed = app._last_paste
    app._selection_standing = True
    calls = _apply_env(monkeypatch, copied="я это уже поправил руками")

    result = app._apply_text("хороший текст")

    assert result["ok"] is False and "press F2 again" in result["error"]
    assert calls["delivered"] == []
    assert calls["collapsed"] == 1
    assert app._armed is None


def test_apply_refuses_when_the_target_window_is_gone(app: App, monkeypatch) -> None:
    _pasted(app, "текст", hwnd=4242)
    app._armed = app._last_paste
    calls = _apply_env(monkeypatch, alive=False)

    result = app._apply_text("новый")

    assert result["ok"] is False and "gone" in result["error"]
    assert calls["activated"] == [] and calls["delivered"] == []
    assert app._armed is None


def test_apply_refuses_when_the_target_will_not_take_focus(app: App, monkeypatch) -> None:
    _pasted(app, "текст", hwnd=4242)
    app._armed = app._last_paste
    calls = _apply_env(monkeypatch, activate=False)

    result = app._apply_text("новый")

    assert result["ok"] is False
    assert calls["delivered"] == []


def test_a_failed_paste_stays_armed_so_apply_can_be_pressed_again(
        app: App, monkeypatch) -> None:
    """The selection is still standing and still verified, and the replacement is now on
    the clipboard."""
    _pasted(app, "текст", hwnd=4242)
    app._armed = app._last_paste
    app._selection_standing = True
    _apply_env(monkeypatch, copied="текст", outcome=paste.Outcome.CLIPBOARD_BUSY)

    result = app._apply_text("новый")

    assert result["ok"] is False and "clipboard" in result["error"]
    assert app._armed is not None
    assert app._selection_standing is True


def test_apply_hands_focus_back_to_whatever_had_it(app: App, monkeypatch) -> None:
    """Normally the review window: it was in front when Apply was clicked, and
    `paste.deliver` cannot hand focus back itself once the target is already foreground."""
    _pasted(app, "текст", hwnd=4242)
    app._armed = app._last_paste
    app._selection_standing = True
    calls = _apply_env(monkeypatch, copied="текст")
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    app._apply_text("новый")

    assert calls["activated"] == [4242, 777]


def test_apply_never_records_a_verdict(app: App, monkeypatch) -> None:
    """"Save as Reference" and "Mark correct as-is" stay the only two ways a correction
    is written -- an applied paste is not a decision about the transcript."""
    _pasted(app, "текст", hwnd=4242, stem="ptt_7")
    app._armed = app._last_paste
    app._selection_standing = True
    _apply_env(monkeypatch, copied="текст")
    monkeypatch.setattr(app, "_status", lambda *a, **kw: None)

    def fail(*a, **kw):
        raise AssertionError("apply must not write a correction")

    monkeypatch.setattr(app_module.archive, "write_correction", fail)
    monkeypatch.setattr(app_module.archive, "confirm_correct", fail)

    assert app._apply_text("новый")["ok"] is True


# ------------------------------------------------------------------ the latch
class _FakeListener:
    def __init__(self) -> None:
        self.unlatched = 0

    def unlatch(self) -> None:
        self.unlatched += 1


def _recording_app(app: App, monkeypatch) -> list[float]:
    """An app mid-recording with nothing real behind it; returns the `_finish` calls."""
    finished: list[float] = []
    monkeypatch.setattr(app, "_finish", finished.append)
    app._listener = _FakeListener()
    app._osd = MagicMock()
    app._tray = None
    app._recording = True
    app._rec_started = time.monotonic()
    return finished


def test_a_latched_recording_survives_the_key_coming_up(app: App, monkeypatch) -> None:
    finished = _recording_app(app, monkeypatch)
    app._latch_recording()
    app._release_recording()
    assert app._recording and finished == []
    app._osd.set_live_hint.assert_called_once_with(app._latch_stop)


def test_the_stop_key_finishes_a_latched_recording(app: App, monkeypatch) -> None:
    finished = _recording_app(app, monkeypatch)
    app._latch_recording()
    app._stop_latched()
    assert len(finished) == 1
    assert not app._recording and not app._latched
    assert app._listener.unlatched >= 1


def test_an_unlatched_release_still_ends_the_recording(app: App, monkeypatch) -> None:
    finished = _recording_app(app, monkeypatch)
    app._release_recording()
    assert len(finished) == 1


def test_a_latch_with_no_recording_is_handed_back(app: App, monkeypatch) -> None:
    """Otherwise Esc would stay swallowed for a recording that does not exist."""
    finished = _recording_app(app, monkeypatch)
    app._recording = False
    app._latch_recording()
    assert not app._latched
    assert app._listener.unlatched == 1
    app._osd.set_live_hint.assert_not_called()
    app._stop_latched()
    assert finished == []


def test_the_live_line_offers_the_latch_and_reserves_room_for_the_stop_hint(
    app: App, monkeypatch,
) -> None:
    _quiet_start(app, monkeypatch, _ScriptedLevels([_SPEECH]))
    # Not the real key-down load: it would put large-v3 into VRAM on a thread that
    # outlives this test.
    monkeypatch.setattr(app, "_begin_model_load", lambda: None)
    app._osd = MagicMock()
    app._start_recording()
    kwargs = app._osd.show_live.call_args.kwargs
    assert kwargs["hint"] == app._latch_offer
    assert set(kwargs["hint_templates"]) == {app._latch_offer, app._latch_stop}


def test_latch_hints_name_the_keys_that_are_actually_bound() -> None:
    offer, stop = app_module.latch_hints("F1", "Space", "Esc")
    assert offer.keys == ("Space",) and not offer.active
    assert stop.keys == ("Esc", "F1") and stop.active
    assert app_module.latch_hints("F1", "", "Esc") == (None, None)
