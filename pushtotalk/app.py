"""Wiring: hotkey -> record -> transcribe -> paste, plus the commands around it.

Threads, and why there are exactly these:

* **main** -- owns the keyboard hook, the OSD and the tray icon, and runs the one Win32
  message loop all three need. It must never block, or the hook gets dropped by Windows.
* **worker** -- one thread, so dictations are strictly serialised. Everything slow lives
  here: capture, inference, clipboard and focus work.
* **loader** -- constructs the model and warms it up, so hotkeys are live immediately.
  Pressing the key during load records straight away and only the transcription waits.
* **media** -- a single-slot executor, so pause and resume can never run out of order
  and leave your music paused forever.
"""

from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import queue
import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import archive, asr, config as cfg, media, micui, paste, recorder
from . import reviewipc, service, settings, text
from . import winapi as W
from .hotkeys import HookListener, pump_messages
from .osd import LiveFrame, StatusWindow
from .tray import MenuItem, Tray
from .version import describe, format_age

log = logging.getLogger("pushtotalk")

_MUTEX_NAME = "Local\\PushToTalk.SingleInstance"
_ACTION_MIC_UI = "mic_ui"
_ACTION_QUIT = "quit"
# Show the review window (the tray item), and F2's show-or-hide version of the same --
# see App._open_review/_toggle_review.
_ACTION_REVIEW = "review"
# The review window's Cleanup tab -- the experimental post-ASR layer. Same path as
# _ACTION_REVIEW except that it also switches tab and carries the selected recording's
# transcript across. See LOCAL_LLM.md; nothing here runs while dictating.
_ACTION_CLEANUP = "cleanup"
_ACTION_REVIEW_TOGGLE = "review_toggle"
# The review window asking, over reviewipc.py's loopback socket, to decode through this
# process's already-loaded model -- see App._handle_review_decode/_run_review_decode.
_ACTION_REVIEW_DECODE = "review_decode"


class _ProgressTicker:
    """Drives the "Transcribing ..." OSD bar while `Engine.transcribe` runs.

    A real completion fraction needs a real-time factor (wall-clock seconds of decode
    per second of *speech*) to turn "N seconds elapsed" into "N% of this dictation" --
    faster-whisper does not know in advance how long a decode will take, so `rtf` is
    supplied by the caller, self-calibrated from this machine's own previous
    dictations this session (see `App._asr_rtf_history`/`App._current_asr_rtf`) -- the
    *median* of the last `cfg.RTF_HISTORY_LEN` per-utterance samples, not a running
    average: backtested against real decode times (CLAUDE.md, BACKLOG item 15), a plain
    exponential average was dragged far off by the occasional utterance whose sequential
    decode ran several times slower than its length predicted, and never fully recovered
    from one within the session. A median shrugs those off as long as they stay a
    minority of the window. It is deliberately calibrated
    against speech seconds, not raw recording length: decode cost tracks how much was
    actually said, not how long the key was held, so a pause-heavy recording and a
    solid block of speech of the same wall-clock length cost very different amounts of
    decode time. `on_start` narrows the estimate's denominator from the recording's
    raw length down to `duration_after_vad` -- what VAD says is actually speech --
    within the first tick or two, before which the raw length is used as a rough
    placeholder. Estimated progress is capped short of 100% so it never claims to
    finish before the decode actually does; a real per-segment fraction from
    `Engine.transcribe`'s `on_progress` overrides the estimate once available, since
    it is ground truth rather than a guess. Before either exists -- no calibration
    sample yet, and no segment decoded yet -- there is nothing to show a bar for, so
    the line is a plain elapsed-time counter instead.
    """

    # Short of 100% for the reason above, not because of anything measured -- 99% is
    # just a recognisable "almost done, but not confirmed" number, the same one most
    # installers and download bars settle on.
    _ESTIMATE_CAP = 0.99

    def __init__(self, osd: StatusWindow | None, duration: float, rtf: float | None) -> None:
        self._osd = osd
        self._speech_seconds = duration
        self._rtf = rtf
        self._started = time.monotonic()
        self._segment_fraction: float | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def on_start(self, _duration: float, duration_after_vad: float) -> None:
        with self._lock:
            self._speech_seconds = duration_after_vad

    def on_progress(self, fraction: float) -> None:
        with self._lock:
            self._segment_fraction = fraction

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    @property
    def speech_seconds(self) -> float:
        with self._lock:
            return self._speech_seconds

    def _run(self) -> None:
        while not self._stop.wait(cfg.TRANSCRIBE_TICK_MS / 1000):
            if self._osd is None:
                continue
            elapsed = time.monotonic() - self._started
            with self._lock:
                segment_fraction = self._segment_fraction
                speech_seconds = self._speech_seconds
            estimate = None
            if self._rtf and self._rtf > 0 and speech_seconds > 0:
                estimate = min(elapsed / (speech_seconds * self._rtf), self._ESTIMATE_CAP)
            candidates = [f for f in (segment_fraction, estimate) if f is not None]
            if candidates:
                fraction = max(candidates)
                self._osd.show(f"Transcribing ... {fraction * 100:.0f}%", 0, progress=fraction)
            else:
                self._osd.show(f"Transcribing ... {elapsed:.1f}s", 0)


