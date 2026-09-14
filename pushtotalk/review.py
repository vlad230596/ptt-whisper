"""The dataset review window (`ptt review`): browse `dataset/`, replay audio, compare
what different settings made of the same recording, and re-decode it until the text is
right.

**It is a repair bench first and a review table second.** Browsing the archive was the
original job (BACKLOG.md item 6), but the thing it is actually used for is the ten
minutes after a dictation came out wrong: rather than retyping a mangled paragraph by
hand, pick the recording, change a setting or two -- or a named preset -- press Run, and
see whether the second or third attempt is good enough to keep. Every attempt is appended
to `dataset/<stem>.json`, so nothing has to be remembered and nothing is lost by trying
again.

**The diff is what makes that fast.** Two decodes of a 300-word dictation usually differ
in a handful of tokens, and reading two paragraphs to find them does not work. The A and
B columns in the runs table pick any two attempts; `textdiff.py` colours what was removed
red, what was added green, and what both agree on grey. Punctuation is diffed as its own
token, deliberately -- the failure this project keeps chasing is a transcript that loses
its punctuation, and that has to show up as a few red marks rather than as a wall of
changed words.

**Running here never changes settings.json.** The settings panel builds a per-call
`overrides=` dict for `asr.Engine.transcribe` (see `asr.OVERRIDABLE`), which lives for
exactly one decode. An experiment must not silently repoint the live dictation the
background instance is doing at the same time; the Settings window is where a preference
is made permanent. The presets in the combo are `pushtotalk/presets.py`'s -- the same
definitions `tools/sweep.py` uses, so a result found here and a sweep arm mean the same
thing.

**Apply closes the loop back into the window the text came out wrong in (2026-09-07).**
Each pane has an Apply button beside its Copy and "Make winner", and it pastes *that
pane's* text over the last dictation -- in the window it was pasted into, in place,
through the running PushToTalk instance (`reviewipc.send_apply`, `app.py`'s
`_handle_review_apply`). The target is armed by F2 on the app's side: it re-selects what
it pasted and verifies it byte for byte before handing this window a description of it
(see `_absorb_payload`/`apply_hint`). Apply is greyed out, with the reason on screen, when
there is nothing armed, when the armed window has gone, when this is a standalone
`ptt review` with no instance to ask, or when the pane is empty. It never records a
decision: keeping a **winner** is the only way one is written, and pasting a repair into
somebody's editor is not one.

**Everything here is an *answer*, and one of them is the winner (2026-09-14).** A
recording has several texts -- the engine whose answer was pasted, every companion engine
that ran beside it, every Run made here, whatever a benchmark file in `logs/external/`
has -- and `build_answers` puts them in one list that the table, the A/B selection and
both panes all read. The **winner** is the one the owner kept; it is the record's existing
`correction` field, and `archive.winner_from` (schema 4) records *which answer it was
taken from*. How far it has been edited since is recomputed from the two texts
(`textdiff.edit_counts`) rather than stored, because a number written down beside two
strings can disagree with them and a derived one cannot.

**"My text (editable)" is gone, and that was the owner's call**: *"мой текст вырожденный
случай ... я редактирую какой-то из вариантов, и тогда, скорее всего, это референс"*.
Typing a transcript from nothing does not happen; taking the better of two engines'
answers and fixing two words in it does. So there is no free-floating buffer to save --
the winner pane edits the winner, a row's menu keeps one in a click ("Make this the
winner") or hands it over to be edited first ("Take it and edit"), and the **Kept** column
marks the row it came from so the choice stays legible afterwards.

**This is a GUI front end over the archive, not a second source of truth.**
`archive.list_entries`/`archive.verdict` classify what is on disk;
`archive.confirm_correct`/`archive.write_correction` are still the only two functions that
put text in `correction`, and `archive.set_winner` -- which every route here goes through
-- is a front door over them that adds the provenance. `cli.py`'s `ptt fix` calls the same
two directly. Running a decode never records a decision by itself, so a comparison can
never be mistaken for one.

**Its own window, not a third tab on `micui.py`'s chooser.** Browsing 386-and-growing
recordings, playing audio and comparing re-runs is a different task from a quick
microphone or ASR-settings tweak, and the chooser's size and "opened for a few seconds"
feel do not fit a list that only grows. Run standalone via `ptt review` -- its own
process, no dependency on a running background instance, exactly like `ptt mic`.

**Run can decode from two different files for the same recording, and that is a different
axis from the `audio_source` override.** `asr.OVERRIDABLE`'s own `audio_source` (mp3/raw
*preprocessing*, whether `Engine.transcribe()` round-trips its input through mp3 one more
time) is forced to `"raw"` here regardless of the panel, for the reason in
`overrides_from_fields`'s own comment -- this window's input is already once-lossy, so the
project-wide `"mp3"` default would silently apply a second lossy pass. What *this* section
is about is a different question: *which file* supplies those input bytes in the first
place. Every recording has an archived mp3 (`entry.mp3`, `_audio_for_selected`); a few
recent ones also still have their true lossless capture in the raw-capture ring
(`cfg.RAW_CAPTURE_DIR`, pruned to `raw_capture_keep` files -- see CLAUDE.md's "audio_source
/ raw_capture_keep" and BACKLOG item 21, the investigation this exists to make
interactive). The "decode from the raw capture instead" checkbox is hidden entirely when
there is none for the selected stem, resets to unticked on every new selection, and its
choice is recorded on the resulting decode as `capture_source`
(`archive.VALID_CAPTURE_SOURCES`) so it stays visible later in the runs table and the pane
combo (the answer's own detail on its row) -- not folded into `settings`, which must stay
exactly `Engine.effective_options()`'s own output. See `_run_audio_source`.

**The window is hidden, never closed, and one process serves every open.** Building it
costs about a second (imports, the Dear PyGui context, the archive scan, the font), which
is cheap once and too much every time F2 is pressed -- so the X, Escape and the Hide
button all hide the window and leave the process running, and `app.py` raises it again
over `reviewipc`'s command channel (`serve_commands`/`send_command`, config.py's
REVIEW_UI_PORT). Dear PyGui has no cancellable close callback, so the viewport's window
procedure is subclassed and WM_CLOSE answered here (`_install_close_hook`), with
`disable_close=True` on the viewport as the fallback if that ever fails to install. While
hidden the render loop keeps running at `REVIEW_HIDDEN_TICK_MS` -- measured at no
detectable CPU, because a hidden swap chain presents to nothing -- which is what keeps the
window able to answer the next show command promptly. Every show rescans `dataset/`,
clears the search box, selects the newest recording -- lighting up its row, since a
selectable's highlight is its own state and nothing but a click would otherwise set it --
and scrolls every container back to the top, or the reused window opens still looking at
wherever it was left and the selected row is the one off-screen above. F2 exists for the
dictation that just came out wrong. Starting a second `ptt review` hands over to the first
(`_hand_over_to_running_window`) rather than leaving two processes fighting over one
command port.

Threading, DPI, font and context-lifetime conventions are copied from `micui.py`,
because they were measured there, not because reinventing them here would meet a
different answer: `create_context()`/`destroy_context()` survives being repeated in one
process; any `dpg.*` call before `create_context()` is an access violation (0xC0000005,
no traceback), hence the lazy import inside `run()`; the built-in font is ASCII-only, so
Cyrillic archive text needs Segoe UI loaded explicitly; the DPI scale must be read after
`winapi.set_dpi_aware()`, not before. See micui.py's module docstring for the actual
measurements -- they are not repeated here.

Running a decode constructs `asr.Engine()` -- the same CUDA + model load `ptt doctor`
pays for -- but only the first time "Run" is clicked in a session, and only then: opening
the window, browsing, comparing and playing audio touch none of it. **And, since
2026-08-26, only when there is no running PushToTalk instance to borrow the model from
instead.** The "use the running PushToTalk's model when available" checkbox (on by
default) makes Run try `reviewipc.try_transcribe()` first -- a loopback socket into the
main app's own already-loaded `Engine`, decoded on its worker thread so it is serialised
against live dictation rather than racing it (see `reviewipc.py` and `app.py`'s
`App._handle_review_decode`). This is try-then-fall-back, never a requirement: standalone
`ptt review` with no PushToTalk running degrades to exactly the local-load path above, so
the "no dependency on a running background instance" invariant two paragraphs up still
holds.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import re
import statistics
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import sounddevice as sd

from . import archive
from . import asr
from . import config as cfg
from . import engines
from . import external
from . import llmclean
from . import paste
from . import presets
from . import reviewipc
from . import settings
from . import text as texttools
from . import textdiff
from . import winapi as W

log = logging.getLogger(__name__)

# The viewport title -- fixed, and imported by app.py's App._foreground_review_window()
# so a second "Review dataset" tray click can find this window by title and bring it
# forward instead of spawning a second `ptt review` process. One source of truth rather
# than the same literal string in both files.
WINDOW_TITLE = "PushToTalk - review"

# One window at a time, same reasoning as micui.py: a second Dear PyGui context in one
# process does not recover.
_open = threading.Lock()
_close_requested = threading.Event()

_MAIN = "review_main"
# The two columns. The dictations stay on the left while the right-hand side is the
# working surface for whichever one is selected -- see `_build_recordings_tab` for why
# the single scrolling column this replaced was the whole complaint.
# The dictations rail. Wide enough for a time, a duration, the engine letters and a
# preview worth reading, and no wider -- the comparison is what the window is for.
_RAIL_W = 340
_LEFT_RAIL = "review_left_rail"
_RIGHT_PANE = "review_right_pane"
_LIST_COUNT = "review_list_count"
_SEL_TIME = "review_selected_time"
_APPLY_BTN = "review_apply_button"
_TRY_AGAIN = "review_try_again"
_ENGINES_NOTE = "review_engines_note"
_SEARCH = "review_search"
_TABLE_HOST = "review_table_host"
# The recordings table itself, inside that host. Tagged so the backfill can append rows
# to it without rebuilding it -- see `_add_table_row`.
_TABLE = "review_table"
# Drawing the recordings table is logged only when it takes at least this long. It is
# rebuilt on every search keystroke, where a line per keystroke would be noise; the open,
# where hundreds of rows are drawn at once, is what the log is for.
_SLOW_TABLE_MS = 20.0
_SELECTED_LABEL = "review_selected_label"
_RATING_LABEL = "review_rating_label"
# The one-line answer to "is what I am typing what is on file?" -- see winner_status.
_REF_LABEL = "review_reference_label"
_RUNS_HOST = "review_runs_host"
_DIFF_SUMMARY = "review_diff_summary"
_APPLY_HINT = "review_apply_hint"
_STATUS = "review_status"
_PROGRESS = "review_progress"

# The two comparison panes. Each is a child window holding a group for the coloured diff
# and one multiline input for the editable text -- both created once at build time, shown
# one at a time. The input is *not* recreated per render on purpose: redrawing the widget
# somebody is typing into loses the caret and, on a multiline input, the scroll position.
_L_SOURCE = "review_left_source"
_R_SOURCE = "review_right_source"
_L_HOST = "review_left_host"
_R_HOST = "review_right_host"
_L_DIFF = "review_left_diff"
_R_DIFF = "review_right_diff"
_L_MINE = "review_left_mine"
_R_MINE = "review_right_mine"
# There is one Apply button (`_APPLY_BTN`), not one per pane. The per-pane pair was the
# right answer when a pane's meaning came from a combo and nothing else said which side
# was which -- the owner's "кнопка рядом с правой панелью". A and B are now on the rows
# and on the button's own label, so a second button would be a second way to ask one
# question, which is what this whole layout is an argument against.

# The settings panel. One tag per overridable option, plus the preset combo -- the values
# are read straight back out of these in `_field_values()`, so the panel and the override
# dict cannot drift apart the way two hand-maintained lists would.
_F_PRESET = "review_f_preset"
_F_LANGUAGE = "review_f_language"
_F_MULTILINGUAL = "review_f_multilingual"
_F_VAD = "review_f_vad_filter"
_F_PAD = "review_f_speech_pad_ms"
_F_CONDITION = "review_f_condition"
_F_TEMPERATURE = "review_f_temperature"
_F_BATCH_MODE = "review_f_batch_mode"
_F_BATCH_ABOVE = "review_f_batch_above_sec"
_F_BATCH_SIZE = "review_f_batch_size"
_F_HOTWORDS = "review_f_hotwords"
_F_PROMPT = "review_f_initial_prompt"

# Widget tag <-> override key. Iterated in both directions (`_field_values`,
# `_set_fields`), which is the whole reason it is one table rather than two functions
# listing the same eleven names.
FIELD_TAGS: dict[str, str] = {
    "language": _F_LANGUAGE,
    "multilingual": _F_MULTILINGUAL,
    "vad_filter": _F_VAD,
    "speech_pad_ms": _F_PAD,
    "condition_on_previous_text": _F_CONDITION,
    "temperature": _F_TEMPERATURE,
    "batch_mode": _F_BATCH_MODE,
    "batch_above_sec": _F_BATCH_ABOVE,
    "batch_size": _F_BATCH_SIZE,
    "hotwords": _F_HOTWORDS,
    "initial_prompt": _F_PROMPT,
}

# The preset combo's "no preset, whatever is in the fields" entry. Not a preset name, and
# never recorded as one -- see `_preset_for_record`.
CUSTOM = "(custom)"

# The "which bytes does Run decode" choice -- not one of FIELD_TAGS/asr.OVERRIDABLE (it
# never reaches Engine.transcribe() as an override), and deliberately not called "audio
# source" anywhere in the UI text: that name is already taken by asr.OVERRIDABLE's own
# mp3/raw preprocessing knob, which this panel forces to "raw" regardless (see
# overrides_from_fields) and does not expose as a field at all. This is a different
# question -- which file on disk supplies the samples Run hands to Engine.transcribe() in
# the first place -- so the checkbox is labelled around "raw capture" instead of "audio
# source" to keep the two apart on screen. See archive.VALID_CAPTURE_SOURCES.
_RUN_USE_RAW = "review_run_use_raw_capture"
_RUN_RAW_HINT = "review_run_raw_hint"

# "Use the running PushToTalk's already-loaded model instead of loading a second copy"
# (reviewipc.py). Default on: reviewing and dictating at the same time is not a real
# workflow (CLAUDE.md), so there is nothing to protect by defaulting it off, and the
# whole point is to save the load every time this window is reopened standalone.
# Try-then-fall-back either way -- unticking it, or no instance being reachable, both
# just mean "load a local model", the only thing this window has ever done before.
_RUN_USE_SHARED = "review_run_use_shared_engine"
# Which recogniser Run hands the audio to. Whisper is the only one with decoding
# parameters, so this also decides whether the settings panel below means anything --
# see `_on_run_engine_changed`.
_RUN_ENGINE = "review_run_engine"
_RUN_ENGINE_NOTE = "review_run_engine_note"

# (token, button label) for the three ratings, in the order they are offered. The tokens
# are archive.VALID_RATINGS -- English internal state, Russian-facing labels, the same
# split archive.py documents. These labels were the F2 popup's (removed 2026-08-28, when
# F2 became "open this window"): rating a dictation you cannot replay or re-decode was a
# guess, and everything needed to do it properly is already on this screen.
RATING_BUTTONS = (("ideal", "Идеально"),
                  ("normal", "Нормально"),
                  ("bad", "Плохо"))

# How long `_show` waits for the window to actually reach the foreground before shrugging
# and carrying on. Short: it runs on the render thread (see _show), and a window that is
# visible but behind is a far smaller problem than a window that stops painting.
_ACTIVATE_TIMEOUT_SEC = 0.3

_DIFF_COLORS = {
    textdiff.SAME: (150, 150, 150),
    textdiff.DEL: (225, 105, 105),
    textdiff.INS: (110, 200, 120),
    # Amber rather than the diff's red: a flagged span is not a deletion, and the two are
    # shown in the same pane on the same tab a minute apart.
    textdiff.MARK: (240, 170, 80),
}

# Fallback when nothing can answer how wide the pane is -- no viewport (tests) and no
# layout yet. Deliberately narrow: a line that wraps early is a cosmetic loss, and one
# that wraps late runs off the right edge of the pane, where the words are simply gone.
_DIFF_FALLBACK_CHARS = 60
# Measured off a screenshot of the real window rather than guessed: 48 characters of
# ordinary Russian occupy 410 px in Segoe UI at 16 px x 1.5 DPI scale, i.e. 5.7 px per
# character per scale unit. The old 7.8 was never wrong in a visible way -- until this
# was fixed `_pane_width_chars` could not measure the pane at all and returned a
# 150-character fallback, so every long line was drawn a third wider than the pane and
# clipped.
#
# Close to the measured average on purpose. The safety margin against a line of capitals
# or Latin technical terms -- both wider than Cyrillic lower case -- is taken **once**,
# in `_SPLIT_CHROME`, which under-reports the pane by about 4%. Taking it here as well
# left a quarter of every pane empty, which on a window whose whole job is reading two
# transcripts side by side is a quarter of the reading room.
_DIFF_PX_PER_CHAR = 5.9

# The tab bar, and the two tabs. The Cleanup tab is where the experimental second layer
# lives; entering it loads a language model and leaving or hiding drops it.
_TAB_BAR = "review_tab_bar"
_TAB_RECORDINGS = "review_tab_recordings"
_TAB_CLEANUP = "review_tab_cleanup"

_C_MODEL = "review_c_model"
_C_MODEL_HINT = "review_c_model_hint"
_C_INSTALL = "review_c_install"
_C_PROMPT_HEADER = "review_c_prompt_header"
_C_PROMPT = "review_c_prompt"
_C_RUN = "review_c_run"
_C_PROGRESS = "review_c_progress"
_C_STATUS = "review_c_status"
_C_STATS = "review_c_stats"
_C_MODE = "review_c_mode"
_C_FLAG_PROMPT = "review_c_flag_prompt"
_C_FIX_NOTE = "review_c_fix_note"
_C_FLAG_NOTE = "review_c_flag_note"
_C_SOURCE = "review_c_source"
# Which dictation and which of its answers the text in the Source box came from. The tab
# is a working surface on somebody's transcript, and until this existed the text arrived
# with no way to tell whose it was -- which matters most in the case the tab is for,
# where the answer being cleaned is one of several for that recording.
_C_FROM = "review_c_from"
_C_OUT_COL = "review_c_out_col"
_C_OUT_HOST = "review_c_out_host"
_C_OUT_TEXT = "review_c_out_text"
_C_SHOW_DIFF = "review_c_show_diff"


# The Cleanup tab's two jobs, and the labels the radio button shows for them. Two prompts
# rather than one because they ask different questions: "rewrite this" reads for fluency
# and goes straight past a mishearing that is grammatical, and "what is wrong here" reads
# for sense and changes nothing. See llmclean.FLAG_PROMPT.
_MODE_FIX, _MODE_FLAG = "Rewrite", "Flag mistakes"
_MODES = (_MODE_FIX, _MODE_FLAG)


@dataclass
class _LlmJob:
    """One in-flight cleanup-tab job, and the only thing its worker shares with the
    render thread. The worker writes fields and writes `done` last; the render thread
    reads them once per frame. Same contract as `_Run` -- no lock, because a half-written
    float shown for one frame of a progress bar is not worth one.
    """
    kind: str                       # "load" | "run" | "install"
    model: str | None = None
    text: str = ""
    prompt: str = ""
    spec: str = ""
    started: float = 0.0
    message: str = ""
    fraction: float | None = None
    result: object | None = None    # llmclean.Result | llmclean.FlagResult
    installed: str | None = None
    error: str | None = None
    done: bool = False


def is_open() -> bool:
    return _open.locked()


def request_close() -> None:
    """Ask an open review window's process to shut down. Safe from any thread.

    Nothing in the UI calls this any more -- the X, Escape and the Hide button all hide
    the window and leave the process running (see the module docstring). It stays as the
    one way to end the loop from inside this process, which is what the tests use and
    what a future "quit" command would.
    """
    _close_requested.set()


# ------------------------------------------------------------------ pure helpers
# Tested without a Dear PyGui context, same split as micui.py's _mic_footer_text etc.

@dataclass(frozen=True)
class ApplyTarget:
    """Where Apply would paste, as described by the app that armed it.

    A snapshot, not a live handle this window owns: the app is the only thing that can
    paste, and it re-verifies the selection before it does. What this is for is telling
    the person *what* Apply would overwrite, and greying the button out when the answer is
    "nothing".
    """
    hwnd: int
    title: str
    chars: int
    stem: str | None


def apply_target_from_payload(payload: dict) -> tuple[ApplyTarget | None, str] | None:
    """Read a show/toggle command's payload as an armed target.

    Three answers, and the third is why this returns an Option-of-a-pair rather than a
    target:

    * `None` -- the payload says nothing about a target at all (the tray's own Show, or
      an app build from before this existed). Leave whatever this window knew alone; it
      is still true, and the app has not said otherwise.
    * `(None, reason)` -- explicitly nothing armed, and why, so the button's hint can say
      "focus has moved since the paste" instead of a shrug.
    * `(target, "")` -- armed.

    Tolerant of anything malformed, like every other reader in this project that only
    ever holds a preference: a payload that cannot be read is "not armed", with the
    failure as the reason, rather than an exception on the render thread.
    """
    if "armed" not in payload:
        return None
    if not payload.get("armed"):
        return None, str(payload.get("reason") or "")
    try:
        target = ApplyTarget(hwnd=int(payload.get("target_hwnd") or 0),
                             title=str(payload.get("target_title") or ""),
                             chars=int(payload.get("chars") or 0),
                             stem=payload.get("stem") or None)
    except (TypeError, ValueError) as exc:
        return None, f"the armed target could not be read ({exc})"
    if not target.hwnd:
        return None, "the armed target has no window"
    return target, ""


def apply_blocked_reason(target: ApplyTarget | None, text: str, *,
                         target_alive: bool) -> str | None:
    """Why Apply must be greyed out, or None if it may be pressed.

    Order matters only in that the most informative reason wins: an empty pane with no
    target armed is first of all a window with nothing armed.
    """
    if target is None:
        return "nothing is armed -- press F2 right after a dictation"
    if not target_alive:
        return f"the target window ({target.title or 'unnamed'}) is gone"
    if not text.strip():
        return "this pane is empty"
    return None


def apply_hint(target: ApplyTarget | None, *, target_alive: bool,
               reason: str = "") -> str:
    """The one line above the panes that says what Apply would overwrite.

    It names the window, the size of what is there now and the recording it came from,
    because Apply replaces text in somebody else's document and "which document" is not
    a detail. When nothing is armed it says why, when there is a why.
    """
    if target is None:
        tail = f" ({reason})" if reason else ""
        return ("Apply: nothing armed -- press F2 right after a dictation, with the "
                f"window you dictated into in front{tail}")
    where = target.title or f"window {target.hwnd:#x}"
    if not target_alive:
        return f"Apply: the target window ({where}) is gone"
    stem = f", from {target.stem}" if target.stem else ""
    return (f"Apply replaces the {target.chars} characters last pasted into "
            f"{where}{stem}")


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


def header_time(entry: archive.Entry) -> str:
    """The time on its own, for the line above the answers.

    Not `list_stamp`: that one folds the date in for an older recording, which is right
    in a list where the date is what tells two rows apart and wrong here, where the very
    next thing on the line is `selected_meta` -- which opens with the date.
    """
    stamp = entry.timestamp
    return entry.stem if stamp is None else stamp.strftime("%H:%M:%S")


def list_stamp(entry: archive.Entry) -> str:
    """The time for a recording made today, the date and time for an older one.

    The full `stamp_text` date is 19 characters of which 10 are the same on every row
    somebody is actually looking at -- the list is newest-first and the work happens on
    what was dictated minutes ago. The date comes back the moment it is the thing that
    tells two rows apart.
    """
    stamp = entry.timestamp
    if stamp is None:
        return entry.stem
    from datetime import datetime
    today = datetime.now().date()
    if stamp.date() == today:
        return stamp.strftime("%H:%M:%S")
    return stamp.strftime("%d %b %H:%M")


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
    """The Duration column: recording length from the record, or an em dash for an entry
    archived before `store()` recorded one."""
    meta = archive.read_meta(entry)
    duration = meta.get("duration_s") if meta else None
    return f"{duration:.1f}s" if duration is not None else "—"


def asr_text(entry: archive.Entry) -> str:
    """The ASR column: real decode time from the record, or an em dash when there is
    none recorded."""
    meta = archive.read_meta(entry)
    asr_ms = meta.get("asr_ms") if meta else None
    return f"{asr_ms / 1000:.2f}s" if asr_ms is not None else "—"


def rating_text(entry: archive.Entry) -> str:
    """The Rating column: whatever the rating buttons recorded, or an em dash."""
    return archive.read_rating(entry) or "—"


def ms_text(asr_ms) -> str:
    """The runs table's ASR column. An em dash rather than 0 for a decode with no timing:
    every migrated historical decode has none, and that is "not recorded", not "fast"."""
    return f"{asr_ms / 1000:.2f}s" if isinstance(asr_ms, (int, float)) else "—"


def when_text(decode: dict) -> str:
    """The runs table's When column. `at` is an ISO timestamp written by whoever produced
    the decode; anything unparseable is shown as-is rather than hidden, because a decode
    with a strange stamp is still a decode."""
    raw = decode.get("at")
    if not isinstance(raw, str):
        return "—"
    return raw[:19].replace("T", " ")


def capture_source_text(decode: dict) -> str:
    """The runs table's Capture column: "raw" for a decode explicitly recorded as coming
    from the raw-capture ring, "mp3" for one explicitly recorded as the archived mp3, an
    em dash for anything that predates this or does not apply (a live dictation is never
    read back from either file). Named "Capture" rather than "Audio" specifically to keep
    it visually apart from the Settings column's own `audio_source` -- see
    `_populate_runs`'s exclusion of that key and the static text above the runs table."""
    value = decode.get("capture_source")
    if value == "raw_capture":
        return "raw"
    if value == "archived_mp3":
        return "mp3"
    return "—"


