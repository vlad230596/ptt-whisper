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
from . import engines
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
_ASR_GIGAAM_POLICY = "asr_gigaam_policy"
_ASR_GIGAAM_IDLE_ROW = "asr_gigaam_idle_row"
_ASR_GIGAAM_IDLE = "asr_gigaam_idle_min"
_ASR_SOURCES = "asr_sources"
_ASR_HINT = "asr_hint"

_ENG_SUMMARY = "engine_summary"
_ENG_SUMMARY_DETAIL = "engine_summary_detail"
_ENG_COLLISION = "engine_device_collision"
_ENG_GIGAAM_DIR = "engine_gigaam_dir"
_ENG_GIGAAM_THREADS = "engine_gigaam_threads"
_ENG_GIGAAM_ROW = "engine_gigaam_row"
_ENG_INSTALL = "engine_install_button"
_ENG_INSTALL_STATUS = "engine_install_status"
_ENG_SOURCES = "engine_sources"
_ENG_HINT = "engine_hint"

_PASTE_REMOTE = "paste_remote_clipboard_delay"
_PASTE_SOURCES = "paste_sources"
_PASTE_HINT = "paste_hint"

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

# And a third group on the same tab, for the same reason again: these say *when* a model
# is in memory, not how it decodes, so they are settings.set_model_override()'s (see
# settings.py's `_MODEL_KEYS`) rather than set_asr_override()'s. Always live-apply, like
# the capture field and unlike compute_type/model_dir: app.py re-reads all four on every
# dictation and on every idle-watchdog tick, so the only thing a restart decides is
# whether "always" got to preload -- which is what the hint below says rather than
# "restart to apply".
#
# One pair per engine since 2026-09-14. They stay on this tab rather than moving to
# "Engines" beside `gigaam_model_dir` because the question is this block's ("when is a
# model in memory") and not that tab's ("which recognisers run") -- and because a second
# settings.set_model_override() caller over there would split one group across two Save
# buttons. What the block's own heading has to carry instead is which numbers belong to
# which model, since the two answers are genuinely different.
_MODEL_FIELDS = ("model_policy", "model_idle_min", "gigaam_policy", "gigaam_idle_min")

# And an eighth group, on its own tab this time (2026-09-13): which recognisers run at
# all. Saved through settings.set_engine_override() -- see settings.py's `_ENGINE_KEYS`
# for why it is not folded into the ASR ones. It gets a tab rather than a block on the
# "Model" tab because the question is a level above: "Model" configures how *Whisper*
# decodes, and on a machine that does not run Whisper none of it applies.
_ENGINE_FIELDS = ("asr_engines", "paste_engine", "gigaam_model_dir", "gigaam_threads")

# Which of the four reach a running instance and when. The split is different in kind
# from the ASR tab's: nothing here needs a restart in the sense `compute_type` does.
# `asr_engines`/`paste_engine` are read fresh by `App._engine_plan()` on every key-down;
# the two `gigaam_*` keys are read by `gigaam.Engine.load()`, so they take effect at the
# next *load* of that model -- which is the next dictation under
# `gigaam_policy = "cached"`/`"per_dictation"`, and a restart under `"always"`, where a
# companion once loaded is never dropped. That is `gigaam_policy`, not `model_policy`:
# the two engines have had a lifetime each since 2026-09-14, and the shipped default for
# this one is `"always"`, so a restart is the usual answer here.
_ENGINE_LIVE_FIELDS = frozenset({"asr_engines", "paste_engine"})
_ENGINE_RELOAD_FIELDS = frozenset({"gigaam_model_dir", "gigaam_threads"})


# The engine colours, shared with the review window's own redesign: one hue per
# recogniser, so a pane, a row and a card that talk about the same engine look like they
# do. Drawn as a coloured glyph column down the left edge of each card rather than as a
# rectangle -- Dear PyGui has no bare rectangle in a layout, and neither this file nor
# review.py had an existing idiom for that kind of mark, so the cheapest honest thing is
# a multi-line `add_text` (see `_stripe_text`) rather than a drawlist per card.
ENGINE_COLORS: dict[str, tuple[int, int, int]] = {
    engines.WHISPER: (0x8F, 0x9B, 0xF5),   # indigo
    engines.GIGAAM: (0x62, 0xC8, 0xB8),    # teal
}
_UNKNOWN_ENGINE_COLOR = (150, 150, 150)