class _TrayTicker:
    """Keeps the tray tooltip counting while a recording runs.

    Why this is a thread of its own rather than another job for the OSD's live tick,
    which is already computing the very same number: `Tray.set_status` is a synchronous
    IPC to explorer.exe, and the OSD's tick runs on the keyboard hook's thread. Measured
    here on an idle machine it is a 1.1 ms median against that thread's 300 ms
    `LowLevelHooksTimeout` -- comfortably affordable, so the cost is not the objection.
    The tail is: the call has no ceiling of its own, because a busy or restarting
    explorer answers when it answers, and a stall there would silently unhook the
    keyboard and take the dictation key down with it, with nothing in any log to say so.
    A daemon thread that blocks instead costs a late tooltip and nothing else.

    Same shape as `_ProgressTicker` above -- a `threading.Event` doubling as the sleep
    and the stop signal -- because that pattern is already here and already understood,
    not because a recording needs anything a decode does not.
    """

    def __init__(self, tray: Tray | None, started: float) -> None:
        self._tray = tray
        self._started = started
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="tray-ticker")
        self._thread.start()

    def stop(self) -> None:
        """Joined, not merely signalled: the caller sets the tooltip back to its idle
        text immediately afterwards, and a tick still in flight would otherwise land
        after it and leave a stopped recording's time frozen in the tooltip."""
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(cfg.TRAY_TICK_MS / 1000):
            if self._tray is None:
                continue
            elapsed = format_elapsed(time.monotonic() - self._started)
            try:
                self._tray.set_status(f"PushToTalk — recording {elapsed}", active=True)
            except Exception:
                # A tooltip is the least important thing on screen; explorer having a
                # bad day must not take a recording with it.
                log.exception("could not update the tray tooltip")
                return


