"""Wiring: hotkey -> record -> transcribe -> paste, plus the commands around it.

Threads, and why there are exactly these:

* **main** -- owns the keyboard hook, the OSD and the tray icon, and runs the one Win32
  message loop all three need. It must never block, or the hook gets dropped by Windows.
* **worker** -- one thread, so dictations are strictly serialised. Everything slow lives
  here: capture, inference, clipboard and focus work.
* **loader** -- constructs the model and warms it up, so hotkeys are live immediately.
  Pressing the key during load records straight away and only the transcription waits.
  Only exists under `model_policy = "always"`; the other two policies load on the worker
  thread, when a dictation actually needs the model (see `_ensure_model`).
* **update watchdog** -- a daemon that `git fetch`es and counts how far behind
  `origin/main` this checkout is, once shortly after startup and then every
  `update_check_hours`. It is a thread of its own for the same reason the two below are:
  it does network I/O (a fetch, and on a no-`.git` install one HTTP GET), and the only
  two threads it could otherwise have shared are the keyboard hook's (300 ms budget) and
  the worker's (which must never be blocked behind a socket while a dictation waits). It
  publishes an immutable `updater.Status` and nothing else.
* **model-idle watchdog** -- a daemon that ticks every `cfg.MODEL_IDLE_TICK_SEC` and,
  under `model_policy = "cached"`, *queues* an unload once the model has gone unused for
  `model_idle_min`. It never touches the engine itself: the unload runs on the worker
  thread like every other action, so it is serialised against every `Engine.transcribe()`
  the same way a review decode already is.
* **media** -- a single-slot executor, so pause and resume can never run out of order
  and leave your music paused forever.
"""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import statistics
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import archive, asr, config as cfg, engines, media, micui, paste, recorder
from . import reviewipc, service, settings, text, updater
from . import winapi as W
from .hotkeys import HookListener, pump_messages
# Re-exported: it lives in its own module so `cli._run` can configure logging
# *before* importing this one -- see logsetup's docstring.
from .logsetup import setup_logging
from .osd import KeyHint, LiveFrame, StatusWindow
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
# The review window asking to paste a repaired string over the text this process last
# pasted -- the closing half of F2's repair loop. Same stash-then-queue split as the
# decode above, and for the same reason: the accept thread only moves bytes, the worker
# thread does the pasting, so it is serialised against live dictation.
# See App._handle_review_apply/_run_review_apply.
_ACTION_REVIEW_APPLY = "review_apply"
# The tray menu's update line was clicked: refuse with a reason, or spawn the separate
# process that pulls, syncs and restarts -- see App._show_update.
_ACTION_UPDATE = "update"
# Drop the model out of VRAM. Queued by the idle watchdog (model_policy="cached") and
# never run on it: it goes through the worker thread so it cannot land in the middle of a
# decode -- see _IdleUnloader and App._unload_model.
_ACTION_UNLOAD_MODEL = "unload_model"
# Stop this instance and start a fresh one. Added 2026-09-09 with `App._cuda_lost`: a
# process whose CUDA context the machine's sleep destroyed can only be fixed by replacing
# it, and until now the only ways to do that were a console (`ptt restart`) or Quit
# followed by remembering how it is normally started. See App._restart_app.
_ACTION_RESTART = "restart"

# How often `_ensure_model` re-checks whether the load it is waiting on is still running.
# Not a latency knob: the model arriving sets `_model_ready` and the wait returns at once.
# It only bounds how long a *failed* load holds the worker, which is why it is coarse.
_LOAD_WAIT_POLL_SEC = 0.1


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


class _UpdateWatcher:
    """`git fetch`es and counts how far behind the tracking branch this checkout is: once
    shortly after startup, then every `update_check_hours`.

    Same `threading.Event`-as-sleep-and-stop shape as `_TrayTicker`, `_ProgressTicker`
    and `_IdleUnloader`, and a daemon thread for a reason that is one step stronger than
    theirs: this one does **network** I/O -- `git fetch`, or on an install with no `.git`
    one HTTP GET. Neither of the two threads that could have carried it can afford that
    -- the keyboard hook's thread has Windows' 300 ms `LowLevelHooksTimeout` over it, and
    the worker thread is the one a dictation queues behind. A fetch that takes
    `UPDATE_FETCH_TIMEOUT_SEC` to fail on either of them would be a real cost for the
    least important thing this program does.

    It publishes and it never decides anything else. `on_status` gets an immutable
    `updater.Status` -- the tray tooltip, the icon badge and the menu line are the app's
    business, not this thread's. `on_news` is asked whether a banner may go up *now* and
    answers False while a dictation is in flight; the tag is only recorded as announced
    when it actually was, so a deferred banner comes back on the next tick rather than
    being lost.

    Three things it does before any request leaves the machine:

    * **The answer is published first with no network at all.** On a checkout that is
      not a cached guess but the *current* truth: `updater.cached_status()` reads the
      behind/ahead counts straight out of `.git` in 42 ms, from whatever the last fetch
      left there. A restart therefore never loses the badge, even for a moment. It is
      published *without* announcing: nothing was discovered, this is what was already
      known, and re-announcing at every startup is exactly the nagging this feature must
      not become.
    * **`update_check` is re-read on every tick**, so switching it off in settings.json
      stops the next request without a restart -- and clears the badge, because leaving
      one up would be indicating something the app is no longer allowed to verify.
    * **`is_due` is asked before every fetch**, not just a timer. That is what makes a
      restart cheap: an instance restarted six times in an afternoon fetches once -- and
      because the counting half is local and free, each of those six restarts still shows
      the right number.

    The tick is coarse (`cfg.UPDATE_CHECK_TICK_SEC`, ten minutes) for the same reason
    `_IdleUnloader`'s is: the thing being measured is hours. A tick that finds nothing due
    costs one settings.json read and one read of the state file.
    """

    def __init__(self, on_status: Callable[[updater.Status], None],
                 on_news: Callable[[updater.Status], bool],
                 first_delay: float | None = None,
                 tick: float | None = None) -> None:
        self._on_status = on_status
        self._on_news = on_news
        self._first_delay = (cfg.UPDATE_FIRST_CHECK_SEC if first_delay is None
                             else first_delay)
        self._tick = cfg.UPDATE_CHECK_TICK_SEC if tick is None else tick
        self._last: updater.Status | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="update")
        self._thread.start()

    def stop(self) -> None:
        """Signalled, not joined -- same as `_IdleUnloader.stop`. Nothing is written
        after it that a tick in flight could land on top of, and shutdown must not wait
        out a ten-minute sleep for a thread whose only job is a tray badge."""
        self._stop.set()

    def _run(self) -> None:
        try:
            self._offer(updater.cached_status(), announce=False)
        except Exception:
            log.exception("could not publish the last known update check")
        if self._stop.wait(self._first_delay):
            return
        while True:
            try:
                self._tick_once()
            except Exception:
                # Never fatal: a dead watchdog costs a badge forever, and a live one that
                # failed once costs nothing.
                log.exception("the update check tick failed")
            if self._stop.wait(self._tick):
                return

    def _tick_once(self) -> None:
        enabled, _source = settings.effective_update_check()
        if not enabled:
            if self._last is not None and self._last.available:
                self._offer(updater.Status(updater.UNKNOWN, self._last.build,
                                           "the update check is switched off"),
                            announce=False)
            return
        hours, _hours_source = settings.effective_update_check_hours()
        if updater.is_due(updater.read_state(), hours):
            self._offer(updater.check())
        else:
            # Nothing to fetch, but the *counts* are re-read anyway: they are local and
            # free, and this checkout may have been pulled or committed to by hand since
            # the last tick. It also gives a banner deferred by a dictation in flight
            # another go -- `pending_announcement` is what keeps that from repeating once
            # it has actually been shown.
            self._offer(updater.cached_status())

    def _offer(self, status: updater.Status, *, announce: bool = True) -> None:
        self._last = status
        self._on_status(status)
        if not announce:
            return
        tag = updater.pending_announcement(status)
        if tag and self._on_news(status):
            updater.mark_announced(tag)


class _IdleUnloader:
    """Watches for the model going unused, under `model_policy = "cached"`.

    The whole point of the "cached" policy is that a machine which dictates twice a day
    does not hold 3.1 GB of VRAM between the two (see MODEL_POLICY in config.py). Something
    has to notice the gap, and the two threads that could have -- the keyboard hook's and
    the OSD's live tick -- are the two with the 300 ms `LowLevelHooksTimeout` budget over
    them, so neither may grow a job that reads settings.json, let alone one that could end
    up destroying a CUDA context. Hence a daemon thread of its own, the same
    `threading.Event`-as-sleep-and-stop shape `_TrayTicker` and `_ProgressTicker` already
    use.

    It decides and queues; it never unloads. `on_idle` puts `_ACTION_UNLOAD_MODEL` on the
    action queue and the *worker* thread does the work, which is what makes the unload
    serialised against every `Engine.transcribe()` in the process -- the same property
    that makes a review decode safe (see `App._handle_review_decode`). A tick that raises
    is logged and the watchdog keeps going: an idle model left resident costs VRAM, a dead
    watchdog thread costs it forever.

    The tick is deliberately coarse (`cfg.MODEL_IDLE_TICK_SEC`, 30 s): the thing being
    measured is fifteen *minutes*, so a finer tick would buy nothing and cost a
    settings.json read for it.
    """

    def __init__(self, tick_sec: float, is_idle: Callable[[], bool],
                 on_idle: Callable[[], None]) -> None:
        self._tick = tick_sec
        self._is_idle = is_idle
        self._on_idle = on_idle
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="model-idle")
        self._thread.start()

    def stop(self) -> None:
        """Signalled, not joined -- unlike `_TrayTicker.stop`, nothing here is written
        after it that a tick in flight could land on top of, and shutdown must not wait
        up to a full tick for a thread whose only job is to save memory."""
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self._tick):
            try:
                if self._is_idle():
                    self._on_idle()
            except Exception:
                log.exception("the model-idle watchdog tick failed")


@dataclass(frozen=True)
class _Decoded:
    """One engine's finished answer for one recording.

    The shape `_transcribe` works in once it stops caring which engine produced what:
    the paste comes from one of these and the archive is written from one or two of them.
    `clean` is the hallucination-filtered text that gets pasted, `raw` the unfiltered one
    (stored only when the two differ -- see `archive.make_decode`).
    """

    engine: str
    clean: str
    raw: str
    asr_ms: float
    settings: dict | None