# An unticked card is dimmed rather than hidden or greyed to one flat colour: the hue is
# what says which engine it is, and a card you cannot identify is not a card you can
# decide to tick. 0.35 is dark enough to read as "off" against the window background.
_INACTIVE_DIM = 0.35
_TITLE_ON = (235, 235, 235)
_TITLE_OFF = (120, 120, 120)
_BODY_ON = (150, 150, 150)
_BODY_OFF = (100, 100, 100)
# The same amber the level meter's own warnings use -- this is a "you probably did not
# mean this", not an error.
_WARN_COLOR = (240, 190, 90)

_STRIPE_GLYPH = "|"
# How tall a card's stripe is, in glyphs. A guess at the laid-out height rather than a
# measurement: nothing in Dear PyGui reports the height of a wrapped `add_text` before it
# is drawn, and being a line out costs a slightly short stripe and nothing else.
_CARD_STRIPE_LINES = 4
_GIGAAM_FIELD_LINES = 5


def _engine_run_tag(name: str) -> str:
    """The checkbox tag for one engine. Derived rather than declared, because the engine
    list belongs to engines.py and duplicating it here is exactly how the two drift."""
    return f"engine_run_{name}"


def _engine_paste_tag(name: str) -> str:
    """The "pastes into your text" selectable for one engine.

    Per card since the 2026-09-14 layout, replacing the single combo: which engine is
    pasted is a property *of* that engine and belongs on its card. The combo's
    consistency rule is unchanged and still lives in `_on_engine_ticked` -- only the
    widget it keeps in step changed. The values of these selectables are the one place
    the choice is held (`_Chooser._pasting_engine` reads them back), exactly as the
    checkboxes hold the engine set: a second copy on the `_Chooser` would be a second
    thing to keep in step.
    """
    return f"engine_paste_{name}"


def _engine_stripe_tag(name: str) -> str:
    return f"engine_stripe_{name}"


def _engine_title_tag(name: str) -> str:
    return f"engine_title_{name}"


def _engine_cost_tag(name: str) -> str:
    return f"engine_cost_{name}"


def _engine_blurb_tag(name: str) -> str:
    return f"engine_blurb_{name}"


def _stripe_text(lines: int) -> str:
    """The coloured column down the left edge of a card, as a multi-line string."""
    return "\n".join(_STRIPE_GLYPH for _ in range(max(1, lines)))


def _engine_stripe_color(name: str, active: bool) -> tuple[int, int, int]:
    """One hue per engine, dimmed when that engine is not ticked. Pure."""
    red, green, blue = ENGINE_COLORS.get(name, _UNKNOWN_ENGINE_COLOR)
    if active:
        return (red, green, blue)
    return (int(red * _INACTIVE_DIM), int(green * _INACTIVE_DIM),
            int(blue * _INACTIVE_DIM))


def _device_word(device: str) -> str:
    """`engines.Spec.device` as it is said out loud. Anything unknown is passed through
    rather than guessed at."""
    return {"cuda": "GPU", "cpu": "CPU"}.get(device, device)


def _join_names(names: list[str]) -> str:
    """"a", "a and b", "a, b and c" -- for a sentence, not for a log line."""
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _engine_cost(name: str) -> str:
    """The pill beside an engine's name: the device it occupies, and what it costs there.

    Derived from `engines.SPECS` rather than restated here, because a second copy of
    "~3.1 GB VRAM" is exactly the kind of thing that goes stale. The figures live in the
    first sentence of `spec.blurb` ("GPU, ~3.1 GB VRAM."), whose leading device word is
    dropped because the pill has already said which device it is.

    A `cost` field on `engines.Spec` would be the tidier home for this, and reading the
    blurb is the deliberate second choice: that module is shared and this change was
    scoped to the chooser. The cost of the choice is that a reworded blurb changes the
    pill -- which is why there is a test per shipped engine pinning what it produces,
    rather than only a test of the parsing.
    """
    if not engines.is_known(name):
        return name
    spec = engines.SPECS[name]
    device = _device_word(spec.device)
    # ". " and not ".", or "~3.1 GB" would be cut in half at its own decimal point.
    head = spec.blurb.split(". ")[0].strip().rstrip(".")
    first, _, rest = head.partition(",")
    if first.strip().upper() == device.upper() and rest.strip():
        head = rest.strip()
    return f"{device} - {head}" if head else device