def kept_from(answers: list[Answer], winner: str | None,
              winner_from: dict | None) -> set[str]:
    """Which rows to mark as the one the winner was taken from.

    Normally exactly one, because the record names it (`archive.winner_from`). The
    fallback matters and is the old behaviour: a record written before that field existed
    -- or a correction typed through `ptt fix`, which has no origin to record -- knows
    only the winner's *text*, so every answer whose text matches is marked. That is the
    honest answer where there is no fact on file about which was kept; marking one would
    be an invention. See the note in CLAUDE.md's repair-bench section.
    """
    origin = find_answer(answers, winner_from)
    if origin is not None:
        return {origin.key}
    kept = (winner or "").strip()
    if not kept:
        return set()
    return {a.key for a in answers
            if a.kind != KIND_WINNER and a.text.strip() and a.text.strip() == kept}


def winner_status(buffer: str, saved: str | None) -> str:
    """The line beside the button that would change the winner: whether what is in the
    editable pane is what is on file.

    Three states, because they call for three different next actions -- keep it, nothing
    to do, or decide which of the two you meant (that last one is what "Revert" is for).
    Compared stripped, the same way `kept_from` and `archive.verdict` compare, so a
    trailing newline typed into the box never reads as an unsaved edit.
    """
    if saved is None:
        return "nothing kept for this recording yet"
    if buffer.strip() == saved.strip():
        return "this is the winner on file"
    return "edited since it was kept -- not saved"


def in_time_order(decodes: list[dict]) -> list[dict]:
    """`archive.iter_decodes`'s decodes, oldest first -- what this window shows.

    **The storage order is not this order, and reading it as though it were is a bug this
    shipped (2026-09-10).** A record groups its decodes by (preset, settings) and folds a
    repeat into the run it belongs to (schema 2, see `archive._fold_decode`), so a Run
    under settings already on file appends *inside* an earlier group -- the new row lands
    in the middle of the table and the last element of the flat list is some older
    attempt. Reported from ordinary use as "the rows just stopped": seven Runs on one
    3.7 s recording, and each new one after the fourth landed above the bottom row, which
    stayed an empty `vad_filter=False` decode -- and `_poll_run` pointed the right pane at
    that empty row every time, because it took `_decodes[-1]` as "the one just produced".

    Grouping is right for the file (it is what stops eight repeats writing the same
    fourteen-key settings dict eight times) and wrong for the screen: the repair bench is
    a log of attempts, and "the one I just ran" has to be findable without reading
    timestamps. `archive.iter_decodes`'s own docstring says to sort on `at` when
    chronological order across runs is what matters; here it is.

    A stable sort on the ISO `at` string, which sorts correctly as text because every
    writer formats it the same way. A decode with no `at` at all -- a migrated historical
    record, which has exactly one -- keeps its place at the front rather than being
    dropped or moved to the end.
    """
    return sorted(decodes, key=lambda d: str(d.get("at") or ""))


def decode_index_at(decodes: list[dict], at: str | None) -> int | None:
    """Which decode was written at `at`, or None if none was.

    `_poll_run` uses this to point the right pane and the status line at the decode a Run
    actually produced, rather than inferring it from a position in the list. `at` is
    `make_decode`'s microsecond timestamp, so it identifies one attempt even among
    repeats of the same settings a second apart -- and unlike an index it cannot be
    invalidated by where the record chose to fold that attempt in.
    """
    if not at:
        return None
    return next((i for i, d in enumerate(decodes) if d.get("at") == at), None)


# ------------------------------------------------------------------- answers
# One recording produces several **answers** now, not one transcript with re-runs filed
# under it: the engine whose text was pasted, every companion engine that ran beside it
# (CLAUDE.md, "Two recognisers at once"), every Run made in this window afterwards,
# whatever a benchmark file in `logs/external/` has for this recording -- and the
# **winner**, the one the owner decided to keep.
#
# They are one list on purpose. Before this the window had three parallel ideas of "a
# text for this recording" -- the decodes table, the pane combo's two fixed entries, and
# an editable buffer with no provenance at all -- and choosing between them meant knowing
# which mechanism held which. `Answer` is the single shape everything downstream reads:
# the table rows, the A/B selection, the pane headers and the diff.
#
# **"My text (editable)" is gone, and that was the owner's call rather than a
# simplification made here**: *"мой текст вырожденный случай... я редактирую какой-то из
# вариантов, и тогда, скорее всего, это референс"*. Typing a transcript from nothing is
# not a thing that happens; taking the better of two engines' answers and fixing two
# words in it is. So the winner is always taken *from* an answer, the record remembers
# which one (`archive.winner_from`), and the row says how far it has since been edited.

KIND_DECODE = "decode"
KIND_COMPANION = "companion"
KIND_EXTERNAL = "external"
KIND_WINNER = "winner"

# What an answer *was* to this recording, which is a different question from which engine
# produced it. "pasted" is the one that reached the caret; "companion" ran beside the
# dictation and did not (see `archive.store`'s `paste_engine`); "re-run" was made here
# afterwards; "benchmark" came from a file; "kept" is the winner.
ROLE_PASTED = "pasted"
ROLE_COMPANION = "companion"
ROLE_RERUN = "re-run"
ROLE_BENCH = "benchmark"
ROLE_KEPT = "kept"

# The fixed key of the winner row. Kept apart from every other key by construction, the
# same rule the old fixed entries followed: a decode's key starts with "#" and an
# engine's is bracketed, so a transcript whose text happens to read "Winner" is still a
# distinct entry. There is a test for that collision.
WINNER = "Winner"

# An engine keeps one colour everywhere -- the recordings list, the answer rows, the pane
# headers, the settings tab. Indigo and teal rather than two blues because at a 3 px
# stripe hue is all there is to tell them apart, and the two have to be told apart at a
# glance while reading a diff between them. The winner is gold (it is not an engine), and
# anything without an engine is the neutral grey every other inactive mark in this window
# already uses.
ENGINE_COLORS: dict[str, tuple[int, int, int]] = {
    engines.WHISPER: (143, 155, 245),
    engines.GIGAAM: (98, 200, 184),
}
WINNER_COLOR = (232, 201, 138)
NEUTRAL_COLOR = (120, 120, 124)

# What a benchmark file's label gets when an engine of the same name also ran live on this
# recording. The collision is real and not hypothetical: `logs/external/gigaam-v3.jsonl`
# is the benchmark of the very engine that now runs beside every dictation, so one name
# can carry two different answers -- decoded from different bytes by different builds.
# The *live* one keeps the plain name here (it is this recording's own, and the one the
# window is about), and the file gets the suffix; `external.LIVE_SUFFIX` marked the
# opposite one, back when the live companion was the newcomer.
BENCH_SUFFIX = " (bench)"


@dataclass(frozen=True)
class Answer:
    """One text for one recording, whatever produced it.

    `key` is the identity: what the A/B selection stores, what a row is tagged with, and
    what a pane is pointed at. It is stable across a Run appending another answer, which
    is what lets a comparison survive one -- see `in_time_order` for why a decode's number
    cannot shift.
    """

    key: str
    kind: str
    text: str
    engine: str = ""
    role: str = ""
    # "· preset pad600", "· from the raw capture", "· from #4 whisper" -- whatever
    # distinguishes this answer from its siblings, already prefixed for display.
    detail: str = ""
    at: str | None = None
    asr_ms: float | None = None
    # The Notes column: at most one phrase, and never a verdict. See `answer_note`.
    note: str = ""
    # The record entry this answer was built from -- a decode or a companion -- kept so
    # that keeping it as the winner can record *which* one without rebuilding the shape
    # `archive.winner_origin` owns. None for a benchmark file and for the winner: neither
    # is in the record, so neither is something the record can point at.
    source: dict | None = None

    @property
    def decode(self) -> dict | None:
        """The underlying Whisper decode, for the settings column and the row menu.

        None for a companion, which has no decoding parameters at all -- which is exactly
        why `archive`'s `companions` is a flat list beside `runs` rather than a kind of
        run, and why the settings column has to have an answer for "this row has none".
        """
        return self.source if self.kind == KIND_DECODE else None

    @property
    def color(self) -> tuple[int, int, int]:
        if self.kind == KIND_WINNER:
            return WINNER_COLOR
        return ENGINE_COLORS.get(self.engine, NEUTRAL_COLOR)

    @property
    def empty(self) -> bool:
        return not self.text.strip()


def engine_color(engine: str) -> tuple[int, int, int]:
    """The stripe colour for `engine`, neutral for one this build does not know.

    A name from a newer build's settings.json is a legitimate thing to meet (see
    `settings.effective_engines`, which drops one rather than failing), and it must read
    as "an engine we have no colour for" rather than borrowing another engine's.
    """
    return ENGINE_COLORS.get(engine, NEUTRAL_COLOR)


def answer_note(text: str) -> str:
    """The Notes column: one thing that stood out about this answer, or nothing.

    Deliberately at most one phrase and never a verdict -- it exists to catch the eye
    while scanning a column of answers, and `archive.looks_unpunctuated` is a heuristic
    that a legitimately short utterance can trip (see its own docstring). An empty cell
    means nothing stood out, not that the answer is good.
    """
    if not text.strip():
        return ""
    return "no sentence punctuation" if archive.looks_unpunctuated(text) else ""


def engine_letter(engine: str) -> str:
    """One character for an engine, for the recordings list, where a column of names
    would cost more width than the preview it would be taking it from."""
    return (engine or "?")[0].upper()


def _dim(color: tuple[int, int, int], factor: float = 0.5) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(c * factor))) for c in color)


def engine_marks(record: dict | None) -> list[tuple[str, tuple[int, int, int]]]:
    """One mark per engine that produced an answer for this recording, the pasted one
    first and brightest.

    This is the whole of what the recordings list says about the multi-engine set, and it
    answers the question that decides whether there is any point opening a recording at
    all: *is there a second answer to look at?* Dim rather than a second glyph for a
    companion, because the column is one character wide per engine and hue plus brightness
    is all there is room for -- the same argument the update badge's colour rests on.
    """
    record = record or {}
    pasted = record.get("paste_engine") or engines.WHISPER
    produced: list[str] = []
    if archive.iter_decodes(record):
        produced.append(engines.WHISPER)
    for engine in archive.latest_companions(record):
        if engine not in produced:
            produced.append(engine)
    if pasted in produced:
        produced.remove(pasted)
        produced.insert(0, pasted)
    return [(engine_letter(name),
             engine_color(name) if name == pasted else _dim(engine_color(name)))
            for name in produced]


def answer_provenance(answer: Answer | None) -> dict | None:
    """What the record should store to say the winner was taken from `answer`.

    **The engine name is passed only for a companion, and that is the whole of this
    function.** `archive.winner_origin` decides which of the two kinds it is writing from
    whether it was given one -- its own docstring says a decode must be recorded without
    an engine name -- and every decode `Answer` carries `engine="whisper"` because that
    is true and useful everywhere else on screen. Handing it over filed every Whisper
    decode as a companion, so `archive.resolve_winner_origin` went looking in
    `companions`, found nothing, and the winner's own row said "taken from an answer no
    longer on file" about an answer sitting two rows above it. Found by porting the tests
    rather than by reading the code.

    None for a benchmark file and for the winner itself: neither is in the record, so
    there is nothing for the record to point at.
    """
    if answer is None or answer.source is None:
        return None
    engine = answer.engine if answer.kind == KIND_COMPANION else None
    try:
        return archive.winner_origin(answer.source, engine=engine)
    except ValueError:
        # An answer with no usable `at` -- a migrated record's single decode. Its text can
        # still be kept; what cannot be recorded is which answer it came from.
        return None


# What a role is, in colour. Deliberately the engine-free part of the vocabulary: the
# stripe already says which engine, and repeating that here would leave the column saying
# nothing the row does not.
_ROLE_COLORS = {
    ROLE_PASTED: (154, 212, 255),
    ROLE_COMPANION: (143, 224, 209),
    ROLE_RERUN: (194, 194, 200),
    ROLE_BENCH: (150, 150, 150),
    ROLE_KEPT: WINNER_COLOR,
}


def note_text(answer: Answer, varying: list[str], kept: bool) -> str:
    """The one Notes cell: that the winner came from here, what stood out about the text,
    and what this Run changed.

    One column rather than three, because on most rows all three are empty and three
    mostly-empty columns are what made the previous table too wide to put anything beside.

    The last two are **joined**, not ranked, and that is a correction rather than a
    detail: they answer different questions -- the setting is what this row *is* in a
    sweep, the flag is how its text turned out -- and ranking them meant the one row whose
    decode came back unpunctuated was also the one row that would not say which arm
    produced it, which is the whole question a sweep is asking. "Kept" still wins alone,
    because it is about the winner and not about this row.
    """
    if kept:
        return "the winner came from this"
    parts = [answer.note]
    if answer.decode is not None and varying:
        parts.append(settings_summary(answer.decode.get("settings"), varying))
    return " · ".join(p for p in parts if p)


def _note_color(answer: Answer) -> tuple[int, int, int]:
    if answer.note and "punctuation" in answer.note:
        return 240, 170, 80
    if answer.note.startswith("failed"):
        return 240, 169, 169
    return 150, 150, 150


def selected_meta(entry: archive.Entry, record: dict | None,
                  winner: str | None) -> str:
    """The grey line beside the selected recording's time.

    Date, length, how many engines answered, and whether anything has been kept -- the
    four facts that decide what to do next, where the nine-column table used to put them
    on every row of a list nobody was reading them from.
    """
    parts = []
    if entry.timestamp is not None:
        parts.append(entry.timestamp.strftime("%d %b"))
    parts.append(duration_text(entry))
    marks = engine_marks(record)
    if marks:
        parts.append(f"{len(marks)} engine" + ("s" if len(marks) != 1 else ""))
    parts.append("kept" if (winner or "").strip() else "no winner yet")
    return " · ".join(p for p in parts if p and p != "—")


def engines_note(record: dict | None) -> str:
    """The sentence under the window: which engines answered this dictation and where.

    It exists because the multi-engine set is invisible the moment both answers look
    alike -- two rows and two times say *that* they ran, and this says what that cost and
    on what. Empty when only one engine answered, since there is then nothing to explain.
    """
    record = record or {}
    names = [name for name in (
        [engines.WHISPER] if archive.iter_decodes(record) else []) + [
        c.get("engine") for c in archive.iter_companions(record)]
        if isinstance(name, str) and name]
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    if len(seen) < 2:
        return ""
    where = ", ".join(
        f"{name} on the {engines.SPECS[name].device.upper()}"
        if engines.is_known(name) else name for name in seen)
    return f"Both ran on this dictation at the same time -- {where}."


def difference_text(left: str, right: str) -> str:
    """How far apart the two panes are, in the same vocabulary the winner's own row uses.

    `textdiff.summary`'s "+9 / -8 of 101 tokens (83% unchanged)" is the older phrasing and
    is still right for a settings sweep, where the question is how much moved. Here the
    question is what somebody has to read, and "12 words and 9 punctuation marks differ"
    answers it in the units the rest of this window now counts in -- with punctuation
    named separately, for the reason it is counted separately everywhere else.
    """
    counts = textdiff.edit_counts(left, right)
    if not counts:
        return "identical"
    words = counts.added + counts.removed + counts.changed
    parts = []
    if words:
        parts.append(f"{words} word" + ("s" if words != 1 else ""))
    if counts.marks:
        parts.append(f"{counts.marks} punctuation mark"
                     + ("s" if counts.marks != 1 else ""))
    # "1 word differs", "1 word and 2 punctuation marks differ": the verb agrees with the
    # whole subject, so it is singular only when there is one thing and one of it. Worth
    # the two lines -- this sentence is the first thing read about every comparison.
    plural = len(parts) > 1 or words > 1 or counts.marks > 1
    return " and ".join(parts) + (" differ" if plural else " differs")


def answer_caption(answer: Answer) -> str:
    """An answer named in running text -- a pane header, the diff summary, a status line.

    The key plus whatever the key does not already say: a decode's key is a bare number
    so it needs its engine, while an engine's key already carries the name. The detail is
    appended as-is because it is already prefixed for display.
    """
    parts = [answer.key]
    if answer.kind == KIND_DECODE and answer.engine:
        parts.append(answer.engine)
    if answer.detail:
        parts.append(answer.detail)
    return " ".join(parts)


def _decode_detail(decode: dict) -> str:
    """What tells one Whisper decode from another on its row: the preset it was run
    under, and the raw capture when that is where its bytes came from. Both are the
    exception rather than the rule, so the common case adds nothing -- the same
    "only the exception is worth a token" rule the answer keys already follow."""
    parts = []
    preset = decode.get("preset")
    if preset:
        parts.append(f"preset {preset}")
    if decode.get("capture_source") == "raw_capture":
        parts.append("from the raw capture")
    return f"· {', '.join(parts)}" if parts else ""


def _companion_error(companion: dict) -> str:
    """A failed companion's reason, short enough for the Notes column.

    `archive.make_companion` records the reason precisely so that a companion whose
    engine could not run is distinguishable from one that was never enabled -- and that
    distinction only pays if it reaches the screen. Trimmed to the first line and capped,
    because a traceback's first line is the useful part and the column is not a log
    viewer; the whole thing is in the record and in `logs/review.log`.
    """
    reason = companion.get("error")
    if not isinstance(reason, str) or not reason.strip():
        return ""
    first = reason.strip().splitlines()[0]
    return f"failed — {first[:60]}"


def build_answers(
    record: dict | None,
    *,
    winner: str | None = None,
    winner_from: dict | None = None,
    externals: list[tuple[str, str, float | None]] | None = None,
) -> list[Answer]:
    """Every answer for one recording, in the order the window shows them.

    Pasted first, because it is the one that came out wrong and the reason the window is
    open; then the companions that ran beside the dictation; then the re-runs, oldest
    first (`in_time_order`); then benchmark files; then the winner, always last and always
    present even when nothing has been kept, so the row that says "nothing kept yet" is in
    the place the kept answer will appear.

    `externals` is `(name, text, asr_ms)` already resolved for this recording by the
    caller -- this function does no file reading, which is what keeps it testable with no
    archive on disk.
    """
    record = record or {}
    paste_engine = record.get("paste_engine") or engines.WHISPER
    decodes = in_time_order(archive.iter_decodes(record))

    pasted: list[Answer] = []
    beside: list[Answer] = []
    reruns: list[Answer] = []

    for index, decode in enumerate(decodes):
        live = decode.get("source") == "live"
        role = ROLE_RERUN
        if live:
            role = ROLE_PASTED if paste_engine == engines.WHISPER else ROLE_COMPANION
        text = str(decode.get("text") or "")
        answer = Answer(
            key=f"#{index + 1}",
            kind=KIND_DECODE,
            text=text,
            engine=engines.WHISPER,
            role=role,
            detail=_decode_detail(decode),
            note=answer_note(text),
            at=decode.get("at") if isinstance(decode.get("at"), str) else None,
            asr_ms=decode.get("asr_ms") if isinstance(
                decode.get("asr_ms"), (int, float)) else None,
            source=decode,
        )
        (pasted if role == ROLE_PASTED else
         beside if role == ROLE_COMPANION else reruns).append(answer)

    # Every companion, in append order, not just the newest per engine. That distinction
    # only started mattering when this window learned to *re-run* an engine: a second
    # GigaAM attempt would otherwise have replaced the first on screen while both sat in
    # the record, which is exactly the shape of the 2026-09-10 bug ("the rows just
    # stopped") one layer along. Append order never reorders, so a key, once given, keeps
    # naming the answer it named -- the same property the decode numbers rest on.
    attempts: dict[str, int] = {}
    for companion in archive.iter_companions(record):
        engine = companion.get("engine")
        if not isinstance(engine, str) or not engine.strip():
            continue
        engine = engine.strip()
        attempts[engine] = attempts.get(engine, 0) + 1
        nth = attempts[engine]
        text = companion.get("text")
        if not isinstance(text, str) or not text.strip():
            # A companion that failed carries its reason and no text (`make_companion`).
            # It is still a row -- "the second engine did not answer" is worth saying, and
            # saying nothing would read as "it was never configured" -- but it can never
            # be pointed at by a pane, which `Answer.empty` is what stops.
            text = ""
        live = companion.get("source") == "live"
        if live:
            role = ROLE_PASTED if engine == paste_engine else ROLE_COMPANION
        else:
            role = ROLE_RERUN
        answer = Answer(
            key=f"[{engine}]" if nth == 1 else f"[{engine} #{nth}]",
            kind=KIND_COMPANION,
            text=text,
            engine=engine,
            role=role,
            note=answer_note(text) or _companion_error(companion),
            at=companion.get("at") if isinstance(companion.get("at"), str) else None,
            asr_ms=companion.get("asr_ms") if isinstance(
                companion.get("asr_ms"), (int, float)) else None,
            source=companion,
        )
        (pasted if role == ROLE_PASTED else
         beside if role == ROLE_COMPANION else reruns).append(answer)

    live_engines = {a.engine for a in (*pasted, *beside, *reruns) if a.engine}
    bench = [
        Answer(
            key=f"[{name}{BENCH_SUFFIX if name in live_engines else ''}]",
            kind=KIND_EXTERNAL,
            text=text,
            engine=name,
            role=ROLE_BENCH,
            note=answer_note(text),
            asr_ms=ms,
        )
        for name, text, ms in (externals or [])
    ]

    answers = [*pasted, *beside, *reruns, *bench]
    answers.append(_winner_answer(answers, winner, winner_from))
    return answers


def _winner_answer(answers: list[Answer], winner: str | None,
                   winner_from: dict | None) -> Answer:
    """The winner row, whether or not anything has been kept.

    Its `detail` names the answer it was taken from and its note says how far it has been
    edited since -- the two things the record could not answer before `winner_from`
    existed. The counts are **derived**, never stored: both texts are on file, so a number
    read off them cannot disagree with them, whereas a number written down beside them
    can.
    """
    text = winner or ""
    if not text.strip():
        return Answer(key=WINNER, kind=KIND_WINNER, text="", role="",
                      note="nothing kept yet")
    origin = find_answer(answers, winner_from)
    if origin is not None:
        detail = f"· from {origin.key} {origin.engine}".rstrip()
    elif winner_from:
        detail = "· taken from an answer no longer on file"
    else:
        detail = ""
    return Answer(key=WINNER, kind=KIND_WINNER, text=text, role=ROLE_KEPT,
                  detail=detail, note=winner_edits_text(origin, text))


def find_answer(answers: list[Answer], winner_from: dict | None) -> Answer | None:
    """The answer `winner_from` points at, or None.

    None covers three different real states and the window says which: nothing has been
    kept, the winner was typed rather than taken (no provenance was recorded), or the
    answer it names is not in the record any more. Guessing between them would be an
    invention -- the same reasoning that makes `kept_from` mark every answer whose text
    matches rather than picking one.
    """
    if not isinstance(winner_from, dict):
        return None
    at = winner_from.get("at")
    if not isinstance(at, str) or not at:
        return None
    kind = winner_from.get("kind")
    engine = winner_from.get("engine")
    for answer in answers:
        if answer.at != at:
            continue
        if kind == KIND_COMPANION and answer.kind != KIND_COMPANION:
            continue
        if kind == KIND_DECODE and answer.kind != KIND_DECODE:
            continue
        if engine and answer.engine != engine:
            continue
        return answer
    return None


def winner_edits_text(origin: Answer | None, winner: str) -> str:
    """How far the winner has been edited away from the answer it was taken from.

    Counted in **words**, with added, removed and changed kept apart -- the owner's own
    ask, and the reason a word swapped for another is one *change* rather than a removal
    plus an addition: *"отдельно, наверное, стоит считать удаление, добавление и смену.
    Но я думаю, справедливее по словам делать."* With no origin on file there is nothing
    to count against, which is a different thing from counting zero edits, so it says so.
    """
    if origin is None:
        return "kept, origin not recorded"
    counts = textdiff.edit_counts(origin.text, winner)
    return textdiff.edit_counts_text(counts)


def pane_options(answers: list[Answer]) -> list[str]:
    """Everything either pane can be pointed at, in the order the table shows them.

    The keys themselves, deliberately terse (`#3`, `[gigaam-v3]`, `Winner`) rather than
    the long "#3  2026-08-25 10:14  sweep pad600" the combo used to carry: the row and
    the pane header say which engine and which settings, in colour, and the same fact
    printed twice in two formats is how the two come to disagree.
    """
    return [a.key for a in answers]


def default_panes(answers: list[Answer]) -> tuple[str, str]:
    """What the two panes show on a fresh selection, with no clicks.

    Left is **the winner when one is kept** and the answer that was pasted otherwise --
    "what I settled on, or what actually went into the document". Right is the first
    answer from a *different engine*, which is the comparison the multi-engine set exists
    to make and the reason the window is usually open: the paste came out wrong and the
    other engine has been sitting there with its own answer since before F2 was pressed.
    With only one engine's answers on file it falls back to the newest of them, which is
    the repair loop's own pairing -- keep the good one on the left, keep trying on the
    right.

    Empty answers are never offered: a failed companion is a row worth seeing and a pane
    that cannot say why it is blank is not (the rule `external.load` already applies to a
    file with no usable line).
    """
    usable = [a for a in answers if not a.empty]
    if not usable:
        return WINNER, WINNER
    left = (next((a for a in usable if a.kind == KIND_WINNER), None)
            or next((a for a in usable if a.role == ROLE_PASTED), None)
            or usable[0])
    others = [a for a in usable if a.key != left.key]
    if not others:
        return left.key, left.key
    # The winner has no engine of its own, so "a different engine" has to be measured
    # against the engine that pasted -- otherwise, in exactly the case where something
    # has been kept, "different from nothing" matches the pasted answer and the other
    # engine is never offered.
    reference = left.engine or next(
        (a.engine for a in usable if a.role == ROLE_PASTED), "")
    beside = next((a for a in others if a.engine and a.engine != reference), None)
    return left.key, (beside or others[-1]).key