class _CompanionRun:
    """One companion engine decoding one recording, on a thread of its own.

    This is what "run both engines at once" actually is. The worker thread owns Whisper
    (it is serialised there against every review decode and the whole model-lifetime
    machinery), so every *other* engine in the set gets a thread, started before the
    Whisper decode so the two overlap. Measured on this archive, a median 18.5 s dictation
    costs Whisper ~2.0 s on the GPU and GigaAM ~0.45 s on the CPU: run in parallel the
    companion is finished about 1.5 s before the engine already being waited for, so it
    adds nothing to the wait at all (GIGAAM.md, "The merge idea, and what it would cost").

    **It archives itself, and that is the part with a race in it.** The companion usually
    finishes *before* the primary, i.e. before `archive.store()` has created the record --
    and whether there will be a record at all is not known until the primary decode comes
    back, since a take that turns out silent is archived nowhere. So the worker tells this
    object which it was, once it knows: `keep(stem)` or `discard()`. Whichever of the two
    threads gets there second does the append, under this object's own lock, which is why
    neither has to wait for the other. `archive.append_companion` is safe to call from
    here: it takes the same cross-process record lock `append_decode` does.

    **Nothing here can fail a dictation.** A companion that raises -- a model that is not
    installed, an onnxruntime that will not start -- records the reason as the companion's
    `error` and is otherwise invisible: the paste, the primary transcript and the record
    are exactly what they would have been with no companion configured. The one exception
    is when this engine *is* the paste engine, where the worker waits for it and reports
    its failure like any other decode failure.
    """

    def __init__(self, engine, audio, data_dir: Path, duration_s: float) -> None:
        self.engine = engine
        self.name = getattr(engine, "name", "?")
        self.text: str = ""
        self.raw_text: str = ""
        self.asr_ms: float | None = None
        self.settings: dict | None = None
        self.error: str | None = None
        self.done = False
        self._data_dir = data_dir
        self._duration_s = duration_s
        self._lock = threading.Lock()
        self._stem: str | None = None
        self._keep = False
        self._archived = False
        self._thread = threading.Thread(
            target=self._run, args=(audio,), daemon=True,
            name=f"companion-{self.name}",
        )

    def start(self) -> None:
        self._thread.start()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the decode is over. True if it finished within `timeout`."""
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self, audio) -> None:
        started = time.monotonic()
        try:
            if not self.engine.ready:
                self.engine.load()
                started = time.monotonic()
            segments = self.engine.transcribe(audio)
            self.asr_ms = (time.monotonic() - started) * 1000
            # The same two-line treatment a primary decode gets, and for the same reason:
            # `raw_text` is only stored when the blocklist actually changed something, so
            # its presence is the signal. It has never fired on GigaAM output -- that
            # model does not produce the subtitle-credit artefact large-v3 does -- which
            # makes running the filter here nearly free and its one hit, if it ever comes,
            # worth knowing about.
            self.text = text.clean(segments)
            self.raw_text = text.join_segments(segments, drop_hallucinations=False)
            self.settings = self.engine.effective_options()
            log.info("companion %s: %d chars in %.2f s", self.name, len(self.text),
                     (self.asr_ms or 0) / 1000)
        except Exception as exc:  # noqa: BLE001 -- a companion may never cost a dictation
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("companion %s failed: %s", self.name, self.error)
        finally:
            with self._lock:
                self.done = True
                if self._keep:
                    self._archive()

    def keep(self, stem: str) -> None:
        """The recording was archived under `stem`; write this companion into its record
        now, or as soon as the decode finishes. Worker thread."""
        with self._lock:
            self._keep = True
            self._stem = stem
            if self.done:
                self._archive()

    def discard(self) -> None:
        """There is no record to write into -- the take was silent, or the primary decode
        failed -- so this result is dropped. Worker thread."""
        with self._lock:
            self._keep = False

    def _archive(self) -> None:
        """Caller holds `self._lock`. Never raises: `append_decode`'s contract is that a
        lost decode is worse than a stopped sweep, but a companion is a comparison aid,
        and losing the paste over one would invert that trade."""
        if self._archived or self._stem is None:
            return
        self._archived = True
        try:
            archive.append_companion(
                self._data_dir, self._stem,
                archive.make_companion(
                    self.name, self.text, raw_text=self.raw_text, source="live",
                    asr_ms=self.asr_ms, settings=self.settings, error=self.error,
                ),
                duration_s=self._duration_s,
            )
        except Exception:  # noqa: BLE001
            log.exception("archiving the %s companion for %s failed", self.name,
                          self._stem)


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


def latch_hints(rec_key: str, latch_key: str,
                stop_key: str) -> tuple[KeyHint | None, KeyHint | None]:
    """The recording line's two keycap hints: (while held, once latched).

    While the dictation key is held the line *offers* the latch -- `[Space] lock`, an
    outline in grey. Once latched it says how to get out -- `[Esc] [F1] stop`, filled in
    the accent colour -- because a recording that no longer needs a key held is exactly
    the one that is easy to forget is still running. (None, None) when the latch is off.
    """
    if not latch_key:
        return None, None
    stops = tuple(k for k in (stop_key, rec_key) if k)
    return KeyHint((latch_key,), "lock"), KeyHint(stops, "stop", active=True)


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


# --------------------------------------------------- F2 arms the last paste
@dataclass(frozen=True)
class _Pasted:
    """One successful delivery: what went out, where, and which archive entry it was.

    Only ever built for `paste.Outcome.OK` -- a dictation left on the clipboard because
    the target was gone is not something a later F2 can go back and select.
    """
    text: str
    hwnd: int
    stem: str | None
    at: float          # wall clock, for the log and the review window's own report


def arm_refusal(last: _Pasted | None, *, foreground: int, target_alive: bool,
                max_chars: int) -> str | None:
    """Why F2 must not try to re-select the last paste, or None if it may.

    Pure, and separated out because every branch here is a decision about someone else's
    window rather than about this program:

    * **Nothing pasted yet** (or the last delivery did not succeed) -- nothing to find.
    * **The target window is gone.** Its handle may even have been reused by now, which
      is exactly why this is checked before any key is injected.
    * **Focus has moved on.** The keystrokes go to whatever is focused *now*, not to a
      handle, so re-selecting means injecting into the wrong window -- and the one case
      where that would be actively destructive is F2 pressed while the review window
      itself is in front (the toggle that means "hide"), where the keys would land in
      "My text". Rather than ask the review process whether it is in front and then race
      the answer, this asks Windows the question that actually matters: is the window I
      pasted into the one that will receive what I inject? A hide can never pass it.
    * **Too long.** See config.py's SELECT_BACK_MAX_CHARS -- 2N+2 injected events at
      ~2.8 ms each end to end, so this is a latency ceiling, not a correctness one.
    """
    if last is None or not last.text:
        return "nothing has been pasted yet"
    if not target_alive:
        return "the window that was pasted into is gone"
    if foreground != last.hwnd:
        return "focus has moved since the paste"
    if len(last.text) > max_chars:
        return (f"the paste is {len(last.text)} characters, over the "
                f"{max_chars}-character limit for re-selecting it")
    return None


def armed_payload(target: _Pasted, title: str) -> dict:
    """What the review window is told about an armed target, on the show/toggle command.

    Enough to describe honestly what Apply would overwrite -- which window, how much text
    and which recording it came from -- plus the handle, so that window can grey Apply out
    by itself once the target stops existing rather than only finding out on the click.
    """
    return {"armed": True, "target_hwnd": target.hwnd, "target_title": title,
            "chars": len(target.text), "stem": target.stem}


def unarmed_payload(reason: str) -> dict:
    """The other half of `armed_payload`: nothing is armed, and why.

    Sent rather than omitted, because "no payload at all" already means something else --
    the tray's own Show, which leaves whatever the window knew alone (see
    `review._drain_commands`).
    """
    return {"armed": False, "reason": reason}


def copy_timeout_for(count: int) -> float:
    """How long to wait for the verification copy of a `count`-character selection."""
    return cfg.SELECT_BACK_COPY_TIMEOUT_SEC + count * cfg.SELECT_BACK_COPY_PER_CHAR_SEC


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
        # Every engine in the set other than Whisper, built on first use and then kept --
        # `engines.create` is cheap (it constructs an unloaded object), but the *model*
        # behind it is not, and a fresh engine per dictation would reload 300 MB of ONNX
        # every time. Only ever touched on the worker and loader threads, both of which
        # go through `_companion_engine`.
        #
        # Whisper deliberately keeps its own attribute rather than joining this dict.
        # Everything special in this file is special because of CUDA -- the `_cuda_lost`
        # latch, the key-down preload's own thread, the review-IPC decode, the idle
        # watchdog's VRAM arithmetic -- and none of it is true of an engine that never
        # touches the GPU. Folding the two would mean a dict lookup at every one of those
        # sites and a branch inside most of them.
        self._companions: dict[str, engines.Engine] = {}
        # The names a companion load is already running for, so a second key-down during
        # the first one does not start a second load of the same model.
        self._companion_loading: set[str] = set()
        # "the model is loaded and usable right now" -- set by whichever load got there
        # first (the startup preload under model_policy="always", or a lazy load on the
        # worker thread under the other two), cleared again by _unload_model. Only
        # _ensure_model's "wait for the preload" branch actually blocks on it; everything
        # else asks the engine itself, which is the thing that can also become unloaded.
        self._model_ready = threading.Event()
        # Set for exactly as long as the startup loader thread is running, so a dictation
        # that arrives during it waits for that load instead of starting a second one --
        # see _ensure_model.
        self._preloading = threading.Event()
        # A strict subset of the above: set only while the *startup* preload runs. The
        # review-IPC decline is the one thing that has to tell the two apart -- a load
        # started by a key-down is over in 2.4-2.7 s and the worker serves the review
        # decode right after it, whereas the startup one can be 9.5 s plus a warm-up.
        self._startup_preloading = threading.Event()
        # Monotonic clock of the last thing that used the *Whisper* model (a load, a
        # dictation, a review decode). Written on the worker/loader threads, read on the
        # watchdog's; a float assignment is atomic enough for a fifteen-minute threshold.
        # Initialised to "now" rather than 0.0: time.monotonic() is time since boot on
        # Windows, so a zero would read as "idle for days" the moment a model appeared.
        self._model_used = time.monotonic()
        # The same clock, one per companion, because each engine now has a lifetime
        # policy of its own (config.py's GIGAAM_POLICY). One shared clock was the bug
        # this splits up: it was only ever touched by Whisper's load and decode, so on a
        # machine where Whisper cannot run -- the owner's, after a sleep killed its CUDA
        # context -- it stood still at process start, every tick read "idle for hours",
        # and GigaAM was dropped 30 s after each dictation and reloaded on the next one.
        # That turned a once-per-session GIL freeze (see GIGAAM_POLICY) into a
        # once-per-dictation one. Keyed by engine name and written on the loader and
        # worker threads, same as the scalar above.
        self._companion_used: dict[str, float] = {}
        # Started in run() whatever the policy, because the policy is read fresh on every
        # tick -- switching to "cached" at runtime must not need a restart to be watched.
        self._idle_unloader: _IdleUnloader | None = None
        # Set once, and never cleared, the first time a CUDA failure this process cannot
        # come back from is seen (asr.CudaContextLost -- the machine slept and took the
        # context with it). It is a one-way latch on purpose: there is no in-process
        # recovery, so every later load would fail identically, and re-discovering that
        # costs ~2 s in front of a dictation plus a banner naming a library error instead
        # of the one action that helps. Written on the loader or worker thread and read on
        # both plus the tray menu's -- a plain string assignment, the same argument
        # `_model_used` and `_update` make above.
        self._cuda_lost: str | None = None
        # The newest answer from the update watchdog, or None until it publishes its
        # first one (which it does from the state file, before any network, within
        # milliseconds of run()). Written on the watchdog's thread and read on the main
        # thread by the tray menu's label callable and by _tooltip -- a plain assignment
        # of a frozen dataclass, the same argument `_model_used` makes: there is no
        # window in which a reader sees half of it.
        self._update: updater.Status | None = None
        self._update_watcher: _UpdateWatcher | None = None
        # What the tooltip last said this app was doing, so that news arriving from the
        # watchdog can be folded into it without the watchdog having to know the state.
        self._tray_status = "starting"
        # settings.json wins over config.py; keeping the source around means the log and
        # the device report can say which file the current microphone came from.
        self._mic, self._mic_source = settings.effective_mic()
        # The two hotkeys: read once here, at startup, same restart-only semantics as
        # compute_type/model_dir -- there is no live teardown/reinstall of the keyboard
        # hook, so a settings.json change only takes effect on the next restart. Settings/
        # Review/Quit have no chord at all any more -- tray-click only, see run().
        self._hotkey_rec, _ = settings.effective_hotkey_rec()
        self._hotkey_review, _ = settings.effective_hotkey_review()
        # The hands-free latch (cfg.HOTKEY_LATCH): the hook owns the key handling, this
        # side owns whether a recording is actually latched. `_listener` is kept so a
        # latch that landed on no recording can be handed back -- see `_latch_recording`.
        self._latch_offer, self._latch_stop = latch_hints(
            self._hotkey_rec, cfg.HOTKEY_LATCH, cfg.HOTKEY_LATCH_STOP)
        self._latched = False
        self._listener: HookListener | None = None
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
        self._pending_review_apply: tuple | None = None

        # --- F2's repair loop (see arm_refusal/armed_payload above and CLAUDE.md).
        # The last *successful* paste, so F2 can go back and select it; None until one
        # happens, and replaced by a later Apply's own paste so the loop can be run twice
        # without another F2.
        self._last_paste: _Pasted | None = None
        # The same object once the selection has been verified byte for byte in the
        # target window, i.e. what Apply is allowed to overwrite. Never set on a
        # mismatch: a wrong selection standing in someone's document is the one outcome
        # this whole path exists to avoid.
        self._armed: _Pasted | None = None
        # Whether that verified selection is still standing there. F2 leaves it standing
        # (that is the visible half of the feature); a paste replaces and collapses it, so
        # the next Apply has to select it again before it can verify anything.
        self._selection_standing = False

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
            templates = tuple(h for h in (self._latch_offer, self._latch_stop) if h)
            self._osd.show_live(self._rec_frame, label_template=_REC_LABEL_SILENT,
                                value_template=_ELAPSED_TEMPLATE,
                                hint=self._latch_offer, hint_templates=templates)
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
        self._tray_status = state
        if self._tray is not None:
            self._tray.set_status(self._tooltip(state), active=state == "recording")

    def _tooltip(self, state: str) -> str:
        """What the tray tooltip says: this app's state, plus the update news if there is
        any.

        The news is a suffix rather than a line of its own because a tooltip is one line
        of at most 127 characters (`Tray.set_status` truncates), and because it must not
        displace the state -- "recording" is the thing being looked for when someone
        hovers the icon mid-dictation.

        A lost CUDA context replaces the state instead of suffixing it, and is the one
        thing that outranks the update news. It has to: every caller that writes a state
        here writes an ordinary one ("idle", from `_finish_recording`'s `finally`, is the
        first thing that lands after the failure), and an icon in the tray reading "idle"
        is a claim that the next F1 will work. That was the third part of the 2026-09-09
        loss -- the app looked completely alive, tray icon and all, and only dictating
        into it revealed otherwise.
        """
        if self._cuda_lost is not None:
            return "PushToTalk — GPU context lost — restart needed"
        text = f"PushToTalk — {state}"
        news = self._update.news() if self._update is not None else ""
        return f"{text} — {news}" if news else text

    # ------------------------------------------------------------------ update check
    def _publish_update(self, status: updater.Status) -> None:
        """The update watchdog's answer, landing on the tray. Runs on **its** thread.

        Three surfaces, one call: the icon badge (`Tray.set_update`, which is a no-op when
        the answer has not changed), the tooltip suffix, and -- for free -- the menu line,
        which is a callable evaluated when the menu opens and therefore needs nothing but
        the attribute below to be current.

        The tooltip is left alone while a recording is running: `_TrayTicker` owns it for
        those seconds and rewrites it every second anyway, so writing "PushToTalk —
        recording" here without the elapsed time would only make it flicker backwards.
        """
        self._update = status
        if self._tray is not None:
            self._tray.set_update(status.available)
        if not self._recording:
            self._tray_state(self._tray_status)

    def _announce_update(self, status: updater.Status) -> bool:
        """One OSD line for a version not announced before. True if it actually went up.

        Never over a dictation: the OSD is the recording line, the "Transcribing ..."
        progress bar and the paste result, in that order, and none of them may be
        replaced by news that has been true for hours and will still be true in ten
        minutes -- which is when the watchdog offers it again (see `_UpdateWatcher`).

        Not `error=True`. The red banner means something went wrong and was measured into
        being loud for that (see CLAUDE.md's alert decision); a release existing is not a
        failure, and spending the loudest thing on screen on it would make it mean less
        the next time capture dies.
        """
        if self._recording or self._busy.is_set():
            log.info("update: holding the banner, a dictation is in flight (%s)",
                     status.news())
            return False
        self._status(f"PushToTalk update: {status.news()} — Update in the tray menu",
                     cfg.UPDATE_BANNER_MS)
        return True

    def _update_line(self) -> str:
        """The tray menu's update line, worked out each time the menu is opened.

        Neutral when there is nothing to say, rather than absent: the menu is built once
        for the life of the app, so the item cannot come and go -- what changes is the
        text and whether it is clickable (`_update_available`, greyed otherwise). It
        deliberately does not distinguish "up to date" from "ahead", "diverged" or
        "could not tell" here; those are sentences, and `ptt update` is where sentences
        go.

        It reads as an *action* rather than as a report ("Update -- 3 commits behind",
        not "3 commits behind"), because that is what clicking it does.
        """
        status = self._update
        if status is None or not status.available:
            return "No new version"
        return f"Update — {status.news()}"

    def _update_available(self) -> bool:
        status = self._update
        return status is not None and status.available

    def _show_update(self) -> None:
        """`_ACTION_UPDATE`: the update line was clicked. Runs on the worker thread.

        The owner's ask, in their own words: *"я хочу кнопку обновить прямо из
        приложения, то есть там где вот кликаю на правую кнопку мыши на контекст"* -- and
        for how: `git pull --ff-only` + `uv sync` + restart.

        What happens here is deliberately *only* the refusals and the spawn, in this
        order:

        1. **Never over a dictation.** A recording in flight or a transcription still
           running (`_recording`, `_busy`) means an update would stop the app mid-word
           and lose it. Refused, loudly, and said rather than queued -- queueing would
           mean the app disappearing some seconds later for reasons the person had
           stopped connecting to their click.
        2. **No `.git`: open the releases page instead.** An unpacked release zip has
           nothing to pull. The owner's own call -- *"если .git нет — просто открывает
           страницу релиза"*.
        3. **Anything else in the way is reported here**, in-process, *without spawning
           anything and without stopping the instance*. `updater.blockers()` costs one
           42 ms `git status` on this thread, and the alternative -- spawn a console that
           refuses -- would be a window appearing and a refusal to read for the most
           common case on the owner's own machine, a dirty tree.
        4. **Only then spawn.** `updater.spawn_apply()` starts a separate process,
           because this one is about to be stopped by it and cannot `uv sync` over its
           own venv. This method returns to the action loop immediately.
        """
        if self._recording or self._busy.is_set():
            log.info("update: refused, a dictation is in flight")
            self._status("Not while dictating — try the update again in a moment",
                         cfg.UPDATE_REFUSED_MS, error=True)
            return
        if not updater.is_git_checkout():
            page = updater.releases_page()
            log.info("update: no .git here, opening %s", page)
            self._status(f"No .git — opening {page}", cfg.UPDATE_BANNER_MS)
            try:
                os.startfile(page)  # the default browser, no webbrowser import needed
            except OSError:
                log.exception("could not open %s", page)
            return
        state = updater.git_state()
        reasons = updater.blockers(state)
        if reasons:
            log.info("update: refused -- %s", "; ".join(reasons))
            self._status(f"Cannot update: {reasons[0]}", cfg.UPDATE_REFUSED_MS,
                         error=True)
            return
        if not state.behind:
            _verdict, detail = updater.compare_commits(state)
            self._status(detail, 2500)
            return
        ok, message = updater.spawn_apply()
        log.info("update: %s", message)
        self._status(message, cfg.UPDATE_BANNER_MS, error=not ok)

    # ------------------------------------------------------------------ restart
    def _restart_line(self) -> str:
        """The restart item's label, resolved each time the menu opens.

        Ordinarily just "Restart". When `_cuda_lost` is latched it says so, because the
        menu is where somebody goes looking after a dictation failed and the tooltip told
        them a restart is needed -- and a line reading "Restart" beside one reading "Quit"
        does not, on its own, look like the answer to anything.
        """
        return ("Restart (required — GPU context lost)" if self._cuda_lost is not None
                else "Restart")

    def _restart_app(self) -> None:
        """`_ACTION_RESTART`: the restart line was clicked. Worker thread.

        Refuses over a dictation for exactly the reason `_show_update` does -- a
        recording or a transcription in flight would be ended mid-word by the `stop()`
        this is about to spawn, and losing an utterance is what this whole change is
        about not doing. Said rather than queued: an app that vanished some seconds after
        a click has stopped being connected to the click.

        The exception is a latched `_cuda_lost`. There, `_busy` may well be set -- the
        failure surfaces *inside* a dictation, and the click that follows it is somebody
        acting on the banner while the worker is still finishing that dictation off --
        and there is nothing left to protect anyway: no further dictation in this process
        can produce a transcript. Refusing would be refusing the one action that helps,
        on the grounds of protecting something that cannot happen.
        """
        if self._cuda_lost is None and (self._recording or self._busy.is_set()):
            log.info("restart: refused, a dictation is in flight")
            self._status("Not while dictating — try the restart again in a moment",
                         cfg.UPDATE_REFUSED_MS, error=True)
            return
        ok, message = service.spawn_restart()
        log.info("restart: %s", message)
        self._status(message, cfg.UPDATE_BANNER_MS, error=not ok)

    # ------------------------------------------------------------------ startup
    def run(self) -> int:
        W.set_dpi_aware()
        self._main_thread_id = W.GetCurrentThreadId()
        if cfg.RAISE_PRIORITY and not W.raise_input_priority():
            log.warning("could not raise the process priority -- under heavy CPU load the "
                        "hotkey may be late")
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
                # Directly under the build identity, because it answers the next question
                # about the same subject: which build is this, and is there a newer one.
                # A callable label *and* a callable `enabled` -- the menu is built here,
                # once, seconds before the first check has even been made, so both the
                # text and whether the line does anything have to be resolved when the
                # menu opens. Greyed and reading "No new version" until there is one; see
                # App._update_line/_update_available and _show_update for what the click
                # does: refuse with a reason, open the releases page, or spawn the
                # separate process that pulls, syncs and restarts.
                MenuItem(self._update_line,
                         lambda: self._actions.put(_ACTION_UPDATE),
                         enabled=self._update_available),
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
                # Next to Quit, because it is the same kind of thing -- ending this
                # instance -- and because the state that most needs it is the one where
                # Quit is the only other honest option. A callable label so that a
                # process with a dead CUDA context says outright that restarting is the
                # fix, in the menu somebody has just opened to look for one.
                MenuItem(self._restart_line, lambda: self._actions.put(_ACTION_RESTART)),
                MenuItem("Quit", lambda: self._actions.put(_ACTION_QUIT)),
            ],
            idle_icon=cfg.ICON_IDLE,
            active_icon=cfg.ICON_RECORDING,
            update_icon=cfg.ICON_UPDATE,
            window_text=f"PushToTalk {build.short()}",  # read back by `ptt status`
        )

        worker = threading.Thread(target=self._worker, name="worker", daemon=True)
        worker.start()
        # The one part of the model-lifetime policy a later settings.json edit cannot
        # undo: whether this run preloaded. Everything else about the policy is read
        # fresh (see _ensure_model/_model_is_idle), but by the time anyone changes the
        # file, startup has either loaded the model or it has not.
        #
        # Per engine since 2026-09-14, and for GigaAM this is the *normal* path rather
        # than an opt-in: its default policy is "always" precisely so that its ~0.9 s of
        # held GIL is paid here, where no key is down, instead of at key-down where it
        # feeds the dictation key's auto-repeat to the focused window (config.py's
        # GIGAAM_POLICY).
        #
        # Before the hook is installed in line order -- but measured 2026-09-21, that
        # ordering does NOT hold at run time and this comment used to claim it did. The
        # load's first ~0.28 s is Python-level (the lazy `import onnxruntime`), which
        # yields the GIL every `sys.getswitchinterval()`, so it delays nothing; the main
        # thread reaches `listener.install()` at ~13 ms and the 603 ms encoder-session
        # freeze lands ~0.27 s later, behind a live hook. What `"always"` actually buys is
        # that the freeze is once per process start rather than once per dictation, not
        # that there is no hook to time out while it runs. Making the claim true is a
        # `join()` here, deliberately not applied -- see BACKLOG item 32 and CLAUDE.md's
        # "One model-lifetime policy per engine".
        running, _paste_engine = self._engine_plan()
        preloading_whisper = False
        for name in running:
            try:
                policy, policy_source, _idle, _idle_source = \
                    settings.effective_engine_lifetime(name)
            except KeyError:
                log.warning("no model-lifetime setting for %r -- not preloading it", name)
                continue
            log.info("%s policy %r (from %s)", name, policy, policy_source)
            if policy != "always":
                continue
            if name == engines.WHISPER:
                # Only when Whisper is actually in the set: a machine configured for
                # GigaAM alone must not pull 3.1 GB into VRAM at startup for a model
                # nothing is going to ask, which is the same rule `_begin_model_load`
                # already follows at key-down.
                preloading_whisper = True
                self._preloading.set()
                self._startup_preloading.set()
                threading.Thread(target=self._load_model, name="loader",
                                 daemon=True).start()
            else:
                self._begin_companion_load(name, startup=True)
        # Started regardless of the policy, so switching to "cached" at runtime is
        # watched without a restart -- the tick itself asks what the policy is, and
        # returns immediately when there is no model resident to drop.
        self._idle_unloader = _IdleUnloader(
            cfg.MODEL_IDLE_TICK_SEC, self._model_is_idle,
            lambda: self._actions.put_nowait(_ACTION_UNLOAD_MODEL))
        self._start_review_ipc()
        # Last, and with a delay of its own before its first request (see
        # cfg.UPDATE_FIRST_CHECK_SEC): nothing about the hotkey being live, the model
        # loading or the tray appearing may wait on a socket to github.com. Started
        # regardless of `update_check`, which the watchdog re-reads on every tick, so
        # switching it on later needs no restart -- the same shape as _IdleUnloader and
        # the model policy.
        self._update_watcher = _UpdateWatcher(self._publish_update, self._announce_update)

        listener = HookListener(
            ptt_key=self._hotkey_rec,
            commands={self._hotkey_review: _ACTION_REVIEW_TOGGLE},
            sink=self._enqueue,
            latch_key=cfg.HOTKEY_LATCH or None,
            stop_key=cfg.HOTKEY_LATCH_STOP or None,
        )
        self._listener = listener
        log.info("%s", build.line())
        log.info("microphone %r (from %s)", self._mic, self._mic_source)
        if preloading_whisper:
            self._status(f"Loading the model — hold {self._hotkey_rec} to dictate", 2500)
        else:
            # Nothing is loading that anybody would wait for, and saying otherwise would
            # be the first thing this line ever got wrong. A companion preloading in the
            # background does not change it: the whole reason its policy defaults to
            # "always" is that it lands before the first dictation rather than during
            # one, so there is nothing here to warn about.
            self._status(f"Ready — hold {self._hotkey_rec} to dictate "
                         f"(the model loads when you do)", 2500)
        self._tray_state(f"hold {self._hotkey_rec} to dictate")
        try:
            with listener:
                pump_messages(listener.on_hotkey)
        finally:
            self._shutdown()
        return 0

    def _shutdown(self) -> None:
        log.info("shutting down")
        if self._review_ipc is not None:
            self._review_ipc.close()
        micui.request_close()  # its thread is a daemon, but its audio stream is not
        if self._idle_unloader is not None:
            self._idle_unloader.stop()
        if self._update_watcher is not None:
            self._update_watcher.stop()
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

    def _load_model(self, *, startup: bool = True) -> None:
        """Load the model on a thread of its own. Two callers, and `startup` is which:
        the `model_policy = "always"` preload from `run()`, and `_begin_model_load()` on
        key-down under the two lazy policies.

        **A key-down load must not announce success, and must announce failure.** It runs
        while the OSD is showing the live recording line, and `_status()` is an ordinary
        `show()`, which cancels live mode -- so announcing a *successful* load would
        replace the elapsed counter and level bar mid-dictation with a line about an
        internal detail nobody asked about. That half is unchanged.

        The failure half was wrong, and it cost a real dictation on 2026-09-09. It used
        to stay quiet, on the reasoning that "`_ensure_model` is about to report the same
        failure where it belongs, in front of the missing transcript, and two banners for
        one problem is one too many". That reasoning holds only while the load might still
        succeed. What actually happened: the load failed **1.9 seconds** into the
        recording (a CUDA context the machine's overnight sleep had destroyed), the app
        said nothing, and the owner went on speaking for **55 more seconds** into a
        process that already knew it could not transcribe a word of it. The two banners
        this silence saved are not two banners for one problem -- they are 55 seconds
        apart, and the first one is the only one that can still stop somebody talking.

        So a failed key-down load is a red banner with `timeout_ms=0`: it stays for the
        rest of the recording, because that is exactly how long the news remains true.
        Cancelling live mode is the right trade here rather than a cost -- an elapsed
        counter over a dictation that cannot be decoded is the least useful thing that
        could be on that screen.

        **It reports and does not cancel the recording**, the same rule the silence
        warning follows (`_rec_frame`, BACKLOG item 12). `_ensure_model` retries the load
        at key-up and a failure that has cleared in the meantime -- another process
        freeing VRAM, say -- still produces the transcript. The one exception is a
        failure that provably cannot clear, `asr.CudaContextLost`, which latches
        `_cuda_lost` so that nothing retries it; even then the audio is kept (see
        `_transcribe`), so the words survive the restart.

        The warm-up rides with `startup` for the reason WARMUP is documented on in
        config.py: it does not make the first decode cheaper, it only moves the cost in
        front of whoever is waiting. At startup nobody is; on key-down it would delay
        `_model_ready` for a dictation that may end at any moment.

        `_preloading` is cleared in a `finally` rather than on the success path: a
        dictation waiting on it has to be released whether the load worked or not, or a
        failed load would strand the next `_ensure_model` on `_model_ready`
        forever. Cleared *after* `_model_ready` is set, so a waiter never observes the
        window where neither is true.
        """
        try:
            took = self._engine.load()
            if startup and cfg.WARMUP:
                took += self._engine.warm_up()
            self._touch_model()
            self._model_ready.set()
            if startup:
                self._status(
                    f"Ready — hold {self._hotkey_rec} to dictate (model {took:.1f}s)", 3000
                )
                self._tray_state(f"hold {self._hotkey_rec} to dictate")
            else:
                log.info("model loaded during the recording in %.1f s", took)
        except Exception as exc:
            log.exception("loading the model failed")
            # Latched before either banner, so that the message below is the useful one
            # and so that a dictation arriving in the meantime is refused at the door by
            # _begin_model_load/_ensure_model rather than after another 2 s of loading.
            if isinstance(exc, asr.CudaContextLost):
                self._cuda_lost = str(exc)
            # `timeout_ms=0` in both cases -- "until something replaces it". At startup
            # nothing will, and there is nothing else to look at; during a recording the
            # replacement is key-up's own outcome, which is exactly how long this needs
            # to be readable. See the docstring: the whole point of the second case is to
            # be on screen while there is still a decision to make about whether to keep
            # talking.
            self._status(self._cuda_lost or f"Model failed to load: {exc}", 0, error=True)
            if startup:
                self._tray_state("model failed to load")
        finally:
            self._preloading.clear()
            if startup:
                self._startup_preloading.clear()

    def _begin_model_load(self) -> None:
        """Start loading the model *now*, at key-down, so it lands while the recording
        is still running instead of after it.

        The owner's ask, and the arithmetic behind it: a load is 2.4-2.7 s and a typical
        dictation is longer than that, so overlapping the two removes the wait from the
        common case entirely rather than shortening it. Before this, the load began in
        `_transcribe` -- i.e. after key-up -- and every first dictation of a burst paid
        it in full with the person watching.

        On its own thread, not on the worker: the worker is what handles key-up, and a
        worker blocked in `load()` would leave the recorder capturing past the release
        for as long as the load took. That would put seconds of whatever-came-after into
        the utterance, which is a much worse bug than the delay this removes.

        Deliberately does not branch on `model_policy`, for the reason `_ensure_model`
        does not either: the question here is only whether a load is already resident or
        already running. Under `"always"` both guards are normally true and this returns
        at once; when a startup preload has *failed*, they are both false and this
        quietly retries it, which is strictly better than the old behaviour of waiting
        for the next dictation to discover the same thing.

        It *does* branch on `_cuda_lost`, which is not a contradiction of that: the two
        guards above ask "is a load needed", and this one asks "is a load possible at
        all". A destroyed CUDA context cannot be rebuilt in this process, so retrying it
        buys nothing and spends 2 s of the recording plus a banner. `_ensure_model` says
        the same thing at key-up, where somebody is waiting for an answer.

        **Since 2026-09-13 it loads the whole engine set, not only Whisper**, and the
        arithmetic is the same one: GigaAM's load is 1.09-1.11 s against a dictation
        that is usually longer, so overlapping the two removes the wait from the common
        case rather than shortening it. Whisper is skipped outright when it is not in the
        set -- a machine configured for `asr_engines: ["gigaam-v3"]` must not pull 3 GB
        into VRAM for a model nothing is going to ask.
        """
        running, _paste = self._engine_plan()
        if engines.WHISPER in running:
            self._begin_whisper_load()
        for name in running:
            if name != engines.WHISPER:
                self._begin_companion_load(name)

    def _begin_whisper_load(self) -> None:
        if self._cuda_lost is not None or self._engine.ready or self._preloading.is_set():
            return
        self._preloading.set()
        threading.Thread(
            target=self._load_model, kwargs={"startup": False},
            name="loader-keydown", daemon=True,
        ).start()

    # ------------------------------------------------------------------ the engine set
    def _engine_plan(self) -> tuple[list[str], str]:
        """`(engines to run, the one whose transcript is pasted)`, read fresh.

        Read fresh on every dictation and every key-down, like `model_policy` and unlike
        `compute_type`: nothing here is baked into an object at construction, so changing
        the engine set in the chooser reaches the very next dictation with no restart.
        The one thing a restart still decides is whether a model that is no longer in the
        set gets dropped promptly -- the idle watchdog does that within
        `MODEL_IDLE_TICK_SEC` under a lazy policy, and not at all under `"always"`.
        """
        running, _source = settings.effective_engines()
        paste_engine, _paste_source = settings.effective_paste_engine()
        return running, paste_engine

    def _companion_engine(self, name: str):
        """The live engine object for `name`, built on first use.

        Constructing one is cheap and loading one is not, so the object is kept for the
        life of the process even after its model has been unloaded -- `load()`/`unload()`
        are what cost, and both are on the object.
        """
        engine = self._companions.get(name)
        if engine is None:
            engine = engines.create(name)
            self._companions[name] = engine
        return engine

    def _begin_companion_load(self, name: str, *, startup: bool = False) -> None:
        """Start loading a companion's model on a thread. Two callers, and `startup` is
        which: `run()`'s preload under that engine's `"always"` policy, and key-down under
        the two lazy ones.

        A thread rather than the worker for exactly the reason the Whisper key-down load
        is on one: the worker handles key-up, and a worker inside `load()` would leave the
        recorder capturing past the release for as long as the load took.

        **The startup caller is the one that matters for the keyboard, and it is why
        `gigaam_policy` defaults to `"always"`.** A GigaAM load holds the GIL for ~0.9 s
        in one block (config.py's GIGAAM_POLICY has the measurement), which is three
        times Windows' `LowLevelHooksTimeout`, so for that second the hook callback
        cannot run and the dictation key's auto-repeat goes to the focused window
        instead. At startup nobody is holding a key; at key-down somebody is, by
        definition.

        A failure here is deliberately quiet -- one log line, no banner. Unlike Whisper's
        key-down load, which owns the transcript and whose failure means there will not be
        one, a companion that cannot load costs nothing anybody is waiting for; the
        decode's own thread will meet the same failure again in a moment and record it as
        the companion's `error`, which is where it belongs. The exception, as everywhere
        else in this feature, is a companion that is also the paste engine: there
        `_transcribe` waits for it and reports what it says. That holds for the startup
        load too -- a machine whose GigaAM weights are missing must still reach its
        hotkey, and `ptt doctor` is what says so in words.
        """
        if name in self._companion_loading:
            return
        try:
            engine = self._companion_engine(name)
        except Exception:  # noqa: BLE001 -- an unknown engine name must not stop a dictation
            log.exception("could not create the %s engine", name)
            return
        if engine.ready:
            return
        self._companion_loading.add(name)

        def load() -> None:
            try:
                took = engine.load()
                self._touch_companion(name)
                log.info("%s loaded %s in %.2f s", name,
                         "at startup" if startup else "during the recording", took)
            except Exception as exc:  # noqa: BLE001
                log.warning("loading %s failed: %s: %s", name, type(exc).__name__, exc)
            finally:
                self._companion_loading.discard(name)

        threading.Thread(target=load, name=f"loader-{name}", daemon=True).start()

    # ------------------------------------------------------------------ model lifetime
    def _touch_model(self) -> None:
        """Restart Whisper's idle clock. Called by every load and after every decode,
        live or review -- "idle" means "nothing has used the model since", so the review
        window borrowing it counts exactly as much as a dictation does."""
        self._model_used = time.monotonic()

    def _touch_companion(self, name: str) -> None:
        """The same, for one companion. Called where the companion is loaded and where a
        dictation starts one decoding -- the two things that "used it" can mean for an
        engine with no review-window path of its own."""
        self._companion_used[name] = time.monotonic()

    def _last_use(self, name: str) -> float:
        """When `name` was last used. An engine that is resident without ever having been
        touched (nothing can produce that today, but a future load path could) reads as
        used *now* rather than at the epoch, so a missing entry can never be the reason a
        model is dropped."""
        if name == engines.WHISPER:
            return self._model_used
        return self._companion_used.get(name, time.monotonic())

    def _any_engine_ready(self) -> bool:
        """Whether *any* engine is holding a model right now.

        The idle watchdog's cheapest check, and it has to span the whole set rather than
        ask Whisper: a machine running only GigaAM would otherwise never unload anything,
        because the attribute the watchdog used to read would be False forever.
        """
        return self._engine.ready or any(e.ready for e in self._companions.values())

    def _resident_engines(self) -> list[tuple[str, engines.Engine]]:
        """`(name, engine)` for every model currently in memory, Whisper included."""
        resident: list[tuple[str, engines.Engine]] = []
        if self._engine.ready:
            resident.append((engines.WHISPER, self._engine))
        for name, engine in self._companions.items():
            if engine.ready:
                resident.append((name, engine))
        return resident

    def _engines_to_drop(self, *, idle: bool,
                         now: float | None = None) -> list[tuple[str, engines.Engine]]:
        """Which resident models this moment's policies say to unload, and why.

        One function for both callers, because the question only differs in which policy
        it is looking for: the watchdog asks for the `"cached"` models that have gone
        unused for their own idle minutes (`idle=True`), and the end of a dictation asks
        for the `"per_dictation"` ones (`idle=False`).

        **Read fresh, per engine, every time**, which is what makes a `settings.json`
        edit reach a running process -- and what makes the two engines independent: since
        2026-09-14 each one has its own policy and its own idle minutes
        (`settings.effective_engine_lifetime`), so Whisper can be `"cached"` at an hour
        while GigaAM is `"always"`, which is the shipped default and the reason the
        keyboard hook is not frozen once per dictation (config.py's GIGAAM_POLICY).

        An engine whose name this build has no lifetime keys for is left resident: that
        can only mean the engine registry and the settings table have drifted apart
        (`settings._LIFETIME_ACCESSORS` has a test against exactly that), and dropping a
        model on the strength of a policy nobody chose for it is the worse guess.
        """
        now = time.monotonic() if now is None else now
        targets: list[tuple[str, engines.Engine]] = []
        for name, engine in self._resident_engines():
            try:
                policy, _psrc, idle_min, _isrc = settings.effective_engine_lifetime(name)
            except KeyError:
                log.warning("no model-lifetime setting for %r -- leaving it loaded", name)
                continue
            if idle:
                if policy == "cached" and now - self._last_use(name) >= idle_min * 60:
                    targets.append((name, engine))
            elif policy == "per_dictation":
                targets.append((name, engine))
        return targets

    def _unload_engines(self, targets: list[tuple[str, engines.Engine]]) -> None:
        """Drop the given models. Worker thread, so this is serialised against every
        `transcribe()` in the process -- the property that makes the unload safe at all.

        `Engine.unload()` never raises (see its docstring), and the `except` is there to
        hold a companion to that same contract: a model that will not go away costs
        memory, and nothing here may cost a dictation.

        `_model_ready` is cleared only when *Whisper* went, not when anything went. It is
        Whisper's own "there is a model to decode with" event, which `_ensure_model`
        waits on; clearing it because a companion was dropped would have been a lie about
        a model still sitting in VRAM.
        """
        released = False
        for name, engine in targets:
            try:
                if engine.unload():
                    released = True
                    if name == engines.WHISPER:
                        self._model_ready.clear()
            except Exception:  # noqa: BLE001 -- unload() promises not to raise; hold it to it
                log.exception("unloading %s failed", name)
        if released:
            self._tray_state(f"hold {self._hotkey_rec} to dictate")

    def _ensure_model(self) -> bool:
        """Worker thread only. Make sure there is a model to decode with.

        Three cases, and deliberately none of them branches on the policy -- the policy
        decides who *starts* a load, not what to do once the audio has already been
        recorded. Asking here would strand a dictation the moment someone edited
        `model_policy` from "cached" to "always" in a running session: nothing would ever
        preload, and this would wait for a preload that was never going to happen.

        * already resident -- the common case under every policy, and free.
        * a startup preload in flight -- wait for it. Starting a second load here would
          put two copies of large-v3 into VRAM to answer one dictation.
        * neither -- load it here and now, which is what "cached"/"per_dictation" mean.
          Measured on the reference RTX 5080: 2.4-2.7 s with a warm file cache, and
          deliberately *without* `warm_up()` (see WARMUP in config.py -- the warm-up does
          not make the first decode cheaper, it only moves the cost in front of it, and
          here someone is already waiting for their own words).

        Returns whether there is a usable model. A load that raises is left to the
        worker's own handler, which shows it: there is nothing useful to do with the
        audio without a model, and swallowing it here would leave "Transcribing ..." on
        screen over a decode that cannot happen.

        One behaviour this quietly fixes: a *failed* startup preload used to leave
        `_model_ready` unset forever, and `_transcribe`'s old `_model_ready.wait()` then
        blocked the worker thread for the life of the process -- every later dictation
        silently going nowhere. `_load_model` now clears `_preloading` in a `finally`, so
        the wait ends, `False` comes back, and `transcribe()` raises where the worker can
        report it.

        **The wait is bounded by `_preloading`, not by `_model_ready` alone, and that is
        the other half of the same bug.** Clearing `_preloading` in a `finally` releases
        the *next* caller, but a worker already sitting inside `_model_ready.wait()` was
        never released at all: `_model_ready` is only set on success, so a failed load
        left that thread blocked for the life of the process -- the very failure the
        paragraph above says was fixed. It was close to unreachable while the only load
        was at startup; a key-down load makes it a plain race on every dictation, so the
        wait now polls `_preloading` as well. An event that is only set on success cannot
        also mean "finished".

        **A fourth case, and it is a refusal rather than a load: `_cuda_lost`.** Once
        this process has met a CUDA context the machine's sleep destroyed, no load in it
        can ever succeed again (see `asr.CudaContextLost`). Raising here rather than
        loading gives the worker's own handler the one message that helps -- restart --
        instead of a library string and a 2 s wait for the same failure, and it gets that
        message in front of the person for every dictation until they act on it, not just
        the first.
        """
        if self._cuda_lost is not None:
            raise asr.CudaContextLost(self._cuda_lost)
        if self._engine.ready:
            return True
        if self._preloading.is_set():
            self._status("Waiting for the model to finish loading ...", 0)
            while self._preloading.is_set():
                if self._model_ready.wait(_LOAD_WAIT_POLL_SEC):
                    break
            return self._engine.ready
        self._status("Loading the model into VRAM ...", 0)
        self._tray_state("loading the model")
        took = self._engine.load()
        self._touch_model()
        self._model_ready.set()
        log.info("model loaded on demand in %.1f s", took)
        return True

    def _model_is_idle(self, now: float | None = None) -> bool:
        """The idle watchdog's whole decision, taken on the watchdog thread. `now` is an
        argument so the arithmetic can be walked in tests without sleeping through
        fifteen minutes -- the same shape `recorder.SilenceTracker` already uses.

        Cheapest check first: `ready` is an attribute read and is False for the whole
        time a fully lazy machine is not dictating, so the usual tick costs nothing and
        never opens settings.json at all. `_recording`/`_busy` keep it quiet across a
        dictation in progress; they are belt and braces rather than the safety property,
        since the unload runs on the worker thread and so cannot land inside a decode
        either way.

        The verdict itself is `_engines_to_drop`'s, per engine and per policy, so a
        machine holding GigaAM under `"always"` and Whisper under `"cached"` -- the
        shipped default -- ticks True for Whisper alone and leaves the other one where it
        is. Under the old single policy the answer was one bool for the whole set.
        """
        if not self._any_engine_ready():
            return False
        if self._recording or self._busy.is_set():
            return False
        return bool(self._engines_to_drop(idle=True, now=now))

    def _unload_model(self) -> None:
        """The worker-thread half of the watchdog, and `_ACTION_UNLOAD_MODEL`'s handler.

        Asks `_engines_to_drop` again rather than trusting the tick that queued this:
        minutes can pass in between, and an `"always"` arriving in settings.json during
        that gap has to win. That re-read is also why the answer can legitimately come
        back empty here, which is not worth a log line -- the tick that queued it said
        something different a moment ago, and both were true when they were taken.

        **It re-asks the whole question, not just the policy, and that closes a small
        hole.** The old version dropped every model whenever the one policy was not
        `"always"`, so an unload queued a moment before a key-down ran *between* key-down
        and key-up -- the worker is idle there, the recorder is not -- and the model was
        dropped and immediately reloaded at key-up. Re-running the idle arithmetic makes
        a model that has just been used ineligible, and `_recording`/`_busy` cover the
        case the clock cannot see: Whisper's clock is not touched by a key-down that
        finds it already loaded.
        """
        if not self._any_engine_ready():
            return
        if self._recording or self._busy.is_set():
            return
        targets = self._engines_to_drop(idle=True)
        if targets:
            log.info("unloading %s: unused for its own idle minutes",
                     ", ".join(name for name, _engine in targets))
        self._unload_engines(targets)

    def _release_model_if_per_dictation(self) -> None:
        """`per_dictation`'s unload, once a dictation (or a review decode) is completely
        finished -- after the paste, never before it. The paste is the only part of this
        anyone is actually waiting on, and even 0.04 s does not belong in front of it.
        Swallows rather than raises for the same reason: the text is already in the
        target window by the time this runs, so a failure here is a log line.

        Per engine, like everything else here: a set where Whisper is `"per_dictation"`
        and GigaAM is `"always"` drops one of the two and keeps the other.
        """
        targets = self._engines_to_drop(idle=False)
        if not targets:
            return
        try:
            self._unload_engines(targets)
        except Exception:  # noqa: BLE001 -- the dictation already succeeded
            log.exception("could not release the model after the dictation")

    def _start_review_ipc(self) -> None:
        """Start listening for the review window's "use the already-loaded model"
        requests (reviewipc.py). Safe to start before the model itself has finished
        loading -- `_handle_review_decode` declines a request that arrives while the
        startup preload is still running (so the caller falls back to its own local
        model) rather than blocking the accept thread on `_model_ready`. It no longer
        declines merely because the model is *unloaded*: under a lazy `model_policy` that
        is the normal state, and the whole point is to lend this process's model rather
        than have a second one loaded -- see `_handle_review_decode`.

        Non-fatal if the port can't be bound (already in use, an odd permissions setup):
        live dictation must not depend on this existing at all, so this only logs and
        moves on, the same way a failed review-window spawn is only ever reported, never
        raised.
        """
        try:
            self._review_ipc = reviewipc.serve(
                self._handle_review_decode, cfg.REVIEW_IPC_HOST, cfg.REVIEW_IPC_PORT,
                apply_call=self._handle_review_apply)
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
            HookListener.PTT_UP: self._release_recording,
            HookListener.LATCH: self._latch_recording,
            HookListener.LATCH_STOP: self._stop_latched,
            _ACTION_MIC_UI: self._choose_microphone,
            _ACTION_QUIT: self._quit,
            _ACTION_REVIEW: self._open_review,
            _ACTION_CLEANUP: self._open_cleanup,
            _ACTION_REVIEW_TOGGLE: self._toggle_review,
            _ACTION_REVIEW_DECODE: self._run_review_decode,
            _ACTION_REVIEW_APPLY: self._run_review_apply,
            _ACTION_UNLOAD_MODEL: self._unload_model,
            _ACTION_UPDATE: self._show_update,
            _ACTION_RESTART: self._restart_app,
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
                self._unlatch()
                self._tray_state("idle")

    # ------------------------------------------------------------------ dictation
    def _start_recording(self) -> None:
        if self._recording:
            return
        self._sync_mic()
        # Remember the destination now, while the caret is still where you are looking.
        # The hook read it as the key went down; asking again here would be later, and
        # under load late enough for focus to have moved.
        self._target_hwnd = ((self._listener.ptt_target if self._listener else 0)
                             or paste.foreground_window())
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
        # Now, not at key-up: the load overlaps the speech and is normally finished
        # before the key is released. After the recorder actually started, so a device
        # that failed to open does not pull 3 GB into VRAM for a dictation that is not
        # happening -- and, since 2026-09-09, after `_show_recording()` rather than
        # before it. That order is what makes a *failed* load's banner reliable: the load
        # runs on its own thread and now reports failure out loud (see `_load_model`),
        # `_status()` is an ordinary `show()` and an ordinary show cancels live mode, so
        # starting the loader first left a window -- narrow, but real, and the kind this
        # project does not ship on a hypothesis -- in which a load failing before
        # `show_live()` had its banner immediately painted over by the recording line.
        # Both calls are non-blocking state writes plus a PostMessage, so the load loses
        # microseconds of overlap and gains a guaranteed ordering.
        self._begin_model_load()
        self._tray_state("recording")
        self._tray_ticker = _TrayTicker(self._tray, self._rec_started)

    def _release_recording(self) -> None:
        """`PTT_UP`: the dictation key came up. Ends the recording unless it is latched.

        The hook swallows the release that follows a latch and never reports it, so the
        guard here is a second line rather than the mechanism -- but a stray release must
        never end a recording somebody deliberately latched.
        """
        if self._latched:
            return
        self._finish_recording()

    def _latch_recording(self) -> None:
        """`LATCH`: the latch key went down while the dictation key was held.

        From here the recording runs until `LATCH_STOP`. If there is no recording to
        latch -- the press that started it was refused because the previous dictation was
        still being finished, or the device failed to open -- the hook's latch is given
        back at once, or Esc would stay swallowed for a recording that does not exist.
        """
        if not self._recording:
            self._unlatch()
            return
        self._latched = True
        if self._osd is not None:
            self._osd.set_live_hint(self._latch_stop)
        log.info("recording latched -- %s or %s ends it",
                 cfg.HOTKEY_LATCH_STOP, self._hotkey_rec)

    def _stop_latched(self) -> None:
        """`LATCH_STOP`: the stop key, or the dictation key pressed again, while latched."""
        if not self._latched:
            self._unlatch()
            return
        log.info("latched recording stopped")
        self._finish_recording()

    def _unlatch(self) -> None:
        self._latched = False
        if self._listener is not None:
            self._listener.unlatch()

    def _finish_recording(self) -> None:
        if not self._recording:
            self._unlatch()
            return
        self._recording = False
        self._unlatch()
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
            # After everything, including the paste -- see
            # _release_model_if_per_dictation. In the `finally` rather than at the end of
            # _transcribe so that a dictation which failed on the way (a decode that
            # raised, "Too short", nothing recognised) still gives the VRAM back under
            # `per_dictation`; a policy that only released after *successful* dictations
            # would hold the model until the next one for the worst possible reason.
            self._release_model_if_per_dictation()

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

    def _start_companions(self, running: list[str], audio,
                          duration_s: float) -> list[_CompanionRun]:
        """Start every engine in the set except Whisper, each on its own thread.

        Started before the Whisper decode rather than after it -- that ordering is the
        entire feature. A companion that began when Whisper did has finished long before
        it; one started afterwards would add its own time to the wait.

        A companion that cannot even be *constructed* (an engine name this build does not
        know, because settings.json came from a newer one) is logged and skipped: the
        dictation goes ahead with whatever is left, which is the same degrade-and-say-so
        rule `settings.effective_engines` follows for the same input.
        """
        runs: list[_CompanionRun] = []
        for name in running:
            if name == engines.WHISPER:
                continue
            try:
                run = _CompanionRun(self._companion_engine(name), audio,
                                    Path(cfg.DATA_DIR), duration_s)
            except Exception:  # noqa: BLE001 -- a companion may never cost a dictation
                log.exception("could not start the %s companion", name)
                continue
            # The other half of this engine's idle clock, alongside its load. "Idle"
            # means nothing has used the model since, and a dictation being fed to it is
            # exactly that -- touched here, on the worker thread, rather than when the
            # decode finishes, because the run's own thread may outlive this dictation
            # and a clock written from there would need a callback for nothing: a decode
            # that started counts as use whatever it goes on to produce.
            self._touch_companion(name)
            run.start()
            runs.append(run)
        return runs

    def _decode_with_whisper(self, audio, duration: float) -> _Decoded:
        """The worker thread's own decode -- unchanged from what this method did before
        there was more than one engine, lifted out so `_transcribe` can call it or not.

        Whisper stays on the worker thread rather than joining the companions on theirs,
        and that is a safety property rather than symmetry: every `Engine.transcribe()`
        in this process is serialised here, against every other dictation and against the
        review window's borrowed decodes, so there is exactly one thread making CUDA calls
        on the resident model. A companion never touches the GPU, which is what makes it
        safe to put on a thread of its own.
        """
        # Waits for the startup preload, or does the load right here under a lazy
        # model_policy -- see _ensure_model for why the three cases do not consult the
        # policy at all, and why a latched `_cuda_lost` is the one thing it refuses.
        self._ensure_model()
        self._status("Transcribing ...", 0)
        self._tray_state("transcribing")
        started = time.monotonic()
        ticker = _ProgressTicker(self._osd, duration, self._current_asr_rtf())
        try:
            segments = self._engine.transcribe(
                audio, on_start=ticker.on_start, on_progress=ticker.on_progress
            )
        finally:
            ticker.stop()
        asr_ms = (time.monotonic() - started) * 1000
        # The idle watchdog measures from the last *use*, not the last load.
        self._touch_model()
        speech_seconds = ticker.speech_seconds
        if speech_seconds > 0:
            self._asr_rtf_history.append((asr_ms / 1000) / speech_seconds)
        return _Decoded(
            engine=engines.WHISPER,
            clean=text.clean(segments),
            raw=text.join_segments(segments, drop_hallucinations=False),
            asr_ms=asr_ms,
            settings=self._engine.effective_options(),
        )

    def _await_paste_companion(self, name: str,
                               runs: list[_CompanionRun]) -> _Decoded:
        """Block until the companion whose text is to be pasted has finished.

        The one place a companion is allowed to make anybody wait, and it is not really a
        wait: when Whisper is also in the set it has already been waited for, and the
        companion finished about 1.5 s earlier. When it is *not*, this is simply the
        decode, and the status line is the same one Whisper's own decode shows.

        No timeout, deliberately. There is nothing sensible to do with a half-finished
        decode of somebody's dictation, and every way the engine can actually fail --
        a missing model, an onnxruntime that will not start -- comes back as `error`
        rather than as a hang. A ceiling here would be a guess that turns a slow machine
        into a lost dictation.
        """
        run = next((r for r in runs if r.name == name), None)
        if run is None:
            raise RuntimeError(f"{name} is the paste engine but it did not start")
        if not run.done:
            self._status("Transcribing ...", 0)
            self._tray_state("transcribing")
        run.wait()
        if run.error is not None:
            raise RuntimeError(f"{name}: {run.error}")
        return _Decoded(engine=name, clean=run.text, raw=run.raw_text,
                        asr_ms=run.asr_ms or 0.0, settings=run.settings)

    def _transcribe(self, audio, elapsed_ms: float) -> None:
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
        #
        # **Ahead of `_ensure_model()` since 2026-09-09, and that ordering is the whole
        # fix for a real loss.** It used to sit after the model load, for no reason other
        # than the order the two features were written in -- this is a copy of bytes
        # already in memory and depends on the model for absolutely nothing. So when a
        # load failed (a CUDA context the machine's sleep had destroyed) the exception
        # left `_transcribe` before this line, and 57 seconds of dictation reached the
        # disk in no form at all: no dataset entry, no raw capture, nothing to re-decode
        # after the restart that fixed the GPU. Audio is the one thing here that cannot be
        # recomputed, so it is now written before anything that can fail.
        raw_capture_keep, _raw_capture_keep_source = settings.effective_raw_capture_keep()
        archive.write_raw_capture(Path(cfg.RAW_CAPTURE_DIR), stem, audio, cfg.SAMPLE_RATE,
                                  raw_capture_keep)
        # The engine set for this dictation, read fresh -- see `_engine_plan`. Every
        # engine other than Whisper is started **here**, before the Whisper decode, so
        # the two overlap: that is the whole of "run both at once". Measured on this
        # archive, the companion finishes about 1.5 s before the engine already being
        # waited for, so on the usual configuration it costs nothing at all.
        running, paste_engine = self._engine_plan()
        companion_runs = self._start_companions(running, audio, elapsed_ms / 1000)

        # Everything from the model load to the end of the decode, under one handler:
        # these are the two steps that can fail with the audio not yet transcribed and
        # nothing on disk but the ring above, which the next couple of dictations can
        # prune away. See _keep_failed_capture.
        whisper: _Decoded | None = None
        try:
            if engines.WHISPER in running:
                try:
                    whisper = self._decode_with_whisper(audio, duration)
                except Exception:
                    # A Whisper failure is only *this dictation's* failure when Whisper
                    # is the engine being pasted. With a companion in that role the
                    # transcript is on its way from somewhere else, and taking the
                    # dictation down here would throw away a perfectly good one -- so it
                    # is re-raised for the handler below only in the first case.
                    if paste_engine == engines.WHISPER:
                        raise
                    log.exception("the whisper decode failed; %s is the paste engine, "
                                  "carrying on without it", paste_engine)
            if paste_engine == engines.WHISPER:
                primary = whisper
            else:
                primary = self._await_paste_companion(paste_engine, companion_runs)
            if primary is None:
                raise RuntimeError(
                    f"{paste_engine} is the paste engine but produced no transcript")
        except Exception as exc:
            # Nothing was archived, so there is no record for a companion to be written
            # into. Their results are in the log and the audio is in failed_captures/,
            # which is what `ptt recover` reads.
            for run in companion_runs:
                run.discard()
            self._keep_failed_capture(stem, audio, exc, elapsed_ms)
            return
        asr_ms = primary.asr_ms

        clean = primary.clean
        raw = primary.raw
        if not clean:
            for run in companion_runs:
                run.discard()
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
            #
            # `runs` holds Whisper decodes and only those (see archive.SCHEMA), so a
            # dictation with no Whisper in the engine set archives the audio and leaves
            # the transcript to the companion about to be appended below --
            # `archive.entry_text` reads it back from there.
            if whisper is not None:
                archive.store(data_dir, stem, audio, cfg.SAMPLE_RATE,
                              whisper.clean, whisper.raw,
                              duration_s=elapsed_ms / 1000, asr_ms=whisper.asr_ms,
                              asr_settings=whisper.settings,
                              paste_engine=primary.engine)
            else:
                archive.store_audio(data_dir, stem, audio, cfg.SAMPLE_RATE,
                                    duration_s=elapsed_ms / 1000,
                                    paste_engine=primary.engine)
            # Hand every companion the stem it is to write itself into. The ones already
            # finished append here and now (~24 ms each, after the archive and before the
            # paste); the ones still decoding append from their own thread when they land.
            # See `_CompanionRun` for why that hand-off is what it is.
            for run in companion_runs:
                run.keep(stem)
        else:
            for run in companion_runs:
                run.discard()

        stats = (f"{len(clean)} chars | rec {elapsed_ms / 1000:.1f}s "
                 f"| asr {asr_ms / 1000:.1f}s")
        if primary.engine != engines.WHISPER:
            # Only when it is not the historical answer: on the default one-engine
            # machine this line is exactly what it has always been.
            stats += f" | {primary.engine}"
        log.info("%s: %s", stats, clean)

        if cfg.KEEP_AUDIO:
            # After the paste, never before it: this is a courtesy to a window that may
            # not even exist, and the words are what the person is waiting for.
            self._notify_review(stem)

        outcome = paste.deliver(clean, self._target_hwnd)
        if outcome is paste.Outcome.OK:
            # What a later F2 goes back and selects. Only on OK: text that was left on
            # the clipboard because the target had gone is not sitting in any window for
            # F2 to find. A new dictation also drops whatever F2 had armed before it --
            # that selection is either gone or about to be, and stale is worse than none.
            self._remember_paste(clean, self._target_hwnd, stem)
            self._status(stats, 2500)
        elif outcome is paste.Outcome.CLIPBOARD_BUSY:
            self._status("Clipboard is locked by another app", 3000, error=True)
        else:
            self._status(f"{outcome.value} — text left in the clipboard", 5000, error=True)

    def _keep_failed_capture(self, stem: str, audio, exc: Exception,
                             elapsed_ms: float) -> None:
        """A dictation that could not be transcribed at all: keep the audio somewhere
        that survives, then say so. Worker thread, from `_transcribe`'s handler.

        **Why the raw-capture ring is not enough on its own**, even now that it is written
        before the model load. Its depth is `raw_capture_keep`, default **2** -- and the
        very first thing anybody does when a dictation fails is dictate it again. Two
        retries and the recording that was actually lost has been pruned out from under
        them by the attempts to replace it. So a failed dictation is written a second
        time, into a ring of its own (`cfg.FAILED_CAPTURE_DIR`, five deep) whose contents
        nothing but another failure can displace. `archive.write_raw_capture` takes the
        directory and the depth as arguments, so this needs no new archive code at all --
        the same tested writer, pruner and WAV codec, pointed somewhere else.

        Independent of `raw_capture_keep` deliberately, including when that is 0 ("write
        nothing at all"): what somebody opts out of there is *debug data about successful
        dictations*, whose audio is in `dataset/<stem>.mp3` for good anyway. A failed
        dictation's audio is here or it is nowhere, which is a different bargain.
        `FAILED_CAPTURE_KEEP = 0` opts out of this one.

        **The banner names the file, and that is the point of it.** "Error: CUDA failed
        with error unknown error" was what this said before -- true, useless, and it read
        as "your words are gone" because they were. Naming the stem and `ptt recover`
        makes it what it should be: a recoverable failure with the recovery written on it.

        Raises nothing back at the worker: the exception is logged here, with its
        traceback, so the worker's generic handler is not needed and cannot overwrite this
        banner with a shorter, less useful one.
        """
        log.exception("transcription failed", exc_info=exc)
        # Latched here as well as in `_load_model`, and both are needed: that one catches
        # the *key-down* load, on its own thread, and this one catches the load or the
        # decode on the **worker** thread -- which is where the observed failure actually
        # surfaced, at key-up, through `_ensure_model`. Missing this half would have left
        # every later dictation paying another failed load to rediscover it.
        if isinstance(exc, asr.CudaContextLost) and self._cuda_lost is None:
            self._cuda_lost = str(exc)
        kept = archive.write_raw_capture(Path(cfg.FAILED_CAPTURE_DIR), stem, audio,
                                         cfg.SAMPLE_RATE, cfg.FAILED_CAPTURE_KEEP)
        if kept is not None:
            log.info("the audio of the failed dictation is kept at %s "
                     "-- `ptt recover` decodes it", kept)
        # `_cuda_lost` first: it is the failure that has an action attached, and its
        # message already carries that action. Anything else is reported as itself.
        reason = self._cuda_lost or str(exc)
        # "run `ptt recover`", not "run it after the restart": a restart is only the fix
        # for a lost context, and `reason` already says so in that case. Saying it here
        # too would tell somebody whose model_dir is simply wrong to restart for nothing.
        where = (f" Your {elapsed_ms / 1000:.0f}s are kept as {stem} — `ptt recover` "
                 "decodes it." if kept is not None
                 else f" The {elapsed_ms / 1000:.0f}s could not be kept either.")
        self._status(f"Could not transcribe: {reason}{where}",
                     cfg.TRANSCRIBE_FAILED_MS, error=True)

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
    def _reach_review(self, command: str, **payload) -> None:
        """Send `command` ("show" or "toggle") to the review process, starting one if
        there is none.

        `payload` rides along in the same header (see `reviewipc.send_command`) and is
        how F2 tells that window which target it just armed. A freshly *spawned* process
        misses it -- there is nothing listening yet to hand it to -- so the first F2 of a
        run builds the window with Apply disabled, and the next one arms it. Better than
        the alternative of holding the arm and re-sending it later, which would mean
        guessing when that process is ready while the selection ages in someone's editor.

        The review window is built once and then hidden rather than closed (see
        review.py), so the common case here is a loopback message to a process that is
        already up: the window appears immediately instead of paying a second for a fresh
        process, its Dear PyGui context, the archive scan and the font.

        **Whether there is one at all is asked of a named mutex, not of the port.** A
        refused connection used to be how this learned that there is no review process
        yet, and on this machine that answer takes ~2.01 s to arrive (see
        `winapi.mutex_exists`) -- two of them, since the spawned process asks the same
        question again, were 4 of the 4.7 seconds measured between F2 and a window on a
        cold open. `mutex_exists` is 1.5 us and cannot be intercepted, because nothing
        leaves the kernel.

        `send_command` is called from the worker thread and blocks for at most
        REVIEW_UI_TIMEOUT_SEC, which is deliberately short: nothing behind it decodes
        anything, it only queues a flag for that process's render loop, so a slow answer
        means it is wedged and spawning a fresh one is the better move.
        """
        if not W.mutex_exists(cfg.REVIEW_MUTEX_NAME):
            self._spawn_review()
            return
        response = reviewipc.send_command(
            command, host=cfg.REVIEW_IPC_HOST, port=cfg.REVIEW_UI_PORT,
            timeout=cfg.REVIEW_UI_TIMEOUT_SEC, **payload)
        if response is not None and response.get("ok"):
            return
        # A process holds the mutex and did not answer: it is starting up (it claims the
        # mutex before it binds its port) or it is wedged. Spawning a second one would
        # leave two processes and one reachable window, so this waits for the next key
        # press instead. This used to ask `self._review_proc`, which is None for a
        # `ptt review` started from a console -- the mutex has no such blind spot.
        log.info("the review process is running but not answering yet; not spawning "
                 "a second")

    def _notify_review(self, stem: str) -> None:
        """Tell a review window, if one is up, that `stem` has been archived.

        It is the review window that refreshes its own table; all this says is "look
        again now". Which matters only when that window is *visible* -- a hidden one
        rescans on its next show anyway -- but that is the case the owner asked for: the
        window open on one screen while dictating into another, listing the dictation
        seconds after it was spoken instead of whenever it is next shown.

        **Never spawns one**, unlike `_reach_review`: nobody asked for a window, and a
        machine that has not opened the review window this run must not have a process
        started for it by dictating. A refused connection is the normal answer and is not
        logged as a failure.

        **On a thread of its own**, and that is the load-bearing part. `send_command`
        blocks for up to REVIEW_UI_TIMEOUT_SEC, and this is the worker thread -- the one
        the next dictation queues behind, and the one `_finish_recording` still has to
        get back to in order to unload the model under `per_dictation`. A wedged review
        process must cost this dictation nothing at all, so nothing here is waited on.
        """
        if not W.mutex_exists(cfg.REVIEW_MUTEX_NAME):
            # No review process at all: say nothing, and above all open no socket. This
            # is the common case on a machine that never opens the window, it is asked
            # once per dictation, and it costs 1.5 us.
            return

        def announce() -> None:
            response = reviewipc.send_command(
                "archived", host=cfg.REVIEW_IPC_HOST, port=cfg.REVIEW_UI_PORT,
                timeout=cfg.REVIEW_UI_TIMEOUT_SEC, stem=stem)
            if response is not None and response.get("ok"):
                log.info("review window told about %s", stem)

        threading.Thread(target=announce, name="review-notify", daemon=True).start()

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
        if not self._engine.ready and self._startup_preloading.is_set():
            # Only while the *startup* preload is running -- `_startup_preloading` rather
            # than `_preloading`, because since the key-down load exists the latter is
            # also set for 2.4-2.7 s of every dictation, and declining there would send
            # the review window off to load the second copy this whole path avoids.
            # Declining because the engine
            # is merely unloaded would be exactly wrong under model_policy=
            # "cached"/"per_dictation": the review window would fall back to loading a
            # second copy of large-v3 into VRAM, which is the thing the policy exists to
            # avoid. Queued instead, and _run_review_decode's own _ensure_model() loads
            # it on the worker thread -- the contract this path keeps is "never block the
            # accept thread on the model, never touch the engine from it", and that is
            # unchanged: the wait below is bounded by REVIEW_IPC_TIMEOUT_SEC (120 s,
            # against a 2.4-2.7 s load), and a preload in flight is still refused
            # outright because the app is about to have the model anyway.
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
            # A review Run counts as use of the model in every way a dictation does: it
            # may load it (under a lazy policy this is the review window's whole reason
            # for asking us instead of loading its own copy) and it resets the idle
            # clock below.
            self._ensure_model()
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
            self._touch_model()
        except Exception as exc:  # noqa: BLE001 -- reported back over the socket
            log.exception("review-ipc: decode failed")
            result.update(ok=False, error=str(exc))
        finally:
            # Answer first, then tidy up: the review window is waiting on this event and
            # must not be held for the length of an unload.
            done.set()
            self._release_model_if_per_dictation()

    # ------------------------------------------------------------------ F2
    def _toggle_review(self) -> None:
        """F2. Show the review window, or hide it if it is already in front -- and, on
        the way, try to hand it the last paste as something Apply can overwrite.

        The show-or-hide decision is the review process's, not this one's: it is the only
        process that can see whether its window is the foreground window at the moment
        the key was pressed, and asking over the wire and then deciding here would be two
        round trips and a race. If nothing answers, there is no review process yet and one
        is spawned -- which shows its window on its own.

        Arming happens **first and here**, before the window is told anything, because
        the keystrokes it injects go to whatever is focused *now*: once the review window
        is up, that is the review window. `arm_refusal` is what keeps that from mattering
        in the hide case -- the review window being in front means the foreground window
        is not the paste target, which is a refusal.
        """
        self._reach_review("toggle", **self._arm_paste_target())

    def _remember_paste(self, text: str, hwnd: int, stem: str | None) -> None:
        """Record a successful delivery as the thing a later F2 (or Apply) works on."""
        self._last_paste = _Pasted(text=text, hwnd=hwnd, stem=stem, at=time.time())
        self._armed = None
        self._selection_standing = False

    def _arm_paste_target(self) -> dict:
        """Select the last paste in the window it went into, verify it, and describe it.

        The whole loop the owner asked for starts here: *"я постоянно сейчас ищу, где что
        вставилось, и это не очень удобно"*. Right after a paste the caret sits at the end
        of what was pasted, so `Shift+Left` x len(text) selects exactly it -- if nothing
        has moved since. That "if" is the entire risk, so it is not assumed: a synthetic
        Ctrl+C reads the selection back and it is compared **byte for byte** with what was
        pasted.

        * **Match** -- the selection is left standing (that is the visible half of the
          feature: the owner sees what Apply will replace) and the target is armed.
        * **Mismatch** -- something has changed under us: the owner typed, a different
          control has focus, an editor that treats Shift+Left differently. The selection
          is collapsed back to where the caret was and **nothing is armed**. Guessing
          would mean Apply overwriting whatever happened to be selected, which is worse
          than making them press F2 again.
        * **Nothing copied at all** -- the caret is not in a text field. Same outcome; the
          only cost is the wait (see `copy_timeout_for`).

        Runs on the worker thread, never on the keyboard hook's: `select_back` at the
        500-character ceiling costs ~250 ms of `SendInput` alone, and the hook's whole
        budget before Windows silently unhooks it is 300 ms.

        **The clipboard is clobbered by the verification copy**, deliberately -- see
        paste.py's module docstring. What it replaces is, in the normal case, the
        dictation itself.
        """
        last = self._last_paste
        refusal = arm_refusal(
            last, foreground=paste.foreground_window(),
            target_alive=bool(last is not None and last.hwnd and W.IsWindow(last.hwnd)),
            max_chars=cfg.SELECT_BACK_MAX_CHARS)
        if refusal is not None:
            log.info("F2: not arming the last paste -- %s", refusal)
            return unarmed_payload(refusal)

        began = time.monotonic()
        try:
            copied = self._verify_last_paste(last)
        except (OSError, paste.ClipboardBusy) as exc:
            # `SendInput` refused (a UIPI boundary, a full input queue), or another
            # application is holding the clipboard open so the verification copy could
            # not be read. Either way nothing is armed, and F2 still has a window to
            # show -- which is why this is caught here rather than left to the worker's
            # action loop. `ClipboardBusy` is a RuntimeError, not an OSError, so it has
            # to be named: leaving it out meant a locked clipboard turned F2 into an
            # error banner and no review window at all.
            log.warning("F2: could not re-select the last paste (%s)", exc)
            return unarmed_payload(f"could not re-select the paste: {exc}")
        elapsed_ms = (time.monotonic() - began) * 1000

        if copied != last.text:
            what = "nothing was selected" if copied is None else "the text has changed"
            log.info("F2: %s in the target window (%d chars back, %.0f ms) -- "
                     "collapsing the selection and arming nothing",
                     what, len(last.text), elapsed_ms)
            if copied is not None:
                # Only when there *is* a selection to collapse: with nothing selected, a
                # plain Right would move the caret instead of staying put.
                try:
                    paste.collapse_selection()
                except OSError:
                    log.warning("F2: could not collapse the selection", exc_info=True)
            self._selection_standing = False
            self._armed = None
            self._status("F2: the pasted text is no longer there — nothing to apply",
                         2500)
            return unarmed_payload(what)

        self._armed = last
        self._selection_standing = True
        title = W.window_title(last.hwnd)
        log.info("F2: armed %d chars in %r (%s) in %.0f ms",
                 len(last.text), title, last.stem, elapsed_ms)
        return armed_payload(last, title)

    def _verify_last_paste(self, last: _Pasted) -> str | None:
        """What the target actually has where the last paste went, or None if nothing
        could be copied at all.

        One attempt normally, two when the first was a Ctrl+C against a selection this
        process *believed* was still standing. A single click anywhere in that window
        collapses the selection without telling us, and answering "nothing was selected"
        to that would make the owner press F2 twice for one question -- so the belief is
        dropped and the characters are selected properly. The retry costs one more copy
        timeout in a case that had already failed, and it cannot turn a mismatch into a
        false match: the second attempt selects from wherever the caret is now, and if
        that is not the end of the paste it comes back different and is refused.
        """
        copied = self._select_last_paste(last)
        if copied != last.text and self._selection_standing:
            log.info("F2: the standing selection was gone; re-selecting %d chars",
                     len(last.text))
            self._selection_standing = False
            copied = self._select_last_paste(last)
        return copied

    def _select_last_paste(self, last: _Pasted) -> str | None:
        """One attempt at the above: select the characters if nothing is standing, then
        copy whatever is selected.

        Two ways in, and the difference is whether a selection is already standing:

        * **After F2 armed it and an Apply then pasted**, nothing is selected -- the paste
          collapsed it -- so the characters have to be selected again first.
        * **With a selection standing** (F2 armed it and nothing has pasted since), a
          Ctrl+C alone answers the question. Re-selecting there would be wrong, not just
          wasteful: `Shift+Left` from an existing selection *extends* it, so it would
          select twice the text and then correctly report a mismatch.
        """
        if not self._selection_standing:
            paste.select_back(len(last.text))
        return paste.copy_selection(copy_timeout_for(len(last.text)))

    def _handle_review_apply(self, text: str) -> dict:
        """The review window's Apply button, over reviewipc.py's decode port
        (`op="apply"`). Called on the accept thread, which only stashes and queues.

        Refused rather than queued while a dictation is in flight: the worker thread is
        busy with it, and an Apply landing after the next dictation has already pasted
        would be replacing the wrong text in the wrong place. "Try again in a moment" is
        the honest answer, and the review window shows it.
        """
        if self._recording or self._busy.is_set():
            return {"ok": False, "error": "a dictation is in progress -- try again"}
        if not text.strip():
            return {"ok": False, "error": "nothing to apply"}
        if self._armed is None:
            return {"ok": False, "error": "no target is armed -- press F2 after a paste"}
        if self._pending_review_apply is not None:
            return {"ok": False, "error": "another apply is already in flight"}
        result: dict = {}
        done = threading.Event()
        self._pending_review_apply = (text, result, done)
        self._actions.put_nowait(_ACTION_REVIEW_APPLY)
        if not done.wait(cfg.REVIEW_APPLY_TIMEOUT_SEC):
            return {"ok": False, "error": "timed out waiting for the worker thread"}
        return result

    def _run_review_apply(self) -> None:
        """The worker-thread half of `_handle_review_apply` -- never called any other
        way, so `self._pending_review_apply` is always set here.

        Re-verifies before it overwrites anything, every time, even when F2 verified the
        same selection thirty seconds ago: between the two the owner may have typed in
        that window, and the verification is the only thing standing between "replace my
        bad dictation" and "replace whatever is selected now". A mismatch disarms and
        reports, so the next step is another F2 rather than a silent surprise.

        Focus is handed back to whatever had it (the review window, normally) after the
        paste, the same courtesy `RESTORE_FOCUS` extends to a dictation -- `paste.deliver`
        cannot do it here, because by the time it runs the target *is* the foreground
        window and it has nothing to go back to.
        """
        text, result, done = self._pending_review_apply
        self._pending_review_apply = None
        try:
            result.update(self._apply_text(text))
        except Exception as exc:  # noqa: BLE001 -- reported back over the socket
            log.exception("review-ipc: apply failed")
            result.update(ok=False, error=str(exc))
        finally:
            done.set()

    def _apply_text(self, text: str) -> dict:
        armed = self._armed
        if armed is None:
            return {"ok": False, "error": "no target is armed -- press F2 after a paste"}
        if not armed.hwnd or not W.IsWindow(armed.hwnd):
            self._armed = None
            self._selection_standing = False
            return {"ok": False, "error": "the target window is gone"}

        # Where to put focus back afterwards -- the review window, in the normal case.
        came_from = paste.foreground_window()
        if not paste.activate(armed.hwnd):
            return {"ok": False, "error": "the target window would not take focus"}
        time.sleep(cfg.FOCUS_SETTLE / 1000)

        copied = self._verify_last_paste(armed)
        if copied != armed.text:
            what = "nothing was selected" if copied is None else "the text has changed"
            if copied is not None:
                try:
                    paste.collapse_selection()
                except OSError:
                    log.warning("apply: could not collapse the selection", exc_info=True)
            self._selection_standing = False
            self._armed = None
            self._restore_focus_to(came_from, armed.hwnd)
            log.info("apply: refused -- %s in %r", what, W.window_title(armed.hwnd))
            return {"ok": False,
                    "error": f"{what} in the target window -- press F2 again"}

        outcome = paste.deliver(text, armed.hwnd)
        if outcome is not paste.Outcome.OK:
            # The selection is still standing and still verified, so this stays armed:
            # the clipboard now holds the replacement and another Apply can retry.
            self._restore_focus_to(came_from, armed.hwnd)
            log.info("apply: %s", outcome.value)
            return {"ok": False, "error": f"{outcome.value} — text left in the clipboard"}

        # The paste replaced the selection and collapsed it, and what is now behind the
        # caret is `text` -- so a second Apply works with no second F2, by selecting that
        # instead. This is also the new "last paste" as far as F2 is concerned.
        self._remember_paste(text, armed.hwnd, armed.stem)
        self._armed = self._last_paste
        self._restore_focus_to(came_from, armed.hwnd)
        title = W.window_title(armed.hwnd)
        log.info("apply: pasted %d chars over the previous %d in %r (%s)",
                 len(text), len(armed.text), title, armed.stem)
        self._status(f"Applied {len(text)} chars to {title or 'the target window'}", 2500)
        return {"ok": True, "chars": len(text), "target_title": title,
                "target": armed_payload(self._last_paste, title)}

    def _restore_focus_to(self, hwnd: int, target: int) -> None:
        """Hand focus back after an Apply, on the same terms `paste.deliver` does after a
        dictation: only under `RESTORE_FOCUS`, only if it is somewhere else, and never
        blocking for long -- the review window being a moment late to the foreground is
        not worth holding the worker thread for."""
        if cfg.RESTORE_FOCUS and hwnd and hwnd != target and W.IsWindow(hwnd):
            paste.activate(hwnd, timeout=0.5)

    def _open_review(self) -> None:
        """The tray's "Review dataset". Same path as F2 except that it never hides: a
        deliberate click on a menu item is a request to see the window.

        No payload, deliberately: clicking the tray icon means the taskbar has the
        foreground, so there is nothing to arm (`arm_refusal` would refuse anyway), and
        sending no `armed` key leaves whatever the review window already knew intact.
        """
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