def _engine_summary(running: list[str], pasting: str) -> tuple[str, str]:
    """What happens on every dictation, in two sentences, above any switch.

    The first line answers "what runs"; the second answers "which answer do I get, and
    where does the other one go". Pure, so it is testable without a context -- the house
    pattern for every other bit of text in this file.
    """
    if not running:
        return ("Nothing is ticked, so a dictation would be decoded by nothing at all.",
                "Tick at least one recogniser below.")
    if len(running) == 1:
        first = f"Every dictation is decoded by {running[0]}."
    else:
        first = (f"Every dictation is decoded by {_join_names(running)} at the same "
                 f"time.")
    if pasting not in running:
        return (first, "Nothing is marked as the one whose text is pasted -- click "
                       "\"pastes into your text\" on one of them.")
    companions = [name for name in running if name != pasting]
    if not companions:
        second = ("Its text is what reaches the caret. Tick a second recogniser to have "
                  "something to compare it with.")
    elif len(companions) == 1:
        other = companions[0]
        device = (_device_word(engines.SPECS[other].device)
                  if engines.is_known(other) else "")
        where = f" on the {device}" if device else ""
        second = (f"{pasting} is the one whose text is pasted; {other} runs beside "
                  f"it{where} and waits for you in the review window -- press F2 to see "
                  f"both.")
    else:
        second = (f"{pasting} is the one whose text is pasted; {_join_names(companions)} "
                  f"run beside it and wait for you in the review window -- press F2 to "
                  f"see them all.")
    return first, second


def _engine_device_warning(running: list[str]) -> str:
    """"" unless two ticked engines occupy the same device, in which case the sentence
    `ptt doctor`, `ptt engines` and `settings.set_engine_override` already say.

    This is the whole reason `engines.Spec.device` exists: the headline claim for a
    second recogniser is that it is free in wall-clock terms, and two on one device is
    exactly when it stops being. Not a refusal anywhere -- comparing two GPU models is a
    legitimate thing to want.
    """
    shared = {device: names for device, names in engines.devices(running).items()
              if len(names) > 1}
    if not shared:
        return ""
    return "; ".join(
        f"{_join_names(names)} {'both' if len(names) == 2 else 'all'} run on the "
        f"{device}: they will not overlap, they will add up"
        for device, names in shared.items()
    )


def _engine_save_hint(changed: set[str], gigaam_policy: str = "") -> str:
    """What to tell the user after "Save engines", given which keys actually changed --
    `_asr_save_hint`'s counterpart, with this tab's own two tiers (see
    `_ENGINE_LIVE_FIELDS`). Pure, so it is testable without a context.

    `gigaam_policy` is what makes the second clause true rather than merely accurate.
    "applies the next time that model is loaded" is the honest general answer, but since
    2026-09-14 that engine's lifetime defaults to "always", under which a companion once
    loaded is never dropped -- so on the usual machine the next load is the next *start*
    of PushToTalk, and a hint that does not say so reads as "it is already in effect".
    Optional, and the general wording stands when it is not supplied: a caller that does
    not know the policy must not be made to invent one.
    """
    if not changed:
        return "Nothing changed."
    parts = []
    live = sorted(changed & _ENGINE_LIVE_FIELDS)
    reload_ = sorted(changed & _ENGINE_RELOAD_FIELDS)
    if live:
        parts.append(f"{', '.join(live)}: applies to the next dictation")
    if reload_:
        clause = f"{', '.join(reload_)}: applies the next time that model is loaded"
        if gigaam_policy == "always":
            clause += " -- gigaam_policy is \"always\", so that means a restart"
        elif gigaam_policy in ("cached", "per_dictation"):
            clause += f" -- gigaam_policy is \"{gigaam_policy}\", so that is the next dictation"
        parts.append(clause)
    return "; ".join(parts)