def setup_logging() -> None:
    log_dir = Path(cfg.LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(
        log_dir / "pushtotalk.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    # Only when there is a console to write to -- under pythonw.exe there is not.
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(console)


def claim_single_instance() -> bool:
    """False if another copy is already running. The handle is leaked deliberately:
    it must stay open for the lifetime of the process."""
    W.CreateMutexW(None, True, _MUTEX_NAME)
    return ctypes.get_last_error() != W.ERROR_ALREADY_EXISTS


# ------------------------------------------------------------- the live REC line
# The two halves of the recording status line, and the templates the OSD window is
# measured against once, when live mode starts (see `osd.StatusWindow.show_live`):
# nothing `App._rec_frame` returns may be wider than these, or it is clipped rather than
# making the window grow mid-recording.
_REC_LABEL = "REC"
# The whole label while the silence warning is up. Deliberately this short: BACKLOG
# item 13's point is that the bar is the primary "the mic is dead" signal and the label
# must stop fighting it for space in a small tooltip window -- a bar sitting flat at zero
# already says "check the microphone" better than a sentence would.
_REC_LABEL_SILENT = "REC — no sound"
# Minutes always present, exactly one decimal -- BACKLOG item 2 decided this explicitly:
# a counter that changes shape at 60 s is exactly the jitter a fixed-width slot exists to
# prevent, and it is the widest string `format_elapsed` can produce.
_ELAPSED_TEMPLATE = "00:00.0"
_ELAPSED_MAX_S = 99 * 60 + 59.9  # the largest reading that still fits the template


def format_elapsed(seconds: float) -> str:
    """`seconds` as MM:SS.s -- "00:00.0", "00:04.2", "01:05.0".

    Never wider than `_ELAPSED_TEMPLATE`, which the OSD's frozen geometry depends on, so
    both ends are clamped rather than left to grow: a negative value cannot happen
    (`_rec_started` is set before the line goes up) but would print as "-1:-1.-8" if it
    did, and an hour and a half of a stuck key would need a three-digit minute field the
    window has no room for. Both clamps produce a wrong-but-harmless reading of a display
    that is already saying something strange is going on.

    Truncated, not rounded: the counter must never show a tenth that has not elapsed yet,
    and 59.98 s has to read "00:59.9" rather than rounding up into a "00:60.0" that does
    not exist.
    """
    tenths = int(max(0.0, min(seconds, _ELAPSED_MAX_S)) * 10)
    return f"{tenths // 600:02d}:{tenths // 10 % 60:02d}.{tenths % 10}"


def level_fraction(rms: float, floor_db: float | None = None) -> float:
    """An rms amplitude as a 0..1 bar fraction, on the same curve the microphone
    chooser's meter already draws (`micui._tick`): dBFS with `cfg.METER_FLOOR_DB` as the
    floor, normalised across that range.

    Copied rather than reinvented on purpose -- BACKLOG item 13 is explicit that a linear
    rms mapping would leave ordinary speech (around -25 dBFS here, i.e. rms 0.056) barely
    moving the needle, which is the opposite of legible. `floor_db` is an argument for the
    same reason `recorder.SilenceTracker` takes its threshold as one: testable without
    monkeypatching config. It must be negative, which every meaningful dBFS floor is.
    """
    floor = cfg.METER_FLOOR_DB if floor_db is None else floor_db
    return max(0.0, min(1.0, (recorder.dbfs(rms, floor) - floor) / -floor))


class App:
    def __init__(self) -> None:
        self._actions: queue.Queue[str] = queue.Queue()
        self._engine = asr.Engine()
        self._model_ready = threading.Event()
        # settings.json wins over config.py; keeping the source around means the log and
        # the device report can say which file the current microphone came from.
        self._mic, self._mic_source = settings.effective_mic()
        # The two hotkeys: read once here, at startup, same restart-only semantics as
        # compute_type/model_dir -- there is no live teardown/reinstall of the keyboard
        # hook, so a settings.json change only takes effect on the next restart. Settings/
        # Review/Quit have no chord at all any more -- tray-click only, see run().
        self._hotkey_rec, _ = settings.effective_hotkey_rec()
        self._hotkey_review, _ = settings.effective_hotkey_review()
        self._recorder = recorder.Recorder(self._mic, cfg.SAMPLE_RATE, cfg.HOST_API_ORDER)
        self._media = media.MediaController(cfg.PAUSE_MEDIA_APPS)
        self._media_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="media")
        self._main_thread_id = 0
        self._osd: StatusWindow | None = None
        self._tray: Tray | None = None
        # The `ptt review` process this App spawned, kept so it can be ended when this
        # one quits: the review window now outlives being closed (it hides instead), so
        # nothing else would ever stop it. Only tracks what this App started -- a
        # `ptt review` run by hand from a console is a different process this has no
        # handle to, the same looseness claim_single_instance() already accepts for the
        # main app, and one that answers the same show/hide commands anyway.
        self._review_proc: subprocess.Popen | None = None
        # The review-IPC server (reviewipc.py), started in run() once the model is
        # loaded -- None if binding failed, which is non-fatal, live dictation must not
        # depend on it. Handed from the accept thread to the worker thread via
        # _pending_review_decode, the same stash-then-queue-a-marker pattern
        # _pending_review_decode already uses below.
        self._review_ipc: reviewipc.Server | None = None
        self._pending_review_decode: tuple | None = None

        self._recording = False
        # Runs only while a recording does; see _TrayTicker for why it is not folded
        # into the OSD's live tick, which already computes the same number.
        self._tray_ticker: _TrayTicker | None = None
        # Set while an utterance is being finished off, so a key press that lands in
        # the middle of it can be rejected at the door instead of queued.
        self._busy = threading.Event()
        self._rec_started = 0.0
        # Wall clock, not monotonic: the tray line prints "since 01:01" as well as the
        # elapsed time. Named apart from `_ProgressTicker._started` and
        # `_TrayTicker._started`, which are per-recording and monotonic.
        self._app_started = time.time()
        # The live REC line's state, all of it reset by _start_recording() on the worker
        # thread and then read/written only by _rec_frame() on the OSD's own thread. The
        # two never overlap: live mode does not exist until show_live() at the very end of
        # _start_recording, and the next ordinary show() cancels it (see _show_recording).
        # Two trackers, two different questions, ORed into one warning -- see their
        # docstrings and BACKLOG item 12. `_silence` catches an input that goes quiet
        # (including one that died halfway through an utterance, which `_quiet` cannot
        # see once real speech has already cleared it); `_quiet` catches an input that
        # was never carrying the speaker in the first place, which `_silence` cannot see
        # when its noise floor sits above MIN_RMS.
        self._silence = recorder.SilenceTracker(cfg.MIN_RMS, cfg.SILENCE_WARNING_MS)
        self._quiet = recorder.QuietInputTracker(cfg.MIN_SPEECH_RMS,
                                                 cfg.SILENCE_WARNING_MS)
        self._silence_warned = False
        # None until the first real level sample of the current recording: no bar at all
        # rather than an empty one, which reads as a dead microphone (BACKLOG item 13).
        self._rec_level: float | None = None
        self._target_hwnd = 0
        self._rec_seq = 0
        # Wall-clock seconds of decode per second of *speech* (post-VAD, not raw
        # recording length -- a pause costs nothing to decode), one sample appended
        # after each dictation this session -- what lets the OSD show a real progress
        # bar instead of a bare clock. `_current_asr_rtf()` takes the *median* of the
        # last cfg.RTF_HISTORY_LEN samples rather than an exponential average of all of
        # them -- see config.py's comment on RTF_HISTORY_LEN and CLAUDE.md/BACKLOG item
        # 15 for the backtest that replaced the average with this. Not persisted: it is
        # a property of this run (thermal state, what else is on the GPU right now),
        # not a setting, and it re-calibrates within the first couple of dictations of
        # the next run anyway.
        self._asr_rtf_history: deque[float] = deque(maxlen=cfg.RTF_HISTORY_LEN)

    # ------------------------------------------------------------------ status
    def _status(self, message: str, timeout_ms: int = 1500, *, error: bool = False) -> None:
        if self._osd is not None:
            self._osd.show(message, timeout_ms, error=error)
        log.log(logging.ERROR if error else logging.INFO, "status: %s", message)

    def _show_recording(self) -> None:
        """Put the live recording line up: elapsed counter, level bar, silence warning.

        There is no matching stop call to forget on the way out -- `show()` and `hide()`
        cancel live mode by themselves (see `osd.StatusWindow.show_live`), so every path
        out of a recording replaces this line simply by saying whatever it was going to
        say anyway: "Too short -- cancelled", "No audio captured ...", "Waiting for the
        model ...", "Transcribing ...", the worker's own "Error: ..." handler, or
        `_shutdown`'s `StatusWindow.destroy()`.

        One log line per recording, keeping the "status: REC ..." shape the static line
        used to write -- the live frames themselves are never logged, at 10 Hz they would
        be nothing but noise.
        """
        if self._osd is not None:
            self._osd.show_live(self._rec_frame, label_template=_REC_LABEL_SILENT,
                                value_template=_ELAPSED_TEMPLATE)
        log.info("status: REC ... (live, %d ms tick)", cfg.REC_TICK_MS)

    def _rec_frame(self, now: float | None = None) -> LiveFrame:
        """One frame of the recording line: (label, elapsed, level fraction, alert).

        **This runs on the OSD's message-pump thread, which is the keyboard hook's
        thread** (see `osd.StatusWindow.show_live`), so everything in it is either
        arithmetic or a read of something another thread already computed:
        `Recorder.read_level()` is a lock, three reads and a sqrt. The whole frame
        measured **1.6 us per call** here (20k calls, each with a real 10 ms capture
        block accumulated first so the sqrt path is taken), against a 100 ms tick and
        Windows' 300 ms `LowLevelHooksTimeout`. Nothing that blocks or touches the disk
        may be added: an overrun silently unhooks the keyboard hook and the hotkey then
        dies with no error anywhere.

        Reports and nothing more: a recording is never cancelled or discarded from here.
        `_finish`'s end-of-recording `MIN_RMS` check stays the authoritative word on
        whether anything was captured (BACKLOG item 12), because "quiet speech" and "dead
        mic" are only told apart at that same threshold and a false auto-cancel loses a
        real dictation, which is worse than a warning that turns out to be wrong.

        `now` is injectable so the tests can walk the whole five-second silence window
        without sleeping through it; live it is always the real monotonic clock.
        """
        if now is None:
            now = time.monotonic()
        window = self._recorder.read_level()
        rms = None if window is None else window[0]
        if rms is not None:
            self._rec_level = level_fraction(rms)
        # `None` -- no capture block arrived in this tick's window at all -- deliberately
        # leaves the bar exactly as it was. Before the first sample that means no bar
        # (item 13's "no fake empty bar" for the opening tick or two -- which really
        # happens: the stream delivers nothing for the first ~40 ms).
        # After it, holding the last fraction is the defensible choice: flipping the bar
        # off and back on for one missed window is exactly the flicker the frozen geometry
        # exists to prevent, and "no measurement" honestly reads as "unchanged", not as
        # "silent". The *bar* holds; the warning deliberately does not follow the same
        # rule -- see SilenceTracker.update on why a None starts a silence run even
        # though it can never clear one.
        # Both are updated on every tick, never short-circuited: each one's verdict is
        # a function of every sample it has been shown, so skipping one because the other
        # already said "warn" would leave it with a hole in its own history.
        went_silent = self._silence.update(rms, now)
        never_loud = self._quiet.update(rms, now)
        alert = went_silent or never_loud
        if alert and not self._silence_warned:
            # Once per recording, never once per tick: this exists so that a post-mortem
            # in logs/pushtotalk.log shows the warning was on screen at all. Which of the
            # two rules fired is in the line, because they mean different things about
            # the device -- "it went quiet" against "it was never carrying you".
            self._silence_warned = True
            log.warning(
                "%s for %.0fs of this recording from %r -- muted, unplugged, or the "
                "wrong device? Recording continues regardless.",
                (f"nothing above rms {cfg.MIN_RMS}" if went_silent
                 else f"nothing has reached rms {cfg.MIN_SPEECH_RMS} (speech level)"),
                cfg.SILENCE_WARNING_MS / 1000, self._mic,
            )
        return (_REC_LABEL_SILENT if alert else _REC_LABEL,
                format_elapsed(now - self._rec_started),
                self._rec_level, alert)

    def _stop_tray_ticker(self) -> None:
        ticker, self._tray_ticker = self._tray_ticker, None
        if ticker is not None:
            ticker.stop()

    def _build_line(self) -> str:
        """The tray menu's top line, worked out each time the menu is opened."""
        clock = time.strftime("%H:%M", time.localtime(self._app_started))
        return (f"PushToTalk {describe().short()} — running "
                f"{format_age(time.time() - self._app_started)} (since {clock})")

    def _tray_state(self, state: str) -> None:
        if self._tray is not None:
            self._tray.set_status(f"PushToTalk — {state}", active=state == "recording")

    # ------------------------------------------------------------------ startup
    def run(self) -> int:
        W.set_dpi_aware()
        self._main_thread_id = W.GetCurrentThreadId()
        self._osd = StatusWindow()
        build = describe()
        self._tray = Tray(
            "PushToTalk — starting",
            [
                # Which build is in the tray and how long it has been there, readable
                # without a console. Greyed, so it is a label rather than a menu entry
                # that does nothing when clicked -- see tray.MenuItem. A callable, not a
                # string, because the menu is built once and shown for the life of the
                # app: "running 3h 12m" has to be worked out when the menu opens, and
                # it is the half of this line that actually answers "is this the
                # instance I restarted a minute ago?" -- the commit date cannot, being
                # identical across every restart of the same commit. `ptt status`
                # answers the same question from a console, off the process creation
                # time rather than this clock, so it works for older builds too.
                MenuItem(self._build_line, lambda: None, enabled=False),
                MenuItem("-", lambda: None),
                # Settings and Quit have no chord -- tray click is the only way to reach
                # them, so there is nothing to put in a suffix (see config.py's HOTKEYS
                # section). Review does have one again since 2026-08-28, and says so: the
                # menu is where someone looks to find out that F2 is the faster way.
                MenuItem("Settings", lambda: self._actions.put(_ACTION_MIC_UI)),
                MenuItem(f"Review dataset ({self._hotkey_review})",
                         lambda: self._actions.put(_ACTION_REVIEW)),
                MenuItem("Cleanup text (experimental)",
                         lambda: self._actions.put(_ACTION_CLEANUP)),
                MenuItem("-", lambda: None),
                MenuItem("Quit", lambda: self._actions.put(_ACTION_QUIT)),
            ],
            idle_icon=cfg.ICON_IDLE,
            active_icon=cfg.ICON_RECORDING,
            window_text=f"PushToTalk {build.short()}",  # read back by `ptt status`
        )

        worker = threading.Thread(target=self._worker, name="worker", daemon=True)
        worker.start()
        threading.Thread(target=self._load_model, name="loader", daemon=True).start()
        self._start_review_ipc()

        listener = HookListener(
            ptt_key=self._hotkey_rec,
            commands={self._hotkey_review: _ACTION_REVIEW_TOGGLE},
            sink=self._enqueue,
        )
        log.info("%s", build.line())
        log.info("microphone %r (from %s)", self._mic, self._mic_source)
        self._status(f"Loading the model — hold {self._hotkey_rec} to dictate", 2500)
        self._tray_state(f"hold {self._hotkey_rec} to dictate")
        try:
            with listener:
                pump_messages()
        finally:
            self._shutdown()
        return 0

    def _shutdown(self) -> None:
        log.info("shutting down")
        if self._review_ipc is not None:
            self._review_ipc.close()
        micui.request_close()  # its thread is a daemon, but its audio stream is not
        self._stop_tray_ticker()  # before the Tray it writes to is destroyed below
        if self._recording:
            # No _osd.hide() to go with this: quitting mid-recording leaves the live line
            # up for the few milliseconds until destroy() below, whose WM_DESTROY kills
            # the tick timer and drops the provider. A posted hide() would not be pumped
            # anyway -- this runs after the message loop has already returned.
            self._recorder.abort()
        self._media_pool.shutdown(wait=False)
        if self._tray is not None:
            self._tray.destroy()
        if self._osd is not None:
            self._osd.destroy()
        self._stop_review_process()

    def _load_model(self) -> None:
        try:
            took = self._engine.load()
            if cfg.WARMUP:
                took += self._engine.warm_up()
            self._model_ready.set()
            self._status(
                f"Ready — hold {self._hotkey_rec} to dictate (model {took:.1f}s)", 3000
            )
            self._tray_state(f"hold {self._hotkey_rec} to dictate")
        except Exception as exc:
            log.exception("loading the model failed")
            self._status(f"Model failed to load: {exc}", 0, error=True)
            self._tray_state("model failed to load")

    def _start_review_ipc(self) -> None:
        """Start listening for the review window's "use the already-loaded model"
        requests (reviewipc.py). Safe to start before the model itself has finished
        loading -- `_handle_review_decode` checks `self._engine.ready` per request and
        declines (so the caller falls back to its own local model) rather than blocking
        the accept thread on `_model_ready`.

        Non-fatal if the port can't be bound (already in use, an odd permissions setup):
        live dictation must not depend on this existing at all, so this only logs and
        moves on, the same way a failed review-window spawn is only ever reported, never
        raised.
        """
        try:
            self._review_ipc = reviewipc.serve(
                self._handle_review_decode, cfg.REVIEW_IPC_HOST, cfg.REVIEW_IPC_PORT)
        except OSError as exc:
            log.warning("review-ipc: could not start on %s:%d (%s) -- the review window "
                       "will load its own model instead", cfg.REVIEW_IPC_HOST,
                       cfg.REVIEW_IPC_PORT, exc)

    # ------------------------------------------------------------------ worker
    def _enqueue(self, action: str) -> None:
        """Hand an action to the worker. Runs inside the hook callback: never blocks.

        A dictation key press arriving while the previous utterance is still being
        transcribed is dropped, not queued. Queuing it would look like it worked and
        then start recording once the transcription finished -- seconds after the words
        were spoken.
        """
        if action == HookListener.PTT_DOWN and self._busy.is_set():
            if self._osd is not None:
                self._osd.show("Still finishing the previous dictation ...", 1500)
            return
        self._actions.put_nowait(action)

    def _worker(self) -> None:
        handlers = {
            HookListener.PTT_DOWN: self._start_recording,
            HookListener.PTT_UP: self._finish_recording,
            _ACTION_MIC_UI: self._choose_microphone,
            _ACTION_QUIT: self._quit,
            _ACTION_REVIEW: self._open_review,
            _ACTION_CLEANUP: self._open_cleanup,
            _ACTION_REVIEW_TOGGLE: self._toggle_review,
            _ACTION_REVIEW_DECODE: self._run_review_decode,
        }
        while True:
            action = self._actions.get()
            handler = handlers.get(action)
            if handler is None:
                log.warning("unknown action %r", action)
                continue
            try:
                handler()
            except Exception as exc:
                log.exception("action %r failed", action)
                self._status(f"Error: {exc}", 6000, error=True)
                self._recording = False
                self._tray_state("idle")

    # ------------------------------------------------------------------ dictation
    def _start_recording(self) -> None:
        if self._recording:
            return
        self._sync_mic()
        # Remember the destination now, while the caret is still where you are looking.
        self._target_hwnd = paste.foreground_window()
        try:
            self._recorder.start()
        except Exception as exc:
            log.exception("could not start recording")
            self._status(f"Recording failed to start: {exc}", 5000, error=True)
            return
        self._recording = True
        self._rec_started = time.monotonic()
        # Per-recording state for the live line, reset before it can be polled: a silence
        # run from the previous dictation must not carry over, and neither must its last
        # level (the bar would open at the volume of a recording that is already over).
        # Recorder.start() has already reset its own level window.
        self._silence.reset()
        self._quiet.reset()
        self._silence_warned = False
        self._rec_level = None
        if cfg.PAUSE_MEDIA:
            self._media_pool.submit(self._media.pause)
        self._show_recording()
        self._tray_state("recording")
        self._tray_ticker = _TrayTicker(self._tray, self._rec_started)

    def _finish_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        elapsed_ms = (time.monotonic() - self._rec_started) * 1000
        # Stopped here rather than in the `finally` below: the recording is over the
        # moment the key comes up, and a tooltip that kept counting through
        # transcription would be reporting a number that has stopped meaning anything.
        self._stop_tray_ticker()
        self._busy.set()
        try:
            self._finish(elapsed_ms)
        finally:
            self._busy.clear()
            self._tray_state("idle")

    def _finish(self, elapsed_ms: float) -> None:
        if elapsed_ms < cfg.MIN_REC_MS:
            self._recorder.abort()
            self._resume_media()
            self._status("Too short — cancelled", 1200)
            return

        # A grace period for speech that trails the key release. Nothing is lost by
        # stopping the stream itself, so this is the only reason to wait at all.
        time.sleep(cfg.TAIL_MS / 1000)
        audio = self._recorder.stop()
        self._resume_media()

        level = recorder.rms(audio)
        if audio.size == 0 or level < cfg.MIN_RMS:
            self._status(
                f"No audio captured (rms {level:.5f}) from {self._mic} — "
                "the tray menu's Settings opens the microphone chooser", 5000, error=True,
            )
            return

        self._transcribe(audio, elapsed_ms)

    def _resume_media(self) -> None:
        if cfg.PAUSE_MEDIA:
            self._media_pool.submit(self._media.resume)

    def _transcribe(self, audio, elapsed_ms: float) -> None:
        if not self._model_ready.is_set():
            self._status("Waiting for the model to finish loading ...", 0)
            self._model_ready.wait()

        self._status("Transcribing ...", 0)
        self._tray_state("transcribing")
        duration = len(audio) / cfg.SAMPLE_RATE
        # Computed once, unconditionally, before transcription even runs -- and reused
        # below for archive.store() too, rather than recomputed after a non-empty
        # transcript is confirmed. That is deliberate: it lets the raw-capture ring below
        # key its file to the same stem the eventual dataset/<stem>.json will use (when
        # there is one), and it means _next_seq() advances even on a take that turns out
        # silent, which matches its own docstring ("keeps two recordings inside the same
        # second from sharing an archive name") -- a silent take and a real one must not
        # collide on the same stem either.
        stem = f"ptt_{datetime.now():%Y%m%d_%H%M%S}_{self._next_seq()}"
        # Unconditional, unlike archive.store() below: a bit-identical copy of exactly
        # what is about to be fed to the model, keyed by `stem` and kept as the newest
        # `raw_capture_keep` recordings -- see config.py's RAW_CAPTURE_DIR/
        # RAW_CAPTURE_KEEP. Never raises (wrapped inside the function).
        raw_capture_keep, _raw_capture_keep_source = settings.effective_raw_capture_keep()
        archive.write_raw_capture(Path(cfg.RAW_CAPTURE_DIR), stem, audio, cfg.SAMPLE_RATE,
                                  raw_capture_keep)
        started = time.monotonic()
        ticker = _ProgressTicker(self._osd, duration, self._current_asr_rtf())
        try:
            segments = self._engine.transcribe(
                audio, on_start=ticker.on_start, on_progress=ticker.on_progress
            )
        finally:
            ticker.stop()
        asr_ms = (time.monotonic() - started) * 1000
        speech_seconds = ticker.speech_seconds
        if speech_seconds > 0:
            sample_rtf = (asr_ms / 1000) / speech_seconds
            self._asr_rtf_history.append(sample_rtf)

        clean = text.clean(segments)
        raw = text.join_segments(segments, drop_hallucinations=False)
        if not clean:
            # A red banner, and up for long enough to be read. This is the other half of
            # BACKLOG item 12 and the one the incident that reopened it actually hit: the
            # microphone was live enough to clear MIN_RMS (so neither the live "no sound"
            # warning nor _finish's end-of-recording check said anything) and VAD still
            # threw away every millisecond of it. Three takes in a row came back here, the
            # old grey 1.8 s line said "Silence -- nothing recognised", and the owner went
            # on dictating into it for minutes. The line has to be as loud as the failure
            # is expensive; the recording length is in it because "34s" is the part that
            # says how much was just thrown away.
            self._status(
                f"Nothing heard in {elapsed_ms / 1000:.0f}s from {self._mic} — no speech "
                "recognised. Check the microphone (tray menu -> Settings).",
                cfg.NOTHING_HEARD_MS, error=True,
            )
            return

        if cfg.KEEP_AUDIO:
            data_dir = Path(cfg.DATA_DIR)
            # The untouched capture, never the audio_source="mp3" round-tripped copy
            # Engine.transcribe() may have decoded from instead -- see CLAUDE.md's
            # "audio_source / raw_capture_keep" decision. archive.store() encodes `audio`
            # itself (this variable), independently of whatever Engine.transcribe() did to
            # its own local copy; a second, needless mp3 generation on top of the first
            # must never happen here.
            archive.store(data_dir, stem, audio, cfg.SAMPLE_RATE, clean, raw,
                          duration_s=elapsed_ms / 1000, asr_ms=asr_ms,
                          asr_settings=self._engine.effective_options())

        stats = (f"{len(clean)} chars | rec {elapsed_ms / 1000:.1f}s "
                 f"| asr {asr_ms / 1000:.1f}s")
        log.info("%s: %s", stats, clean)

        outcome = paste.deliver(clean, self._target_hwnd)
        if outcome is paste.Outcome.OK:
            self._status(stats, 2500)
        elif outcome is paste.Outcome.CLIPBOARD_BUSY:
            self._status("Clipboard is locked by another app", 3000, error=True)
        else:
            self._status(f"{outcome.value} — text left in the clipboard", 5000, error=True)

    def _next_seq(self) -> int:
        # Keeps two recordings inside the same second from sharing an archive name.
        self._rec_seq += 1
        return self._rec_seq

    def _current_asr_rtf(self) -> float | None:
        """The OSD progress bar's calibration estimate: the median of this session's
        last `cfg.RTF_HISTORY_LEN` per-utterance realtime factors, or None before the
        first dictation has finished -- at which point `_ProgressTicker` falls back to
        a plain elapsed-time counter instead of showing a fabricated bar."""
        if not self._asr_rtf_history:
            return None
        return statistics.median(self._asr_rtf_history)

    # ------------------------------------------------------------------ microphone
    def _sync_mic(self) -> None:
        """Pick up a choice made outside this process before recording.

        `ptt mic` run from a console writes settings.json in a process of its own, and
        the running instance would otherwise keep the old device until it was restarted.
        This is one small read on the worker thread, ahead of opening a stream that
        costs orders of magnitude more.
        """
        mic, source = settings.effective_mic()
        if mic == self._mic:
            return
        self._mic, self._mic_source = mic, source
        self._recorder.set_mic(mic)
        log.info("microphone changed to %r (from %s)", mic, source)

    def _choose_microphone(self) -> None:
        """Open the chooser on a thread of its own.

        Not on this one: the worker is the dictation thread, and running a window's
        render loop here would stop dictation working for as long as the window was up.
        """
        if micui.open_in_thread(
            self._mic, self._apply_mic, mic_source=self._mic_source
        ) is None:
            self._status("The microphone window is already open", 2000)

    def _apply_mic(self, name: str) -> None:
        """Called from the chooser's thread when a device is accepted."""
        if not settings.set_mic(name):
            raise RuntimeError(f"could not write {settings.path()}")
        self._mic, self._mic_source = name, settings.SETTINGS_SOURCE
        self._recorder.set_mic(name)
        self._status(f"Microphone: {name}", 3000)

    def _quit(self) -> None:
        log.info("quit requested")
        W.PostThreadMessageW(self._main_thread_id, W.WM_QUIT, 0, 0)

    # ------------------------------------------------------------------ dataset review
    def _reach_review(self, command: str) -> None:
        """Send `command` ("show" or "toggle") to the review process, starting one if
        there is none.

        The review window is built once and then hidden rather than closed (see
        review.py), so the common case here is a loopback message to a process that is
        already up: the window appears immediately instead of paying a second for a fresh
        process, its Dear PyGui context, the archive scan and the font. A refused
        connection is not an error -- it is how this learns that there is no review
        process yet.

        `send_command` is called from the worker thread and blocks for at most
        REVIEW_UI_TIMEOUT_SEC, which is deliberately short: nothing behind it decodes
        anything, it only queues a flag for that process's render loop, so a slow answer
        means it is wedged and spawning a fresh one is the better move.
        """
        response = reviewipc.send_command(
            command, host=cfg.REVIEW_IPC_HOST, port=cfg.REVIEW_UI_PORT,
            timeout=cfg.REVIEW_UI_TIMEOUT_SEC)
        if response is not None and response.get("ok"):
            return
        if self._review_proc is not None and self._review_proc.poll() is None:
            # It is starting up (or wedged): its command server is not listening yet.
            # Spawning a second one would leave two processes and one reachable window,
            # so this waits for the next key press instead.
            log.info("the review process is running but not answering yet; not spawning "
                     "a second")
            return
        self._spawn_review()

    def _spawn_review(self) -> None:
        """Launch `ptt review` as its own detached process, which shows its own window.

        Not in-process: Dear PyGui allows exactly one live context per process (see
        micui.py's own docstring), and the settings window's chooser may already have one
        open. review.py's `open_window()` was built to run standalone, with its own
        module-level "already open" lock scoped to *that* process -- running it here would
        risk two live DPG contexts at once, which has never been exercised and is not
        something to find out about live. So this reuses exactly the way service.start()
        launches the main app: `service.pythonw()` for the windowed interpreter, with
        `CREATE_NO_WINDOW` and no `DETACHED_PROCESS` -- see the flag note at the top of
        service.py for why that pair is not interchangeable, and why this window used to
        drag a console window on screen with it -- and `-m pushtotalk review` so it goes
        through the same CLI argparse entry a console would use.

        Lazily, on the first F2 or tray click of this run: a machine that never opens the
        review window never pays for the process. Every later open is the message in
        `_reach_review` instead.
        """
        try:
            self._review_proc = subprocess.Popen(
                [str(service.pythonw()), "-m", "pushtotalk", "review"],
                cwd=str(service.PROJECT_ROOT),
                creationflags=service.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
            )
            log.info("review window: spawned pid %d", self._review_proc.pid)
        except Exception as exc:
            log.exception("could not launch the review window")
            self._status(f"Could not open the review window: {exc}", 5000, error=True)

    def _stop_review_process(self) -> None:
        """End the review process this App spawned, on the way out.

        It hides rather than closes, so nothing else would ever stop it and it would
        outlive the app that started it -- with a global hotkey that no longer reaches
        anything. `terminate()` rather than a graceful command: there is no unsaved state
        in that window (every correction, rating and decode is written when it is made),
        and shutdown must not block on a process that may be mid-decode.
        """
        proc = self._review_proc
        self._review_proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=cfg.REVIEW_UI_TIMEOUT_SEC)
        except Exception:  # noqa: BLE001 -- shutdown must not fail over this
            log.warning("the review process did not stop cleanly", exc_info=True)

    def _handle_review_decode(self, audio, overrides: dict) -> dict:
        """Called from the review-IPC accept thread (reviewipc.py) when the review
        window asks to decode through this process's already-loaded model instead of
        loading its own. Hops onto the worker thread so every `Engine.transcribe()`
        call -- live dictation or a review Run -- is serialised through the one thread
        that already owns the resident model; see the module docstring's thread list.
        """
        if not self._engine.ready:
            return {"ok": False, "error": "model not loaded yet"}
        result: dict = {}
        done = threading.Event()
        self._pending_review_decode = (audio, overrides, result, done)
        self._actions.put_nowait(_ACTION_REVIEW_DECODE)
        if not done.wait(cfg.REVIEW_IPC_TIMEOUT_SEC):
            return {"ok": False, "error": "timed out waiting for the worker thread"}
        return result

    def _run_review_decode(self) -> None:
        """The worker-thread half of `_handle_review_decode` -- never called any other
        way, so `self._pending_review_decode` is always set here."""
        audio, overrides, result, done = self._pending_review_decode
        self._pending_review_decode = None
        try:
            effective = self._engine.effective_options(overrides)
            began = time.perf_counter()
            segments = self._engine.transcribe(audio, overrides=overrides)
            asr_ms = (time.perf_counter() - began) * 1000
            clean = text.clean(segments)
            raw = text.join_segments(segments, drop_hallucinations=False)
            result.update(
                ok=True, text=clean,
                raw_text=raw if raw.strip() != clean.strip() else None,
                asr_ms=round(asr_ms, 1), effective_options=effective,
            )
            log.info("review-ipc: decoded %d chars in %.2fs for the review window",
                     len(clean), asr_ms / 1000)
        except Exception as exc:  # noqa: BLE001 -- reported back over the socket
            log.exception("review-ipc: decode failed")
            result.update(ok=False, error=str(exc))
        finally:
            done.set()

    # ------------------------------------------------------------------ F2
    def _toggle_review(self) -> None:
        """F2. Show the review window, or hide it if it is already in front.

        The decision is the review process's, not this one's: it is the only process that
        can see whether its window is the foreground window at the moment the key was
        pressed, and asking over the wire and then deciding here would be two round trips
        and a race. If nothing answers, there is no review process yet and one is spawned
        -- which shows its window on its own.
        """
        self._reach_review("toggle")

    def _open_review(self) -> None:
        """The tray's "Review dataset". Same path as F2 except that it never hides: a
        deliberate click on a menu item is a request to see the window."""
        self._reach_review("show")

    def _open_cleanup(self) -> None:
        """The tray's "Cleanup text (experimental)".

        The same one-process-owns-the-window path as Review, with one extra instruction
        for the far end: switch to the Cleanup tab and bring the recording that is
        selected there along, so the tab opens on the phrase rather than an empty box.
        Loading the language model is the review process's business, on entering the tab.
        """
        self._reach_review("cleanup")



def main() -> int:
    setup_logging()
    if not claim_single_instance():
        W.MessageBoxW(None, "PushToTalk is already running.", "PushToTalk",
                      W.MB_ICONINFORMATION | W.MB_TOPMOST)
        return 1
    log.info("starting up (pid %d)", os.getpid())
    try:
        return App().run()
    except Exception as exc:
        log.exception("fatal error")
        W.MessageBoxW(None, f"{type(exc).__name__}: {exc}\n\n"
                            f"See {Path(cfg.LOG_DIR) / 'pushtotalk.log'}",
                      "PushToTalk failed to start", W.MB_ICONERROR | W.MB_TOPMOST)
        return 2