def progress_overlay(phase: str, elapsed: float, fraction: float | None) -> str:
    """The text drawn inside the Run progress bar.

    A percentage only when there is a real estimate behind it; otherwise the elapsed
    seconds, which is honest about knowing nothing and still visibly moving. Same
    distinction `app.py`'s OSD ticker makes for the same reason.
    """
    if fraction is None:
        return f"{phase} ... {elapsed:.1f}s"
    return f"{phase} ... {fraction * 100:.0f}%"


def indeterminate(elapsed: float, period: float = 1.5) -> float:
    """A bar position for when there is nothing to estimate from: a sawtooth, so the bar
    is visibly alive during a model load rather than sitting at zero looking hung."""
    return (elapsed % period) / period


def findings_text(findings: list) -> str:
    """The Flag pass's answer as plain text, one finding per line.

    This is what the read-only pane shows and what Copy copies, so it has to survive
    leaving the window: quote first because that is what you search the transcript for,
    then the guess, then the reason. A finding whose quote could not be found in the text
    says so rather than being dropped -- it usually points at something real, it just
    cannot be highlighted, and silently losing it would make the count disagree with the
    stats line.
    """
    lines = []
    for finding in findings:
        parts = [f"«{finding.quote}»"]
        if finding.guess:
            parts.append(f"probably: {finding.guess}")
        if finding.reason:
            parts.append(finding.reason)
        if not finding.located:
            parts.append("[not found in the text]")
        lines.append(" -- ".join(parts))
    return "\n".join(lines)


def varying_keys(settings_list: list) -> list[str]:
    """The setting names that are not the same across every one of `settings_list`.

    The runs table has one column for "what was different about this decode", and
    printing all fourteen effective options in it would be unreadable and, worse, mostly
    identical between rows. So only the ones that actually vary *within this recording*
    are shown -- which is exactly the question being asked when two rows are compared.

    Entries that are None (a migrated historical decode, settings genuinely unknown) take
    no part: they cannot make a key vary, and treating them as one more distinct value
    would mark every key as varying the moment a single legacy decode is on file.
    """
    known = [s for s in settings_list if isinstance(s, dict)]
    if len(known) < 2:
        return []
    missing = "\x00missing"
    out = []
    for key in sorted({k for s in known for k in s}):
        values = {json.dumps(s.get(key, missing), sort_keys=True, default=str)
                  for s in known}
        if len(values) > 1:
            out.append(key)
    return out


def _short_value(value) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(f"{v:g}" if isinstance(v, (int, float)) else str(v)
                              for v in value) + "]"
    if isinstance(value, str):
        return '"' + (value if len(value) <= 20 else value[:17] + "...") + '"'
    return str(value)


def settings_summary(settings_dict, keys: list[str]) -> str:
    """The runs table's Settings cell: one `key=value` per varying key.

    "unknown" rather than an em dash when the decode has no settings at all -- the two
    mean different things, and the distinction is the reason the record stores settings
    in the first place (CLAUDE.md, "Archiving": a migrated entry's settings are genuinely
    unknown and must not be guessed).
    """
    if not isinstance(settings_dict, dict):
        return "unknown"
    if not keys:
        return "—"
    return "  ".join(f"{key}={_short_value(settings_dict.get(key))}" for key in keys)