def _install_status_text(directory: str, gaps: list[str], size_mb: float) -> str:
    """The line under the install button. Pure, like every other text helper here.

    Names the directory in both states: "installed" without a path is not an answer when
    the path is a setting, and neither is "missing"."""
    if not gaps:
        return f"installed: {directory} ({size_mb:.0f} MB)"
    return f"not installed at {directory}: {', '.join(gaps)}"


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
        # And for the four engine settings -- see _refresh_engine_snapshot /
        # _apply_engine_values.
        self._engine_snapshot: dict[str, tuple] = {}
        # The GigaAM download, which runs on a thread of its own because it takes ~95 s.
        # These three are the whole of what crosses that boundary: the worker writes
        # `_install_progress` and `_install_result`, the render thread reads them in
        # `_tick_install`, and nothing else is shared. `_install_result` is written last
        # and is the one field whose ordering matters -- the same contract review.py's
        # `_Run.done` has.
        self._install_running = False
        self._install_progress = ""
        self._install_result: tuple[bool, str] | None = None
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
                self._tick_install()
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
        # "Pasting" is the Remote Desktop wait. "Microphone" is everything the chooser has always had, "Model" is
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
            with dpg.tab(label="Engines"):
                self._build_engines_section()
            with dpg.tab(label="Model"):
                self._build_asr_section()
            with dpg.tab(label="Hotkeys"):
                self._build_hotkeys_section()
            with dpg.tab(label="Pasting"):
                self._build_paste_section()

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

    # ------------------------------------------------------------------ engines
    def _refresh_engine_snapshot(self) -> None:
        """(value, source) for each of the four engine settings. No dpg calls, like
        every other `_refresh_*_snapshot` here."""
        self._engine_snapshot = {
            "asr_engines": settings.effective_engines(),
            "paste_engine": settings.effective_paste_engine(),
            "gigaam_model_dir": settings.effective_gigaam_model_dir(),
            "gigaam_threads": settings.effective_gigaam_threads(),
        }

    def _build_engines_section(self) -> None:
        """The tab, top to bottom: what happens on every dictation, then one card per
        recogniser, then Save.

        The order is the whole of the 2026-09-14 rework. It used to open with a row of
        checkboxes and a paragraph explaining what ticking them would mean; a summary
        that states the *current* answer in one sentence is the thing somebody opening
        this tab actually wants, and it belongs above the switches rather than under
        them. Nothing underneath changed: the same `settings.set_engine_override()`
        call, the same snapshot diff, the same consistency rule between the set and the
        pasted engine.
        """
        dpg = self._dpg
        self._refresh_engine_snapshot()
        running = list(self._engine_snapshot["asr_engines"][0])
        pasting = self._engine_snapshot["paste_engine"][0]
        dpg.add_spacer(height=10)
        dpg.add_text("Recognisers")
        dpg.add_text("", tag=_ENG_SUMMARY, wrap=int(780 * self._scale))
        dpg.add_text("", tag=_ENG_SUMMARY_DETAIL, color=_BODY_ON,
                     wrap=int(780 * self._scale))
        dpg.add_text("", tag=_ENG_COLLISION, color=_WARN_COLOR, show=False,
                     wrap=int(780 * self._scale))
        dpg.add_spacer(height=8)
        for name in engines.NAMES:
            self._build_engine_card(name, running, pasting)
        # The one thing the old paragraph said that a card does not: where the claims in
        # those blurbs come from.
        dpg.add_text("Each blurb is the short version of GIGAAM.md's 530-recording "
                     "comparison of the two.",
                     color=_BODY_ON, wrap=int(780 * self._scale))
        dpg.add_text("", tag=_ENG_SOURCES, color=_BODY_ON,
                     wrap=int(780 * self._scale))
        dpg.add_button(label="Save engines", callback=self._on_engines_save_clicked)
        dpg.add_text("", tag=_ENG_HINT, color=_BODY_ON, wrap=int(780 * self._scale))
        self._show_engine_sources()
        # One call does the summary, the card colours, the GigaAM fields' visibility and
        # the install line -- the same call every tick of a checkbox makes, so the tab
        # cannot open in a state its own callbacks would never produce.
        self._sync_engine_cards()

    def _build_engine_card(self, name: str, running: list[str], pasting: str) -> None:
        """One engine: what it is, what it costs, what it is good and bad at, and the two
        decisions about it (does it run, is it the one that gets pasted).

        The left-edge stripe is a coloured glyph column (`_stripe_text`) rather than a
        drawn rectangle: Dear PyGui has no rectangle that lays out inline, and a drawlist
        per card would be a new mechanism for a mark three pixels wide.
        """
        dpg = self._dpg
        spec = engines.SPECS[name]
        with dpg.group(horizontal=True):
            dpg.add_text(_stripe_text(_CARD_STRIPE_LINES),
                         tag=_engine_stripe_tag(name),
                         color=_engine_stripe_color(name, name in running))
            with dpg.group():
                with dpg.group(horizontal=True):
                    dpg.add_checkbox(tag=_engine_run_tag(name),
                                     default_value=name in running,
                                     callback=self._on_engine_ticked)
                    dpg.add_text(spec.label, tag=_engine_title_tag(name))
                    dpg.add_text(f"[{_engine_cost(name)}]", tag=_engine_cost_tag(name),
                                 color=_BODY_ON)
                    dpg.add_selectable(label="pastes into your text",
                                       tag=_engine_paste_tag(name),
                                       default_value=(name == pasting),
                                       width=int(160 * self._scale),
                                       callback=self._on_paste_picked, user_data=name)
                dpg.add_text(spec.blurb, tag=_engine_blurb_tag(name), color=_BODY_ON,
                             wrap=int(700 * self._scale))
                if name == engines.GIGAAM:
                    self._build_gigaam_fields()
        dpg.add_spacer(height=8)

    def _build_gigaam_fields(self) -> None:
        """`gigaam_model_dir`, `gigaam_threads` and the installer, inside that engine's
        own card rather than in a row of their own beneath the list -- they are settings
        of one engine and of nothing else, which a row below the cards did not say."""
        dpg = self._dpg
        with dpg.group(tag=_ENG_GIGAAM_ROW):
            dpg.add_spacer(height=2)
            with dpg.group(horizontal=True):
                dpg.add_text("gigaam_model_dir")
                dpg.add_input_text(
                    tag=_ENG_GIGAAM_DIR,
                    default_value=self._engine_snapshot["gigaam_model_dir"][0],
                    width=int(380 * self._scale))
            with dpg.group(horizontal=True):
                dpg.add_text("gigaam_threads  ")
                dpg.add_input_int(
                    tag=_ENG_GIGAAM_THREADS,
                    default_value=int(self._engine_snapshot["gigaam_threads"][0]),
                    width=int(100 * self._scale), min_value=0, min_clamped=True)
                dpg.add_text("0 = min(8, cpu count)", color=_BODY_ON)
            with dpg.group(horizontal=True):
                dpg.add_button(label="Install the GigaAM model", tag=_ENG_INSTALL,
                               width=int(200 * self._scale),
                               callback=self._on_install_gigaam_clicked)
                dpg.add_text("", tag=_ENG_INSTALL_STATUS, color=_BODY_ON)

    def _ticked_engines(self) -> list[str]:
        return [name for name in engines.NAMES
                if self._dpg.get_value(_engine_run_tag(name))]

    def _pasting_engine(self) -> str:
        """Which card is marked "pastes into your text", read back off the selectables.

        Derived from the widgets exactly as `_ticked_engines` is, rather than mirrored on
        the `_Chooser`: one copy of a piece of state cannot disagree with itself.
        """
        for name in engines.NAMES:
            if self._dpg.get_value(_engine_paste_tag(name)):
                return name
        return ""

    def _set_pasting_engine(self, pasting: str) -> None:
        """Exactly one card marked, or none when nothing is ticked at all."""
        for name in engines.NAMES:
            self._dpg.set_value(_engine_paste_tag(name), name == pasting)

    def _on_engine_ticked(self, sender=None, app_data=None, user_data=None) -> None:
        """Keep the "pastes into your text" mark on an engine that actually runs.

        The alternative -- let any card be marked and refuse the impossible combination
        on save -- puts the explanation after the click. `settings.set_engine_override`
        still refuses it, because a caller need not come through this window, but nobody
        using this window should be able to build the refusal in the first place. That
        was the combo's `items=` list before this tab had cards; it is the same rule,
        enforced on the same event.
        """
        self._sync_engine_cards()

    def _on_paste_picked(self, sender=None, app_data=None, user_data=None) -> None:
        """Move the paste mark to the card that was clicked.

        A selectable owns its own highlight and nothing ever clears the previous one --
        the same trap `review.py`'s `_highlight_row` documents -- so the mark is written
        across every card rather than left to the click. Clicking the card that is
        already marked is a no-op rather than an unmark: no engine marked is not a state
        this window may produce while something is ticked, since something has to be
        pasted.
        """
        name = str(user_data or "")
        if name in self._ticked_engines():
            self._set_pasting_engine(name)
        self._sync_engine_cards()

    def _sync_engine_cards(self) -> None:
        """Repaint everything that is a function of the two choices on this tab.

        Called from `_build_engines_section` and from both callbacks, so the tab has one
        description of what it should look like rather than one per event. No settings
        are read or written here -- this is the widgets talking to each other.
        """
        dpg = self._dpg
        ticked = self._ticked_engines()
        pasting = self._pasting_engine()
        if pasting not in ticked:
            pasting = ticked[0] if ticked else ""
            self._set_pasting_engine(pasting)
        gigaam_ticked = engines.GIGAAM in ticked
        for name in engines.NAMES:
            active = name in ticked
            lines = _CARD_STRIPE_LINES
            if name == engines.GIGAAM and gigaam_ticked:
                lines += _GIGAAM_FIELD_LINES
            dpg.set_value(_engine_stripe_tag(name), _stripe_text(lines))
            dpg.configure_item(_engine_stripe_tag(name),
                               color=_engine_stripe_color(name, active))
            dpg.configure_item(_engine_title_tag(name),
                               color=_TITLE_ON if active else _TITLE_OFF)
            dpg.configure_item(_engine_cost_tag(name),
                               color=_BODY_ON if active else _BODY_OFF)
            dpg.configure_item(_engine_blurb_tag(name),
                               color=_BODY_ON if active else _BODY_OFF)
            # Disabled rather than hidden on an unticked card: the mark is part of what
            # that card *is*, and a control that vanishes is one you cannot learn about.
            dpg.configure_item(_engine_paste_tag(name), enabled=active)
        # The GigaAM fields follow their own card's checkbox. They used to be shown
        # unconditionally, which put a model directory and a download button in front of
        # somebody who had just decided not to run that engine.
        dpg.configure_item(_ENG_GIGAAM_ROW, show=gigaam_ticked)
        summary, detail = _engine_summary(ticked, pasting)
        dpg.set_value(_ENG_SUMMARY, summary)
        dpg.set_value(_ENG_SUMMARY_DETAIL, detail)
        warning = _engine_device_warning(ticked)
        dpg.set_value(_ENG_COLLISION, warning)
        dpg.configure_item(_ENG_COLLISION, show=bool(warning))
        self._refresh_install_status()

    def _refresh_install_status(self) -> None:
        """The line under the install button, and whether that button is worth pressing.

        Reads the *field*, not the saved setting: somebody typing a new directory wants
        to know whether a model is at that path before deciding to download one into it.
        """
        from . import gigaam

        dpg = self._dpg
        if self._install_running:
            return
        directory = Path(dpg.get_value(_ENG_GIGAAM_DIR) or "")
        gaps = gigaam.missing(directory)
        dpg.set_value(_ENG_INSTALL_STATUS,
                      _install_status_text(str(directory), gaps, gigaam.size_mb(directory)))
        dpg.configure_item(_ENG_INSTALL, enabled=bool(gaps))

    def _on_install_gigaam_clicked(self, sender=None, app_data=None,
                                   user_data=None) -> None:
        """Download the model on a thread, and let `_tick_install` show what it is doing.

        A thread because the download is ~95 s here: doing it on the render thread would
        freeze the window for a minute and a half, which is indistinguishable from a hang.
        The thread touches no Dear PyGui at all -- it writes two plain attributes and the
        per-frame tick reads them -- which is the same rule `review.py`'s Run worker
        follows, for the same reason.
        """
        from . import gigaam

        if self._install_running:
            return
        directory = Path(self._dpg.get_value(_ENG_GIGAAM_DIR) or "")
        self._install_running = True
        self._install_progress = "starting ..."
        self._install_result = None
        self._dpg.configure_item(_ENG_INSTALL, enabled=False)

        def work() -> None:
            def progress(done: int, total: int) -> None:
                if total:
                    self._install_progress = (f"downloading {done / 2**20:.0f} of "
                                              f"{total / 2**20:.0f} MB")
                else:
                    self._install_progress = f"downloading {done / 2**20:.0f} MB"

            try:
                ok, message = gigaam.fetch(directory, progress=progress)
            except Exception as exc:  # noqa: BLE001 -- fetch promises not to; hold it to it
                ok, message = False, f"{type(exc).__name__}: {exc}"
            self._install_result = (ok, message)

        threading.Thread(target=work, name="gigaam-install", daemon=True).start()

    def _tick_install(self) -> None:
        """Once per rendered frame. The only thing that writes the install status while a
        download is running -- see `_on_install_gigaam_clicked` for why the worker does
        not."""
        if not self._install_running:
            return
        result = self._install_result
        if result is None:
            self._dpg.set_value(_ENG_INSTALL_STATUS, self._install_progress)
            return
        self._install_running = False
        ok, message = result
        self._dpg.set_value(_ENG_INSTALL_STATUS,
                            message if ok else f"install failed -- {message}")
        self._refresh_install_status()

    def _show_engine_sources(self) -> None:
        self._dpg.set_value(
            _ENG_SOURCES,
            "sources: " + ", ".join(f"{key}={source}"
                                    for key, (_value, source)
                                    in self._engine_snapshot.items()),
        )

    def _apply_engine_values(self, asr_engines: list[str], paste_engine: str,
                             gigaam_model_dir: str, gigaam_threads: int) -> str:
        """Diff the four engine fields against the snapshot, save what changed, and
        return the hint. Plain values in, string out -- testable without a context, the
        same shape as `_apply_asr_values`."""
        current = {
            "asr_engines": asr_engines,
            "paste_engine": paste_engine,
            "gigaam_model_dir": gigaam_model_dir,
            "gigaam_threads": gigaam_threads,
        }
        changed = {key for key in _ENGINE_FIELDS
                   if current[key] != self._engine_snapshot[key][0]}
        if not changed:
            return "Nothing changed."
        # Both halves of the pair are sent whenever either changed: they are validated
        # against each other (see settings.set_engine_override), and sending one of a
        # consistent pair would be checked against the file's *old* other half.
        payload = {key: current[key] for key in changed}
        if "asr_engines" in payload or "paste_engine" in payload:
            payload["asr_engines"] = current["asr_engines"]
            payload["paste_engine"] = current["paste_engine"]
        try:
            settings.set_engine_override(**payload)
        except ValueError as exc:
            return f"Could not save: {exc}"
        self._refresh_engine_snapshot()
        # The hint's second clause is only true once it knows this machine's GigaAM
        # lifetime -- under the shipped "always" the next load of that model is the next
        # start of PushToTalk. Read here rather than in `_engine_save_hint`, which stays
        # pure; a policy that cannot be read costs the clause its detail and nothing more.
        try:
            gigaam_policy = settings.effective_gigaam_policy()[0]
        except Exception:  # noqa: BLE001 -- a hint must not be what takes the window down
            log.exception("could not read gigaam_policy for the save hint")
            gigaam_policy = ""
        return _engine_save_hint(changed, gigaam_policy)

    def _on_engines_save_clicked(self, sender=None, app_data=None,
                                 user_data=None) -> None:
        dpg = self._dpg
        hint = self._apply_engine_values(
            self._ticked_engines(),
            self._pasting_engine(),
            dpg.get_value(_ENG_GIGAAM_DIR),
            dpg.get_value(_ENG_GIGAAM_THREADS),
        )
        dpg.set_value(_ENG_HINT, hint)
        self._show_engine_sources()
        self._sync_engine_cards()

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
            "gigaam_policy": settings.effective_gigaam_policy(),
            "gigaam_idle_min": settings.effective_gigaam_idle_min(),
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
            "How long each model stays in memory. \"always\" loads it at startup and "
            "keeps it; \"cached\" loads it on the first dictation and drops it after the "
            "idle minutes beside it; \"per_dictation\" loads it for each dictation and "
            "drops it as soon as the text is pasted. All of them apply to the next "
            "dictation, no restart. One pair per engine, because the two cost different "
            "things: Whisper is ~3.1 GB of VRAM and about 2.5 s to reload, GigaAM ~500 MB "
            "of RAM and a reload that freezes the keyboard for ~0.9 s -- past the 300 ms "
            "Windows allows a hotkey hook, so a GigaAM load during a dictation leaks that "
            "key's auto-repeat into whatever you are dictating into. That is why its "
            "default is \"always\": the freeze is paid at startup, with no key held. See "
            "config.py's GIGAAM_POLICY.",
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
        # The second engine's own pair, laid out identically -- two rows that read the
        # same way are what makes "one policy each" legible at a glance.
        with dpg.group(horizontal=True):
            dpg.add_text("gigaam_policy ", indent=int(4 * self._scale))
            dpg.add_combo(list(settings.VALID_MODEL_POLICIES), tag=_ASR_GIGAAM_POLICY,
                          default_value=self._model_snapshot["gigaam_policy"][0],
                          width=int(160 * self._scale),
                          callback=self._on_gigaam_policy_changed)
            with dpg.group(horizontal=True, tag=_ASR_GIGAAM_IDLE_ROW):
                dpg.add_text("gigaam_idle_min", indent=int(4 * self._scale))
                dpg.add_input_int(
                    tag=_ASR_GIGAAM_IDLE,
                    default_value=max(1, int(self._model_snapshot["gigaam_idle_min"][0])),
                    width=int(100 * self._scale), min_value=1, min_clamped=True)
        dpg.configure_item(
            _ASR_GIGAAM_IDLE_ROW,
            show=_model_idle_visible(self._model_snapshot["gigaam_policy"][0]),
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

    def _apply_model_values(self, model_policy: str, model_idle_min: int,
                            gigaam_policy: str, gigaam_idle_min: int) -> str:
        """`_apply_asr_values`'s mirror for the model-lifetime fields: diff against the
        last-known snapshot, save through settings.set_model_override() (not
        set_asr_override() -- see _MODEL_FIELDS), return this third of the Save button's
        hint. Always "applies to the next dictation": app.py re-reads all four on every
        dictation and every idle-watchdog tick, so there is no restart tier here -- with
        the one honest exception that switching *to* "always" cannot retroactively make
        this run preload, which costs the first dictation one load and nothing more.

        Both engines' pairs go in one call, and only what actually changed is written:
        saving a Whisper policy must not also stamp GigaAM's current value into
        settings.json as though somebody had chosen it.
        """
        current = {"model_policy": model_policy, "model_idle_min": model_idle_min,
                   "gigaam_policy": gigaam_policy, "gigaam_idle_min": gigaam_idle_min}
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

    def _on_gigaam_policy_changed(self, sender=None, app_data=None,
                                  user_data=None) -> None:
        """The same, for the second engine's row. Two callbacks rather than one with a
        `user_data` tag: the pair is tiny and a shared one would only hide which row it
        was talking about."""
        self._dpg.configure_item(_ASR_GIGAAM_IDLE_ROW, show=_model_idle_visible(app_data))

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
            dpg.get_value(_ASR_MODEL_POLICY), dpg.get_value(_ASR_MODEL_IDLE),
            dpg.get_value(_ASR_GIGAAM_POLICY), dpg.get_value(_ASR_GIGAAM_IDLE))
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
    # ------------------------------------------------------------------ pasting
    def _build_paste_section(self) -> None:
        dpg = self._dpg
        delay, source = settings.effective_remote_clipboard_delay()
        dpg.add_spacer(height=10)
        dpg.add_text("Pasting into Remote Desktop")
        dpg.add_text(
            "The remote machine has its own clipboard, and Windows updates it a moment "
            "after ours. This is how long to wait before pressing Ctrl+V there. Raise it "
            "if a dictation does not appear, or the previous one appears instead; 0 turns "
            "the wait off. Other windows are not affected. Applies to the next dictation.",
            color=(150, 150, 150), wrap=int(780 * self._scale),
        )
        with dpg.group(horizontal=True):
            dpg.add_text("Wait before pasting, ms", indent=int(4 * self._scale))
            dpg.add_input_int(
                tag=_PASTE_REMOTE, default_value=delay, step=100,
                width=int(140 * self._scale), min_value=0, min_clamped=True,
                max_value=settings.MAX_REMOTE_CLIPBOARD_DELAY, max_clamped=True,
            )
        dpg.add_text(f"source: {source}", tag=_PASTE_SOURCES, color=(150, 150, 150))
        dpg.add_button(label="Save", callback=self._on_paste_save_clicked)
        dpg.add_text("", tag=_PASTE_HINT, color=(150, 150, 150),
                     wrap=int(780 * self._scale))

    def _apply_paste_values(self, remote_clipboard_delay: int) -> str:
        """Save the field if it changed and return the hint -- no dpg calls, like its
        neighbours. Compared against the file itself, so there is no snapshot to keep."""
        if remote_clipboard_delay == settings.effective_remote_clipboard_delay()[0]:
            return "Nothing changed."
        try:
            saved = settings.set_paste_override(
                remote_clipboard_delay=remote_clipboard_delay)
        except ValueError as exc:
            return f"Could not save: {exc}"
        if not saved:
            return f"Could not save: could not write {settings.path()}"
        return "Saved -- applies to the next dictation."

    def _on_paste_save_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        dpg = self._dpg
        dpg.set_value(_PASTE_HINT, self._apply_paste_values(dpg.get_value(_PASTE_REMOTE)))
        dpg.set_value(_PASTE_SOURCES,
                      f"source: {settings.effective_remote_clipboard_delay()[1]}")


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
