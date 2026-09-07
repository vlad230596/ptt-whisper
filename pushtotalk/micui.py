"""The microphone chooser: a list of microphones and a live level meter.

Why a real GUI toolkit here and nowhere else. The OSD and the tray icon are hand-painted
GDI because they are a line of text and an icon, and because they must live on the same
thread and message loop as the keyboard hook. A meter that follows your voice is an
animation with a redraw every frame, and hand-painting that in ctypes would cost several
hundred lines for a bar that moves. Dear PyGui draws it in ten.

**Threading.** Dear PyGui owns a render loop and a single global context, and the main
thread here is not available -- it belongs to the keyboard hook, which Windows silently
unhooks if its callback is late. So the chooser runs on its own thread, and `app.py`
starts that thread rather than handing the work to the dictation worker: the worker
would be blocked for as long as the window stayed open, i.e. dictation would stop
working while you were choosing a microphone.

Measured on this machine before any of this was written, dearpygui 2.3.1, because none
of it is safe to assume:

* `create_context()` ... `destroy_context()` survives being repeated in one process, so
  the window can be opened, closed and opened again for the life of the app;
* it works from a secondary thread while the main thread runs its own Win32 message
  loop -- both cycles rendered 120 frames at ~40 fps with the hook loop pumping;
* it works under `pythonw.exe`, which is how the background instance runs.

And the trap the same measurements found: **any `dpg.*` call before `create_context()`
is an access violation that takes the process down** -- not an exception, nothing in the
log, exit code 0xC0000005. Not even `get_dearpygui_version()` is exempt. Hence the
import is lazy and everything below runs inside a live context.

Every callback takes the full `(sender, app_data, user_data)` even where it ignores all
three: Dear PyGui inspects the signature and passes as many as it fits, and a mismatch
surfaces as a callback that silently never runs.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import config as cfg
from . import recorder
from . import settings
from . import winapi as W
from .version import describe

log = logging.getLogger(__name__)

# One window at a time, held for as long as it is up: a second Ctrl+Alt+M while the
# chooser is open must not create a second Dear PyGui context in the same process.
_open = threading.Lock()
_close_requested = threading.Event()

_TABLE_HOST = "device_table_host"
_BAR = "level_bar"
_READOUT = "level_readout"
_HINT = "level_hint"
_DEVICE_LINE = "device_line"
_FOOTER = "footer"

_ASR_COMPUTE = "asr_compute_type"
_ASR_MODEL_DIR = "asr_model_dir"
_ASR_BATCH_MODE = "asr_batch_mode"
_ASR_BATCH_ABOVE_ROW = "asr_batch_above_row"
_ASR_BATCH_ABOVE = "asr_batch_above_sec"
_ASR_BATCH_SIZE = "asr_batch_size"
_ASR_SPEECH_PAD = "asr_speech_pad_ms"
_ASR_AUDIO_SOURCE = "asr_audio_source"
_ASR_RAW_KEEP = "asr_raw_capture_keep"
_ASR_MODEL_POLICY = "asr_model_policy"
_ASR_MODEL_IDLE_ROW = "asr_model_idle_row"
_ASR_MODEL_IDLE = "asr_model_idle_min"
_ASR_SOURCES = "asr_sources"
_ASR_HINT = "asr_hint"

_HK_REC = "hotkey_rec_input"
_HK_REVIEW = "hotkey_review_input"
_HK_SOURCES = "hotkey_sources"
_HK_HINT = "hotkey_hint"

# Field order and the label shown next to each input -- also the iteration order for the
# snapshot dict below, so a dict comprehension over it stays deterministic. Settings and
# Quit have no chord any more (tray-click only, see app.py/config.py), so this shrank from
# four fields to two; the second one was "Rate last dictation" until 2026-08-28, when F2
# became "show or hide the review window" and rating moved into that window.
_HOTKEY_FIELDS = (
    ("hotkey_rec", "Dictate (hold)"),
    ("hotkey_review", "Review window"),
)

# Which of the seven ASR settings need a restart to take effect (the resident model is
# built once at startup, and there is no reload path) versus which are read fresh on
# every transcription -- see asr.py and the comments on these names in config.py.
# speech_pad_ms joined the live-apply set on 2026-08-24, same as batch_mode and its
# siblings: asr.py reads it fresh via settings.effective_speech_pad_ms() on every call.
# audio_source joined the same way on 2026-08-25 (Engine.transcribe() reads it fresh via
# settings.effective_audio_source()) -- see CLAUDE.md's "audio_source / raw_capture_keep".
_ASR_RESTART_FIELDS = frozenset({"compute_type", "model_dir"})
_ASR_LIVE_FIELDS = frozenset({"batch_mode", "batch_above_sec", "batch_size", "speech_pad_ms",
                              "audio_source"})
_ASR_FIELDS = ("compute_type", "model_dir", "batch_mode", "batch_above_sec", "batch_size",
              "speech_pad_ms", "audio_source")

# raw_capture_keep is its own field, not one of _ASR_FIELDS -- it is not an ASR decoding
# option (it never reaches Engine.transcribe(), see settings.py's `_CAPTURE_KEYS`), so it
# is validated and saved through settings.set_capture_override(), a separate call from
# set_asr_override(). It shares the "Model" tab and its Save button purely as a matter of
# screen layout (the owner's call, not a claim that the two groups are the same kind of
# setting) -- see _apply_capture_values / _combine_save_hints below. Always live-apply:
# app.py reads it fresh before every raw-capture write, so there is no restart tier here
# at all, unlike the ASR fields above.
_CAPTURE_FIELDS = ("raw_capture_keep",)

# And a third group on the same tab, for the same reason again: model_policy/
# model_idle_min say *when* the model is in VRAM, not how it decodes, so they are
# settings.set_model_override()'s (see settings.py's `_MODEL_KEYS`) rather than
# set_asr_override()'s. Always live-apply, like the capture field and unlike
# compute_type/model_dir: app.py re-reads both on every dictation and on every
# idle-watchdog tick, so the only thing a restart decides is whether "always" got to
# preload -- which is what the hint below says rather than "restart to apply".
_MODEL_FIELDS = ("model_policy", "model_idle_min")


def is_open() -> bool:
    return _open.locked()


def _mic_footer_text(name: str | None, source: str) -> str:
    """The "In use: ..." line, with the source alongside it -- the gap this closes: the
    window used to say only the name, even though `settings.effective_mic()` has always
    computed the source, and `ptt devices`/`ptt doctor`/the log all show it. A pure
    function so it is testable without a Dear PyGui context."""
    if name is None:
        return "In use: no microphone chosen yet"
    return f"In use: {recorder.display_name(name)} (from {source})"


def _asr_save_hint(changed: set[str]) -> str:
    """What to tell the user after "Save ASR settings", given which keys actually
    changed. Restart-only and live-apply fields can both change in one save, hence two
    clauses rather than one branch."""
    if not changed:
        return "Nothing changed."
    parts = []
    restart = sorted(changed & _ASR_RESTART_FIELDS)
    live = sorted(changed & _ASR_LIVE_FIELDS)
    if restart:
        parts.append(f"{', '.join(restart)}: restart PushToTalk to apply")
    if live:
        parts.append(f"{', '.join(live)}: applies to the next dictation")
    return "; ".join(parts)


def _combine_save_hints(*hints: str) -> str:
    """Join the three halves of one Save click into the single line shown under the
    button -- one panel, one button, but three independent settings.set_*_override()
    calls underneath (ASR, capture, model lifetime; see the _CAPTURE_FIELDS and
    _MODEL_FIELDS comments above for why they stay separate calls). Without this, saving
    only a capture change while the other fields were untouched would show three
    "Nothing changed."s glued together.

    Variadic rather than two fixed arguments since 2026-09-07: the model-lifetime pair
    was the third caller, and a helper that has to grow a parameter per group is a helper
    that will be forgotten the fourth time."""
    parts = [hint for hint in hints if hint and hint != "Nothing changed."]
    return "; ".join(parts) if parts else "Nothing changed."


def _batch_above_visible(mode: str) -> bool:
    """Whether batch_above_sec is worth showing for a given batch_mode -- hidden only
    for "sequential", where it plays no part at all. Left visible for "batched" too:
    hiding it there would need a second rule to explain why it reappears the moment you
    switch back to "adaptive", and simplicity wins here. A pure function, like
    _mic_footer_text/_asr_save_hint above, so it is testable without a context."""
    return mode != "sequential"


def _model_idle_visible(policy: str) -> bool:
    """Whether the idle-minutes field means anything for a given model_policy -- only
    "cached" waits, so it is hidden outright for the other two rather than greyed, the
    same call `_batch_above_visible` above makes for batch_above_sec under
    "sequential". Pure, so it is testable without a context."""
    return policy == "cached"


def request_close() -> None:
    """Ask an open chooser to shut down. Safe from any thread -- used by the Close
    button, by Escape, and by the tests."""
    _close_requested.set()


def open_window(
    mic: str | None,
    on_apply: Callable[[str], None] | None = None,
    *,
    mic_source: str = settings.CONFIG_SOURCE,
    sample_rate: int = cfg.SAMPLE_RATE,
    host_api_order: tuple[str, ...] = cfg.HOST_API_ORDER,
) -> bool:
    """Run the chooser on the calling thread until the window closes.

    False if a chooser is already open. `on_apply` receives the chosen device name and
    is what makes the choice stick; without it the window is a read-only meter.
    `mic_source` is shown next to "In use:" -- both real callers (app.py, cli.py) pass
    exactly what `settings.effective_mic()` returned alongside `mic`.
    """
    if not _open.acquire(blocking=False):
        log.info("the microphone chooser is already open")
        return False
    _close_requested.clear()
    try:
        _Chooser(mic, mic_source, on_apply, sample_rate, host_api_order).run()
    finally:
        _open.release()
    return True


def open_in_thread(
    mic: str | None, on_apply: Callable[[str], None] | None = None,
    *, mic_source: str = settings.CONFIG_SOURCE,
) -> threading.Thread | None:
    """Same, on a thread of its own. None if a chooser is already open."""
    if is_open():
        return None

    def target() -> None:
        try:
            open_window(mic, on_apply, mic_source=mic_source)
        except Exception:
            log.exception("the microphone chooser failed")

    thread = threading.Thread(target=target, name="micui", daemon=True)
    thread.start()
    return thread


class _Chooser:
    def __init__(
        self,
        mic: str | None,
        mic_source: str,
        on_apply: Callable[[str], None] | None,
        sample_rate: int,
        host_api_order: tuple[str, ...],
    ) -> None:
        self._configured = mic          # what the app records with right now
        self._configured_source = mic_source
        self._selected = mic or ""      # what is highlighted in the list
        self._on_apply = on_apply
        self._sample_rate = sample_rate
        self._host_api_order = host_api_order
        self._devices: list[dict] = []
        self._monitor: recorder.LevelMonitor | None = None
        self._hold_db = cfg.METER_FLOOR_DB
        self._hold_until = 0.0
        self._quiet_since = time.monotonic()
        # Snapshot of the ASR settings as last saved/loaded, so Save can tell which
        # fields actually changed -- see _refresh_asr_snapshot / _apply_asr_values.
        self._asr_snapshot: dict[str, tuple] = {}
        # Same idea for raw_capture_keep, kept apart because it is not an ASR setting --
        # see _refresh_capture_snapshot / _apply_capture_values.
        self._capture_snapshot: dict[str, tuple] = {}
        # And again for the model-lifetime pair -- see _refresh_model_snapshot /
        # _apply_model_values.
        self._model_snapshot: dict[str, tuple] = {}
        # Same idea, for the two hotkeys -- see _refresh_hotkey_snapshot / _apply_hotkey_values.
        self._hotkey_snapshot: dict[str, tuple] = {}
        # Filled in by run(), *after* the process is DPI aware: GetDpiForSystem reports
        # 96 to a process that is not, which would size the window for a 100 % display
        # on a 125 % one.
        self._scale = 1.0
        self._dpg = None
        self._theme_normal = 0
        self._theme_hot = 0

    # ------------------------------------------------------------------ lifecycle
    def run(self) -> None:
        import dearpygui.dearpygui as dpg  # lazy: nothing may touch dpg before this

        # The app is already per-monitor DPI aware for the OSD's sake; a standalone
        # `ptt mic` is not, and Windows would scale the viewport into a blur. The scale
        # can only be read once that is true -- see __init__.
        W.set_dpi_aware()
        self._scale = W.system_dpi() / 96.0
        self._dpg = dpg
        dpg.create_context()
        try:
            self._build()
            while dpg.is_dearpygui_running() and not _close_requested.is_set():
                self._tick()
                dpg.render_dearpygui_frame()
        finally:
            self._stop_monitor()
            dpg.destroy_context()
            self._dpg = None
            log.info("microphone chooser closed")

    def _build(self) -> None:
        dpg = self._dpg
        width, height = cfg.MIC_WINDOW_SIZE
        icon = cfg.ICON_IDLE if Path(cfg.ICON_IDLE).is_file() else ""
        # ASCII only in the title: the viewport title does not go through the font
        # below, and a non-ASCII character came back as mojibake in the title bar.
        dpg.create_viewport(
            title=f"PushToTalk {describe().short()} - settings",
            width=int(width * self._scale), height=int(height * self._scale),
            min_width=520, min_height=420, small_icon=icon, large_icon=icon,
        )
        dpg.setup_dearpygui()
        self._load_font()
        self._make_themes()
        # Three tabs: "Microphone" is everything the chooser has always had, "Model" is
        # the ASR section, "Hotkeys" is view/edit/restart-only for the two global hotkeys
        # that still have a chord (dictate, rate-last -- Settings/Review/Quit are
        # tray-click only, see app.py/config.py). A pure layout change -- nothing here
        # changes what any callback does or how the ASR/mic/hotkey logic works.
        with dpg.window(tag="main"), dpg.tab_bar():
            with dpg.tab(label="Microphone"):
                dpg.add_text("Recording device")
                dpg.add_text(
                    "The host API is not a choice: each microphone is opened through the "
                    f"first of {', '.join(self._host_api_order)} that accepts it.",
                    color=(150, 150, 150), wrap=int(760 * self._scale),
                )
                dpg.add_spacer(height=4)
                with dpg.child_window(tag=_TABLE_HOST, height=int(210 * self._scale)):
                    pass
                dpg.add_spacer(height=6)
                dpg.add_text("", tag=_DEVICE_LINE, color=(150, 150, 150),
                             wrap=int(780 * self._scale))
                dpg.add_spacer(height=6)
                dpg.add_text("Level - speak, and the bar should follow your voice")
                dpg.add_progress_bar(tag=_BAR, default_value=0.0, width=-1,
                                     height=int(26 * self._scale), overlay="")
                dpg.add_text("", tag=_READOUT, color=(150, 150, 150))
                dpg.add_text("", tag=_HINT, wrap=int(780 * self._scale))
                dpg.add_spacer(height=10)
                with dpg.group(horizontal=True):
                    dpg.add_button(label="Use this microphone", width=int(190 * self._scale),
                                   callback=self._on_apply_clicked)
                    dpg.add_button(label="Reset to default", width=int(140 * self._scale),
                                   callback=self._on_reset_clicked)
                    dpg.add_button(label="Rescan", width=int(100 * self._scale),
                                   callback=self._on_rescan_clicked)
                    dpg.add_button(label="Close", width=int(100 * self._scale),
                                   callback=self._on_close_clicked)
                dpg.add_spacer(height=6)
                dpg.add_text("", tag=_FOOTER, color=(150, 150, 150),
                             wrap=int(780 * self._scale))
            with dpg.tab(label="Model"):
                self._build_asr_section()
            with dpg.tab(label="Hotkeys"):
                self._build_hotkeys_section()

        with dpg.handler_registry():
            dpg.add_key_press_handler(dpg.mvKey_Escape, callback=self._on_close_clicked)

        dpg.set_primary_window("main", True)
        dpg.show_viewport()
        self._populate()
        self._footer(_mic_footer_text(self._configured, self._configured_source))

    def _load_font(self) -> None:
        """Segoe UI, or the built-in font and a note in the log.

        Dear PyGui's built-in font is ASCII-only, and a device name it cannot draw comes
        out as a row of question marks -- which on a Russian Windows is every microphone
        ("Микрофон (Realtek High Definition Audio)"). Segoe UI covers them; 2.x builds
        the glyph ranges automatically, so no range hints are needed (they are deprecated
        no-ops there and warn if called).

        Loading the font at a size already multiplied by the DPI scale is also what keeps
        the window sharp, so this replaces `set_global_font_scale` rather than adding to
        it -- doing both would scale twice.
        """
        dpg = self._dpg
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf"
        if not path.is_file():
            log.info("%s not found; falling back to the built-in ASCII font", path)
            dpg.set_global_font_scale(self._scale)
            return
        with dpg.font_registry():
            font = dpg.add_font(str(path), int(16 * self._scale))
        dpg.bind_font(font)

    def _make_themes(self) -> None:
        dpg = self._dpg

        def bar_theme(color: tuple[int, int, int]) -> int:
            # A progress bar's fill is ImGuiCol_PlotHistogram.
            with dpg.theme() as theme:
                with dpg.theme_component(dpg.mvProgressBar):
                    dpg.add_theme_color(dpg.mvThemeCol_PlotHistogram, color)
            return theme

        self._theme_normal = bar_theme((70, 175, 100))
        self._theme_hot = bar_theme((215, 75, 60))

    # ------------------------------------------------------------------ device list
    def _populate(self) -> None:
        """(Re)build the device table. Also the Rescan button: a USB microphone plugged
        in while the window is open should become selectable without reopening it."""
        dpg = self._dpg
        dpg.delete_item(_TABLE_HOST, children_only=True)
        try:
            self._devices = recorder.physical_devices(self._host_api_order)
        except Exception as exc:  # noqa: BLE001 -- PortAudio raises its own types
            log.exception("enumerating input devices failed")
            self._devices = []
            self._stop_monitor()
            dpg.add_text(f"Could not list input devices: {exc}", parent=_TABLE_HOST,
                         color=(230, 120, 110))
            return
        if not self._devices:
            self._stop_monitor()
            self._selected = ""
            dpg.add_text("No input devices at all - is a microphone plugged in and "
                         "enabled in Windows?", parent=_TABLE_HOST, color=(230, 120, 110))
            return

        with dpg.table(parent=_TABLE_HOST, header_row=True, row_background=True,
                       policy=dpg.mvTable_SizingStretchProp, resizable=True):
            dpg.add_table_column(label="Microphone")
            dpg.add_table_column(label="Host API", width_fixed=True,
                                 init_width_or_weight=int(130 * self._scale))
            dpg.add_table_column(label="Ch", width_fixed=True,
                                 init_width_or_weight=int(40 * self._scale))
            dpg.add_table_column(label="Rate", width_fixed=True,
                                 init_width_or_weight=int(100 * self._scale))
            for index, device in enumerate(self._devices):
                with dpg.table_row():
                    dpg.add_selectable(
                        label=recorder.display_name(device["name"]),
                        tag=self._row_tag(index),
                        span_columns=True, callback=self._on_row_clicked,
                        user_data=index,
                    )
                    dpg.add_text(device["api"])
                    dpg.add_text(str(device["channels"]))
                    dpg.add_text(f"{device['default_samplerate']:.0f} Hz")

        # Keep the highlight where it was; if that device has gone away, fall back to
        # the configured one and then to the first, rather than metering nothing.
        chosen = self._index_of(self._selected)
        if chosen is None:
            chosen = self._index_of(self._configured)
        self._select(0 if chosen is None else chosen)

    @staticmethod
    def _row_tag(index: int) -> str:
        return f"device_row_{index}"

    def _index_of(self, name: str) -> int | None:
        if not name:
            return None
        for index, device in enumerate(self._devices):
            if recorder._matches(device["name"], name):
                return index
        return None

    def _select(self, index: int) -> None:
        dpg = self._dpg
        for other in range(len(self._devices)):
            tag = self._row_tag(other)
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, other == index)
        device = self._devices[index]
        self._selected = device["name"]

        rate_note = ("" if int(device["default_samplerate"]) == self._sample_rate
                     else f", resampled to {self._sample_rate} Hz for recognition")
        others = [api for api in device["apis"] if api != device["api"]]
        also = f"   |   also exposed by {', '.join(others)}" if others else ""
        # ASCII in everything this file writes: the loaded font covers Latin-1 and
        # Cyrillic (for device names), not General Punctuation, so an em dash or a
        # middle dot would draw as a question mark. Measured, not assumed.
        dpg.set_value(
            _DEVICE_LINE,
            f"[{device['index']}] {recorder.display_name(device['name'])} - "
            f"{device['api']} at {device['default_samplerate']:.0f} Hz{rate_note}{also}",
        )
        self._start_monitor()

    # ------------------------------------------------------------------ metering
    def _start_monitor(self) -> None:
        dpg = self._dpg
        self._stop_monitor()
        self._hold_db = cfg.METER_FLOOR_DB
        self._quiet_since = time.monotonic()
        monitor = recorder.LevelMonitor(self._selected, self._sample_rate,
                                        self._host_api_order)
        if not monitor.start():
            self._monitor = None
            dpg.set_value(_BAR, 0.0)
            dpg.configure_item(_BAR, overlay="")
            dpg.set_value(_READOUT, "")
            self._hint(f"Cannot open this device: {monitor.error}", (230, 120, 110))
            return
        self._monitor = monitor

    def _stop_monitor(self) -> None:
        monitor, self._monitor = self._monitor, None
        if monitor is not None:
            monitor.stop()

    def _tick(self) -> None:
        if self._monitor is None:
            return
        dpg = self._dpg
        level, peak = self._monitor.read()
        floor = cfg.METER_FLOOR_DB
        level_db = recorder.dbfs(level, floor)
        peak_db = recorder.dbfs(peak, floor)

        now = time.monotonic()
        if peak_db >= self._hold_db or now >= self._hold_until:
            self._hold_db = peak_db
            self._hold_until = now + cfg.METER_PEAK_HOLD_MS / 1000

        dpg.set_value(_BAR, max(0.0, min(1.0, (level_db - floor) / -floor)))
        dpg.configure_item(_BAR, overlay=f"{level_db:5.1f} dBFS")
        dpg.bind_item_theme(
            _BAR, self._theme_hot if peak_db >= cfg.METER_CLIP_DB else self._theme_normal
        )
        dpg.set_value(
            _READOUT,
            f"peak {peak_db:6.1f} dBFS   |   peak hold {self._hold_db:6.1f} dBFS"
            f"   |   rms {level:.5f}",
        )

        # MIN_RMS is the threshold the dictation path uses to decide that nothing was
        # captured at all, so the wording here matches what a real utterance would say.
        if level >= cfg.MIN_RMS:
            self._quiet_since = now
        if peak_db >= cfg.METER_CLIP_DB:
            self._hint("Too hot - the input is clipping. Turn the level down in the "
                       "Windows sound settings.", (240, 190, 90))
        elif now - self._quiet_since > 2.0:
            self._hint(f"Silence - nothing above the {cfg.MIN_RMS} threshold that "
                       f"dictation treats as 'no audio at all'. Muted, or the wrong "
                       f"device?", (240, 190, 90))
        else:
            self._hint("Signal is arriving.", (120, 200, 130))

    def _hint(self, message: str, color: tuple[int, int, int]) -> None:
        self._dpg.set_value(_HINT, message)
        self._dpg.configure_item(_HINT, color=color)

    def _footer(self, message: str) -> None:
        self._dpg.set_value(_FOOTER, message)

    # ------------------------------------------------------------------ ASR settings
    def _refresh_asr_snapshot(self) -> None:
        """(value, source) for each of the seven ASR settings, right now. No dpg calls,
        so it is what a test exercises directly rather than going through the widgets."""
        self._asr_snapshot = {
            "compute_type": settings.effective_compute_type(),
            "model_dir": settings.effective_model_dir(),
            "batch_mode": settings.effective_batch_mode(),
            "batch_above_sec": settings.effective_batch_above_sec(),
            "batch_size": settings.effective_batch_size(),
            "speech_pad_ms": settings.effective_speech_pad_ms(),
            "audio_source": settings.effective_audio_source(),
        }

    def _refresh_capture_snapshot(self) -> None:
        """Same idea as `_refresh_asr_snapshot`, for the one capture-ring setting --
        kept as its own dict/function pair because it is not an ASR setting (see the
        _CAPTURE_FIELDS comment) and is saved through a different settings.py call."""
        self._capture_snapshot = {
            "raw_capture_keep": settings.effective_raw_capture_keep(),
        }

    def _refresh_model_snapshot(self) -> None:
        """Same idea as `_refresh_asr_snapshot`, for the two model-lifetime settings --
        its own dict/function pair because they are saved through a different settings.py
        call (see the _MODEL_FIELDS comment)."""
        self._model_snapshot = {
            "model_policy": settings.effective_model_policy(),
            "model_idle_min": settings.effective_model_idle_min(),
        }

    def _build_asr_section(self) -> None:
        dpg = self._dpg
        self._refresh_asr_snapshot()
        self._refresh_capture_snapshot()
        self._refresh_model_snapshot()
        dpg.add_spacer(height=10)
        dpg.add_separator()
        dpg.add_text("ASR (this machine)")
        dpg.add_text(
            "Overrides config.py the same way the microphone does. compute_type and "
            "model_dir need a restart of PushToTalk; batch_mode, the batching pair, "
            "speech_pad_ms, audio_source and raw_capture_keep apply to the next "
            "dictation. audio_source picks what the model actually decodes (the mp3 "
            "round trip, or the untouched raw capture); raw_capture_keep is how many "
            "recent raw captures to keep on disk for comparing the two -- not an ASR "
            "option itself, see CLAUDE.md's \"audio_source / raw_capture_keep\".",
            color=(150, 150, 150), wrap=int(780 * self._scale),
        )
        with dpg.group(horizontal=True):
            dpg.add_text("compute_type", indent=int(4 * self._scale))
            dpg.add_combo(list(settings.VALID_COMPUTE_TYPES), tag=_ASR_COMPUTE,
                         default_value=self._asr_snapshot["compute_type"][0],
                         width=int(160 * self._scale))
        with dpg.group(horizontal=True):
            dpg.add_text("model_dir     ", indent=int(4 * self._scale))
            dpg.add_input_text(tag=_ASR_MODEL_DIR,
                               default_value=self._asr_snapshot["model_dir"][0],
                               width=int(460 * self._scale))
        with dpg.group(horizontal=True):
            dpg.add_text("batch_mode    ", indent=int(4 * self._scale))
            dpg.add_combo(list(settings.VALID_BATCH_MODES), tag=_ASR_BATCH_MODE,
                         default_value=self._asr_snapshot["batch_mode"][0],
                         width=int(160 * self._scale), callback=self._on_batch_mode_changed)
        with dpg.group(horizontal=True):
            # Only batch_above_sec is nested in its own (taggable) sub-group: it plays
            # no part at all in "sequential" mode, so it is hidden there rather than
            # greyed out, which makes the reason it's gone obvious at a glance.
            # batch_size is a sibling widget, not inside that sub-group, so it stays
            # visible unconditionally -- it still matters for "batched" and for
            # "adaptive" once triggered, in every mode.
            with dpg.group(horizontal=True, tag=_ASR_BATCH_ABOVE_ROW):
                dpg.add_text("batch_above_sec", indent=int(4 * self._scale))
                dpg.add_input_int(tag=_ASR_BATCH_ABOVE,
                                  default_value=int(self._asr_snapshot["batch_above_sec"][0]),
                                  width=int(100 * self._scale), min_value=1, min_clamped=True)
            dpg.add_text("batch_size")
            dpg.add_input_int(tag=_ASR_BATCH_SIZE,
                              default_value=int(self._asr_snapshot["batch_size"][0]),
                              width=int(100 * self._scale), min_value=1, min_clamped=True)
        with dpg.group(horizontal=True):
            dpg.add_text("speech_pad_ms", indent=int(4 * self._scale))
            dpg.add_input_int(tag=_ASR_SPEECH_PAD,
                              default_value=int(self._asr_snapshot["speech_pad_ms"][0]),
                              width=int(100 * self._scale), min_value=0, min_clamped=True)
        dpg.configure_item(
            _ASR_BATCH_ABOVE_ROW,
            show=_batch_above_visible(self._asr_snapshot["batch_mode"][0]),
        )
        with dpg.group(horizontal=True):
            dpg.add_text("audio_source  ", indent=int(4 * self._scale))
            dpg.add_combo(list(settings.VALID_AUDIO_SOURCES), tag=_ASR_AUDIO_SOURCE,
                         default_value=self._asr_snapshot["audio_source"][0],
                         width=int(160 * self._scale))
        with dpg.group(horizontal=True):
            dpg.add_text("raw_capture_keep", indent=int(4 * self._scale))
            dpg.add_input_int(
                tag=_ASR_RAW_KEEP,
                default_value=int(self._capture_snapshot["raw_capture_keep"][0]),
                width=int(100 * self._scale), min_value=0, min_clamped=True,
            )
        dpg.add_spacer(height=6)
        dpg.add_text("Model lifetime")
        dpg.add_text(
            "How long the model stays in VRAM. \"always\" loads it at startup and keeps "
            "it (~3.1 GB here); \"cached\" loads it on the first dictation and drops it "
            "after the idle minutes below; \"per_dictation\" loads it for each dictation "
            "and drops it as soon as the text is pasted. A load costs about 2.5 s on this "
            "machine, an unload 0.04 s -- see CLAUDE.md's \"The model does not have to "
            "stay in VRAM\". Both apply to the next dictation, no restart.",
            color=(150, 150, 150), wrap=int(780 * self._scale),
        )
        with dpg.group(horizontal=True):
            dpg.add_text("model_policy  ", indent=int(4 * self._scale))
            dpg.add_combo(list(settings.VALID_MODEL_POLICIES), tag=_ASR_MODEL_POLICY,
                          default_value=self._model_snapshot["model_policy"][0],
                          width=int(160 * self._scale),
                          callback=self._on_model_policy_changed)
            # Only "cached" waits, so the field is nested in its own taggable sub-group
            # and hidden for the other two policies -- the same shape as the
            # batch_above_sec row above, and for the same reason.
            with dpg.group(horizontal=True, tag=_ASR_MODEL_IDLE_ROW):
                dpg.add_text("model_idle_min", indent=int(4 * self._scale))
                # Whole minutes on screen, the same compromise `batch_above_sec` above
                # already makes for a setting that accepts any positive number. The
                # `max(1, ...)` matters here and not there: a hand-written fractional
                # value (0.5, which is only really useful for testing the watchdog) would
                # truncate to 0, which is the one value set_model_override() rejects, so
                # the field would open on a number that cannot be saved.
                dpg.add_input_int(
                    tag=_ASR_MODEL_IDLE,
                    default_value=max(1, int(self._model_snapshot["model_idle_min"][0])),
                    width=int(100 * self._scale), min_value=1, min_clamped=True)
        dpg.configure_item(
            _ASR_MODEL_IDLE_ROW,
            show=_model_idle_visible(self._model_snapshot["model_policy"][0]),
        )
        dpg.add_text("", tag=_ASR_SOURCES, color=(150, 150, 150),
                     wrap=int(780 * self._scale))
        dpg.add_button(label="Save ASR settings", callback=self._on_asr_save_clicked)
        dpg.add_text("", tag=_ASR_HINT, color=(150, 150, 150), wrap=int(780 * self._scale))
        self._show_asr_sources()

    def _show_asr_sources(self) -> None:
        sources = (list(self._asr_snapshot.items()) + list(self._capture_snapshot.items())
                   + list(self._model_snapshot.items()))
        self._dpg.set_value(
            _ASR_SOURCES,
            "sources: " + ", ".join(f"{key}={source}" for key, (_value, source) in sources),
        )

    def _apply_asr_values(
        self, compute_type: str, model_dir: str, batch_mode: str,
        batch_above_sec: int, batch_size: int, speech_pad_ms: int, audio_source: str,
    ) -> str:
        """Diff the seven ASR fields against the last-known snapshot, save only what
        changed, and return the hint text to show. Deliberately takes plain values
        rather than reading dpg itself, so it is testable without a context.

        raw_capture_keep is deliberately not one of these seven -- it is not an ASR
        setting (see _CAPTURE_FIELDS) and is saved through _apply_capture_values instead,
        even though both share the same Save button on screen."""
        current = {
            "compute_type": compute_type,
            "model_dir": model_dir,
            "batch_mode": batch_mode,
            "batch_above_sec": batch_above_sec,
            "batch_size": batch_size,
            "speech_pad_ms": speech_pad_ms,
            "audio_source": audio_source,
        }
        changed = {key for key in _ASR_FIELDS if current[key] != self._asr_snapshot[key][0]}
        if changed:
            try:
                settings.set_asr_override(**{key: current[key] for key in changed})
            except ValueError as exc:
                return f"Could not save: {exc}"
            self._refresh_asr_snapshot()
        return _asr_save_hint(changed)

    def _apply_capture_values(self, raw_capture_keep: int) -> str:
        """`_apply_asr_values`'s mirror for the one capture-ring field: diff against the
        last-known snapshot, save through settings.set_capture_override() (not
        set_asr_override() -- see _CAPTURE_FIELDS), return the hint text for this half of
        the Save button. Always "applies to the next dictation": app.py reads
        raw_capture_keep fresh before every raw-capture write, so there is no restart
        tier to report here."""
        current = {"raw_capture_keep": raw_capture_keep}
        changed = {key for key in _CAPTURE_FIELDS
                  if current[key] != self._capture_snapshot[key][0]}
        if not changed:
            return "Nothing changed."
        try:
            settings.set_capture_override(**{key: current[key] for key in changed})
        except ValueError as exc:
            return f"Could not save: {exc}"
        self._refresh_capture_snapshot()
        return f"{', '.join(sorted(changed))}: applies to the next dictation"

    def _apply_model_values(self, model_policy: str, model_idle_min: int) -> str:
        """`_apply_asr_values`'s mirror for the model-lifetime pair: diff against the
        last-known snapshot, save through settings.set_model_override() (not
        set_asr_override() -- see _MODEL_FIELDS), return this third of the Save button's
        hint. Always "applies to the next dictation": app.py re-reads both on every
        dictation and every idle-watchdog tick, so there is no restart tier here -- with
        the one honest exception that switching *to* "always" cannot retroactively make
        this run preload, which costs the first dictation a 2.5 s load and nothing more.
        """
        current = {"model_policy": model_policy, "model_idle_min": model_idle_min}
        changed = {key for key in _MODEL_FIELDS
                   if current[key] != self._model_snapshot[key][0]}
        if not changed:
            return "Nothing changed."
        try:
            settings.set_model_override(**{key: current[key] for key in changed})
        except ValueError as exc:
            return f"Could not save: {exc}"
        self._refresh_model_snapshot()
        return f"{', '.join(sorted(changed))}: applies to the next dictation"

    def _on_model_policy_changed(self, sender=None, app_data=None, user_data=None) -> None:
        """Live preview of the field's own relevance, same as `_on_batch_mode_changed`:
        only "cached" has idle minutes to wait, so the row appears and disappears with
        it -- see `_model_idle_visible`."""
        self._dpg.configure_item(_ASR_MODEL_IDLE_ROW, show=_model_idle_visible(app_data))

    def _on_asr_save_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """One Save button for the whole "Model" tab -- the ASR fields go through
        set_asr_override(), raw_capture_keep through set_capture_override(), the
        model-lifetime pair through set_model_override(), and the three hint parts are
        joined into the one line the button shows underneath (see _combine_save_hints).
        They stay three settings.py calls, one button."""
        dpg = self._dpg
        asr_hint = self._apply_asr_values(
            dpg.get_value(_ASR_COMPUTE),
            dpg.get_value(_ASR_MODEL_DIR),
            dpg.get_value(_ASR_BATCH_MODE),
            dpg.get_value(_ASR_BATCH_ABOVE),
            dpg.get_value(_ASR_BATCH_SIZE),
            dpg.get_value(_ASR_SPEECH_PAD),
            dpg.get_value(_ASR_AUDIO_SOURCE),
        )
        capture_hint = self._apply_capture_values(dpg.get_value(_ASR_RAW_KEEP))
        model_hint = self._apply_model_values(
            dpg.get_value(_ASR_MODEL_POLICY), dpg.get_value(_ASR_MODEL_IDLE))
        dpg.set_value(_ASR_HINT,
                      _combine_save_hints(asr_hint, capture_hint, model_hint))
        self._show_asr_sources()

    def _on_batch_mode_changed(self, sender=None, app_data=None, user_data=None) -> None:
        """Live preview of the field's own relevance: switching to "sequential" hides
        batch_above_sec, switching away shows it again -- see _batch_above_visible."""
        self._dpg.configure_item(_ASR_BATCH_ABOVE_ROW, show=_batch_above_visible(app_data))

    # ------------------------------------------------------------------ hotkeys
    def _refresh_hotkey_snapshot(self) -> None:
        """(value, source) for each of the two hotkeys, right now. No dpg calls, so it
        is what a test exercises directly, same as _refresh_asr_snapshot."""
        self._hotkey_snapshot = {
            "hotkey_rec": settings.effective_hotkey_rec(),
            "hotkey_review": settings.effective_hotkey_review(),
        }

    _HOTKEY_TAGS = {
        "hotkey_rec": _HK_REC, "hotkey_review": _HK_REVIEW,
    }

    def _build_hotkeys_section(self) -> None:
        dpg = self._dpg
        self._refresh_hotkey_snapshot()
        dpg.add_spacer(height=10)
        dpg.add_separator()
        dpg.add_text("Hotkeys (this machine)")
        dpg.add_text(
            "Settings and Quit have no chord -- the tray menu always works, hotkey or "
            "not. View and edit only for the two below: PushToTalk "
            "builds the keyboard hook once at startup, so a change here needs a restart "
            "of PushToTalk to take effect. There is no live re-registration of the hook.",
            color=(150, 150, 150), wrap=int(780 * self._scale),
        )
        for key, label in _HOTKEY_FIELDS:
            with dpg.group(horizontal=True):
                dpg.add_text(f"{label:16}", indent=int(4 * self._scale))
                dpg.add_input_text(tag=self._HOTKEY_TAGS[key],
                                   default_value=self._hotkey_snapshot[key][0],
                                   width=int(160 * self._scale))
        dpg.add_text("", tag=_HK_SOURCES, color=(150, 150, 150),
                     wrap=int(780 * self._scale))
        dpg.add_button(label="Save hotkeys", callback=self._on_hotkeys_save_clicked)
        dpg.add_text("", tag=_HK_HINT, color=(150, 150, 150), wrap=int(780 * self._scale))
        self._show_hotkey_sources()

    def _show_hotkey_sources(self) -> None:
        self._dpg.set_value(
            _HK_SOURCES,
            "sources: " + ", ".join(
                f"{key}={source}" for key, (_value, source) in self._hotkey_snapshot.items()
            ),
        )

    def _apply_hotkey_values(self, hotkey_rec: str, hotkey_review: str) -> str:
        """Diff the two fields against the last-known snapshot, save only what changed,
        and return the hint text to show. Deliberately takes plain values rather than
        reading dpg itself, so it is testable without a context -- same shape as
        _apply_asr_values, but the success hint is unconditional: unlike the ASR tab's
        restart/live split, both of these need a restart, so there is only one message
        rather than two clauses to combine."""
        current = {"hotkey_rec": hotkey_rec, "hotkey_review": hotkey_review}
        changed = {key for key, _label in _HOTKEY_FIELDS
                  if current[key] != self._hotkey_snapshot[key][0]}
        if not changed:
            return "Nothing changed."
        try:
            settings.set_hotkeys(**{key: current[key] for key in changed})
        except ValueError as exc:
            return f"Could not save: {exc}"
        self._refresh_hotkey_snapshot()
        return "Saved -- restart PushToTalk to apply."

    def _on_hotkeys_save_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        dpg = self._dpg
        hint = self._apply_hotkey_values(
            dpg.get_value(_HK_REC), dpg.get_value(_HK_REVIEW),
        )
        dpg.set_value(_HK_HINT, hint)
        self._show_hotkey_sources()

    # ------------------------------------------------------------------ callbacks
    def _on_row_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        self._select(int(user_data))

    def _on_rescan_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        self._populate()

    def _on_close_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        request_close()

    def _on_apply_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if not self._selected:
            self._footer("Nothing selected.")
            return
        if self._on_apply is not None:
            try:
                self._on_apply(self._selected)
            except Exception as exc:  # noqa: BLE001 -- shown in the window, not swallowed
                log.exception("applying the microphone choice failed")
                self._footer(f"Could not save the choice: {exc}")
                return
        self._configured = self._selected
        self._configured_source = settings.SETTINGS_SOURCE
        self._footer(_mic_footer_text(self._configured, self._configured_source))
        request_close()

    def _on_reset_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """Go back to whatever config.py says (or "unconfigured"). CLI-only until now
        (`ptt mic --reset`); this is the same mechanism, from the window.

        Deliberately does not close the window -- unlike applying a choice, this is not
        a "pick one and go" action, and staying open lets you pick a real device next.
        """
        if not settings.clear_mic():
            self._footer(f"Could not reset: could not write {settings.path()}")
            return
        name, source = settings.effective_mic()
        self._configured, self._configured_source = name, source
        self._footer(_mic_footer_text(name, source))
