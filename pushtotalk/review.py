"""The dataset review window (`ptt review`): browse `dataset/`, replay audio, correct a
transcription, tweak `HOTWORDS` and re-transcribe on the spot to see whether it helped.

**Its own window, not a third tab on `micui.py`'s chooser.** Browsing 386-and-growing
recordings, playing audio and comparing a re-run is a different task from a quick
microphone or ASR-settings tweak, and the chooser's size and "opened for a few seconds"
feel do not fit a list that only grows. So this is a second, independent Dear PyGui
window, run standalone via `ptt review` -- its own process, no dependency on a running
background instance, exactly like `ptt mic` today.

**This is a GUI front end over BACKLOG.md item 6's `.fixed.txt` scheme, not a second
source of truth.** `archive.list_entries`/`archive.verdict` classify what is on disk;
`archive.confirm_correct`/`archive.write_correction` are the only two ways a `.fixed.txt`
gets written, and `cli.py`'s `ptt fix` uses the same two functions. Re-running a
recording with edited hotwords never writes `.fixed.txt` by itself -- "Save correction"
and "Mark correct as-is" are separate, explicit actions, so a comparison never gets
mistaken for a verdict.

Threading, DPI, font and context-lifetime conventions are copied from `micui.py`,
because they were measured there, not because reinventing them here would meet a
different answer: `create_context()`/`destroy_context()` survives being repeated in one
process; any `dpg.*` call before `create_context()` is an access violation (0xC0000005,
no traceback), hence the lazy import inside `run()`; the built-in font is ASCII-only, so
Cyrillic archive text needs Segoe UI loaded explicitly; the DPI scale must be read after
`winapi.set_dpi_aware()`, not before. See micui.py's module docstring for the actual
measurements -- they are not repeated here.

Re-running a recording constructs `asr.Engine()` -- the same CUDA + model load `ptt
doctor` pays for -- but only the first time "Re-run" is clicked in a session, and only
then: opening the window, browsing and playing audio touch none of it.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import numpy as np
import sounddevice as sd

from . import archive
from . import config as cfg
from . import settings
from . import text as texttools
from . import winapi as W

log = logging.getLogger(__name__)

# One window at a time, same reasoning as micui.py: a second Dear PyGui context in one
# process does not recover.
_open = threading.Lock()
_close_requested = threading.Event()

_SEARCH = "review_search"
_TABLE_HOST = "review_table_host"
_SELECTED_LABEL = "review_selected_label"
_TEXT_FIELD = "review_text_field"
_HOTWORDS_FIELD = "review_hotwords_field"
_RERUN_OUTPUT = "review_rerun_output"
_STATUS = "review_status"


def is_open() -> bool:
    return _open.locked()


def request_close() -> None:
    """Ask an open review window to shut down. Safe from any thread."""
    _close_requested.set()


# ------------------------------------------------------------------ pure helpers
# Tested without a Dear PyGui context, same split as micui.py's _mic_footer_text etc.

def _matches_query(haystack: str, query: str) -> bool:
    """Case-insensitive substring match; an empty (or all-whitespace) query matches
    everything, which is what an untouched search box should do."""
    query = query.strip()
    return not query or query.lower() in haystack.lower()


def filter_rows(
    rows: list[tuple[archive.Entry, str]], query: str
) -> list[tuple[archive.Entry, str]]:
    """`rows` is (entry, archived text) pairs; keep the ones whose text matches `query`."""
    return [(entry, text) for entry, text in rows if _matches_query(text, query)]


def stamp_text(entry: archive.Entry) -> str:
    """The Date column: a formatted timestamp, or the raw stem when it does not parse
    (see archive._parse_timestamp) -- a pure function so the table layout is testable
    without a context."""
    return entry.timestamp.strftime("%Y-%m-%d %H:%M:%S") if entry.timestamp else entry.stem


def preview_text(text: str, limit: int = 90) -> str:
    """The Preview column: whitespace-collapsed, truncated with an ellipsis past
    `limit` characters."""
    preview = " ".join(text.split())
    if len(preview) > limit:
        preview = preview[: limit - 3] + "..."
    return preview


def flag_text(entry: archive.Entry, text: str) -> str:
    """The Flag column: "!" when `text` has the exact unpunctuated/all-lower-case shape
    CLAUDE.md's "Known limitations" describes (`archive.looks_unpunctuated`), "[raw]"
    when the hallucination filter actually dropped something for this entry -- both, one,
    or neither, so a suspect entry stands out while scrolling instead of only being
    visible after opening it."""
    parts = []
    if archive.looks_unpunctuated(text):
        parts.append("!")
    if archive.entry_raw_text(entry) is not None:
        parts.append("[raw]")
    return " ".join(parts)


def duration_text(entry: archive.Entry) -> str:
    """The Duration column: recording length from `<stem>.meta.json`, or an em dash for
    an entry archived before `store()` grew that sidecar."""
    meta = archive.read_meta(entry)
    duration = meta.get("duration_s") if meta else None
    return f"{duration:.1f}s" if duration is not None else "—"


def asr_text(entry: archive.Entry) -> str:
    """The ASR column: real decode time from `<stem>.meta.json`, or an em dash when
    there is none recorded."""
    meta = archive.read_meta(entry)
    asr_ms = meta.get("asr_ms") if meta else None
    return f"{asr_ms / 1000:.2f}s" if asr_ms is not None else "—"


def rating_text(entry: archive.Entry) -> str:
    """The Rating column: whatever F2 (`rating.py`/`app.py`) recorded, or an em dash."""
    return archive.read_rating(entry) or "—"


def _load_rows(data_dir: Path) -> list[tuple[archive.Entry, str]]:
    """Every archived recording with its transcript. The transcript comes from
    `archive.entry_text`, not from `entry.txt`: a recording archived after the two-file
    change has no `.txt` at all, and a migrated one may have both."""
    return [(entry, archive.entry_text(entry)) for entry in archive.list_entries(data_dir)]


# ------------------------------------------------------------------ lifecycle
def open_window() -> bool:
    """Run the review window on the calling thread until it closes. False if one is
    already open."""
    if not _open.acquire(blocking=False):
        log.info("the review window is already open")
        return False
    _close_requested.clear()
    try:
        _Review().run()
    finally:
        _open.release()
    return True


class _Review:
    def __init__(self) -> None:
        self._data_dir = Path(cfg.DATA_DIR)
        self._rows: list[tuple[archive.Entry, str]] = []
        self._visible: list[tuple[archive.Entry, str]] = []
        self._query = ""
        self._selected: archive.Entry | None = None
        self._selected_audio: np.ndarray | None = None
        self._engine = None  # asr.Engine, constructed lazily on first "Re-run"
        # Filled in by run(), after the process is DPI aware -- see micui.py for why.
        self._scale = 1.0
        self._dpg = None

    # ------------------------------------------------------------------ lifecycle
    def run(self) -> None:
        import dearpygui.dearpygui as dpg  # lazy: nothing may touch dpg before this

        W.set_dpi_aware()
        self._scale = W.system_dpi() / 96.0
        self._dpg = dpg
        dpg.create_context()
        try:
            self._reload()
            self._build()
            while dpg.is_dearpygui_running() and not _close_requested.is_set():
                dpg.render_dearpygui_frame()
        finally:
            sd.stop()
            dpg.destroy_context()
            self._dpg = None
            log.info("review window closed")

    def _build(self) -> None:
        dpg = self._dpg
        icon = cfg.ICON_IDLE if Path(cfg.ICON_IDLE).is_file() else ""
        dpg.create_viewport(
            title="PushToTalk - review",
            # Widened from 1000 when the table grew from one label per row to eight
            # columns (Date/Preview/Verdict/Rating/Chars/Duration/ASR/Flag) -- at 1000 the
            # new columns ran past the right edge of the window on first open.
            width=int(1280 * self._scale), height=int(760 * self._scale),
            min_width=900, min_height=520, small_icon=icon, large_icon=icon,
        )
        dpg.setup_dearpygui()
        self._load_font()
        with dpg.window(tag="review_main"):
            with dpg.group(horizontal=True):
                dpg.add_text("Search")
                dpg.add_input_text(tag=_SEARCH, width=int(400 * self._scale),
                                   callback=self._on_search_changed)
                dpg.add_button(label="Rescan", callback=self._on_rescan_clicked)
                dpg.add_button(label="Close", callback=self._on_close_clicked)
            dpg.add_spacer(height=6)
            with dpg.child_window(tag=_TABLE_HOST, height=int(260 * self._scale)):
                pass
            dpg.add_spacer(height=8)
            dpg.add_separator()
            dpg.add_text("", tag=_SELECTED_LABEL, color=(150, 150, 150))
            dpg.add_input_text(tag=_TEXT_FIELD, multiline=True, width=-1,
                               height=int(120 * self._scale))
            with dpg.group(horizontal=True):
                dpg.add_button(label="Save correction",
                               callback=self._on_save_correction_clicked)
                dpg.add_button(label="Mark correct as-is",
                               callback=self._on_mark_correct_clicked)
                dpg.add_button(label="Play", callback=self._on_play_clicked)
                dpg.add_button(label="Stop", callback=self._on_stop_clicked)
            dpg.add_spacer(height=8)
            dpg.add_separator()
            dpg.add_text(
                "HOTWORDS (this machine) -- edit and re-run to compare against the "
                "archived text above",
                color=(150, 150, 150), wrap=int(900 * self._scale),
            )
            dpg.add_input_text(tag=_HOTWORDS_FIELD, width=-1)
            dpg.add_button(label="Re-run with these hotwords",
                           callback=self._on_rerun_clicked)
            dpg.add_text("", tag=_RERUN_OUTPUT, wrap=int(900 * self._scale))
            dpg.add_text("", tag=_STATUS, color=(150, 150, 150),
                         wrap=int(900 * self._scale))

        with dpg.handler_registry():
            dpg.add_key_press_handler(dpg.mvKey_Escape, callback=self._on_close_clicked)

        dpg.set_primary_window("review_main", True)
        dpg.show_viewport()
        hotwords, _source = settings.effective_hotwords()
        dpg.set_value(_HOTWORDS_FIELD, hotwords)
        self._populate_table()

    def _load_font(self) -> None:
        """Segoe UI, or the built-in ASCII-only font and a note in the log -- same trap
        and same fix as micui.py: the archive is full of Russian text."""
        dpg = self._dpg
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf"
        if not path.is_file():
            log.info("%s not found; falling back to the built-in ASCII font", path)
            dpg.set_global_font_scale(self._scale)
            return
        with dpg.font_registry():
            font = dpg.add_font(str(path), int(16 * self._scale))
        dpg.bind_font(font)

    # ------------------------------------------------------------------ data
    def _reload(self) -> None:
        self._rows = _load_rows(self._data_dir)
        self._apply_filter()

    def _apply_filter(self) -> None:
        self._visible = filter_rows(self._rows, self._query)

    def _reload_keeping_selection(self) -> None:
        stem = self._selected.stem if self._selected is not None else None
        self._reload()
        self._populate_table()
        if stem is None:
            return
        for index, (entry, _text) in enumerate(self._visible):
            if entry.stem == stem:
                self._select(index)
                return

    # ------------------------------------------------------------------ table
    def _populate_table(self) -> None:
        """A real `dpg.table` (same shape as `micui.py`'s device table), not one
        `add_selectable` per row -- Date/Preview/Verdict/Rating/Chars/Duration/ASR/Flag
        is more than fits in one hand-formatted label string. The first column's
        selectable spans the whole row (`span_columns=True`, same as the device table),
        so clicking anywhere in a row still selects it."""
        dpg = self._dpg
        dpg.delete_item(_TABLE_HOST, children_only=True)
        if not self._visible:
            message = ("No recordings match." if self._rows
                      else f"No recordings in {self._data_dir}.")
            dpg.add_text(message, parent=_TABLE_HOST, color=(150, 150, 150))
            return
        with dpg.table(parent=_TABLE_HOST, header_row=True, row_background=True,
                       policy=dpg.mvTable_SizingStretchProp, resizable=True):
            dpg.add_table_column(label="Date", width_fixed=True,
                                 init_width_or_weight=int(150 * self._scale))
            dpg.add_table_column(label="Preview")
            dpg.add_table_column(label="Verdict", width_fixed=True,
                                 init_width_or_weight=int(90 * self._scale))
            dpg.add_table_column(label="Rating", width_fixed=True,
                                 init_width_or_weight=int(70 * self._scale))
            dpg.add_table_column(label="Chars", width_fixed=True,
                                 init_width_or_weight=int(60 * self._scale))
            dpg.add_table_column(label="Duration", width_fixed=True,
                                 init_width_or_weight=int(75 * self._scale))
            dpg.add_table_column(label="ASR", width_fixed=True,
                                 init_width_or_weight=int(65 * self._scale))
            dpg.add_table_column(label="Flag", width_fixed=True,
                                 init_width_or_weight=int(55 * self._scale))
            for index, (entry, text) in enumerate(self._visible):
                with dpg.table_row():
                    dpg.add_selectable(
                        label=stamp_text(entry), tag=self._row_tag(index),
                        span_columns=True, callback=self._on_row_clicked,
                        user_data=index,
                    )
                    dpg.add_text(preview_text(text))
                    dpg.add_text(archive.verdict(entry))
                    dpg.add_text(rating_text(entry))
                    dpg.add_text(str(len(text)))
                    dpg.add_text(duration_text(entry))
                    dpg.add_text(asr_text(entry))
                    dpg.add_text(flag_text(entry, text))

    @staticmethod
    def _row_tag(index: int) -> str:
        return f"review_row_{index}"

    def _select(self, index: int) -> None:
        dpg = self._dpg
        entry, text = self._visible[index]
        self._selected = entry
        self._selected_audio = None  # decoded lazily by Play / Re-run
        dpg.set_value(_SELECTED_LABEL, f"{entry.stem}   ({archive.verdict(entry)})")
        dpg.set_value(_TEXT_FIELD, text)
        dpg.set_value(_RERUN_OUTPUT, "")
        dpg.set_value(_STATUS, "")

    def _audio_for_selected(self) -> np.ndarray | None:
        if self._selected is None:
            return None
        if self._selected_audio is None:
            try:
                self._selected_audio = archive.decode_mp3(self._selected.mp3, cfg.SAMPLE_RATE)
            except Exception as exc:  # noqa: BLE001 -- PyAV raises its own types
                log.exception("decoding %s failed", self._selected.mp3)
                self._status(f"could not decode {self._selected.mp3.name}: {exc}")
                return None
        return self._selected_audio

    def _status(self, message: str) -> None:
        self._dpg.set_value(_STATUS, message)

    # ------------------------------------------------------------------ callbacks
    def _on_search_changed(self, sender=None, app_data=None, user_data=None) -> None:
        self._query = app_data or ""
        self._apply_filter()
        self._populate_table()

    def _on_rescan_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        self._reload_keeping_selection()

    def _on_close_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        request_close()

    def _on_row_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        self._select(int(user_data))

    def _on_play_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        audio = self._audio_for_selected()
        if audio is None or audio.size == 0:
            self._status("nothing to play")
            return
        sd.play(audio, cfg.SAMPLE_RATE)

    def _on_stop_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        sd.stop()

    def _on_save_correction_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if self._selected is None:
            self._status("nothing selected")
            return
        edited = self._dpg.get_value(_TEXT_FIELD)
        fixed = archive.write_correction(self._selected, edited)
        # _reload_keeping_selection() re-selects the row, and _select() clears the
        # status text -- so the "saved" message has to be set *after* that, or it is
        # overwritten before it is ever seen.
        self._reload_keeping_selection()
        self._status(f"saved {fixed.name}")

    def _on_mark_correct_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if self._selected is None:
            self._status("nothing selected")
            return
        fixed = archive.confirm_correct(self._selected)
        self._reload_keeping_selection()
        self._status(f"saved {fixed.name}")

    def _on_rerun_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if self._selected is None:
            self._status("nothing selected")
            return
        hotwords = (self._dpg.get_value(_HOTWORDS_FIELD) or "").strip()
        if not hotwords:
            self._status("hotwords must not be empty")
            return
        if not settings.set_asr_override(hotwords=hotwords):
            self._status(f"could not save hotwords to {settings.path()}")
            return
        audio = self._audio_for_selected()
        if audio is None or audio.size == 0:
            self._status("nothing to re-run")
            return
        if self._engine is None:
            self._status("loading the model (first re-run only) ...")
            from . import asr

            self._engine = asr.Engine()
            try:
                took = self._engine.load()
            except Exception as exc:  # noqa: BLE001 -- surfaced in the window
                log.exception("loading the model for re-run failed")
                self._status(f"could not load the model: {exc}")
                self._engine = None
                return
            log.info("review: model loaded in %.1f s", took)
        self._status("transcribing ...")
        segments = self._engine.transcribe(audio)
        new_text = texttools.clean(segments)
        self._dpg.set_value(_RERUN_OUTPUT, f"Re-run result: {new_text}")
        self._status("re-ran with the hotwords above; nothing was saved -- "
                     "use Save correction / Mark correct as-is for that")