def format_temperature(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        value = [value]
    return ", ".join(f"{float(v):g}" for v in value)


def parse_temperature(raw: str) -> list[float]:
    """faster-whisper's temperature fallback ladder, as typed into one text box.

    A list rather than a single number because that is what the option *is*: the values a
    failed segment is retried at, and shortening that ladder is one of the two mechanisms
    implicated in the tail-degeneration bugs (see `presets.py`'s `temp0`).
    """
    parts = [p for p in re.split(r"[,\s]+", (raw or "").strip()) if p]
    if not parts:
        raise ValueError("temperature must not be empty -- try 0 for no fallback")
    try:
        return [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"temperature: {raw!r} is not a list of numbers") from None


def default_field_values() -> dict:
    """What the settings panel shows before anything is chosen: the options that would be
    in force for a real dictation right now, so pressing Run with nothing touched
    reproduces the live pipeline rather than some other baseline."""
    hotwords, _ = settings.effective_hotwords()
    speech_pad_ms, _ = settings.effective_speech_pad_ms()
    batch_mode, _ = settings.effective_batch_mode()
    batch_above_sec, _ = settings.effective_batch_above_sec()
    batch_size, _ = settings.effective_batch_size()
    return {
        "language": cfg.LANGUAGE,
        "multilingual": True,
        "vad_filter": True,
        "speech_pad_ms": int(speech_pad_ms),
        "condition_on_previous_text": asr.LIBRARY_DEFAULTS["condition_on_previous_text"],
        "temperature": format_temperature(asr.LIBRARY_DEFAULTS["temperature"]),
        "batch_mode": batch_mode,
        "batch_above_sec": int(batch_above_sec),
        "batch_size": int(batch_size),
        "hotwords": hotwords,
        "initial_prompt": "",
    }


def preset_field_values(name: str) -> dict:
    """The panel as a named preset would set it: the live defaults, then that preset's
    overrides on top.

    Reset-then-apply, not apply-on-top-of-whatever-is-there: `baseline` states no
    `initial_prompt`, so selecting it after `prompt` has to *clear* the prompt box, or the
    arm being run is neither of the two.
    """
    values = default_field_values()
    for key, value in presets.preset_overrides(name).items():
        values[key] = format_temperature(value) if key == "temperature" else value
    return values


def overrides_from_fields(values: dict) -> dict:
    """The panel's contents as an `asr.Engine.transcribe(overrides=...)` dict.

    Raises ValueError with a message meant for the status line -- every one of these is a
    typo in a text box, not a bug, and refusing with a reason beats decoding for a minute
    under a silently coerced value.

    An empty `initial_prompt` box is *not* an override: left alone, the prompt is derived
    from whatever hotwords are in the box above it, which is the mechanism CLAUDE.md calls
    the single most valuable setting ("initial_prompt built from HOTWORDS"). Overriding it
    with "" would switch that off without saying so.
    """
    def whole(key: str, minimum: int) -> int:
        try:
            number = int(values.get(key))
        except (TypeError, ValueError):
            raise ValueError(f"{key}: {values.get(key)!r} is not a whole number") from None
        if number < minimum:
            raise ValueError(f"{key} must be at least {minimum}")
        return number

    batch_mode = values.get("batch_mode")
    if batch_mode not in settings.VALID_BATCH_MODES:
        raise ValueError("batch_mode must be one of "
                         + ", ".join(settings.VALID_BATCH_MODES))
    language = (values.get("language") or "").strip()
    if not language:
        raise ValueError("language must not be empty")

    overrides = {
        "language": language,
        "multilingual": bool(values.get("multilingual")),
        "vad_filter": bool(values.get("vad_filter")),
        "speech_pad_ms": whole("speech_pad_ms", 0),
        "condition_on_previous_text": bool(values.get("condition_on_previous_text")),
        "temperature": parse_temperature(values.get("temperature")),
        "batch_mode": batch_mode,
        "batch_above_sec": whole("batch_above_sec", 0),
        "batch_size": whole("batch_size", 1),
        "hotwords": values.get("hotwords") or "",
        # Forced, not read from the panel: `self._selected_audio` (what Run decodes) is
        # already `archive.decode_mp3()` of the archived recording -- i.e. already
        # once-lossy -- so taking the new "mp3" default (config.py's AUDIO_SOURCE, BACKLOG
        # item 21) here would silently apply a second, redundant mp3 pass on top of
        # already-degraded audio on every Run. "raw" means "decode exactly the bytes this
        # window is handing you, don't re-encode them."
        "audio_source": "raw",
    }
    prompt = values.get("initial_prompt") or ""
    if prompt.strip():
        overrides["initial_prompt"] = prompt
    return overrides


def _load_rows_for(data_dir: Path, stems) -> list[tuple[archive.Entry, str]]:
    """Named recordings with their transcripts, in the order the stems are given.

    The transcript comes from `archive.entry_text`, not from `entry.txt`: a recording
    archived after the two-file change has no `.txt` at all, and a migrated one may have
    both. This replaced a `_load_rows(data_dir)` that read the whole archive in one go --
    nothing asks for all of it at once any more, which is the point of `_first_load`.

    A stem that no longer reads as a recording is skipped rather than raising, for the
    reason `archive.list_entries` skips one: this directory is read while another process
    writes to it, and a half-written archive must not make the window unusable.
    """
    rows = []
    for stem in stems:
        entry = archive.entry_for(data_dir, stem)
        if entry is not None:
            rows.append((entry, archive.entry_text(entry)))
    return rows


class _Stopwatch:
    """Phase timings for one operation, reported as a single log line.

    Opening this window is a chain of half a dozen steps -- the interpreter, the imports,
    the archive scan, Dear PyGui's context and font atlas, the first frame -- and "it
    takes a while to open" is not something anybody can act on without knowing which of
    them it is. One line per phase would bury that; one line carrying every phase sits
    next to the same line from the last time the window opened and can be compared with
    it.
    """

    def __init__(self) -> None:
        self._start = time.perf_counter()
        self._last = self._start
        self._parts: list[str] = []

    def mark(self, name: str) -> float:
        """Close off a phase and name it. Returns its own duration in milliseconds."""
        now = time.perf_counter()
        ms = (now - self._last) * 1000
        self._last = now
        self._parts.append(f"{name} {ms:.0f}ms")
        return ms

    @property
    def total_ms(self) -> float:
        return (time.perf_counter() - self._start) * 1000

    def line(self) -> str:
        return ", ".join(self._parts) or "no phases"


def _process_age_ms() -> float | None:
    """How long ago this process was created, or None if Windows will not say.

    Every phase measured inside this process starts *after* the interpreter, uv's
    trampoline and 0.42 s of imports -- which together are most of what somebody who
    pressed F2 is actually waiting for on the open that has to spawn a process. Asking
    Windows is the only way to see them from in here; it is the same call `ptt status`
    uses to age a running instance.
    """
    started = W.process_start_time(os.getpid())
    if started is None:
        return None
    return (time.time() - started) * 1000


@dataclass
class _Backfill:
    """The rest of the archive, read on a worker thread after the window is already up.

    The newest `cfg.REVIEW_FIRST_PAGE` recordings are read before the window is built --
    they are what F2 is for, and they cost a few milliseconds -- and everything older
    arrives here. Same division of labour as `_Run`: the worker only ever appends, the
    render thread only ever takes, `done` is written last, and nothing here touches Dear
    PyGui.

    The rows arrive strictly older than everything already on screen, because the stems
    were ordered (by the timestamp in the name, no file read) before the thread started.
    That is what lets a batch be *appended* to the table instead of repopulating it, so
    the existing rows keep their numbers, their tags, the selection and the scroll
    position while the archive fills in underneath them.
    """

    stems: list[str]
    lock: threading.Lock = field(default_factory=threading.Lock)
    rows: list[tuple] = field(default_factory=list)
    loaded: int = 0
    done: bool = False
    cancelled: bool = False
    started: float = field(default_factory=time.perf_counter)

    def put(self, row: tuple) -> None:
        with self.lock:
            self.rows.append(row)
            self.loaded += 1

    def take(self) -> list[tuple]:
        with self.lock:
            rows, self.rows = self.rows, []
        return rows


@dataclass
class _Run:
    """One in-flight decode, shared between the render thread and the worker.

    Deliberately plain fields rather than a queue or an event: the worker only ever
    *writes* progress and results, the render thread only ever reads them, and a
    half-written float shown for one frame of a progress bar is not a problem worth a lock
    over -- unlike `done`, which is written last and is the one field ordering matters
    for.

    `on_start`/`on_progress` are handed to `Engine.transcribe`, which calls them from the
    worker thread too. `on_start` narrows the estimate's denominator from the recording's
    raw length down to what VAD says is actually speech, and `on_progress` replaces the
    estimate with a real fraction once one exists -- both exactly as `app.py`'s OSD ticker
    uses them, for the reasons in its docstring.
    """

    stem: str
    overrides: dict
    preset: str | None
    audio: "np.ndarray"
    speech_seconds: float
    rtf: float | None
    # Which file on disk `audio` came from -- one of archive.VALID_CAPTURE_SOURCES, or
    # None if that is not being recorded for this run (kept optional rather than required
    # so a future caller of _Run does not have to know about the raw-capture ring at all).
    capture_source: str | None = None
    phase: str = "Starting"
    started: float = field(default_factory=time.monotonic)
    # False until the decode itself begins. The estimate below is calibrated against
    # decode time and says nothing at all about how long loading a 3 GB model takes -- it
    # was seen walking to 99% during a cold load, which is exactly the lie a progress bar
    # must not tell. The load gets the elapsed-time overlay and the sawtooth instead.
    decoding: bool = False
    segment_fraction: float | None = None
    done: bool = False
    error: BaseException | None = None
    text: str | None = None
    asr_ms: float | None = None
    # `at` of the answer this run appended to the record -- how `_poll_run` finds the row
    # it produced without assuming where the record filed it (see `in_time_order`).
    decode_at: str | None = None
    # Which engine to decode with. Whisper files a decode under `runs`; anything else
    # files a companion, because a run's `settings` block *is* faster-whisper's options
    # and another engine has none -- the same argument that made `companions` a flat list
    # beside `runs` rather than a kind of run (CLAUDE.md, schema 3).
    engine: str = engines.WHISPER

    # Short of 100% so the bar never claims to finish before the decode does -- the same
    # number and the same reasoning as `app.py._ProgressTicker._ESTIMATE_CAP`.
    _CAP = 0.99

    def on_start(self, _duration: float, duration_after_vad: float) -> None:
        if duration_after_vad > 0:
            self.speech_seconds = duration_after_vad

    def on_progress(self, fraction: float) -> None:
        self.segment_fraction = fraction

    def fraction(self, elapsed: float) -> float | None:
        """Best available completion, or None when there is nothing to go on and the bar
        should fall back to showing elapsed time."""
        if not self.decoding:
            return None
        estimate = None
        if self.rtf and self.rtf > 0 and self.speech_seconds > 0:
            estimate = min(elapsed / (self.speech_seconds * self.rtf), self._CAP)
        candidates = [f for f in (self.segment_fraction, estimate) if f is not None]
        return max(candidates) if candidates else None


# ------------------------------------------------------------------ lifecycle
def _find_own_window() -> int:
    """This process's viewport window, by title *and* process id.

    Dear PyGui does not hand out its viewport's HWND, so it has to be found by title --
    and `FindWindowW` returns whichever window with that title Windows happens to reach
    first, which can be a review process left over from an older build (they all use
    WINDOW_TITLE). Subclassing someone else's window would then hide the wrong one and
    leave this one's X dead. So the search walks every match and keeps the one that
    belongs to this process; 0 if there is none.
    """
    mine = os.getpid()
    hwnd = W.FindWindowExW(None, None, None, WINDOW_TITLE)
    while hwnd:
        pid = ctypes.c_ulong()
        W.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == mine:
            return hwnd
        hwnd = W.FindWindowExW(None, hwnd, None, WINDOW_TITLE)
    return 0


def open_window() -> bool:
    """Run the review window on the calling thread until the process is asked to quit.

    False if this process already has one open, or if another process does -- in the
    second case that one is raised instead of a second window being built, see
    `_hand_over_to_running_window`.

    "Until it closes" is no longer what this does: closing the window hides it and the
    loop keeps running, so this returns only on `request_close()` (nothing in the UI calls
    it any more) or when the process is killed. That is the point -- the next F2 shows a
    window that is already built.
    """
    if not _open.acquire(blocking=False):
        log.info("the review window is already open")
        return False
    try:
        if _hand_over_to_running_window():
            return False
        # From here on this process *is* the review window, and says so to anything that
        # asks (app.py's F2, a second `ptt review`) for as long as it lives -- see
        # winapi.claim_mutex for why the handle is never closed. Claimed here rather than
        # after `_build()` deliberately: the interesting couple of seconds are the ones
        # before the window exists, and a process that announced itself only once it was
        # ready would be invisible during exactly the stretch somebody is waiting through.
        W.claim_mutex(cfg.REVIEW_MUTEX_NAME)
        _close_requested.clear()
        _Review().run()
    finally:
        _open.release()
    return True


def _hand_over_to_running_window() -> bool:
    """True if another review process is already there, so this one has nothing to do --
    raising that window if it can be reached.

    Now that the window outlives being closed, a second `ptt review` would leave two
    processes fighting over one command port and one window title, with the hidden one
    unreachable. So the question is asked first.

    **It is asked of a kernel object, not of the port, and that is where the seconds
    went.** "Nobody there" is the common answer here -- it is what every first open of a
    session gets -- and on this machine a connect to a port nobody is listening on is not
    refused for ~2.01 s (see `winapi.mutex_exists`). This function ran inside the freshly
    spawned process, so that wait sat between the click and the window on every cold
    open, invisible in the logs because it happened before anything was set up to write
    one. The mutex answers the same question in 1.5 us.

    A mutex that exists with nothing answering the port is a process that is still
    starting up (it claims the mutex before it binds), or one that is wedged. Neither is
    fixed by building a second window, so both hand over.
    """
    if not W.mutex_exists(cfg.REVIEW_MUTEX_NAME):
        return False
    response = reviewipc.send_command(
        "show", host=cfg.REVIEW_IPC_HOST, port=cfg.REVIEW_UI_PORT,
        timeout=cfg.REVIEW_UI_TIMEOUT_SEC)
    if response is None:
        log.info("another review process is running but did not answer -- it is probably "
                 "still starting up; not opening a second window")
    else:
        log.info("a review window is already running; raised it instead of opening a "
                 "second")
    return True


class _Review:
    def __init__(self) -> None:
        self._data_dir = Path(cfg.DATA_DIR)
        # Another engine's transcripts of these same recordings, as a pane each -- see
        # external.py. Re-read by `_reload`, so Rescan picks up a file dropped in while
        # the window was open, which matters because this window is never closed.
        self._external_dir = Path(cfg.EXTERNAL_DIR)
        self._external: dict[str, dict[str, external.Entry]] = {}
        # The benchmark files are the whole of `_external`; a recording's own live
        # companions come out of its record instead and are folded in by `build_answers`,
        # which is also where a benchmark file of the same name as a live engine gets its
        # `(bench)` suffix. Nothing reads `_external` for a pane any more -- everything
        # goes through `_answers`.
        self._rows: list[tuple[archive.Entry, str]] = []
        self._visible: list[tuple[archive.Entry, str]] = []
        # What the last directory scan saw (stem -> archive.Signature), and the loaded
        # rows keyed the same way. Between them they are how this window decides what to
        # re-read: a show used to call `list_entries` again -- 223 ms parsing 9.8 MB of
        # records to discover that nothing had changed -- and now costs one `os.scandir`
        # (measured 1.2 ms over 557 recordings) plus a read of whatever actually moved.
        # A dict because the unit of change is one recording.
        self._signature: dict[str, tuple] = {}
        self._by_stem: dict[str, tuple[archive.Entry, str]] = {}
        # The tail of the archive, still being read -- see _Backfill.
        self._backfill: _Backfill | None = None
        self._backfill_thread: threading.Thread | None = None
        # Set when something (a dictation pushed over from app.py) has to be folded in at
        # a moment when the table cannot be touched. `_poll_rows` does it when it can.
        self._rows_stale = False
        self._query = ""
        self._selected: archive.Entry | None = None
        # Its row in `_visible`, so a saved rating can repaint that row's own cell.
        self._selected_index: int | None = None
        self._selected_audio: np.ndarray | None = None
        # Whether the selected recording still has a file in the raw-capture ring -- see
        # _refresh_raw_capture_option. Most stems have none (raw_capture_keep defaults to
        # a small ring), so this is False far more often than True.
        self._raw_capture_available = False
        # Every answer for the selected recording, in screen order, and the same list
        # keyed for lookup -- see `build_answers`. The rows of the answers table, what A
        # and B name, and what every pane reads. Rebuilt per selection and after every
        # Run; the record it was built from is kept beside it because the row menu and the
        # settings column need the underlying decode.
        # The theme that makes a chosen A/B cell readable -- built with the window, so it
        # is None until then and every use is guarded (the tests never build one).
        self._ab_theme = None
        # Half the split, in pixels, kept by `_relayout` -- the panes cannot measure
        # themselves on the frame they are filled.
        self._pane_px = 0
        # Makes the selected row in the dictations list readable -- see the theme itself.
        self._row_theme = None
        self._answers: list[Answer] = []
        self._by_key: dict[str, Answer] = {}
        self._record: dict | None = None
        # What the two panes are pointed at -- an answer key each.
        self._left = WINNER
        self._right = WINNER
        # The winner, live: the buffer the winner pane edits. State rather than "whatever
        # is in the widget" because the same text is shown by two widgets, one per pane,
        # and only ever one at a time.
        self._winner = ""
        # What is actually on file for it (the record's `correction`) and which answer it
        # was taken from (`winner_from`). Cached rather than re-read because the "unsaved"
        # indicator and the edit counts are recomputed on every keystroke, and
        # `archive.entry_correction` stats a legacy sidecar. Every write goes through
        # `_after_winner_write`, which refreshes both and the `Entry` they came from.
        self._winner_saved: str | None = None
        self._winner_from: dict | None = None
        # (popup window, item-handler registry) per decode row -- see _build_run_menu.
        # Neither is a child of the row, so neither goes when the runs table is rebuilt,
        # and the runs table is rebuilt on every selection.
        self._run_menus: list[tuple] = []
        # What the Cleanup tab's Source box is a copy of, in words -- see
        # `set_cleanup_source`. Empty means it did not come from a recording.
        self._llm_from = ""
        self._engine = None  # asr.Engine, constructed lazily on the first Run
        # The other recognisers, one per name, constructed lazily on the first Run that
        # asks for one and then kept for the life of the process -- the same bargain the
        # Whisper engine above makes, at a twentieth of the memory.
        self._companion_engines: dict[str, object] = {}
        # An in-flight Run. The decode happens off the render thread so the window keeps
        # painting a progress bar; `_run` is the only thing the two threads share, and the
        # worker never touches Dear PyGui. See `_run_worker`/`_poll_run`.
        self._run: _Run | None = None
        self._run_thread: threading.Thread | None = None
        self._rtf_samples: list[float] | None = None
        # The viewport's own window, its original window procedure and the ctypes
        # trampoline that replaced it -- see _install_close_hook. The trampoline is held
        # here for its lifetime on purpose: Windows keeps a raw pointer to it, so letting
        # it be garbage collected would crash the process on the next message.
        self._hwnd = 0
        self._prev_wndproc = 0
        self._wndproc = None
        self._hidden = False
        # Show/hide requests from app.py, put here by reviewipc's accept thread and acted
        # on by the render thread -- the only one that may touch Dear PyGui. A
        # (command, payload) pair since 2026-09-07: F2's armed target rides along on the
        # show, and plain data on a queue is exactly as thread-safe as a bare string was.
        self._commands: "queue.SimpleQueue[tuple[str, dict]]" = queue.SimpleQueue()
        # What Apply would paste over, as last described by the app (see
        # `_absorb_payload`), and why there is nothing when there is nothing.
        self._apply_target: ApplyTarget | None = None
        self._apply_reason = ""
        self._ui_server = None  # reviewipc.Server for those commands
        # Filled in by run(), after the process is DPI aware -- see micui.py for why.
        self._scale = 1.0
        self._dpg = None
        self._tight = None  # theme: zero item spacing, for the diff's coloured runs
        # --- the experimental Cleanup tab. Its model is a child llama-server, started on
        # entering the tab and stopped on leaving it or hiding the window: see llmclean.
        self._llm_models_dir = Path(settings.effective_llm_models_dir()[0])
        self._llm = llmclean.LlmServer(
            models_dir=self._llm_models_dir,
            llamacpp_dir=settings.effective_llamacpp_dir()[0])
        self._llm_model: str | None = None
        self._llm_tab_active = False
        self._llm_source = ""
        self._llm_output = ""
        self._llm_mode = _MODE_FIX
        # The findings of the last Flag run, kept apart from `_llm_output` because they
        # are two views of one answer: the list is what Copy copies, the spans are what
        # the highlighted view draws.
        self._llm_findings: list = []
        self._llm_job: _LlmJob | None = None
        self._llm_thread: threading.Thread | None = None
        # Set when a hide arrives while a job is in flight -- the server is stopped on the
        # poll after it finishes instead, so the worker fails in no new way.
        self._llm_stop_pending = False

    # ------------------------------------------------------------------ lifecycle
    def run(self) -> None:
        import dearpygui.dearpygui as dpg  # lazy: nothing may touch dpg before this

        watch = _Stopwatch()
        # Everything before this line -- uv's trampoline, the interpreter and 0.42 s of
        # imports on this machine (sounddevice 0.16 s, numpy 0.07 s, av 0.04 s) -- is
        # invisible from in here except by asking Windows when the process was created.
        # On the open that has to spawn a process it is most of the wait, so it belongs
        # on the same line as the phases it dwarfs.
        startup_ms = _process_age_ms()
        W.set_dpi_aware()
        self._scale = W.system_dpi() / 96.0
        self._dpg = dpg
        dpg.create_context()
        watch.mark("dpg context")
        try:
            self._first_load()
            watch.mark("index")
            self._build()
            watch.mark("build")
            self._start_command_server()
            first_frame = True
            while dpg.is_dearpygui_running() and not _close_requested.is_set():
                self._drain_commands()
                self._poll_rows()
                self._poll_backfill()
                self._poll_run()
                self._poll_llm()
                dpg.render_dearpygui_frame()
                if first_frame:
                    # The one measurement somebody waiting for this window would
                    # recognise: everything from the process being created to the first
                    # painted frame, split by phase. The font atlas and the GL context
                    # are built inside `show_viewport`/this frame rather than by
                    # `setup_dearpygui`, so they land in "build" and "first frame" --
                    # which is exactly why the split is logged rather than a total.
                    first_frame = False
                    watch.mark("first frame")
                    age = _process_age_ms()
                    since = (f"{age:.0f} ms after this process was created"
                             if age is not None else f"in {watch.total_ms:.0f} ms")
                    before = ("" if startup_ms is None
                              else f"interpreter + imports {startup_ms:.0f}ms, ")
                    log.info("review window ready %s -- %s%s",
                             since, before, watch.line())
                if self._hidden:
                    # Nothing to animate and nobody looking: back off from vsync to a
                    # tick that still answers a show command promptly. Hidden frames cost
                    # no measurable CPU either way (see the module docstring), so this is
                    # about not spinning, not about a measured saving.
                    time.sleep(cfg.REVIEW_HIDDEN_TICK_MS / 1000)
        finally:
            if self._backfill is not None:
                self._backfill.cancelled = True
            if self._ui_server is not None:
                self._ui_server.close()
            self._llm_stop_pending = False
            self._llm.stop()
            self._restore_wndproc()
            sd.stop()
            dpg.destroy_context()
            self._dpg = None
            log.info("review window closed")

    # ------------------------------------------------------------------ show / hide
    def _install_close_hook(self) -> None:
        """Make the title bar's X hide this window instead of ending the process.

        Dear PyGui owns the viewport's window and offers no cancellable close callback
        (`set_exit_callback` fires while it is already going down), so the window
        procedure is subclassed: WM_CLOSE is answered here and everything else is chained
        straight through to Dear PyGui's own procedure via `CallWindowProcA` -- never
        `DefWindowProcA`, which would skip it entirely and break the window.

        **The A forms, and this is load-bearing rather than arbitrary.** Dear PyGui's
        viewport window is an ANSI window, and `SetWindowLongPtrW` on one does not just
        install a procedure -- it converts the window to Unicode, after which Windows
        stops translating WM_CHAR for it the way Dear PyGui expects. That is what broke
        typing Russian into "My text": "Привет" arrived in the box as "Ïðèâåò", the cp1251
        bytes read back as Latin-1 codepoints. `SetWindowLongPtrA` leaves the window as it
        found it and the characters intact. See `winapi.py`'s note above the bindings for
        the four-way comparison behind that (comctl32's `SetWindowSubclass` is broken the
        same way, for the same reason -- it uses the W form internally).

        `disable_close=True` on the viewport is the belt to this pair of braces: if the
        subclass ever fails to install (no window found by title, an API that refuses),
        the X does nothing at all rather than killing a process `app.py` expects to keep
        talking to.

        The WM_CLOSE handler only *queues* the hide. It runs on the render thread, inside
        `render_dearpygui_frame`, i.e. in the middle of Dear PyGui's own frame -- so it
        gets out of the way and lets the loop act on it a moment later, the same
        stash-then-act split the command server uses for the same reason.
        """
        self._hwnd = _find_own_window()
        if not self._hwnd:
            log.warning("could not find the review window by title; the close button "
                        "will do nothing (disable_close) instead of hiding it")
            return

        @W.WNDPROC
        def _proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == W.WM_CLOSE:
                self._commands.put(("hide", {}))
                return 0
            return W.CallWindowProcA(self._prev_wndproc, hwnd, msg, wparam, lparam)

        self._wndproc = _proc  # must outlive the window: Windows holds a raw pointer
        self._prev_wndproc = W.SetWindowLongPtrA(
            self._hwnd, W.GWLP_WNDPROC, ctypes.cast(_proc, ctypes.c_void_p).value)
        if not self._prev_wndproc:
            log.warning("subclassing the review window failed; the close button will do "
                        "nothing (disable_close) instead of hiding it")
            self._wndproc = None

    def _restore_wndproc(self) -> None:
        """Put Dear PyGui's own window procedure back before the context is destroyed --
        otherwise the trampoline outlives what it chains to."""
        if self._hwnd and self._prev_wndproc:
            W.SetWindowLongPtrA(self._hwnd, W.GWLP_WNDPROC, self._prev_wndproc)
        self._prev_wndproc = 0
        self._wndproc = None

    def _start_command_server(self) -> None:
        """Listen for app.py's show/hide commands (reviewipc.serve_commands).

        Non-fatal if the port cannot be bound: the window still works, F2 just cannot
        reach it and will spawn a new process instead -- the same shape of degradation as
        the decode channel's own bind failure in app.py.
        """
        try:
            self._ui_server = reviewipc.serve_commands(
                self._on_command, cfg.REVIEW_IPC_HOST, cfg.REVIEW_UI_PORT)
        except OSError as exc:
            log.warning("review-ui: could not listen on %s:%d (%s) -- F2 will spawn a "
                        "new window instead of raising this one",
                        cfg.REVIEW_IPC_HOST, cfg.REVIEW_UI_PORT, exc)

    def _on_command(self, command: str, payload: dict) -> dict:
        """reviewipc's accept thread, so it touches nothing but the queue: Dear PyGui is
        single-threaded and the render loop is the only place the window may be shown,
        hidden or repopulated.

        The payload (F2's armed target) goes on the queue with the command rather than
        being read here, for exactly that reason -- absorbing it repaints two widgets.
        """
        self._commands.put((command, payload))
        return {"ok": True}

    def _drain_commands(self) -> None:
        while True:
            try:
                command, payload = self._commands.get_nowait()
            except queue.Empty:
                return
            if command == "hide":
                self._hide()
            elif command == "show":
                self._absorb_payload(payload)
                self._show()
            elif command == "cleanup":
                # "show, switch to the Cleanup tab, and bring the selected recording's
                # transcript with you" -- the tray item's whole point.
                self._absorb_payload(payload)
                self._show()
                text = (archive.entry_text(self._selected) if self._selected is not None
                        else self._llm_source)
                self.set_cleanup_source(text)
            elif command == "archived":
                self._on_archived(payload)
            elif command == "toggle":
                if self._is_in_front():
                    # A toggle that hides deliberately ignores the payload: this window
                    # being in front is *why* the app could not arm anything (its
                    # keystrokes would have landed here), so the "not armed" that comes
                    # with it says nothing about the target and must not clear it.
                    self._hide()
                else:
                    self._absorb_payload(payload)
                    self._show()
            else:
                log.warning("ignoring unknown review command %r", command)

    def _absorb_payload(self, payload: dict) -> None:
        """Take an armed target off a show command, if it carries one."""
        read = apply_target_from_payload(payload or {})
        if read is None:
            return  # says nothing about a target; leave what we knew
        self._apply_target, self._apply_reason = read
        if self._apply_target is not None:
            log.info("review: Apply armed on %r (%d chars, %s)",
                     self._apply_target.title, self._apply_target.chars,
                     self._apply_target.stem)
        else:
            log.info("review: Apply not armed (%s)", self._apply_reason or "no reason")
        self._refresh_apply()

    def _is_in_front(self) -> bool:
        """Visible *and* the foreground window. F2 is a toggle, and a window sitting
        behind the editor being corrected is one to raise, not one to hide."""
        return bool(
            self._hwnd and not self._hidden and W.IsWindowVisible(self._hwnd)
            and W.GetForegroundWindow() == self._hwnd
        )

    def _hide(self) -> None:
        if not self._hwnd:
            return
        sd.stop()  # nothing should keep playing to a window nobody can see
        W.ShowWindow(self._hwnd, W.SW_HIDE)
        self._hidden = True
        # Hiding is what the X, Escape and the Hide button all do, so this is the one
        # place that reliably means "nobody is looking": drop the language model rather
        # than hold gigabytes of VRAM for it.
        self._llm_shutdown("window hidden")
        log.info("review window hidden; the process stays alive for the next F2")

    def _show(self) -> None:
        if not self._hwnd:
            return
        W.ShowWindow(self._hwnd, W.SW_RESTORE if W.IsIconic(self._hwnd) else W.SW_SHOW)
        # paste.activate rather than a bare SetForegroundWindow: this process is not the
        # foreground one when F2 is pressed (whatever was being corrected is), and
        # Windows refuses the plain call in exactly that case -- it flashes the taskbar
        # button instead, which is exactly what this window did until 2026-09-04, because
        # the attach-to-the-input-queue dance in paste.activate was attaching the wrong
        # queue for a target of our own. See paste.activate for the measurement. A short
        # timeout because this runs on the render thread: the window is visible either
        # way, and waiting seconds to find out whether it also took focus would freeze
        # it.
        if not paste.activate(self._hwnd, timeout=_ACTIVATE_TIMEOUT_SEC):
            log.info("the review window was shown but did not take the foreground")
        self._hidden = False
        self._show_newest()

    def _show_newest(self) -> None:
        """Rescan and select the newest recording on every show.

        That is what F2 is for: the dictation that just came out wrong is the one to
        repair, and it did not exist when this window was last on screen. The search box
        is cleared first, or a filter left from an earlier session would decide what
        "newest" means.

        Skipped while a decode is in flight -- re-selecting would pull the settings, the
        panes and the editable text out from under a Run that is still writing to them,
        and so is the scroll reset with it: yanking the viewport away from a running Run
        is the same surprise for the same reason.
        """
        if self._run is not None and not self._run.done:
            log.info("review window shown mid-decode; keeping the current selection")
            return
        watch = _Stopwatch()
        self._query = ""
        self._dpg.set_value(_SEARCH, "")
        refreshed = self._refresh_rows()
        watch.mark("refresh")
        # Repainted when the rows moved, and when clearing the search box above has just
        # widened what is visible. Neither: the table on screen is already the right one,
        # and rebuilding hundreds of rows to redraw them identically is the cost this
        # window was paying on every single F2.
        if refreshed or len(self._visible) != len(self._rows):
            self._apply_filter()
            self._populate_table()
        watch.mark("table")
        self._select_newest()
        # And put every scroll back to the top. This window is hidden and reused rather
        # than rebuilt, so Dear PyGui still has last time's scroll offsets -- which meant
        # F2 opened onto the middle of the settings panel with the recordings table
        # scrolled past its own first row, the one row F2 exists to reach. Selecting the
        # newest recording is not visible if the viewport is not looking at it.
        self._scroll_to_top()
        watch.mark("select")
        log.info("review: shown in %.0f ms -- %s", watch.total_ms, watch.line())

    def _select_newest(self) -> None:
        """Select the newest recording, if the filtered list has one.

        One method rather than the same two lines in `_build` and `_show_newest`, because
        the two have to agree: the index is newest first (`archive.stems_newest_first`),
        and a window that selected nothing on one of those paths is the bug this exists
        to stop coming back.
        """
        if self._visible:
            self._select(0)

    def _scroll_to_top(self) -> None:
        for tag in (_MAIN, _TABLE_HOST, _RUNS_HOST):
            if self._dpg.does_item_exist(tag):
                self._dpg.set_y_scroll(tag, 0.0)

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

    def _build(self) -> None:
        dpg = self._dpg
        icon = cfg.ICON_IDLE if Path(cfg.ICON_IDLE).is_file() else ""
        dpg.create_viewport(
            title=WINDOW_TITLE,
            # Taller than the 760 the table-only window needed: the runs table, the diff
            # pane and the settings panel all sit below the recordings list now. The
            # primary window scrolls, so a shorter display loses nothing but the scroll.
            width=int(1380 * self._scale), height=int(940 * self._scale),
            min_width=900, min_height=520, small_icon=icon, large_icon=icon,
            # The X must not end the process: this window is hidden and reused, not
            # rebuilt per open. See _install_close_hook, which turns the X into a hide;
            # this flag is what happens if that subclass ever fails to install.
            disable_close=True,
        )
        dpg.setup_dearpygui()
        self._load_font()
        with dpg.theme() as self._row_theme:
            with dpg.theme_component(dpg.mvAll):
                # The list is paged with the arrow keys, so which row is selected has to
                # be readable at a glance and from the far side of the window. The stock
                # Header colour sits a few values off the row background -- fine for a
                # row you have just clicked, invisible for one the keyboard moved to.
                dpg.add_theme_color(dpg.mvThemeCol_Header, (29, 151, 236, 110))
                dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, (29, 151, 236, 70))
                dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, (29, 151, 236, 150))
        with dpg.theme() as self._ab_theme:
            with dpg.theme_component(dpg.mvAll):
                # A selectable's "on" state is `mvThemeCol_Header`, whose default here
                # sits a few values off the row background -- fine for a row you have
                # just clicked, useless for a mark you are meant to read across a table.
                # A and B are the only state in this window with no other indication of
                # themselves, so they get a colour that cannot be mistaken for striping.
                dpg.add_theme_color(dpg.mvThemeCol_Header, (29, 151, 236, 190))
                dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, (29, 151, 236, 110))
                dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, (29, 151, 236, 220))
        with dpg.theme() as self._tight:
            with dpg.theme_component(dpg.mvAll):
                # The diff draws one add_text per coloured run, and the spacing between
                # them has to be zero or every colour change opens a gap in the middle of
                # a sentence. The gap between *tokens* is a real space inside the string
                # (see textdiff.tokenize), not layout.
                dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 0, 0)

        with dpg.window(tag=_MAIN):
            # A tab bar rather than one long scroll: the Cleanup tab is an experiment
            # with its own model in VRAM and its own lifecycle, and mixing it into the
            # recordings screen would mean loading a language model to look at a table.
            with dpg.tab_bar(tag=_TAB_BAR, callback=self._on_tab_changed):
                with dpg.tab(label="Recordings", tag=_TAB_RECORDINGS):
                    self._build_recordings_tab()
                with dpg.tab(label="Cleanup (experimental)", tag=_TAB_CLEANUP):
                    self._build_cleanup_tab()

        with dpg.handler_registry():
            dpg.add_key_press_handler(dpg.mvKey_Escape, callback=self._on_hide_clicked)
            # Up/Down page through the recordings table, so a comparison made across
            # hundreds of rows does not mean reaching for the mouse on every one. Both go
            # through `_step_selection`, which is where the guards live: the same two keys
            # move the caret inside every text box in this window.
            dpg.add_key_press_handler(dpg.mvKey_Up, callback=self._on_prev_recording)
            dpg.add_key_press_handler(dpg.mvKey_Down, callback=self._on_next_recording)

        dpg.set_primary_window(_MAIN, True)
        # The panes are the one part that should take whatever room is left, and Dear
        # PyGui has no "fill the rest" for a child window inside a table cell -- the cell
        # sizes to its content, so a `height=-1` there collapses. So the height is
        # computed from the viewport and recomputed when it changes.
        try:
            dpg.set_viewport_resize_callback(self._on_viewport_resize)
        except Exception:  # noqa: BLE001 -- an older build, or the fake dpg in tests
            log.debug("no viewport resize callback available")
        dpg.show_viewport()
        self._relayout()
        self._install_close_hook()
        self._set_fields(default_field_values())
        self._populate_table()
        # The newest recording, selected here as well as on every show.
        #
        # **A freshly spawned window never gets a "show".** `App._reach_review` sends the
        # command *first* and spawns only when nothing answers, so the process it starts
        # is not listening yet and the payload is not re-sent (see BACKLOG item 27). The
        # build was therefore the one path that selected nothing, and the very first
        # review window of every run came up with no row lit and both comparison panes
        # empty -- reported as "открылось пустое окно ... как будто бы никакая не
        # выбрана". It was invisible for as long as the window took seconds to appear;
        # making the open fast is what put it in front of somebody.
        #
        # Safe before the first frame: `_populate_table` above has already created the
        # row tags, and the panes' width lookup has a documented fallback for exactly
        # this moment (see `_DIFF_PX_PER_CHAR`).
        self._select_newest()
        # So the Apply line reads "nothing armed -- press F2 ..." from the first frame
        # rather than sitting empty next to two greyed buttons with no explanation.
        # After `_select`, which repaints the panes it talks about.
        self._refresh_apply()

    def _build_recordings_tab(self) -> None:
        """Two columns: the dictations on the left, the one being worked on to the right.

        **The stacked layout this replaced was the whole complaint.** Everything lived in
        one scroll -- search, a nine-column table of every recording, the answers, the
        panes, the settings -- so the list you pick from and the thing you picked were
        never on screen at the same time, and the window opened on a wall of grey text.
        The split is what makes the right-hand side a working surface: the list stays put
        while you page through it with Up/Down, and nothing below the fold moves.
        """
        dpg = self._dpg
        scale = self._scale
        with dpg.group(horizontal=True):
            with dpg.child_window(tag=_LEFT_RAIL, width=int(_RAIL_W * scale), height=-1,
                                  border=False):
                self._build_left_rail()
            with dpg.child_window(tag=_RIGHT_PANE, width=-1, height=-1, border=False):
                self._build_right_pane()

    def _build_left_rail(self) -> None:
        """Search, the legend for the engine letters, and the list itself."""
        dpg = self._dpg
        scale = self._scale
        with dpg.group(horizontal=True):
            dpg.add_input_text(tag=_SEARCH, width=int(200 * scale),
                               hint="Search transcripts",
                               callback=self._on_search_changed)
            dpg.add_button(label="Rescan", callback=self._on_rescan_clicked)
            # "Hide", not "Close": this window is kept alive and reused, and so are
            # Escape and the title bar's X. Nothing in the UI ends the process any more
            # -- it goes when PushToTalk does.
            dpg.add_button(label="Hide", callback=self._on_hide_clicked)
        # The legend for the two letters each row carries. Built once, its count updated
        # per scan: without it `W G` is two letters nobody has been told the meaning of,
        # and the meaning (which engine pasted) is the one thing the column is for.
        with dpg.group(horizontal=True):
            dpg.add_text("", tag=_LIST_COUNT, color=(150, 150, 150))
            dpg.add_text(engine_letter(engines.WHISPER),
                         color=engine_color(engines.WHISPER))
            dpg.add_text("pasted", color=(150, 150, 150))
            dpg.add_text(engine_letter(engines.GIGAAM),
                         color=_dim(engine_color(engines.GIGAAM)))
            dpg.add_text("ran beside it", color=(150, 150, 150))
        with dpg.child_window(tag=_TABLE_HOST, width=-1, height=-1):
            pass

    def _build_right_pane(self) -> None:
        """Everything about the one recording that is selected, top to bottom."""
        dpg = self._dpg
        scale = self._scale
        with dpg.group(horizontal=True):
            dpg.add_text("", tag=_SEL_TIME)
            dpg.add_text("", tag=_SELECTED_LABEL, color=(150, 150, 150))
            dpg.add_button(label="Play", callback=self._on_play_clicked)
            dpg.add_button(label="Stop", callback=self._on_stop_clicked)
            # Rating lives here rather than in a popup over the last dictation: this is
            # the one screen where the recording can be replayed and re-decoded before it
            # is judged. Writes through `archive.write_rating`, the single path.
            dpg.add_text("Rating", color=(150, 150, 150))
            dpg.add_text("", tag=_RATING_LABEL)
            for token, label in RATING_BUTTONS:
                dpg.add_button(label=label, user_data=token,
                               callback=self._on_rating_clicked)

        with dpg.group(horizontal=True):
            dpg.add_text("Answers")
            dpg.add_text("every text this recording has -- compare two, keep one as the "
                         "winner; right-click a row for what else it can do",
                         color=(150, 150, 150))
        with dpg.child_window(tag=_RUNS_HOST, width=-1, height=int(150 * scale)):
            pass

        dpg.add_text("", tag=_DIFF_SUMMARY, color=(150, 150, 150))
        self._build_panes()

        with dpg.group(horizontal=True):
            # One Apply, naming the side it applies -- the canvas's own arrangement, and
            # it still answers the question the per-pane buttons existed for ("which one
            # is being applied"), because the label says B and swapping the sides is one
            # click on the rows above. Keeping an answer stays per pane, where the text
            # is.
            dpg.add_button(label="Apply B -> window", tag=_APPLY_BTN, enabled=False,
                           callback=self._on_apply_clicked, user_data="right")
            dpg.add_button(label="Send B to Cleanup ->",
                           callback=self._on_send_to_cleanup_clicked)
            # The way back: the winner pane is seeded from the record and then overwritten
            # by typing and by the row menu's "take it and edit", and before this existed
            # the only undo was reselecting the recording, which throws the rest of the
            # screen away with it.
            dpg.add_button(label="Revert to what is kept",
                           callback=self._on_revert_winner_clicked)
            dpg.add_text("", tag=_REF_LABEL, color=(150, 150, 150))
        # Its own line, wrapped: the reason Apply is greyed out is a sentence, and on the
        # button row it ran off the right edge of the window -- where a disabled button's
        # explanation is the one thing that must be readable.
        dpg.add_text("", tag=_APPLY_HINT, color=(150, 150, 150),
                     wrap=int(900 * scale))

        # Folded, because it is the *second* thing this window is for. Open it and the
        # panes give up the room; leave it shut and the comparison has the screen.
        with dpg.collapsing_header(label="Try again -- decode this recording once more",
                                   tag=_TRY_AGAIN, default_open=False):
            self._build_settings_panel()
        dpg.add_text("", tag=_STATUS, color=(150, 150, 150),
                     wrap=int(900 * scale))
        dpg.add_text("", tag=_ENGINES_NOTE, color=(150, 150, 150),
                     wrap=int(900 * scale))

    # What the right-hand column spends on everything that is not the panes: the header,
    # the answers table, the summary, the action bar, the fold and the two status lines.
    # Measured off the built window rather than added up from the widgets, because Dear
    # PyGui's own padding between items is part of it.
    _PANE_CHROME = 430
    _PANE_MIN = 140
    # What the table, the two child windows and their borders take between them, so that
    # what is left divides in two as the panes' width. Measured off the built window the
    # same way `_PANE_CHROME` was.
    _SPLIT_CHROME = 118

    def _on_viewport_resize(self, sender=None, app_data=None) -> None:
        self._relayout()

    def _relayout(self) -> None:
        """Give the panes whatever height the window has left."""
        dpg = self._dpg
        if dpg is None or not dpg.does_item_exist(_L_HOST):
            return
        try:
            available = int(dpg.get_viewport_client_height())
        except Exception:  # noqa: BLE001 -- no viewport (tests)
            return
        height = max(int(self._PANE_MIN * self._scale),
                     available - int(self._PANE_CHROME * self._scale))
        for host, mine in ((_L_HOST, _L_MINE), (_R_HOST, _R_MINE)):
            dpg.configure_item(host, height=height)
            dpg.configure_item(mine, height=height - int(16 * self._scale))
        try:
            client = int(dpg.get_viewport_client_width())
        except Exception:  # noqa: BLE001 -- no viewport (tests)
            return
        # Half of what is left after the rail and the padding the table, the two child
        # windows and their borders take between them. Derived rather than measured,
        # because the pane's own rect is 0 until it has been drawn -- one frame too late
        # for the render that fills it.
        pane = (client - int((_RAIL_W + self._SPLIT_CHROME) * self._scale)) // 2
        pane = max(int(self._PANE_MIN * self._scale), pane)
        if pane != self._pane_px:
            self._pane_px = pane
            if self._answers:
                self._render_panes()

    def _build_panes(self) -> None:
        """The two comparison panes, side by side, each with its own source combo.

        A `dpg.table` rather than two child windows in a horizontal group: the table gives
        each pane exactly half the window and keeps them that way when it is resized,
        which a fixed pixel width would not, and lets the divider be dragged.

        Both the coloured-diff group and the editable input are created here, once, and
        shown one at a time -- see the tag block at the top of this file for why the input
        is never recreated per render.
        """
        dpg = self._dpg
        height = int(220 * self._scale)
        with dpg.table(header_row=False, resizable=True,
                       policy=dpg.mvTable_SizingStretchProp):
            # An explicit, equal weight on both columns -- without one, DPG only settles
            # on real proportional widths after the table's first layout pass, and the
            # editable add_input_text(width=-1) inside can resolve to an oversized width
            # on the very first frame: all the text on one long line with a horizontal
            # scrollbar, which reads as "word-wrap is broken" when it is really a layout-
            # timing gap.
            dpg.add_table_column(init_width_or_weight=1)
            dpg.add_table_column(init_width_or_weight=1)
            with dpg.table_row():
                for source_tag, host_tag, diff_tag, mine_tag, side in (
                    (_L_SOURCE, _L_HOST, _L_DIFF, _L_MINE, "left"),
                    (_R_SOURCE, _R_HOST, _R_DIFF, _R_MINE, "right"),
                ):
                    with dpg.group():
                        with dpg.group(horizontal=True):
                            # The combo is a second way of saying what A and B already
                            # say on the rows -- kept because it names what the pane is
                            # showing, which a highlight two tables up does not, and
                            # because it is where the keyboard can reach the choice.
                            dpg.add_combo(tag=source_tag, items=[WINNER],
                                          default_value=WINNER,
                                          width=int(240 * self._scale),
                                          callback=self._on_pane_source_changed,
                                          user_data=side)
                            dpg.add_button(label="Copy", callback=self._on_copy_clicked,
                                           user_data=side)
                            # One click from "this one is better" to it being the kept
                            # answer -- the step the old "-> mine" plus "Save as
                            # Reference" took two of, for what the owner says is the
                            # normal case.
                            dpg.add_button(label="Make winner",
                                           callback=self._on_make_winner_clicked,
                                           user_data=side)
                        with dpg.child_window(tag=host_tag, height=height):
                            dpg.add_input_text(tag=mine_tag, multiline=True, width=-1,
                                               height=height - int(16 * self._scale),
                                               show=False,
                                               callback=self._on_winner_changed,
                                               user_data=side)
                            dpg.add_group(tag=diff_tag)

    def _build_settings_panel(self) -> None:
        """Every `asr.OVERRIDABLE` option, laid out in four rows.

        Deliberately the whole set rather than the two or three that have been
        interesting so far: the point of the window is to find out which one fixes a
        given recording, and a knob that is not on screen cannot be tried.
        """
        dpg = self._dpg
        scale = self._scale
        with dpg.group(horizontal=True):
            dpg.add_text("Preset")
            dpg.add_combo(tag=_F_PRESET, items=[CUSTOM, *presets.NAMES],
                          default_value=CUSTOM, width=int(160 * scale),
                          callback=self._on_preset_changed)
            dpg.add_text("with")
            dpg.add_combo(tag=_RUN_ENGINE, items=list(engines.NAMES),
                          default_value=engines.WHISPER,
                          width=int(130 * scale),
                          callback=self._on_run_engine_changed)
            dpg.add_button(label="Run", callback=self._on_run_clicked)
            dpg.add_progress_bar(tag=_PROGRESS, width=int(260 * scale), overlay="",
                                 show=False)
            dpg.add_text("(decodes the selected recording and appends the result)",
                         color=(150, 150, 150))
        # Said once, where the fields are, rather than left to be inferred from a panel
        # that stops doing anything: GigaAM has no decoding parameters at all, so Run with
        # it selected decodes the same audio again and the grid below is not consulted.
        dpg.add_text("", tag=_RUN_ENGINE_NOTE, color=(150, 150, 150),
                     show=False, wrap=int(1100 * scale))
        with dpg.group(horizontal=True):
            dpg.add_checkbox(tag=_RUN_USE_SHARED,
                             label="use the running PushToTalk's model when available",
                             default_value=True)
        with dpg.group(horizontal=True):
            # Which file supplies the bytes Run hands to Engine.transcribe() -- the
            # archived mp3 (default, always available) or this stem's raw-capture-ring
            # file (lossless, only there when raw_capture_keep hasn't pruned it away yet).
            # Hidden entirely rather than shown-disabled when there is none: see
            # _select/_refresh_raw_capture_option and the module comment on _RUN_USE_RAW.
            dpg.add_checkbox(tag=_RUN_USE_RAW, label="decode from the raw capture instead",
                             show=False)
            dpg.add_text("", tag=_RUN_RAW_HINT, color=(150, 150, 150), show=False)
        with dpg.group(horizontal=True):
            dpg.add_input_text(tag=_F_LANGUAGE, label="language", width=int(60 * scale))
            dpg.add_checkbox(tag=_F_MULTILINGUAL, label="multilingual")
            dpg.add_checkbox(tag=_F_VAD, label="vad_filter")
            dpg.add_input_int(tag=_F_PAD, label="speech_pad_ms", step=50,
                              width=int(120 * scale))
        with dpg.group(horizontal=True):
            dpg.add_checkbox(tag=_F_CONDITION, label="condition_on_previous_text")
            dpg.add_input_text(tag=_F_TEMPERATURE, label="temperature",
                               width=int(200 * scale))
        with dpg.group(horizontal=True):
            dpg.add_combo(tag=_F_BATCH_MODE, label="batch_mode",
                          items=list(settings.VALID_BATCH_MODES), width=int(120 * scale))
            dpg.add_input_int(tag=_F_BATCH_ABOVE, label="batch_above_sec", step=1,
                              width=int(110 * scale))
            dpg.add_input_int(tag=_F_BATCH_SIZE, label="batch_size", step=1,
                              width=int(110 * scale))
        dpg.add_input_text(tag=_F_HOTWORDS, label="hotwords", width=int(700 * scale))
        dpg.add_input_text(tag=_F_PROMPT, label="initial_prompt", width=int(700 * scale),
                           hint="empty = derived from hotwords")

    # ------------------------------------------------------------------ data
    # ------------------------------------------------------------------ the row index
    # Three ways in, and which one a caller wants is the whole of this section:
    #
    #   _first_load()   once, before the window is built: the newest page synchronously,
    #                   the rest on a thread.
    #   _refresh_rows() everything afterwards -- a show, a rating, a decode, a dictation
    #                   pushed over by app.py: one scandir, then a read of what moved.
    #   _reload()       read every record again, now. The Rescan button, and the tests.
    def _first_load(self) -> None:
        """Read enough of the archive to build the window, and start a thread for the
        rest.

        Measured on this machine's own 557 recordings: `archive.list_entries` parses all
        9.8 MB of records in 223 ms with a warm file cache -- more from a cold one, and
        it grows with the archive, which only ever grows -- for a table whose first
        screenful is the only part anybody looks at when the window opens. F2 exists to
        reach the dictation that just happened. So the newest `cfg.REVIEW_FIRST_PAGE` are
        read here, where somebody is waiting for them, and everything older arrives under
        a window that is already usable (`_poll_backfill`).
        """
        watch = _Stopwatch()
        self._signature = archive.scan_stems(self._data_dir)
        watch.mark("scan")
        stems = archive.stems_newest_first(self._signature)
        watch.mark("order")
        page = stems[:cfg.REVIEW_FIRST_PAGE] if cfg.REVIEW_FIRST_PAGE > 0 else stems
        self._by_stem = {}
        self._add_loaded(_load_rows_for(self._data_dir, page))
        watch.mark(f"{len(page)} records")
        self._external = external.load(self._external_dir)
        watch.mark("external")
        log.info("review: %d recordings in %s, %d read up front -- %s",
                 len(stems), self._data_dir, len(page), watch.line())
        self._start_backfill(stems[len(page):])

    def _reload(self) -> None:
        """Re-read every record, synchronously. The Rescan button's own meaning, and the
        escape hatch if a signature ever fails to notice something."""
        self._signature = {}
        self._by_stem = {}
        self._refresh_rows(force=True)

    def _refresh_rows(self, *, force: bool = False) -> bool:
        """Fold in whatever has changed on disk since the last look. True if `_rows`
        moved at all, which is the caller's cue to repaint the table.

        The cheap path is the point: one `os.scandir` answers "has anything changed" for
        the whole archive, and only the records that actually moved are opened. A show
        that finds nothing new costs about a millisecond instead of a fifth of a second,
        which is what makes F2 on an already-built window feel like showing a window.

        `force` re-reads every record instead of only the changed ones. A signature is a
        file's size and mtime, so the one thing it cannot see is a rewrite that changed
        neither -- hence the button.
        """
        watch = _Stopwatch()
        seen = archive.scan_stems(self._data_dir)
        known = self._signature
        self._signature = seen
        # `force` only widens what counts as *changed* -- what has gone is always asked of
        # the real previous scan, or a forced rescan (whose `previous` is empty by
        # construction) would be the one path that could not notice a deletion.
        previous = {} if force else known
        # Cheap (4 ms for one source over this archive) and unconditional: a benchmark
        # file dropped into logs/external while this window was open is picked up by the
        # next show, which is what Rescan promised when this window never closed.
        self._external = external.load(self._external_dir)
        added = [stem for stem in seen if stem not in previous]
        changed = [stem for stem in seen if stem in previous and seen[stem] != previous[stem]]
        gone = [stem for stem in known if stem not in seen]
        if not (added or changed or gone):
            return False
        for stem in gone:
            self._by_stem.pop(stem, None)
        self._add_loaded(_load_rows_for(self._data_dir, added + changed))
        log.info("review: %d new, %d changed, %d gone -- %d rows in %.0f ms",
                 len(added), len(changed), len(gone), len(self._rows), watch.total_ms)
        return True

    def _add_loaded(self, rows: list[tuple], *, append: bool = False) -> int:
        """Put loaded rows into the index. Returns how many of them are *visible* under
        the current search query, which is how many rows were drawn.

        `append` is the backfill's promise that these are older than everything already
        there -- so the rows on screen keep their numbers, their tags and the selection,
        and the new ones go on the end. Everything else rebuilds the order, because a
        record that changed may be anywhere and a new dictation belongs at the top.
        """
        for row in rows:
            self._by_stem[row[0].stem] = row
        if not append:
            order = archive.stems_newest_first(self._by_stem)
            self._rows = [self._by_stem[stem] for stem in order]
            self._apply_filter()
            return len(self._visible)
        before = len(self._visible)
        self._rows.extend(rows)
        self._visible.extend(filter_rows(rows, self._query))
        # The legend counts what is in the list, and the backfill is most of it -- left
        # to the first page it would sit at 60 for the life of the window.
        if self._dpg is not None and self._dpg.does_item_exist(_LIST_COUNT):
            self._dpg.set_value(_LIST_COUNT, self._list_count_text())
        return len(self._visible) - before

    def _apply_filter(self) -> None:
        self._visible = filter_rows(self._rows, self._query)

    # ------------------------------------------------------------------ the backfill
    def _start_backfill(self, stems: list[str]) -> None:
        if not stems:
            return
        self._backfill = _Backfill(stems=list(stems))
        self._backfill_thread = threading.Thread(
            target=self._backfill_worker, args=(self._backfill,),
            name="review-backfill", daemon=True)
        self._backfill_thread.start()

    def _backfill_worker(self, backfill: _Backfill) -> None:
        """The tail of the archive, one record at a time, on a thread of its own.

        It reads files and appends to `backfill`; the only thing it touches on `self` is
        `_data_dir`, which is set once in `__init__` and never reassigned. Never raises
        out of the thread: a backfill that dies costs the older half of the table until
        the next Rescan, and must not take the window with it.

        The `sleep(0)` every batch is a yield, not pacing -- `json.loads` holds the GIL,
        and five hundred records read back to back would make the window it is filling in
        stutter while doing it.
        """
        try:
            for number, stem in enumerate(backfill.stems, start=1):
                if backfill.cancelled:
                    return
                entry = archive.entry_for(self._data_dir, stem)
                if entry is not None:
                    backfill.put((entry, archive.entry_text(entry)))
                if number % cfg.REVIEW_BACKFILL_BATCH == 0:
                    time.sleep(0)
        except Exception:  # noqa: BLE001 -- logged; the window keeps what it has
            log.exception("reading the rest of the archive failed")
        finally:
            backfill.done = True

    def _poll_backfill(self) -> None:
        """Put whatever the backfill has read on screen. Render thread, once per frame,
        and a no-op with nothing in flight.

        A row whose stem is already loaded is dropped rather than appended: a refresh may
        have read that record while it was in the queue, and that copy is the newer one.
        """
        backfill = self._backfill
        if backfill is None:
            return
        rows = [row for row in backfill.take() if row[0].stem not in self._by_stem]
        if rows:
            drawn = self._add_loaded(rows, append=True)
            if drawn:
                if self._dpg.does_item_exist(_TABLE):
                    for index in range(len(self._visible) - drawn, len(self._visible)):
                        entry, text = self._visible[index]
                        self._add_table_row(index, entry, text)
                else:
                    # There was no table to append to -- the window came up on an empty
                    # archive, or on a search that matched none of the first page.
                    self._populate_table()
        if backfill.done:
            self._backfill = None
            self._backfill_thread = None
            log.info("review: the rest of the archive is in -- %d recordings in %.0f ms",
                     backfill.loaded, (time.perf_counter() - backfill.started) * 1000)

    def _poll_rows(self) -> None:
        """Fold in a change that arrived when the table could not be touched.

        Render thread, once per frame. The one thing that defers is a decode in flight,
        for the reason `_show_newest` refuses there: renumbering the rows underneath a
        Run pulls the selection, the panes and the editable text out from under it.
        """
        if not self._rows_stale:
            return
        if self._run is not None and not self._run.done:
            return
        self._rows_stale = False
        self._reload_keeping_selection()

    def _on_archived(self, payload: dict) -> None:
        """app.py has just archived a dictation -- see `App._notify_review`.

        The push is what makes a review window that is *open* show a dictation seconds
        after it was spoken instead of whenever it is next shown. A hidden one would have
        found it at the next show regardless, since every show rescans; either way the
        work is the same incremental refresh, so nothing here has to trust the message
        beyond "look again now".
        """
        stem = payload.get("stem") if isinstance(payload, dict) else None
        log.info("review: told that %s was archived", stem or "a dictation")
        self._rows_stale = True
        self._poll_rows()

    def _reload_keeping_selection(self, *, force: bool = False) -> None:
        stem = self._selected.stem if self._selected is not None else None
        if not self._refresh_rows(force=force):
            return  # nothing moved, so the table on screen is already right
        self._selected_index = None  # rows are about to be renumbered
        self._populate_table()
        if stem is None:
            return
        for index, (entry, _text) in enumerate(self._visible):
            if entry.stem == stem:
                self._select(index)
                return

    # ------------------------------------------------------------------ recordings table
    def _populate_table(self) -> None:
        """The dictations, two lines each: when it was, and what it said.

        Not the nine-column table this replaced. That table answered questions about a
        recording you had not selected yet -- verdict, rating, chars, duration, ASR -- in
        the space where the only question is *which one do I want*, and it was wide enough
        to leave no room beside it for the thing you picked. What survives is the part
        that decides whether a row is worth opening: when, roughly what it said, whether
        something was kept, whether it looks run-on, and which engines answered.
        """
        dpg = self._dpg
        watch = _Stopwatch()
        dpg.delete_item(_TABLE_HOST, children_only=True)
        dpg.set_value(_LIST_COUNT, self._list_count_text())
        if not self._visible:
            message = ("No recordings match." if self._rows
                       else f"No recordings in {self._data_dir}.")
            dpg.add_text(message, parent=_TABLE_HOST, color=(150, 150, 150))
            return
        with dpg.table(parent=_TABLE_HOST, tag=_TABLE, header_row=False,
                       row_background=True, policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column()
            dpg.add_table_column(width_fixed=True,
                                 init_width_or_weight=int(38 * self._scale))
            for index, (entry, text) in enumerate(self._visible):
                self._add_table_row(index, entry, text)
        drawing = watch.total_ms
        if drawing >= _SLOW_TABLE_MS:
            log.info("review: drew %d rows in %.0f ms", len(self._visible), drawing)

    def _list_count_text(self) -> str:
        if self._query and len(self._visible) != len(self._rows):
            return f"{len(self._visible)} of {len(self._rows)} match"
        return f"{len(self._rows)} dictations"

    def _add_table_row(self, index: int, entry: archive.Entry, text: str) -> None:
        """One row of the dictations list.

        Split out of `_populate_table` so the backfill can *append* rows to the table that
        is already on screen rather than rebuilding it -- see `_poll_backfill`. `parent` is
        explicit for that reason; inside `_populate_table`'s own `with` block it names the
        table that was just opened, which is the same thing.

        The clickable part is the top line. A two-line `add_selectable` would make the
        whole block the hover target, but a selectable carries one label in one colour,
        and the time and the preview are deliberately not the same colour -- the preview
        is what you skim and the time is what you aim at.
        """
        dpg = self._dpg
        record = archive.entry_record(entry)
        with dpg.table_row(parent=_TABLE):
            with dpg.group():
                with dpg.group(horizontal=True):
                    # No explicit width: it would win over `span_columns`, and the
                    # highlight would be a box around the time rather than the row --
                    # which reads as "nothing is selected" on a list you page through
                    # with the arrow keys.
                    dpg.add_selectable(label=list_stamp(entry),
                                       tag=self._row_tag(index), span_columns=True,
                                       callback=self._on_row_clicked, user_data=index)
                    if self._row_theme is not None:
                        dpg.bind_item_theme(self._row_tag(index), self._row_theme)
                    dpg.add_text(duration_text(entry), color=(150, 150, 150))
                    flag = flag_text(entry, text)
                    if flag and flag != "—":
                        dpg.add_text(flag, color=(240, 170, 80))
                    dpg.add_text("winner" if archive.entry_correction(entry) else "",
                                 tag=self._winner_badge_tag(index), color=WINNER_COLOR)
                dpg.add_text(preview_text(text, 44), color=(150, 150, 150))
            with dpg.group(horizontal=True):
                for letter, color in engine_marks(record):
                    dpg.add_text(letter, color=color)

    @staticmethod
    def _winner_badge_tag(index: int) -> str:
        return f"review_row_winner_{index}"

    @staticmethod
    def _row_tag(index: int) -> str:
        return f"review_row_{index}"

    # There is no Rating or Verdict cell in the rail any more. Both were columns of the
    # nine-column table this replaced; a rating is a judgement about a recording you are
    # looking at, not something to scan a list for, and the verdict became the winner
    # badge above -- which says the same thing in the vocabulary the rest of the window
    # now uses.

    @staticmethod
    def _run_row_tag(index: int) -> str:
        return f"review_run_row_{index}"

    def _highlight_row(self, index: int) -> None:
        """Light up row `index` and clear whichever row was lit before it.

        A `dpg.add_selectable` owns its highlight: clicking one sets it and nothing ever
        unsets it, so two clicked rows both stayed lit -- and a selection made in code
        (F2's "select the newest") showed no highlight at all, which read as "it did not
        select anything". Reads `self._selected_index`, so it has to run before the caller
        moves that on.
        """
        dpg = self._dpg
        for row in {self._selected_index, index} - {None}:
            tag = self._row_tag(row)
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, row == index)

    def _select(self, index: int) -> None:
        dpg = self._dpg
        entry, text = self._visible[index]
        self._highlight_row(index)  # before _selected_index moves off the old row
        self._selected = entry
        self._selected_index = index
        self._selected_audio = None  # decoded lazily by Play / Run
        dpg.set_value(_SEL_TIME, header_time(entry))
        dpg.set_value(_RATING_LABEL, rating_text(entry))
        # The winner starts as whatever is on file, and **empty** when nothing has been
        # kept -- deliberately not seeded from the transcript. Seeding it is what made the
        # old "My text" read as an editable copy of the transcript; the winner is a
        # decision somebody made, and having made none is a state worth showing rather
        # than hiding behind a pre-filled box.
        self._winner_saved = archive.entry_correction(entry)
        self._winner = self._winner_saved or ""
        dpg.set_value(_STATUS, "")
        self._refresh_raw_capture_option()
        # After the winner fields: `_populate_answers` marks the row it was taken from,
        # and `_load_answers` reads `winner_from` off the same record it builds from.
        self._load_answers(reset_panes=True)
        self._set_winner_status()

    # Every text box in this window. An arrow key inside one of them is a caret move, and
    # "which widget has the keyboard right now" is the only thing that can tell that apart
    # from an arrow key meant for the recordings table. The settings panel's own fields
    # (FIELD_TAGS) are added to this at the point of use rather than listed twice.
    _TEXT_INPUTS = (_SEARCH, _L_MINE, _R_MINE, _C_SOURCE, _C_PROMPT, _C_FLAG_PROMPT)

    def _typing(self) -> bool:
        """Whether a text box currently has the keyboard.

        "Cannot tell" answers False on purpose: that is the fake dpg in the tests and any
        build without `is_item_focused`, and a paging key that never works is a worse
        failure than one that occasionally moves the selection while typing -- the
        selection is one keystroke to put back, and nothing is written by moving it.
        """
        dpg = self._dpg
        focused = getattr(dpg, "is_item_focused", None)
        if focused is None:
            return False
        for tag in (*self._TEXT_INPUTS, *FIELD_TAGS.values()):
            try:
                if dpg.does_item_exist(tag) and focused(tag):
                    return True
            except Exception:  # noqa: BLE001 -- an item that cannot answer is not focused
                continue
        return False

    def _step_selection(self, delta: int) -> None:
        """Move the recordings selection `delta` rows down the filtered list.

        Refused while a Run is in flight, for the reason `_show_newest` refuses there:
        re-selecting pulls the settings, the panes and the editable text out from under a
        decode that is still writing to them. Refused on the Cleanup tab, which has its
        own screen and no recordings list on it, and while a text box has the keyboard.
        """
        if self._dpg is None or not self._visible:
            return
        if self._llm_tab_active or self._typing():
            return
        if self._run is not None and not self._run.done:
            self._dpg.set_value(
                _STATUS, "a decode is running -- the selection is left where it is")
            return
        current = self._selected_index
        index = (0 if current is None
                 else max(0, min(len(self._visible) - 1, current + delta)))
        if index == current:
            return
        self._select(index)
        self._scroll_row_into_view(index)

    def _scroll_row_into_view(self, index: int) -> None:
        """Scroll the recordings table the least amount that puts row `index` on screen.

        Dear PyGui has no "scroll this item into view", so the row's position is worked
        out from the container: content height is `y_scroll_max + visible height`, and the
        rows are uniform, so one row is that over the row count plus the header. That is a
        derived height rather than a measured one -- good to a pixel or two, which is all
        this needs, since the only thing riding on it is whether a row that was already
        visible stays put (it does: both branches are skipped) and a row that was not
        comes just inside the edge.
        """
        dpg = self._dpg
        rows = len(self._visible)
        try:
            visible = dpg.get_item_rect_size(_TABLE_HOST)[1]
            limit = dpg.get_y_scroll_max(_TABLE_HOST)
            current = dpg.get_y_scroll(_TABLE_HOST)
        except Exception:  # noqa: BLE001 -- no layout yet, or the fake dpg in tests
            return
        if not rows or visible <= 0 or limit <= 0:
            return
        row_height = (limit + visible) / (rows + 1)  # + the header row
        top = row_height * (index + 1)
        if top < current:
            dpg.set_y_scroll(_TABLE_HOST, max(0.0, top))
        elif top + row_height > current + visible:
            dpg.set_y_scroll(_TABLE_HOST, min(limit, top + row_height - visible))

    def _set_winner_status(self) -> None:
        """Repaint the one line that says whether the winner pane is what is on file.
        Called from everywhere the buffer or the saved winner can move -- selection,
        typing, "make winner", a revert -- because an indicator that is only sometimes
        right is worse than none."""
        self._dpg.set_value(_REF_LABEL,
                            winner_status(self._winner, self._winner_saved))

    def _after_winner_write(self, origin: Answer | None = None) -> None:
        """Repaint exactly what keeping a winner changed, and nothing else.

        Not `_reload_keeping_selection()`: that rebuilds a table of hundreds of rows and
        goes back through `_select`, which would throw the winner buffer away. What
        actually moved is this recording's `correction` and `winner_from`, so: the
        `Entry`'s cached record (a snapshot taken when the row was loaded, so
        `entry_correction` on the old object would keep answering with the pre-write
        value), the "kept" note on every answer row (the previous origin loses it as the
        new one gains it), the winner badge on this recording's row in the rail, the
        header line, the indicator, and any pane showing the winner.
        """
        dpg = self._dpg
        self._refresh_selected_entry()
        self._winner_saved = (None if self._selected is None
                              else archive.entry_correction(self._selected))
        self._winner_from = archive.read_winner_from(
            None if self._selected is None
            else archive.entry_record(self._selected))
        self._paint_kept_marks()
        self._refresh_winner_row()
        if self._selected is not None:
            self._paint_header()
            if self._selected_index is not None:
                tag = self._winner_badge_tag(self._selected_index)
                if dpg.does_item_exist(tag):
                    dpg.set_value(tag, "winner" if self._winner_saved else "")
            log.info("review: the winner for %s is now %s (%d chars)",
                     self._selected.stem,
                     answer_caption(origin) if origin is not None else "an edit",
                     len(self._winner_saved or ""))
        self._render_panes()

    def _paint_kept_marks(self) -> None:
        """Repaint the Notes cell on every answer row from the record's own provenance.

        One cell per row rather than a table rebuild, for the reason `_after_winner_write`
        gives: rebuilding takes the A/B selection and the scroll with it.
        """
        dpg = self._dpg
        kept = kept_from(self._answers, self._winner_saved, self._winner_from)
        keys = self._varying_keys()
        for row, answer in enumerate(self._answers):
            tag = self._cell_tag("note", row)
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, note_text(answer, keys, answer.key in kept))

    def _refresh_selected_entry(self) -> None:
        """Re-read the selected recording's `Entry` in place, so its cached record
        reflects a write just made through `archive`.

        `archive.entry_for` returns a new object; both `_rows` and `_visible` hold the old
        one (`_visible` is a filtered view over the same tuples), so both are repointed,
        or the next `_populate_table` would paint a stale verdict.
        """
        if self._selected is None:
            return
        fresh = archive.entry_for(self._data_dir, self._selected.stem)
        if fresh is None:
            return
        for bucket in (self._rows, self._visible):
            for position, (entry, text) in enumerate(bucket):
                if entry.stem == fresh.stem:
                    bucket[position] = (fresh, text)
        self._selected = fresh

    def _refresh_raw_capture_option(self) -> None:
        """Show or hide the "decode from the raw capture instead" checkbox for whichever
        recording is now selected, and reset it to unchecked -- a new selection must not
        silently inherit "use the raw capture" from whatever the previous one had, since
        most recordings do not have one at all and the checkbox would then be hidden while
        still ticked underneath."""
        dpg = self._dpg
        self._raw_capture_available = self._selected is not None and (
            archive.raw_capture_path_if_exists(
                Path(cfg.RAW_CAPTURE_DIR), self._selected.stem) is not None
        )
        dpg.configure_item(_RUN_USE_RAW, show=self._raw_capture_available)
        dpg.set_value(_RUN_USE_RAW, False)
        dpg.configure_item(
            _RUN_RAW_HINT, show=self._raw_capture_available,
        )
        dpg.set_value(
            _RUN_RAW_HINT,
            "still in the raw-capture ring for this recording" if self._raw_capture_available
            else "",
        )

    # ------------------------------------------------------------------ runs table + diff
    def _load_answers(self, *, reset_panes: bool = False) -> None:
        """Re-read the selected recording's answers and repaint everything that depends
        on them: the answers table, both pane combos, and the comparison itself.

        `reset_panes` on a new selection only. A Run must *not* reset them -- it points
        the right pane at the answer it just produced and leaves the left one wherever the
        comparison was being made from, which is the whole loop: keep the good one on the
        left, keep trying on the right.
        """
        if self._selected is None:
            self._record = None
            self._answers = []
        else:
            # `legacy_record` for an entry that has never been migrated: it rebuilds the
            # one live decode from the sidecars, read-only, so an un-migrated recording
            # shows a row and can be compared against a fresh Run instead of appearing to
            # have no answers at all.
            self._record = (archive.read_record(self._data_dir, self._selected.stem)
                            or archive.legacy_record(self._data_dir, self._selected.stem))
            # From the same record the answers are built from, so the origin can never
            # name an answer this list was not built with.
            self._winner_from = archive.read_winner_from(self._record)
            self._answers = build_answers(
                self._record, winner=self._winner, winner_from=self._winner_from,
                externals=self._external_rows())
        self._by_key = {a.key: a for a in self._answers}
        options = pane_options(self._answers)
        if reset_panes:
            self._left, self._right = default_panes(self._answers)
        else:
            # A decode's key is its position in time order, where appending is always at
            # the end, so an existing key keeps naming the answer it named -- which was
            # not true of the storage order this window used to show (see
            # `in_time_order`). A pane pointed at an answer that is gone anyway must not
            # be left naming a row that is not there.
            self._left = self._left if self._left in options else WINNER
            self._right = self._right if self._right in options else WINNER
        self._populate_answers()
        self._sync_pane_combos(options)
        self._render_panes()
        self._paint_header()

    def _paint_header(self) -> None:
        """The two lines that describe the selection rather than any one answer."""
        dpg = self._dpg
        if self._selected is None:
            dpg.set_value(_SELECTED_LABEL, "")
            dpg.set_value(_ENGINES_NOTE, "")
            return
        dpg.set_value(_SELECTED_LABEL,
                      selected_meta(self._selected, self._record, self._winner_saved))
        dpg.set_value(_ENGINES_NOTE, engines_note(self._record))

    def _external_rows(self) -> list[tuple[str, str, float | None]]:
        """This recording's benchmark answers as `build_answers` wants them.

        The file sources only -- the record's own companions are read straight from it,
        so there is exactly one place a companion comes from and no chance of the same
        engine's live answer arriving down two paths.
        """
        stem = self._stem()
        if not stem:
            return []
        rows = []
        for name in external.source_names(self._external):
            entry = self._external[name].get(stem)
            if entry is not None:
                rows.append((name, entry.text, entry.ms))
        return rows

    def _sync_pane_combos(self, options: list[str]) -> None:
        for tag, value in ((_L_SOURCE, self._left), (_R_SOURCE, self._right)):
            self._dpg.configure_item(tag, items=options)
            self._dpg.set_value(tag, value)

    # A glyph rather than a drawlist: a 3 px rule down the left of a row is a
    # `draw_rectangle` in its own drawing surface in Dear PyGui, which is a whole widget
    # per row for two pixels of colour, and an `add_text` takes the colour directly.
    #
    # **ASCII, and that is a measurement rather than a preference.** The first version
    # used U+258C -- a left half block, exactly the mark the design asks for -- on the
    # reasoning that Segoe UI contains it. It does; the *atlas Dear PyGui builds from it*
    # does not, so every row drew the missing-glyph diamond in the right colour. Visible
    # in the first screenshot of the real window and in nothing before it, which is the
    # whole argument for taking one. `micui.py` reached the same answer independently for
    # the engine cards (`_STRIPE_GLYPH`), so the two files use the same character.
    STRIPE = "|"

    @staticmethod
    def _cell_tag(kind: str, index: int) -> str:
        return f"review_ans_{kind}_{index}"

    def _ab_tag(self, side: str, index: int) -> str:
        return self._cell_tag(side, index)

    def _varying_keys(self) -> list[str]:
        """The settings that actually differ between this recording's own decodes.

        `audio_source` excluded on purpose: `overrides_from_fields` always forces it to
        "raw" here (it is not an editable field at all), so its only way of "varying" is
        against the live decode's "mp3" -- noise, and the same two words the capture
        detail uses for the unrelated question of which *file* supplied the bytes.
        """
        return [k for k in varying_keys(
            [a.decode.get("settings") for a in self._answers if a.decode is not None])
            if k != "audio_source"]

    def _populate_answers(self) -> None:
        """The answers table: one row per answer, A and B picked on it.

        This replaced the decodes table *and* the two pane combos. They were two
        mechanisms for one choice -- the table listed the decodes and the combos chose
        between them, and the combos also carried entries the table had no rows for
        ("My text", "Reference", a benchmark file). Everything is a row now and the row is
        where it is chosen, which is also what makes the comparison legible: the two
        things being diffed are lit in the list they came from.
        """
        dpg = self._dpg
        dpg.delete_item(_RUNS_HOST, children_only=True)
        self._delete_run_menus()
        if not self._answers:
            dpg.add_text("Nothing recorded for this recording.",
                         parent=_RUNS_HOST, color=(150, 150, 150))
            return
        # audio_source excluded on purpose: `overrides_from_fields` always forces it to
        # "raw" here (it is not an editable field at all), so its only way of "varying" is
        # against the live decode's "mp3" -- noise in this column, and the same two words
        # the Capture detail uses for the unrelated question of which *file* supplied the
        # bytes.
        keys = self._varying_keys()
        kept = kept_from(self._answers, self._winner_saved, self._winner_from)
        scale = self._scale
        with dpg.table(parent=_RUNS_HOST, header_row=True, row_background=True,
                       policy=dpg.mvTable_SizingStretchProp, resizable=True):
            dpg.add_table_column(label="A", width_fixed=True,
                                 init_width_or_weight=int(24 * scale))
            dpg.add_table_column(label="B", width_fixed=True,
                                 init_width_or_weight=int(24 * scale))
            dpg.add_table_column(label="", width_fixed=True,
                                 init_width_or_weight=int(12 * scale))
            dpg.add_table_column(label="Text from")
            dpg.add_table_column(label="Role", width_fixed=True,
                                 init_width_or_weight=int(92 * scale))
            dpg.add_table_column(label="Decode", width_fixed=True,
                                 init_width_or_weight=int(64 * scale))
            dpg.add_table_column(label="Chars", width_fixed=True,
                                 init_width_or_weight=int(52 * scale))
            dpg.add_table_column(label="Notes")
            for index, answer in enumerate(self._answers):
                with dpg.table_row():
                    for side, chosen in (("left", self._left), ("right", self._right)):
                        tag = self._ab_tag(side, index)
                        dpg.add_selectable(label="A" if side == "left" else "B",
                                           tag=tag,
                                           default_value=answer.key == chosen,
                                           callback=self._on_ab_clicked,
                                           user_data=(side, index))
                        if self._ab_theme is not None:
                            dpg.bind_item_theme(tag, self._ab_theme)
                    dpg.add_text(self.STRIPE, color=answer.color)
                    # A selectable rather than a plain `add_text`, because a `dpg.popup`
                    # has to hang off a real clickable item -- measured against dearpygui
                    # 2.3.1 rather than assumed: `dpg.popup(parent=<table_row>)` is
                    # refused outright ("Item Handler Registry includes inapplicable
                    # handler: mvClickedHandler"). Not `span_columns=True` any more: the
                    # A and B cells are clickable in their own right now, and a spanning
                    # selectable would sit over both of them.
                    dpg.add_selectable(label=answer_caption(answer),
                                       tag=self._run_row_tag(index),
                                       callback=self._on_answer_row_clicked,
                                       user_data=index)
                    self._build_run_menu(index, answer)
                    dpg.add_text(answer.role or "", color=_ROLE_COLORS.get(
                        answer.role, (150, 150, 150)))
                    dpg.add_text(ms_text(answer.asr_ms))
                    dpg.add_text(str(len(answer.text)),
                                 tag=self._cell_tag("chars", index))
                    # The settings that differ and the "kept" mark share the Notes column
                    # rather than taking two of their own: both are empty on most rows,
                    # and two mostly-empty columns are what made the old table too wide to
                    # sit beside anything.
                    dpg.add_text(note_text(answer, keys, answer.key in kept),
                                 tag=self._cell_tag("note", index),
                                 color=_note_color(answer))

    def _paint_winner_row(self) -> None:
        """Repaint the three cells of the winner's row that move as the buffer does.

        Its own row only: the counts and the character total are functions of a text that
        changes on every keystroke, while every other row is a function of the record,
        which does not. See `_refresh_winner_row` for why the whole table is not rebuilt.
        """
        dpg = self._dpg
        index = self._answer_index(WINNER)
        if index is None:
            return
        answer = self._by_key[WINNER]
        for kind, value in (("note", answer.note),
                            ("chars", str(len(answer.text)))):
            tag = self._cell_tag(kind, index)
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, value)
        tag = self._run_row_tag(index)
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, label=answer_caption(answer))

    def _highlight_ab(self) -> None:
        """Light exactly the two cells A and B name, and unlight the rest.

        A `dpg.add_selectable` owns its highlight -- clicking one sets it and nothing ever
        unsets it -- which is the same trap the recordings table hit in 2026-09-04 and
        the reason that one has `_highlight_row`. Two selections rather than one, so both
        columns are swept.
        """
        dpg = self._dpg
        for index, answer in enumerate(self._answers):
            for side, key in (("left", self._left), ("right", self._right)):
                tag = self._ab_tag(side, index)
                if dpg.does_item_exist(tag):
                    dpg.set_value(tag, answer.key == key)

    def _on_ab_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """Point one pane at the answer on this row.

        Clicking A on the row B already names swaps them rather than showing the same
        text twice: the diff is the point of the screen, and "both sides" is a state you
        can only have asked for by accident from here.
        """
        side, index = user_data
        if not (0 <= index < len(self._answers)):
            return
        key = self._answers[index].key
        other = self._right if side == "left" else self._left
        if key == other:
            if side == "left":
                self._left, self._right = key, self._left
            else:
                self._right, self._left = key, self._right
        elif side == "left":
            self._left = key
        else:
            self._right = key
        self._highlight_ab()
        self._sync_pane_combos(pane_options(self._answers))
        self._render_panes()

    def _build_run_menu(self, index: int, answer: "Answer") -> None:
        """The right-click menu on one answer row.

        The reason it exists: **the winner is usually an answer already on file, not
        something typed.** It came out of the other engine, or out of a Run under other
        settings, and keeping it used to be three deliberate steps (point a pane at it,
        "-> mine", "Save as Reference"). One click here, or one click and an edit, is the
        same write through the same archive functions.

        Built per row and torn down by `_delete_run_menus` on the next
        `_populate_answers` -- *not* by the table's own `delete_item`, for the measured
        reason in the comment at the end of this method. The items are `add_selectable`s
        because that is Dear PyGui's own idiom for a popup menu (see its `demo.py`); the
        leading `add_text` names the row it belongs to, since a popup opens away from the
        row that spawned it and there is otherwise nothing on screen saying which answer
        is about to be written.
        """
        dpg = self._dpg
        row = self._run_row_tag(index)
        with dpg.popup(row, mousebutton=dpg.mvMouseButton_Right) as popup:
            dpg.add_text(answer_caption(answer))
            dpg.add_separator()
            if answer.kind != KIND_WINNER:
                dpg.add_selectable(label="Make this the winner",
                                   callback=self._on_make_winner_row_clicked,
                                   user_data=index)
                dpg.add_selectable(label="Take it and edit",
                                   callback=self._on_take_and_edit_clicked,
                                   user_data=index)
                dpg.add_separator()
            else:
                # The one thing the winner's own row can do that no other row can: keep
                # the edits made in its pane. Without it, keeping an edited buffer meant
                # pointing a pane at the winner first and pressing the pane's own button
                # -- three steps where every other answer takes one.
                dpg.add_selectable(label="Keep these edits",
                                   callback=self._on_keep_edits_clicked,
                                   user_data=index)
                dpg.add_separator()
            dpg.add_selectable(label="Copy text",
                               callback=self._on_copy_answer_clicked, user_data=index)
            dpg.add_selectable(label="Show in the left pane",
                               callback=self._on_show_answer_clicked,
                               user_data=(index, "left"))
            dpg.add_selectable(label="Show in the right pane",
                               callback=self._on_show_answer_clicked,
                               user_data=(index, "right"))
        # `dpg.popup` builds *two* things that are not children of the row: a top-level
        # window (`parent: None` in the item tree, which is also why it is not a fourth
        # cell) and an item-handler registry bound to the row, carrying the clicked
        # handler that shows the window. Measured against dearpygui 2.3.1 rather than
        # assumed: three repopulates of a three-row table went from 3 to 9 registries and
        # from 3 to 9 popup windows, because `delete_item(_RUNS_HOST, children_only=True)`
        # takes neither -- and this table is rebuilt on every selection, in a window that
        # is now never closed. Deleting the popup does take its items with it, but leaves
        # the registry, so both ids are kept and both are deleted next time round.
        self._run_menus.append((popup, dpg.get_item_info(row).get("handlers")))

    def _delete_run_menus(self) -> None:
        """Drop the previous rows' popups and their handler registries. Called from
        `_populate_runs` before it builds new ones -- see `_build_run_menu` for what
        Dear PyGui leaves behind and why this is not free."""
        dpg = self._dpg
        for item in (i for pair in self._run_menus for i in pair):
            if item is not None and dpg.does_item_exist(item):
                dpg.delete_item(item)
        self._run_menus = []

    # ------------------------------------------------------------------ the two panes
    def _stem(self) -> str | None:
        return self._selected.stem if self._selected is not None else None

    def _answer(self, key: str) -> Answer | None:
        return self._by_key.get(key)

    def _answer_index(self, key: str) -> int | None:
        return next((i for i, a in enumerate(self._answers) if a.key == key), None)

    def _pane_text(self, key: str) -> str:
        """Whatever the pane pointed at `key` is showing, as plain text.

        The winner comes from the live buffer rather than from the answer built for it,
        so a pane opposite it re-diffs on every keystroke -- which is what makes the edit
        counts beside the winner move as the words do.
        """
        if key == WINNER:
            return self._winner.strip()
        answer = self._answer(key)
        return answer.text.strip() if answer is not None else ""

    @staticmethod
    def _pane_tags(side: str) -> tuple[str, str, str]:
        """(source combo, coloured-diff group, editable input) for one side."""
        if side == "left":
            return _L_SOURCE, _L_DIFF, _L_MINE
        return _R_SOURCE, _R_DIFF, _R_MINE

    def _pane_label(self, side: str) -> str:
        return self._left if side == "left" else self._right

    def _pane_pixels(self, side: str) -> int:
        """How many pixels wide one pane is, or 0 if nothing can say.

        Asks the pane itself first, because the split is resizable and a fixed column
        would either waste half the width or overflow it -- but **the answer is 0 for the
        whole of the first render**: the panes are filled from `_build`, before Dear PyGui
        has laid anything out, and nothing refilled them afterwards. So the arithmetic
        `_relayout` already does for the height is the fallback, and it is the one that
        answers in practice.
        """
        host = _L_HOST if side == "left" else _R_HOST
        try:
            width = int(self._dpg.get_item_rect_size(host)[0])
        except Exception:  # noqa: BLE001 -- no layout yet, or the fake dpg in tests
            width = 0
        return width or self._pane_px

    def _pane_width_chars(self, side: str) -> int:
        """How many characters fit on one line of that pane."""
        width = self._pane_pixels(side)
        if not width:
            return _DIFF_FALLBACK_CHARS
        # The child window pads both sides and reserves a scrollbar gutter, none of which
        # the text may use.
        usable = width - int(24 * self._scale)
        return max(20, int(usable / (_DIFF_PX_PER_CHAR * self._scale)))

    def _render_panes(self) -> None:
        self._render_summary()
        self._render_pane("left")
        self._render_pane("right")
        self._refresh_apply()

    def _target_alive(self) -> bool:
        """Whether the armed window still exists. Asked of Windows on every refresh
        rather than cached: the whole point of the check is that the window can go away
        while this one sits there hidden."""
        target = self._apply_target
        return bool(target is not None and target.hwnd and W.IsWindow(target.hwnd))

    def _refresh_apply(self) -> None:
        """Repaint the Apply hint and the button's enabled state.

        Always about B: one button, and its label says which side it takes. Cheap enough
        to run on every pane repaint and every keystroke in the winner pane -- one
        `configure_item`, one `set_value` and one `IsWindow`.
        """
        dpg = self._dpg
        if dpg is None or not dpg.does_item_exist(_APPLY_HINT):
            return  # not built yet
        alive = self._target_alive()
        dpg.set_value(_APPLY_HINT, apply_hint(self._apply_target, target_alive=alive,
                                              reason=self._apply_reason))
        text = self._pane_text(self._pane_label("right"))
        blocked = apply_blocked_reason(self._apply_target, text, target_alive=alive)
        dpg.configure_item(_APPLY_BTN, enabled=blocked is None)

    def _pane_ms(self, key: str) -> float | None:
        """How long the thing this pane shows took to decode, when that is on file.

        A decode and a companion each carry their own `asr_ms`, a benchmark file carries
        whatever its own run recorded, and the winner carries nothing -- it is something
        a person decided on, not a decode with a duration.
        """
        answer = self._answer(key)
        return None if answer is None else answer.asr_ms

    def _timing_note(self, left: str, right: str) -> str:
        """`   5.68s -> 1.56s` when either side has a time, otherwise nothing.

        Speed is half of what a comparison against another engine is for, and the
        recordings table's ASR column only ever shows this recording's *live* decode --
        which is not necessarily either of the two things on screen.
        """
        a, b = self._pane_ms(left), self._pane_ms(right)
        if a is None and b is None:
            return ""
        return f"      {ms_text(a)} -> {ms_text(b)}"

    def _pane_caption(self, key: str) -> str:
        answer = self._answer(key)
        return answer_caption(answer) if answer is not None else key

    def _render_summary(self) -> None:
        left, right = self._left, self._right
        if left == right:
            self._dpg.set_value(_DIFF_SUMMARY,
                                f"{self._pane_caption(left)}  --  both sides")
            return
        self._dpg.set_value(
            _DIFF_SUMMARY,
            f"A {self._pane_caption(left)}   ->   B {self._pane_caption(right)}"
            f"      {difference_text(self._pane_text(left), self._pane_text(right))}"
            f"{self._timing_note(left, right)}")

    def _render_pane(self, side: str) -> None:
        """Repaint one half of the split.

        The editable source swaps the input in and the coloured group out; every other
        source does the reverse. Which *half* of the diff a coloured pane draws depends on
        what is opposite it: normally its own side (left keeps the deletions, right the
        insertions), but when the other pane is the editable box -- which cannot be
        coloured at all -- this one draws the whole inline diff, or the deletions would be
        shown nowhere. See `textdiff.side`.
        """
        dpg = self._dpg
        _source, diff_tag, mine_tag = self._pane_tags(side)
        label = self._pane_label(side)
        dpg.delete_item(diff_tag, children_only=True)
        if label == WINNER:
            dpg.set_value(mine_tag, self._winner)
            dpg.show_item(mine_tag)
            return
        dpg.hide_item(mine_tag)
        other = self._pane_label("right" if side == "left" else "left")
        if other == label:
            # Dear PyGui wraps a single `add_text` itself, so this one is given real
            # pixels rather than the character count the coloured diff has to work in.
            dpg.add_text(self._pane_text(label), parent=diff_tag,
                         wrap=max(int(120 * self._scale),
                                  self._pane_pixels(side) - int(44 * self._scale)))
            return
        pieces = textdiff.word_diff(self._pane_text(self._left),
                                    self._pane_text(self._right))
        half = "both" if other == WINNER else side
        width = self._pane_width_chars(side)
        for line in textdiff.wrap(textdiff.side(pieces, half), width):
            group = dpg.add_group(horizontal=True, parent=diff_tag)
            if self._tight is not None:
                dpg.bind_item_theme(group, self._tight)
            for kind, chunk in line:
                dpg.add_text(chunk, color=_DIFF_COLORS[kind], parent=group)

    def _set_winner_text(self, text: str) -> None:
        """Point the winner buffer at `text` and get both copies of the widget, both
        panes and the answers table back in step -- the buffer is shown by one of two
        widgets, diffed against by the other pane, and counted against its origin on the
        winner's own row, so nothing may update just one of the four."""
        self._winner = text
        # The widgets get a soft-wrapped copy and `_winner` keeps the real one: an
        # editable Dear PyGui field cannot wrap, so without this a transcript shows as one
        # endless line. `_on_winner_changed` unwraps on the way back. Deliberately not
        # re-wrapped while typing, which would move the caret under the user's hands.
        wrapped = textdiff.soft_wrap(text, self._mine_wrap_width())
        for tag in (_L_MINE, _R_MINE):
            self._dpg.set_value(tag, wrapped)
        self._refresh_winner_row()
        self._render_panes()

    def _refresh_winner_row(self) -> None:
        """Rebuild the winner's own `Answer` and repaint its row and its indicator.

        Only the winner's row: the counts and the "unsaved" line are functions of the
        buffer, which moves on every keystroke, while every other row is a function of the
        record, which does not. Repopulating the whole table per keystroke would also take
        the A/B selection with it.
        """
        if not self._answers or self._answers[-1].kind != KIND_WINNER:
            return
        self._answers[-1] = _winner_answer(
            self._answers[:-1], self._winner, self._winner_from)
        self._by_key[WINNER] = self._answers[-1]
        self._paint_winner_row()
        self._set_winner_status()

    # ------------------------------------------------------------------ settings panel
    def _mine_wrap_width(self) -> int:
        """Characters per line for the editable panes, from the left pane's real width."""
        return max(40, self._pane_width_chars("left"))

    def _field_values(self) -> dict:
        return {key: self._dpg.get_value(tag) for key, tag in FIELD_TAGS.items()}

    def _set_fields(self, values: dict) -> None:
        for key, tag in FIELD_TAGS.items():
            self._dpg.set_value(tag, values[key])

    def _preset_for_record(self) -> str | None:
        """The preset name to record with this decode, or None.

        Only when the fields still match that preset exactly. Selecting `pad600` and then
        nudging `batch_size` produces something that is not `pad600`, and labelling it so
        would poison every later comparison against a sweep arm of that name -- the exact
        after-the-fact-reconstruction problem BACKLOG item 18 is about.
        """
        name = self._dpg.get_value(_F_PRESET)
        if name not in presets.PRESETS:
            return None
        return name if self._field_values() == preset_field_values(name) else None

    # ------------------------------------------------------------------ callbacks
    def _on_search_changed(self, sender=None, app_data=None, user_data=None) -> None:
        self._query = app_data or ""
        self._apply_filter()
        self._populate_table()

    def _on_rescan_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        # force: the button exists to re-read the archive, not to ask whether it needs
        # re-reading -- everything else in this window takes the cheap incremental path.
        self._reload_keeping_selection(force=True)

    def _on_hide_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """The Hide button and Escape. Queued rather than done here for the same reason
        the WM_CLOSE handler queues it: this runs inside Dear PyGui's own frame."""
        self._commands.put(("hide", {}))

    def _on_rating_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """One of the three rating buttons. `user_data` is the token, not the label --
        see RATING_BUTTONS."""
        if self._selected is None:
            self._status("Select a recording first.")
            return
        try:
            archive.write_rating(self._selected, user_data)
        except Exception as exc:  # noqa: BLE001 -- reported in the window, not raised
            log.exception("writing the rating for %s failed", self._selected.stem)
            self._status(f"Could not save the rating: {exc}")
            return
        log.info("rating %s for %s", user_data, self._selected.stem)
        # One label, because the rail has no rating cell to keep in step with it -- see
        # the note where `_rating_cell_tag` used to be.
        self._dpg.set_value(_RATING_LABEL, rating_text(self._selected))
        self._status(f"Rating saved: {user_data}")

    def _on_prev_recording(self, sender=None, app_data=None, user_data=None) -> None:
        self._step_selection(-1)

    def _on_next_recording(self, sender=None, app_data=None, user_data=None) -> None:
        self._step_selection(1)

    def _on_row_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        self._select(int(user_data))

    def _on_preset_changed(self, sender=None, app_data=None, user_data=None) -> None:
        name = app_data or self._dpg.get_value(_F_PRESET)
        if name in presets.PRESETS:
            # The combo has already taken the new value when Dear PyGui calls this, but
            # setting it again costs nothing and makes the callback correct when it is
            # invoked directly (a test, or a future "apply this preset" button).
            self._dpg.set_value(_F_PRESET, name)
            self._set_fields(preset_field_values(name))
            log.info("review: preset %r applied -- %s", name, preset_field_values(name))

    def _on_pane_source_changed(self, sender=None, app_data=None, user_data=None) -> None:
        label = app_data if app_data is not None else self._dpg.get_value(
            self._pane_tags(user_data)[0])
        if user_data == "left":
            self._left = label
        else:
            self._right = label
        self._render_panes()

    def _on_winner_changed(self, sender=None, app_data=None, user_data=None) -> None:
        """Typing in the winner pane. Repaints the *other* pane only -- redrawing the one
        being typed into would delete the widget mid-keystroke."""
        self._winner = textdiff.unwrap(app_data or "")
        other = "right" if user_data == "left" else "left"
        # Against cached values: `_winner_saved` and `_winner_from` are not re-read from
        # disk per keystroke, which is why they are cached at all. The row's own counts
        # move with the buffer, which is the point of showing them there.
        self._refresh_winner_row()
        self._render_summary()
        if self._pane_label(other) != WINNER:
            self._render_pane(other)
        # An empty pane cannot be applied, and this is where it stops being empty.
        self._refresh_apply()

    def _on_copy_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """That pane's text to the system clipboard. The coloured panes are `add_text`
        items, which Dear PyGui does not let you select with the mouse, so without this
        the only copyable pane would be the editable one."""
        label = self._pane_label(user_data)
        try:
            self._dpg.set_clipboard_text(self._pane_text(label))
        except Exception as exc:  # noqa: BLE001 -- surfaced in the window
            self._status(f"could not copy: {exc}")
            return
        self._status(f"copied {label} to the clipboard")

    def _on_make_winner_clicked(self, sender=None, app_data=None,
                                user_data=None) -> None:
        """Keep what this pane is showing as the recording's winner.

        One click for the case the owner says is the normal one -- *"я редактирую какой-то
        из вариантов, и тогда, скорее всего, это референс"* -- and the edit that usually
        follows happens in the winner pane afterwards, against a buffer that now knows
        where it came from.

        Pressed on the winner pane itself it means "keep the edits I have just made",
        which is the same write with the origin left as it was: the text moved, the answer
        it was taken from did not.
        """
        key = self._pane_label(user_data)
        if key == WINNER:
            self._keep_winner(self._answer(WINNER), self._winner, keep_origin=True)
            return
        answer = self._answer(key)
        if answer is None or answer.empty:
            self._status("that pane has nothing in it")
            return
        self._keep_winner(answer, answer.text)

    def _on_apply_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """Paste this pane's text over the last dictation, in the window it went into.

        The paste itself belongs to the running app -- it is the process that remembers
        the target, holds the verified selection and owns the worker thread everything
        else is serialised on -- so this is one loopback request and a status line
        (`reviewipc.send_apply`). Nothing here is written to `dataset/`: Apply is not a
        verdict, and "Save as Reference" is still the only thing that records one.

        Blocked rather than queued while a decode is in flight, because both would want
        the app's worker thread and the render thread is the one that would wait.

        This blocks the render thread for the round trip -- measured well under a second
        for a paste of this size (see config.py's REVIEW_APPLY_TIMEOUT_SEC, which only
        bounds a hang). Unlike Run, which can take minutes and therefore has a worker
        thread and a progress bar, a click that pauses for a few hundred milliseconds is
        not worth a second concurrency mechanism.
        """
        label = self._pane_label(user_data)
        text = self._pane_text(label)
        if self._run is not None and not self._run.done:
            self._status("a decode is running -- wait for it to finish")
            return
        blocked = apply_blocked_reason(self._apply_target, text,
                                       target_alive=self._target_alive())
        if blocked is not None:
            self._status(f"cannot apply: {blocked}")
            self._refresh_apply()
            return
        log.info("review: applying %d chars from %s to %r", len(text), label,
                 self._apply_target.title)
        response = reviewipc.send_apply(
            text, host=cfg.REVIEW_IPC_HOST, port=cfg.REVIEW_IPC_PORT,
            timeout=cfg.REVIEW_APPLY_TIMEOUT_SEC)
        if response is None:
            # Nothing listening: no PushToTalk, or it went away since it armed this.
            self._apply_target, self._apply_reason = None, "PushToTalk is not running"
            self._refresh_apply()
            self._status("cannot apply: PushToTalk is not running")
            return
        if not response.get("ok"):
            # Left armed on purpose: most refusals are momentary ("a dictation is in
            # progress"), and the app is the authority on the ones that are not -- it
            # will refuse again with the same reason rather than pasting anywhere wrong.
            self._status(f"could not apply: {response.get('error') or 'refused'}")
            return
        target = response.get("target")
        if isinstance(target, dict):
            # The app re-armed itself on what it just pasted, so a second Apply needs no
            # second F2.
            self._absorb_payload(target)
        else:
            self._refresh_apply()
        where = str(response.get("target_title") or "the target window")
        self._status(f"applied {label} to {where} "
                     f"({response.get('chars', len(text))} chars)")

    def _on_play_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        audio = self._audio_for_selected()
        if audio is None or audio.size == 0:
            self._status("nothing to play")
            return
        sd.play(audio, cfg.SAMPLE_RATE)

    def _on_stop_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        sd.stop()

    # ------------------------------------------------------- keeping a winner
    def _keep_winner(self, origin: "Answer | None", text: str, *,
                     keep_origin: bool = False) -> None:
        """The one place the winner is written.

        Everything that keeps an answer comes through here -- the pane button, the row
        menu, the Cleanup tab -- so the provenance is recorded in one place and the screen
        is put back in step in one place. `archive.set_winner` is itself a front door over
        `confirm_correct`/`write_correction`, which remain the only two functions that put
        text in the record's `correction`: the rule CLAUDE.md's repair-bench decision set
        is unchanged, this just adds which answer the text came from.

        `keep_origin` means "keep the edits I have just made in the winner pane": the text
        moved, the answer it was taken from did not, so the provenance stays and the
        counts beside it grow.
        """
        if self._selected is None:
            self._status("nothing selected")
            return
        kept = (text or "").strip()
        if not kept:
            self._status("there is nothing to keep")
            return
        if keep_origin:
            provenance = self._winner_from
        elif origin is not None and origin.source is not None:
            provenance = answer_provenance(origin)
        else:
            # A benchmark file's answer is not in the record, so there is nothing for the
            # record to point at. Its text is kept and the row says the origin was not
            # recorded, which is true -- rather than inventing a pointer to a line in a
            # file the record knows nothing about.
            provenance = None
        try:
            saved = archive.set_winner(self._selected, kept, provenance)
        except Exception as exc:  # noqa: BLE001 -- reported in the window, not raised
            log.exception("keeping the winner for %s failed", self._selected.stem)
            self._status(f"could not keep it: {exc}")
            return
        self._winner = kept
        self._after_winner_write(None if keep_origin else origin)
        self._set_winner_text(kept)
        what = "the edits" if keep_origin else (
            answer_caption(origin) if origin is not None else "that text")
        self._status(f"kept {what} as the winner in {saved.name}")

    def _on_revert_winner_clicked(self, sender=None, app_data=None,
                                  user_data=None) -> None:
        """Put the kept winner back into the pane, discarding whatever is in the box.

        The way back the buffer did not have: it is seeded from the record on selection
        and then overwritten by typing and by the row menu's "take and edit", and until
        this existed nothing short of reselecting the recording could undo that -- which
        throws the rest of the screen's state away with it. Reads the cached value, so
        "there is none" is answered with no disk read.
        """
        if self._selected is None:
            self._status("nothing selected")
            return
        if self._winner_saved is None:
            self._status("nothing has been kept for this recording yet -- "
                         "nothing to revert to")
            return
        self._set_winner_text(self._winner_saved)
        self._status("the winner pane is back to what is kept")

    # ------------------------------------------- the answer row's right-click menu
    def _answer_at(self, user_data) -> "Answer | None":
        """The answer a menu item's `user_data` names, or None with the reason on screen.

        Every item on that menu is built against a row of the table as it was when
        `_populate_answers` last ran, and the table is rebuilt whenever the selection or
        the answer list changes -- so an out-of-range index means the menu outlived its
        rows, which is something to report rather than to index into.
        """
        if self._selected is None:
            self._status("nothing selected")
            return None
        index = int(user_data)
        if not 0 <= index < len(self._answers):
            self._status("that row is no longer on screen -- rescan and try again")
            return None
        return self._answers[index]

    def _on_answer_row_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """A left click on the name cell of an answer row.

        Deliberately not a selector: A and B are the one mechanism for choosing what is
        compared, and they are two cells to the left on this very row. The name cell is a
        selectable only because a `dpg.popup` needs a clickable item to hang off, so the
        click is answered by clearing the highlight it just set and saying where the
        actions are -- silence would read as a dead row.
        """
        tag = self._run_row_tag(int(user_data)) if user_data is not None else None
        if tag is not None and self._dpg.does_item_exist(tag):
            self._dpg.set_value(tag, False)
        self._status("A and B compare it; right-click for what else it can do")

    def _on_make_winner_row_clicked(self, sender=None, app_data=None,
                                    user_data=None) -> None:
        """One click from the row: this answer becomes the winner.

        The point of the whole menu, and the owner's own framing of the common case --
        the good text is already on file, it came out of another engine or another Run,
        and nobody is going to type it again.
        """
        answer = self._answer_at(user_data)
        if answer is None:
            return
        if answer.kind == KIND_WINNER:
            self._status("that row already is the winner")
            return
        if answer.empty:
            self._status("that answer is empty -- nothing to keep")
            return
        self._keep_winner(answer, answer.text)

    def _on_keep_edits_clicked(self, sender=None, app_data=None,
                               user_data=None) -> None:
        """Keep what is in the winner pane, leaving the provenance where it is: the text
        moved, the answer it was taken from did not."""
        self._keep_winner(None, self._winner, keep_origin=True)

    def _on_take_and_edit_clicked(self, sender=None, app_data=None,
                                  user_data=None) -> None:
        """Load this answer into the winner pane and leave the person in it -- **without
        writing anything**.

        The owner's second phrasing, *"там я уже редактирую"*: the answer is nearly right
        and wants a word changed before it is kept. Writing first and letting it be edited
        afterwards would record a decision nobody has reached yet and would make the
        difference between the two menu items invisible. So this only fills the buffer,
        the status line says in so many words that nothing was written, and the indicator
        beside the pane immediately reads as an unsaved edit.
        """
        answer = self._answer_at(user_data)
        if answer is None:
            return
        if answer.empty:
            self._status("that answer is empty -- nothing to take")
            return
        # The provenance follows the text, so that keeping the edits afterwards records
        # where they started from rather than losing it: taking an answer *is* choosing
        # the origin, even though nothing is written until it is kept.
        self._winner_from = answer_provenance(answer)
        self._set_winner_text(answer.text.strip())
        self._status(f"{answer_caption(answer)} is in the winner pane -- "
                     "not kept yet, press Make winner to keep it")

    def _on_copy_answer_clicked(self, sender=None, app_data=None,
                                user_data=None) -> None:
        """That answer's text to the clipboard, without pointing a pane at it first --
        the same service the per-pane Copy button does, one click from the row."""
        answer = self._answer_at(user_data)
        if answer is None:
            return
        try:
            self._dpg.set_clipboard_text(answer.text.strip())
        except Exception as exc:  # noqa: BLE001 -- surfaced in the window
            self._status(f"could not copy: {exc}")
            return
        self._status(f"copied {answer_caption(answer)} to the clipboard")

    def _on_show_answer_clicked(self, sender=None, app_data=None,
                                user_data=None) -> None:
        """Point one pane at this answer.

        The same state A and B hold, set from the row menu instead -- one piece of state
        and one way of reading it, a second way of typing it.
        """
        index, side = user_data
        answer = self._answer_at(index)
        if answer is None:
            return
        if side == "left":
            self._left = answer.key
        else:
            self._right = answer.key
        self._highlight_ab()
        self._sync_pane_combos(pane_options(self._answers))
        self._render_panes()
        self._status(f"{answer_caption(answer)} shown in the {side} pane")

    # ------------------------------------------------------------------ Run
    def _run_engine(self) -> str:
        """The engine Run will use. Whatever the combo holds, falling back to Whisper for
        a build where the combo does not exist yet (the tests' fake dpg, and any code path
        that reaches Run before `_build`)."""
        try:
            value = self._dpg.get_value(_RUN_ENGINE)
        except Exception:  # noqa: BLE001 -- no such item, or no dpg at all
            return engines.WHISPER
        return value if value in engines.NAMES else engines.WHISPER

    def _on_run_engine_changed(self, sender=None, app_data=None,
                               user_data=None) -> None:
        """Show or hide the settings panel's own note when the engine changes.

        The fields stay on screen rather than being hidden: they are what the *next*
        Whisper run will use, and a panel that empties itself when a combo moves reads as
        having lost them.
        """
        engine = self._run_engine()
        whisper = engine == engines.WHISPER
        self._dpg.configure_item(_RUN_ENGINE_NOTE, show=not whisper)
        if not whisper:
            self._dpg.set_value(
                _RUN_ENGINE_NOTE,
                f"{engine} has no decoding parameters -- Run decodes the same audio "
                "again and the settings below are not consulted. Its answer is filed "
                "beside the dictation's own, not as a Whisper attempt.")

    def _on_run_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """Start decoding the selected recording under whatever is in the settings panel.

        Pressing Run twice with nothing changed is a *supported* thing to do, not a
        mistake: it is the cheapest way to ask whether a difference came from the setting
        or from the GPU. The second result is appended as another attempt under the same
        settings, which the record stores without writing the settings out again (see
        `archive.append_decode`).

        Returns as soon as the worker is started -- the decode itself runs off the render
        thread so the window keeps painting the progress bar. `_poll_run` picks the result
        up; nothing here or in `_run_worker` touches Dear PyGui from the worker.
        """
        if self._run is not None:
            self._status("a decode is already running")
            return
        if self._selected is None:
            self._status("nothing selected")
            return
        try:
            overrides = overrides_from_fields(self._field_values())
        except ValueError as exc:
            self._status(str(exc))
            return
        audio, capture_source = self._run_audio_source()
        if audio is None or audio.size == 0:
            self._status("nothing to decode")
            return
        run = _Run(
            stem=self._selected.stem,
            overrides=overrides,
            preset=self._preset_for_record(),
            audio=audio,
            speech_seconds=len(audio) / cfg.SAMPLE_RATE,
            rtf=self._rtf(),
            capture_source=capture_source,
            engine=self._run_engine(),
        )
        self._run = run
        self._run_thread = threading.Thread(target=self._run_worker, args=(run,),
                                            daemon=True, name="review-run")
        self._run_thread.start()
        self._dpg.show_item(_PROGRESS)
        self._status("")
        self._poll_run()

    def _run_worker(self, run: "_Run") -> None:
        """The decode, on its own thread. Never touches Dear PyGui -- every field it sets
        is read back by `_poll_run` on the render thread.

        Tries the running PushToTalk instance's already-loaded model first
        (`reviewipc.py`, when the "use the running PushToTalk's model" checkbox is on)
        -- skips loading a local `asr.Engine` entirely on success, which is the whole
        point: no second copy of large-v3 in VRAM and no load wait every time this
        window is reopened standalone. Falls back to the local engine, exactly as this
        did before that existed, on any failure to reach or use a shared one: not
        running, connection refused, timed out, or declined because its own model has
        not finished loading yet.

        Logged unconditionally, before the decode starts and again once it finishes --
        the settings confusion this exists to end was previously only diagnosable by
        re-reading the archive JSON by hand.
        """
        log.info("review: run for %s engine=%s overrides=%s preset=%r "
                 "capture_source=%r", run.stem, run.engine, run.overrides, run.preset,
                 run.capture_source)
        if run.engine != engines.WHISPER:
            self._run_companion(run)
            return
        try:
            clean = raw = effective = asr_ms = None
            if self._dpg.get_value(_RUN_USE_SHARED):
                run.phase = "Transcribing (shared model)"
                run.started = time.monotonic()
                run.decoding = True
                shared = reviewipc.try_transcribe(
                    run.audio, run.overrides, host=cfg.REVIEW_IPC_HOST,
                    port=cfg.REVIEW_IPC_PORT, timeout=cfg.REVIEW_IPC_TIMEOUT_SEC)
                if shared is not None:
                    log.info("review: decoded via the running instance's "
                             "already-loaded model")
                    clean, raw = shared["text"], shared.get("raw_text")
                    effective, asr_ms = shared["effective_options"], shared["asr_ms"]
                else:
                    log.info("review: no running instance reachable, "
                             "loading a local model instead")
                    run.decoding = False
            if effective is None:
                if self._engine is None:
                    run.phase = "Loading the model"
                    run.decoding = False
                    engine = asr.Engine()
                    took = engine.load()
                    log.info("review: model loaded in %.1f s", took)
                    self._engine = engine
                run.phase = "Transcribing"
                run.started = time.monotonic()
                run.decoding = True
                effective = self._engine.effective_options(run.overrides)
                began = time.perf_counter()
                segments = self._engine.transcribe(
                    run.audio, overrides=run.overrides,
                    on_start=run.on_start, on_progress=run.on_progress)
                asr_ms = (time.perf_counter() - began) * 1000
                # app.py's own split, so a decode run here and a live one mean the same
                # thing in the same field: `text` is what would have been pasted,
                # `raw_text` only when the hallucination filter actually dropped
                # something.
                clean = texttools.clean(segments)
                raw = texttools.join_segments(segments, drop_hallucinations=False)
            record = archive.read_record(self._data_dir, run.stem)
            repeat = archive.next_repeat(record, run.preset, effective)
            decode = archive.make_decode(clean, raw_text=raw, source="review",
                                         preset=run.preset, repeat=repeat,
                                         asr_ms=round(asr_ms, 1), settings=effective,
                                         capture_source=run.capture_source)
            archive.append_decode(
                self._data_dir, run.stem, decode,
                duration_s=len(run.audio) / cfg.SAMPLE_RATE,
            )
            # Kept so `_poll_run` can find this attempt in the reloaded record by its own
            # timestamp instead of guessing at its position -- see `in_time_order`.
            run.decode_at = decode.get("at")
            run.asr_ms = asr_ms
            run.text = clean
            log.info("review: run for %s finished -- %d chars in %.2fs (repeat %d)",
                     run.stem, len(clean), asr_ms / 1000, repeat)
        except Exception as exc:  # noqa: BLE001 -- reported in the window by _poll_run
            log.exception("running %s failed", run.stem)
            run.error = exc
        finally:
            run.done = True

    def _run_companion(self, run: "_Run") -> None:
        """Decode with an engine that is not Whisper, and file the result as a companion.

        Its own method rather than a branch inside `_run_worker`, because almost nothing
        is shared: there are no overrides to resolve, no `effective_options` to record, no
        repeat to number under settings that do not exist, and no shared-model shortcut --
        the running instance's IPC serves Whisper decodes and nothing else, so borrowing
        it is not on the table and a local load is the only path. The one thing that is
        shared is the contract with the render thread: every field `_poll_run` reads is
        set here, `done` last, and Dear PyGui is never touched.

        **A second copy of this engine, deliberately.** Unlike Whisper, whose 3 GB in VRAM
        is the whole reason `reviewipc` exists, GigaAM is ~500 MB of RAM on the CPU -- so
        a review process holding its own is a cost worth paying for not inventing a second
        IPC surface.
        """
        engine = self._companion_engines.get(run.engine)
        try:
            if engine is None:
                run.phase = f"Loading {run.engine}"
                run.decoding = False
                run.started = time.monotonic()
                engine = engines.create(run.engine)
                took = engine.load()
                log.info("review: %s loaded in %.1f s", run.engine, took)
                self._companion_engines[run.engine] = engine
            run.phase = f"Transcribing ({run.engine})"
            run.started = time.monotonic()
            run.decoding = True
            began = time.perf_counter()
            segments = engine.transcribe(run.audio)
            asr_ms = (time.perf_counter() - began) * 1000
            clean = texttools.clean(segments)
            raw = texttools.join_segments(segments, drop_hallucinations=False)
            companion = archive.make_companion(
                run.engine, clean, raw_text=raw, source="review",
                asr_ms=round(asr_ms, 1), settings=engine.effective_options())
            archive.append_companion(
                self._data_dir, run.stem, companion,
                duration_s=len(run.audio) / cfg.SAMPLE_RATE,
            )
            run.decode_at = companion.get("at")
            run.asr_ms = asr_ms
            run.text = clean
            log.info("review: %s run for %s finished -- %d chars in %.2fs",
                     run.engine, run.stem, len(clean), asr_ms / 1000)
        except Exception as exc:  # noqa: BLE001 -- reported in the window by _poll_run
            log.exception("running %s with %s failed", run.stem, run.engine)
            run.error = exc
        finally:
            run.done = True

    def _poll_run(self) -> None:
        """Once per rendered frame: move the progress bar, and apply the result when the
        worker is finished. The only place a Run touches the window."""
        run = self._run
        if run is None:
            return
        dpg = self._dpg
        if not run.done:
            elapsed = time.monotonic() - run.started
            fraction = run.fraction(elapsed)
            dpg.configure_item(
                _PROGRESS, overlay=progress_overlay(run.phase, elapsed, fraction))
            dpg.set_value(_PROGRESS,
                          indeterminate(elapsed) if fraction is None else fraction)
            return
        self._run = None
        self._run_thread = None
        dpg.hide_item(_PROGRESS)
        if run.error is not None:
            self._status(f"decode failed: {run.error}")
            return
        if run.asr_ms:
            # This machine, this session, this GPU -- a fresher sample than the archive's
            # and worth more than one of them, but only as one more sample.
            self._note_rtf(run.asr_ms / 1000 / max(run.speech_seconds, 1e-6))
        self._load_answers()
        # Point the right pane at the attempt that was just asked about and leave the left
        # one where it was: keep the reference on the left, keep trying on the right.
        #
        # By `at`, never by position. This used to take `_decodes[-1]` and was wrong for
        # every repeat of settings already on file: the record folds such an attempt into
        # its existing run, so the last element of the list was an older decode -- see
        # `in_time_order` for the report that found it. The list is in time order now, so
        # the new attempt is in fact last, but asking for the one that was written is
        # what makes this correct rather than what makes it happen to work.
        produced = next(
            (a for a in self._answers if a.at and a.at == run.decode_at), None)
        if produced is None:
            kind = (KIND_DECODE if run.engine == engines.WHISPER else KIND_COMPANION)
            produced = next((a for a in reversed(self._answers)
                             if a.kind == kind), None)
        if produced is not None:
            self._right = produced.key
            self._highlight_ab()
            self._sync_pane_combos(pane_options(self._answers))
            self._render_panes()
        named = answer_caption(produced) if produced is not None else "a decode"
        self._status(f"decoded in {run.asr_ms / 1000:.2f}s as {named} "
                     f"({len(run.text or '')} chars) -- nothing was kept")

    def _join_run(self, timeout: float = 120.0) -> bool:
        """Wait for an in-flight decode and apply its result here and now -- what the
        render loop does one frame at a time, in one call. For a caller that has no render
        loop, which today means the tests."""
        thread = self._run_thread
        if thread is None:
            return False
        thread.join(timeout)
        self._poll_run()
        return True

    # ------------------------------------------------------------------ progress estimate
    def _rtf(self) -> float | None:
        """Seconds of decode per second of recording, for turning elapsed time into a
        percentage. None when the archive has nothing to learn from.

        Calibrated against *recording* length, not speech seconds the way `app.py`'s OSD
        ticker is, because that is what the archive actually holds: every decode records
        `asr_ms` and every record a `duration_s`. Same median-of-samples choice for the
        same measured reason (CLAUDE.md/BACKLOG item 15 -- an exponential average never
        recovers from the occasional decode that runs several times slower than its length
        predicts). The window starts with hundreds of samples rather than none, so unlike
        a fresh dictation session the very first Run already gets a real bar.
        """
        if self._rtf_samples is None:
            self._rtf_samples = self._collect_rtf_samples()
        return statistics.median(self._rtf_samples) if self._rtf_samples else None

    def _collect_rtf_samples(self) -> list[float]:
        samples: list[float] = []
        for entry, _text in self._rows:
            record = archive.entry_record(entry)
            duration = (record or {}).get("duration_s")
            if not isinstance(duration, (int, float)) or duration <= 0:
                continue
            for decode in archive.iter_decodes(record):
                asr_ms = decode.get("asr_ms")
                if isinstance(asr_ms, (int, float)) and asr_ms > 0:
                    samples.append(asr_ms / 1000 / duration)
        return samples

    def _note_rtf(self, sample: float) -> None:
        if self._rtf_samples is None:
            self._rtf_samples = self._collect_rtf_samples()
        self._rtf_samples.append(sample)

    def _audio_for_selected(self) -> np.ndarray | None:
        """The archived mp3, decoded -- what Play always uses, and what Run uses unless
        the raw-capture checkbox is both visible and ticked (see `_run_audio_source`)."""
        if self._selected is None:
            return None
        if self._selected_audio is None:
            try:
                self._selected_audio = archive.decode_mp3(self._selected.mp3,
                                                          cfg.SAMPLE_RATE)
            except Exception as exc:  # noqa: BLE001 -- PyAV raises its own types
                log.exception("decoding %s failed", self._selected.mp3)
                self._status(f"could not decode {self._selected.mp3.name}: {exc}")
                return None
        return self._selected_audio

    def _run_audio_source(self) -> tuple[np.ndarray | None, str | None]:
        """(audio, capture_source) for the next Run.

        The archived mp3 (`"archived_mp3"`) unless the "decode from the raw capture
        instead" checkbox is both showing (a raw capture still exists for this stem --
        see `_refresh_raw_capture_option`) and ticked, in which case the exact lossless
        capture (`"raw_capture"`) is read instead and the mp3 is not touched at all. Play
        is unaffected -- it always calls `_audio_for_selected` directly, because listening
        back is not the experiment this checkbox is for.
        """
        if not (self._raw_capture_available and self._dpg.get_value(_RUN_USE_RAW)):
            return self._audio_for_selected(), "archived_mp3"
        try:
            audio = archive.read_raw_capture(Path(cfg.RAW_CAPTURE_DIR), self._selected.stem)
        except Exception as exc:  # noqa: BLE001 -- surfaced in the window, not raised
            log.exception("reading the raw capture for %s failed", self._selected.stem)
            self._status(f"could not read the raw capture: {exc}")
            return None, None
        return audio, "raw_capture"

    # ------------------------------------------------------------------ cleanup tab
    def _build_cleanup_tab(self) -> None:
        """The experimental second layer: one transcript in, the model's version out.

        Deliberately not wired to the recordings table's own Run button or its settings
        panel. That one re-decodes *audio* under different ASR options; this one takes
        text and asks a language model to clean it, which is a different experiment with a
        different model in VRAM. Switching to this tab is what loads that model, and
        hiding the window is what unloads it -- holding gigabytes for a tab nobody is
        looking at is the one thing this must not do.
        """
        dpg = self._dpg
        scale = self._scale
        dpg.add_text(
            "Experimental. Loads a local LLM when you open this tab and unloads it when "
            "the window hides. Nothing here touches dictation.",
            color=(150, 150, 150), wrap=int(1100 * scale))
        dpg.add_spacer(height=4)

        with dpg.group(horizontal=True):
            dpg.add_text("Model")
            dpg.add_combo([], tag=_C_MODEL, width=int(420 * scale),
                          callback=self._on_llm_model_changed)
            # "+" installs a new one. A .gguf path, an https URL or the owner/repo:file
            # form the model cards use -- see llmclean.parse_install_spec.
            dpg.add_button(label="+", width=int(26 * scale),
                           callback=self._on_llm_install_clicked)
            dpg.add_input_text(tag=_C_INSTALL, width=int(430 * scale),
                               hint="owner/repo:file.gguf, an https URL, or a local .gguf")
        dpg.add_text("", tag=_C_MODEL_HINT, color=(150, 150, 150),
                     wrap=int(1100 * scale))

        dpg.add_spacer(height=4)
        dpg.add_text("", tag=_C_FROM, color=(150, 150, 150),
                     wrap=int(1060 * scale))

        dpg.add_spacer(height=4)
        # The radio sits above the fold because it decides what everything below it means:
        # which prompt is being edited, what Run produces, and what the right-hand pane is
        # showing.
        with dpg.group(horizontal=True):
            dpg.add_text("Mode")
            dpg.add_radio_button(list(_MODES), tag=_C_MODE, horizontal=True,
                                 default_value=_MODE_FIX,
                                 callback=self._on_llm_mode_changed)

        dpg.add_spacer(height=4)
        # Under a fold, closed: it is long, it rarely changes, and it would otherwise push
        # the two texts off the screen.
        with dpg.collapsing_header(label="Prompt", tag=_C_PROMPT_HEADER,
                                   default_open=False):
            dpg.add_text(
                "Prompt v2 of the six that were measured -- it won on every model it was "
                "compared against. The <t></t> fence is not decoration: without it, 5 of "
                "171 archived dictations were executed rather than cleaned, because they "
                "are themselves instructions dictated at an agent. Edits apply to the "
                "next Run and are not saved.",
                tag=_C_FIX_NOTE, color=(150, 150, 150), wrap=int(1060 * scale))
            dpg.add_input_text(tag=_C_PROMPT, multiline=True, width=-1,
                               height=int(150 * scale),
                               default_value=llmclean.SYSTEM_PROMPT)
            dpg.add_text(
                "Finds places where the recognition mis-heard a word, and changes "
                "nothing. It reads the transcript in pieces of about "
                f"{cfg.LLM_FLAG_CHUNK_CHARS} characters, which is the whole reason it "
                "works: on the recording this was tuned against, a whole-text pass missed "
                "the same artifact in 3 runs out of 3. The second column is a guess at "
                "what was said and is often wrong -- it is asked for because asking cuts "
                "false positives, not because it can be trusted. Edits apply to the next "
                "Run and are not saved.",
                tag=_C_FLAG_NOTE, color=(150, 150, 150), wrap=int(1060 * scale),
                show=False)
            dpg.add_input_text(tag=_C_FLAG_PROMPT, multiline=True, width=-1,
                               height=int(150 * scale), show=False,
                               default_value=llmclean.FLAG_PROMPT)

        dpg.add_spacer(height=4)
        with dpg.group(horizontal=True):
            dpg.add_button(label="Run", tag=_C_RUN, width=int(90 * scale),
                           callback=self._on_llm_run_clicked)
            dpg.add_button(label="<- from selected recording",
                           callback=self._on_llm_take_selected_clicked)
            dpg.add_button(label="Copy result", callback=self._on_llm_copy_clicked)
            # Closing the loop the tab did not have: until now the only way out of here
            # was the clipboard, so a cleaned transcript could not become the recording's
            # winner without being pasted through a third place. It goes through the same
            # `_keep_winner` every other route does, with no origin recorded -- a language
            # model's rewrite is not one of the answers on file, and pointing the record
            # at one would claim it was.
            dpg.add_button(label="Keep as the winner",
                           callback=self._on_llm_keep_clicked)
            dpg.add_text("", tag=_C_STATS, color=(150, 150, 150))
        dpg.add_progress_bar(tag=_C_PROGRESS, width=-1, height=int(16 * scale),
                             overlay="", show=False)
        dpg.add_text("", tag=_C_STATUS, color=(150, 150, 150),
                     wrap=int(1100 * scale))

        dpg.add_spacer(height=4)
        # Same table trick the recordings tab's panes use: two stretch columns keep the
        # halves equal through a resize, and the explicit init_width_or_weight is what
        # stops a width=-1 input resolving oversized on the first frame.
        with dpg.table(header_row=True, resizable=True, borders_innerV=True,
                       policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column(label="Source (editable)", init_width_or_weight=1)
            dpg.add_table_column(label="Cleaned", tag=_C_OUT_COL,
                                 init_width_or_weight=1)
            with dpg.table_row():
                dpg.add_input_text(tag=_C_SOURCE, multiline=True, width=-1,
                                   height=int(330 * scale),
                                   callback=self._on_llm_source_changed)
                with dpg.group():
                    # The result is plain text by default and the coloured view is a
                    # *view* of it. A read-only input rather than coloured `add_text`, so
                    # the mouse can select it and Ctrl+C works -- Dear PyGui will not let
                    # you select an add_text, which is exactly why the coloured panes on
                    # the other tab need a Copy button of their own.
                    #
                    # One checkbox, two meanings: in Rewrite it swaps the plain result for
                    # the diff against the source, in Flag it swaps the list of findings
                    # for the source with those findings highlighted in place. Both are
                    # "show me this the other way round", and both draw into the same
                    # coloured child window below.
                    dpg.add_checkbox(label="show diff", tag=_C_SHOW_DIFF,
                                     default_value=False,
                                     callback=self._on_llm_show_diff_changed)
                    dpg.add_input_text(tag=_C_OUT_TEXT, multiline=True, readonly=True,
                                       width=-1, height=int(306 * scale))
                    with dpg.child_window(tag=_C_OUT_HOST, width=-1,
                                          height=int(306 * scale), show=False):
                        pass

        self._refresh_cleanup_models()
        self._apply_mode()

    # -- model list --------------------------------------------------------
    def _refresh_cleanup_models(self, *, select: str | None = None) -> None:
        """Repopulate the dropdown from the models directory and settings.json."""
        dpg = self._dpg
        models = llmclean.installed_models(self._llm_models_dir)
        chosen = select or self._llm_model
        if chosen not in models:
            saved, _source = settings.effective_llm_model()
            chosen = saved if saved in models else (models[0] if models else "")
        self._llm_model = chosen or None
        dpg.configure_item(_C_MODEL, items=models, default_value=chosen or "")
        dpg.set_value(_C_MODEL, chosen or "")
        if not models:
            self._llm_hint(
                f"No .gguf in {self._llm_models_dir}. Install one with + -- for example "
                "unsloth/Qwen3-4B-Instruct-2507-GGUF:Qwen3-4B-Instruct-2507-Q4_K_M.gguf "
                "(2.5 GB), the fastest of the two that measured best. LOCAL_LLM.md has "
                "the rest.")
        else:
            self._llm_hint(self._loaded_hint())

    def _loaded_hint(self) -> str:
        """What is loaded and roughly what it costs in VRAM.

        "About", because the figure is a difference in total GPU memory across the load,
        so anything else that allocated at the same moment lands in it. Measured once per
        load, never per frame.
        """
        if not self._llm.is_running():
            return "not loaded yet"
        parts = [f"loaded: {self._llm.model}"]
        mib = self._llm.vram_mib
        if mib:
            parts.append(f"about {mib / 1024:.1f} GB VRAM")
        total = llmclean.gpu_used_mib()
        if total:
            parts.append(f"GPU {total / 1024:.1f} GB used in total")
        return " -- ".join(parts)

    def _llm_hint(self, message: str) -> None:
        if self._dpg is not None:
            self._dpg.set_value(_C_MODEL_HINT, message)

    def _llm_status(self, message: str) -> None:
        if self._dpg is not None:
            self._dpg.set_value(_C_STATUS, message)
        if message:
            log.info("cleanup tab: %s", message)

    # -- lifecycle tied to the tab and to hiding ---------------------------
    def _on_tab_changed(self, sender=None, app_data=None, user_data=None) -> None:
        """Load the model on entering the Cleanup tab, drop it on leaving.

        Dear PyGui hands the callback the newly selected tab's numeric id, so it is turned
        back into the alias before comparing -- comparing ids would depend on build order.
        """
        dpg = self._dpg
        if dpg is None:
            return
        try:
            alias = dpg.get_item_alias(app_data) if app_data else ""
        except Exception:
            alias = ""
        on_cleanup = alias == _TAB_CLEANUP
        if on_cleanup == self._llm_tab_active:
            return
        self._llm_tab_active = on_cleanup
        if on_cleanup:
            self._llm_ensure_loaded()
        else:
            self._llm_shutdown("left the Cleanup tab")

    def _llm_ensure_loaded(self) -> None:
        """Start the server for the chosen model, off the render thread."""
        if self._llm_job is not None:
            return
        if not self._llm_model:
            self._refresh_cleanup_models()
            if not self._llm_model:
                self._llm_status("choose or install a model first")
                return
        if self._llm.is_running() and self._llm.model == self._llm_model:
            return
        self._start_llm_job(_LlmJob(kind="load", model=self._llm_model))

    def _llm_shutdown(self, why: str = "") -> None:
        """Stop the child server. Safe from the render thread and from `_hide`."""
        if self._llm_thread is not None and self._llm_thread.is_alive():
            # A load or a run is in flight. Stopping the server under it would only make
            # the worker fail in a less readable way; the job is short and the window is
            # already hidden, so let it finish and stop on its next poll.
            self._llm_stop_pending = True
            return
        self._llm_stop_pending = False
        if self._llm.is_running():
            self._llm.stop()
            if why:
                self._llm_status(f"model unloaded -- {why}")
            self._llm_hint("not loaded yet")

    # -- the worker --------------------------------------------------------
    def _start_llm_job(self, job: "_LlmJob") -> None:
        self._llm_job = job
        job.started = time.monotonic()
        self._llm_thread = threading.Thread(
            target=self._llm_worker, args=(job,), daemon=True,
            name=f"llmclean-{job.kind}")
        self._llm_thread.start()
        dpg = self._dpg
        if dpg is not None:
            dpg.configure_item(_C_RUN, enabled=False)
            dpg.configure_item(_C_PROGRESS, show=True, overlay="")

    def _llm_worker(self, job: "_LlmJob") -> None:
        """Runs off the render thread and never touches Dear PyGui -- it only writes
        fields on `job`, and writes `done` last. Same split as `_run_worker`."""
        try:
            if job.kind == "install":
                job.message = "downloading"

                def progress(done: int, total: int) -> None:
                    job.fraction = (done / total) if total else None
                    job.message = (f"downloading {done / 1e9:.2f} of {total / 1e9:.2f} GB"
                                   if total else f"downloading {done / 1e9:.2f} GB")

                path = llmclean.install_model(job.spec, self._llm_models_dir,
                                              progress=progress)
                job.installed = path.name
                job.message = f"installed {path.name}"
            else:
                if not (self._llm.is_running() and self._llm.model == job.model):
                    job.message = f"loading {job.model}"
                    job.fraction = None
                    self._llm.start(job.model)
                if job.kind == "run":
                    job.message = "cleaning"

                    def token(count: int, expected: int) -> None:
                        # Capped below 1.0 the way the OSD's estimate is: a cleanup can
                        # legitimately run past its input length, and a bar that claims
                        # completion before the answer arrives is the lie to avoid.
                        job.fraction = (min(0.99, count / expected) if expected
                                        else None)
                        job.message = f"cleaning -- {count} tokens"

                    job.result = self._llm.clean(job.text, job.prompt, progress=token)
                elif job.kind == "flag":
                    job.message = "checking"

                    def flag_token(count: int, expected: int,
                                   piece: int, pieces: int) -> None:
                        job.fraction = (min(0.99, count / expected) if expected
                                        else None)
                        # The piece count is the honest part of this bar: the token
                        # estimate is a guess at how much the model will say, but "piece 2
                        # of 6" is a fact, and on a long recording it is the number that
                        # tells you the run is going somewhere.
                        job.message = (f"checking -- piece {piece} of {pieces}"
                                       if pieces > 1 else f"checking -- {count} tokens")

                    job.result = self._llm.flag(job.text, job.prompt,
                                                progress=flag_token)
        except llmclean.LlmError as exc:
            job.error = str(exc)
        except Exception as exc:                      # never take the window down
            log.exception("cleanup tab: %s job failed", job.kind)
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            job.done = True

    def _poll_llm(self) -> None:
        """Once per rendered frame: reflect the worker's fields, finish the job."""
        job = self._llm_job
        dpg = self._dpg
        if job is None or dpg is None:
            return
        elapsed = time.monotonic() - job.started
        if not job.done:
            if job.fraction is None:
                # Nothing to measure yet: loading a model reports no progress, and a run
                # reports none until its first token. A sawtooth says "alive, unknown";
                # it is replaced by a real fraction the moment there is one, rather than
                # sweeping end to end for the whole job.
                dpg.configure_item(
                    _C_PROGRESS, default_value=indeterminate(elapsed),
                    overlay=f"{job.message} -- {elapsed:.0f}s")
            else:
                dpg.configure_item(_C_PROGRESS, default_value=job.fraction,
                                   overlay=f"{job.message} -- {job.fraction * 100:.0f}%")
            return

        if self._llm_thread is not None:
            self._llm_thread.join(timeout=5.0)
        self._llm_thread = None
        self._llm_job = None
        dpg.configure_item(_C_PROGRESS, show=False, overlay="")
        dpg.configure_item(_C_RUN, enabled=True)

        if job.error:
            self._llm_status(job.error)
        elif job.kind == "install":
            self._refresh_cleanup_models(select=job.installed)
            settings_ok = True
            try:
                settings.set_llm_override(llm_model=job.installed)
            except Exception:
                settings_ok = False
                log.exception("cleanup tab: could not remember the installed model")
            self._llm_status(f"{job.message} in {elapsed:.0f}s"
                             + ("" if settings_ok else " (not remembered in settings.json)"))
        elif job.kind == "load":
            self._llm_hint(self._loaded_hint())
            self._llm_status(f"model loaded in {elapsed:.1f}s")
        elif job.kind == "flag" and job.result is not None:
            self._llm_findings = list(job.result.findings)
            self._llm_output = findings_text(self._llm_findings)
            self._render_cleanup_output()
            located = len(job.result.located)
            missing = len(self._llm_findings) - located
            dpg.set_value(_C_STATS,
                          f"{job.result.ms / 1000:.1f} s · {located} flagged"
                          + (f" · {missing} not found in the text" if missing else "")
                          + (f" · {job.result.chunks} pieces"
                             if job.result.chunks > 1 else ""))
            log.info("cleanup tab: flagged %d place(s) in %d piece(s), %.1f s",
                     located, job.result.chunks, job.result.ms / 1000)
            self._llm_status("nothing looked wrong" if not self._llm_findings else "")
        elif job.result is not None:
            self._llm_output = job.result.text
            self._llm_findings = []
            self._render_cleanup_output()
            stats = (f"{job.result.ms:.0f} ms · {job.result.out_tokens} tok"
                     + (f" · {job.result.tok_per_s:.0f} tok/s" if job.result.tok_per_s
                        else ""))
            if job.result.streamed:
                # The server's output parser refused the answer and it came back streaming
                # instead -- which in measurement meant a degenerate decode. Worth saying.
                stats += " · streamed fallback"
            dpg.set_value(_C_STATS, stats)
            self._llm_status("")

        if self._llm_stop_pending:
            self._llm_shutdown("window hidden")

    # -- rendering ---------------------------------------------------------
    def _render_cleanup_output(self) -> None:
        """Show the answer, and its other view only if the checkbox asks for it.

        Plain is the default in both modes because the plain thing is what the result
        *is* -- the diff, and the highlighted source, are ways of reading it. It goes into
        a read-only input so it can be selected and copied like any other text; the
        coloured views cannot be, which is what the Copy button is for.
        """
        dpg = self._dpg
        if dpg is None:
            return
        coloured = bool(dpg.get_value(_C_SHOW_DIFF))
        dpg.configure_item(_C_OUT_TEXT, show=not coloured)
        dpg.configure_item(_C_OUT_HOST, show=coloured)
        dpg.set_value(_C_OUT_TEXT,
                      textdiff.soft_wrap(self._llm_output, self._mine_wrap_width()))
        dpg.delete_item(_C_OUT_HOST, children_only=True)
        if not coloured:
            return
        if self._llm_mode == _MODE_FLAG:
            if not self._llm_findings:
                return
            # The source with the flagged spans in it, rather than the source against the
            # answer: a flagging pass changes nothing, so there is no second text to diff
            # against -- the whole answer is *where* it is pointing.
            pieces = textdiff.mark(
                self._llm_source,
                [(f.start, f.end) for f in self._llm_findings if f.located])
        else:
            if not self._llm_output:
                return
            # Both halves: the source sits in an `add_input_text`, which cannot be
            # coloured, so the deletions would otherwise be shown nowhere. Same case as
            # `_render_pane`'s `"both"`.
            pieces = textdiff.side(
                textdiff.word_diff(self._llm_source, self._llm_output), "both")
        width = _DIFF_FALLBACK_CHARS
        try:
            available = dpg.get_item_rect_size(_C_OUT_HOST)[0]
            if available:
                # Times the DPI scale: the width comes back in real pixels and the font
                # is scaled with the display, so dividing by the unscaled figure wrapped
                # at half again the pane's width on a 150% display.
                width = max(20, int(available / (_DIFF_PX_PER_CHAR * self._scale)))
        except Exception:
            pass
        for line in textdiff.wrap(pieces, width):
            group = dpg.add_group(horizontal=True, parent=_C_OUT_HOST)
            if self._tight is not None:
                dpg.bind_item_theme(group, self._tight)
            for kind, chunk in line:
                dpg.add_text(chunk, color=_DIFF_COLORS[kind], parent=group)

    def _apply_mode(self) -> None:
        """Show the half of the tab the current mode owns. No model work, no requests."""
        dpg = self._dpg
        if dpg is None:
            return
        flagging = self._llm_mode == _MODE_FLAG
        dpg.configure_item(_C_FIX_NOTE, show=not flagging)
        dpg.configure_item(_C_PROMPT, show=not flagging)
        dpg.configure_item(_C_FLAG_NOTE, show=flagging)
        dpg.configure_item(_C_FLAG_PROMPT, show=flagging)
        dpg.configure_item(_C_SHOW_DIFF,
                           label="show it marked up" if flagging else "show diff")
        dpg.configure_item(_C_OUT_COL,
                           label="Suspicious places" if flagging else "Cleaned")
        self._render_cleanup_output()

    def _on_llm_show_diff_changed(self, sender=None, app_data=None,
                                  user_data=None) -> None:
        self._render_cleanup_output()

    def set_cleanup_source(self, text: str, *, focus: bool = True,
                           came_from: str = "") -> None:
        """Put a transcript in the Source box, optionally switching to the tab.

        This is what "go there with the phrase already in it" means: the tray item and the
        recordings tab both come through here.

        `came_from` names the dictation and the answer, for the line above the box. Its
        absence is meaningful rather than a default: text typed or pasted in by hand came
        from nowhere this window knows about, and saying so is better than leaving the
        previous recording's name over somebody else's paragraph.
        """
        dpg = self._dpg
        if dpg is None:
            return
        self._llm_from = came_from
        dpg.set_value(_C_FROM,
                      f"working on {came_from}" if came_from
                      else "working on text that did not come from a recording")
        self._llm_source = textdiff.unwrap(text or "")
        self._llm_output = ""
        # Spans into the old text would point at the wrong words in the new one, which is
        # worse than showing nothing.
        self._llm_findings = []
        dpg.set_value(_C_SOURCE,
                      textdiff.soft_wrap(self._llm_source, self._mine_wrap_width()))
        dpg.set_value(_C_STATS, "")
        self._render_cleanup_output()
        if focus:
            try:
                dpg.set_value(_TAB_BAR, _TAB_CLEANUP)
            except Exception:
                log.exception("cleanup tab: could not switch to the tab")
            if not self._llm_tab_active:
                self._llm_tab_active = True
                self._llm_ensure_loaded()

    # -- handlers ----------------------------------------------------------
    def _on_llm_source_changed(self, sender=None, app_data=None, user_data=None) -> None:
        # Unwrapped, because the box holds a soft-wrapped copy -- see textdiff.soft_wrap.
        self._llm_source = textdiff.unwrap(self._dpg.get_value(_C_SOURCE) or "")
        if self._llm_findings:
            # Every span is an offset into the text as it was when the run finished, so
            # one keystroke in the source can slide the highlight onto the wrong word.
            # Dropping them says "run it again" instead of pointing somewhere wrong.
            self._llm_findings = []
            self._render_cleanup_output()

    def _on_llm_model_changed(self, sender=None, app_data=None, user_data=None) -> None:
        chosen = (app_data or "").strip()
        if not chosen or chosen == self._llm_model:
            return
        self._llm_model = chosen
        try:
            settings.set_llm_override(llm_model=chosen)
        except Exception:
            log.exception("cleanup tab: could not save the model choice")
        # Swapping models means a different server: drop the old one first so two copies
        # never sit in VRAM at once.
        self._llm_shutdown("switching models")
        if self._llm_tab_active:
            self._llm_ensure_loaded()

    def _on_llm_install_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if self._llm_job is not None:
            self._llm_status("busy -- wait for the current job to finish")
            return
        spec = (self._dpg.get_value(_C_INSTALL) or "").strip()
        try:
            llmclean.parse_install_spec(spec)
        except llmclean.LlmError as exc:
            self._llm_status(str(exc))
            return
        self._start_llm_job(_LlmJob(kind="install", spec=spec))

    def _on_llm_mode_changed(self, sender=None, app_data=None, user_data=None) -> None:
        """Switching modes is a view change and nothing else.

        Notably it does not clear the last answer: flipping to the other mode and back to
        look at a result the other way round is the obvious thing to try, and throwing the
        answer away for it would mean paying for the run again.
        """
        chosen = app_data if app_data in _MODES else _MODE_FIX
        if chosen == self._llm_mode:
            return
        self._llm_mode = chosen
        self._apply_mode()

    def _on_llm_run_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if self._llm_job is not None:
            self._llm_status("busy -- wait for the current job to finish")
            return
        self._llm_source = textdiff.unwrap(self._dpg.get_value(_C_SOURCE) or "")
        if not self._llm_source.strip():
            self._llm_status("nothing to work on -- the Source box is empty")
            return
        if not self._llm_model:
            self._llm_status("choose or install a model first")
            return
        if self._llm_mode == _MODE_FLAG:
            prompt = ((self._dpg.get_value(_C_FLAG_PROMPT) or "").strip()
                      or llmclean.FLAG_PROMPT)
            kind = "flag"
        else:
            prompt = ((self._dpg.get_value(_C_PROMPT) or "").strip()
                      or llmclean.SYSTEM_PROMPT)
            kind = "run"
        self._start_llm_job(_LlmJob(kind=kind, model=self._llm_model,
                                    text=self._llm_source, prompt=prompt))

    def _on_send_to_cleanup_clicked(self, sender=None, app_data=None,
                                    user_data=None) -> None:
        """Recordings -> Cleanup, carrying the selected recording's transcript."""
        if self._selected is None:
            self._status("select a recording first")
            return
        # The answer on the right, not the recording's own transcript: the whole reason
        # for pressing this is that one of the answers is the one worth cleaning, and
        # which one is a choice the panes have already made.
        key = self._pane_label("right")
        self.set_cleanup_source(
            self._pane_text(key) or archive.entry_text(self._selected),
            came_from=f"{self._selected.stem} -- {self._pane_caption(key)}")
        self._status("sent to the Cleanup tab")

    def _on_llm_take_selected_clicked(self, sender=None, app_data=None,
                                      user_data=None) -> None:
        if self._selected is None:
            self._llm_status("no recording selected on the Recordings tab")
            return
        key = self._pane_label("right")
        self.set_cleanup_source(
            self._pane_text(key) or archive.entry_text(self._selected), focus=False,
            came_from=f"{self._selected.stem} -- {self._pane_caption(key)}")

    def _on_llm_keep_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        """Keep the cleaned text as the selected recording's winner.

        Deliberately the *result*, never whatever the coloured view happens to be showing
        -- the same distinction the Copy button already makes, and for the same reported
        reason ("I cannot copy the result, it copies as a diff").

        It writes with **no origin**: the text came out of a language model, which is not
        one of the answers in the record, so there is nothing for `winner_from` to point
        at and the row will say the origin was not recorded. That is true, and it is the
        honest half of letting an experimental layer reach the archive at all -- nothing
        here edits a dictation by itself, a person presses this.
        """
        if self._selected is None:
            self._llm_status("no recording selected on the Recordings tab")
            return
        if not self._llm_output.strip():
            self._llm_status("nothing to keep yet -- run the cleanup first")
            return
        self._keep_winner(None, self._llm_output)
        self._llm_status(f"kept as the winner for {self._selected.stem}")

    def _on_llm_copy_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        if not self._llm_output:
            self._llm_status("nothing to copy yet")
            return
        # In Flag mode `_llm_output` is the list of findings, which is the thing worth
        # taking away from a pass that produces no text of its own.
        try:
            # `_llm_output` is the model's own text. Deliberately not whatever the right
            # side is showing: with "show diff" ticked that would be the diff, which is
            # the one thing nobody wants on the clipboard.
            self._dpg.set_clipboard_text(self._llm_output)
        except Exception as exc:  # noqa: BLE001 -- surfaced in the window
            self._llm_status(f"could not copy: {exc}")
            return
        self._llm_status("cleaned text copied")

    def _status(self, message: str) -> None:
        self._dpg.set_value(_STATUS, message)
