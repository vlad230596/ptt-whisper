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
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import archive, asr, config as cfg, media, micui, paste, recorder, service, settings, text
from . import winapi as W
from .hotkeys import HookListener, pump_messages
from .osd import StatusWindow
from .tray import MenuItem, Tray

log = logging.getLogger("pushtotalk")

_MUTEX_NAME = "Local\\PushToTalk.SingleInstance"
_ACTION_MIC_UI = "mic_ui"
_ACTION_QUIT = "quit"
_ACTION_REVIEW = "review"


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


class App:
    def __init__(self) -> None:
        self._actions: queue.Queue[str] = queue.Queue()
        self._engine = asr.Engine()
        self._model_ready = threading.Event()
        # settings.json wins over config.py; keeping the source around means the log and
        # the device report can say which file the current microphone came from.
        self._mic, self._mic_source = settings.effective_mic()
        # The four hotkeys: read once here, at startup, same restart-only semantics as
        # compute_type/model_dir -- there is no live teardown/reinstall of the keyboard
        # hook, so a settings.json change only takes effect on the next restart.
        self._hotkey_rec, _ = settings.effective_hotkey_rec()
        self._hotkey_mic, _ = settings.effective_hotkey_mic()
        self._hotkey_quit, _ = settings.effective_hotkey_quit()
        self._hotkey_review, _ = settings.effective_hotkey_review()
        self._recorder = recorder.Recorder(self._mic, cfg.SAMPLE_RATE, cfg.HOST_API_ORDER)
        self._media = media.MediaController(cfg.PAUSE_MEDIA_APPS)
        self._media_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="media")
        self._main_thread_id = 0
        self._osd: StatusWindow | None = None
        self._tray: Tray | None = None

        self._recording = False
        # Set while an utterance is being finished off, so a key press that lands in
        # the middle of it can be rejected at the door instead of queued.
        self._busy = threading.Event()
        self._rec_started = 0.0
        self._target_hwnd = 0
        self._rec_seq = 0

    # ------------------------------------------------------------------ status
    def _status(self, message: str, timeout_ms: int = 1500, *, error: bool = False) -> None:
        if self._osd is not None:
            self._osd.show(message, timeout_ms, error=error)
        log.log(logging.ERROR if error else logging.INFO, "status: %s", message)

    def _tray_state(self, state: str) -> None:
        if self._tray is not None:
            self._tray.set_status(f"PushToTalk — {state}", active=state == "recording")

    # ------------------------------------------------------------------ startup
    def run(self) -> int:
        W.set_dpi_aware()
        self._main_thread_id = W.GetCurrentThreadId()
        self._osd = StatusWindow()
        self._tray = Tray(
            "PushToTalk — starting",
            [
                MenuItem(f"Settings ({self._hotkey_mic})",
                         lambda: self._actions.put(_ACTION_MIC_UI)),
                MenuItem(f"Review dataset ({self._hotkey_review})",
                         lambda: self._actions.put(_ACTION_REVIEW)),
                MenuItem("-", lambda: None),
                MenuItem(f"Quit ({self._hotkey_quit})",
                         lambda: self._actions.put(_ACTION_QUIT)),
            ],
            idle_icon=cfg.ICON_IDLE,
            active_icon=cfg.ICON_RECORDING,
        )

        worker = threading.Thread(target=self._worker, name="worker", daemon=True)
        worker.start()
        threading.Thread(target=self._load_model, name="loader", daemon=True).start()

        listener = HookListener(
            ptt_key=self._hotkey_rec,
            commands={
                self._hotkey_mic: _ACTION_MIC_UI,
                self._hotkey_quit: _ACTION_QUIT,
                self._hotkey_review: _ACTION_REVIEW,
            },
            sink=self._enqueue,
        )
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
        micui.request_close()  # its thread is a daemon, but its audio stream is not
        if self._recording:
            self._recorder.abort()
        self._media_pool.shutdown(wait=False)
        if self._tray is not None:
            self._tray.destroy()
        if self._osd is not None:
            self._osd.destroy()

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
        if cfg.PAUSE_MEDIA:
            self._media_pool.submit(self._media.pause)
        self._status("REC ...", 0)
        self._tray_state("recording")

    def _finish_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        elapsed_ms = (time.monotonic() - self._rec_started) * 1000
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
                f"{self._hotkey_mic} opens the microphone chooser", 5000, error=True,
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
        started = time.monotonic()
        segments = self._engine.transcribe(audio)
        asr_ms = (time.monotonic() - started) * 1000

        clean = text.clean(segments)
        raw = text.join_segments(segments, drop_hallucinations=False)
        if not clean:
            self._status("Silence — nothing recognised", 1800)
            return

        stem = f"ptt_{datetime.now():%Y%m%d_%H%M%S}_{self._next_seq()}"
        if cfg.KEEP_AUDIO:
            archive.store(Path(cfg.DATA_DIR), stem, audio, cfg.SAMPLE_RATE, clean, raw)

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
    def _open_review(self) -> None:
        """Launch `ptt review` as its own detached process.

        Not in-process: Dear PyGui allows exactly one live context per process (see
        micui.py's own docstring), and the settings window's chooser may already have one
        open. review.py's `open_window()` was built to run standalone, with its own
        module-level "already open" lock scoped to *that* process -- running it here would
        risk two live DPG contexts at once, which has never been exercised and is not
        something to find out about live. So this reuses exactly the way service.start()
        launches the main app: `service.pythonw()` for the windowed interpreter, detached
        and with no console, `-m pushtotalk review` so it goes through the same CLI
        argparse entry a console would use.
        """
        try:
            subprocess.Popen(
                [str(service.pythonw()), "-m", "pushtotalk", "review"],
                cwd=str(service.PROJECT_ROOT),
                creationflags=service.DETACHED_PROCESS | service.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
            )
        except Exception as exc:
            log.exception("could not launch the review window")
            self._status(f"Could not open the review window: {exc}", 5000, error=True)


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
