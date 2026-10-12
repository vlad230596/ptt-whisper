"""The on-screen status line ("REC ...", "Transcribing ...", errors).

A borderless, click-through, non-activating topmost window painted with GDI. This
replaces AutoHotkey's ToolTip and is deliberately not tkinter: the window lives on the
same thread as the keyboard hook and is driven by the same message loop, so there is no
second event loop and no cross-thread UI marshalling to get wrong.

`show()` is safe to call from any thread -- it stores the text and posts a message.

`show_live()` is the same window driven by a repeating timer instead of one fixed string:
the caller hands over a provider that this window polls on its own thread, which is what
lets the recording display (elapsed counter, level meter, "no sound" warning) update
without a second thread and without painting from one. An alerting line -- `error=True`
on `show()`, or a frame whose `alert` is set on `show_live()` -- repaints the *whole*
window in `cfg.OSD_BG_ALERT`: a red banner, not red text on the usual charcoal. Its geometry is frozen for the
whole run -- see the docstring there, and `live_size` below for the pure part of it.

The two lines draw their `progress` fraction differently on purpose. `show()`'s is a
decode percentage, which is honestly a bar, so it stays the plain rectangle it always was.
`show_live()`'s is a microphone level, and is drawn as a microphone glyph filling from the
bottom -- built as a GDI *region* (see `glyph_rects` and `_build_glyph_region`) rather than
as a bitmap mask, because a region is exactly the vector fill-clip primitive that was
assumed not to exist: combine the shapes, select the result as the clip, and two `FillRect`
calls over the glyph's bounding box paint the track and the filled part through it.

A live line is **one row**: microphone, label, value, left to right (`live_size`,
`live_text_left`, `glyph_top`). It was two rows -- the text with the glyph on a reserved
strip beneath it -- until 2026-08-29.

Everything is measured at the DPI of the monitor the window is about to be *placed* on,
not the one it is currently on: see `_target_monitor`, and `WM_DPICHANGED` for the case
where Windows rescales the window afterwards anyway.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable
from typing import NamedTuple

from . import config as cfg
from . import winapi as W

log = logging.getLogger(__name__)

_WM_SHOW = W.WM_APP + 1
_WM_HIDE = W.WM_APP + 2
_WM_LIVE = W.WM_APP + 4  # +3 was the rating popup's, removed 2026-08-28; not reused
_TIMER_ID = 1
# A second id, not a reuse of _TIMER_ID: the auto-hide timer is one-shot and the live tick
# repeats, so sharing an id would let either one silently kill the other -- a KillTimer on
# hide would stop a live recording display, and a live tick would outlive its own line.
_LIVE_TIMER_ID = 2
_PADDING = 10  # px at 96 dpi
_BAR_HEIGHT = 4  # px at 96 dpi -- the transcribe line's rectangle bar only
_BAR_GAP = 6  # px at 96 dpi, between the transcribe line's text and its bar
_GLYPH_GAP = 6  # px at 96 dpi, between a live line's microphone and its label
_LABEL_GAP = 6  # px at 96 dpi, between a live line's label and its value
_HINT_GAP = 12  # px at 96 dpi, between a live line's value and its keycap hint
_KEY_PAD_X = 5  # px at 96 dpi, inside a keycap, either side of its text
_KEY_PAD_Y = 1  # px at 96 dpi, inside a keycap, above and below its text
_KEY_GAP = 4  # px at 96 dpi, between two keycaps and before the caption
_KEY_RADIUS = 6  # px at 96 dpi, a keycap's corner
_HINT_FONT_DELTA_PT = 2  # the hint is drawn this much smaller than the line itself
_CLASS_NAME = "PushToTalkOSD"

# One line, left-aligned, vertically centred in the text band. The two faces of a live
# line have different line heights (Segoe UI 20 px against Consolas 18 px at 11 pt/96 dpi,
# measured here), so centring each in the same band leaves their baselines a pixel or two
# apart -- but the band is fixed for the whole run, so nothing moves between ticks, which
# is the property that actually shows.
_LIVE_TEXT_FLAGS = W.DT_LEFT | W.DT_SINGLELINE | W.DT_VCENTER | W.DT_NOPREFIX
_KEY_TEXT_FLAGS = W.DT_CENTER | W.DT_SINGLELINE | W.DT_VCENTER | W.DT_NOPREFIX

# (label, value, progress, alert) -- see StatusWindow.show_live.
LiveFrame = tuple[str, str, float | None, bool]
LiveProvider = Callable[[], LiveFrame]


class KeyHint(NamedTuple):
    """The keycap hint at the right of a live line: `[Space] lock`, `[Esc] [F1] stop`.

    `active` is the difference between offering something (an outlined key in grey) and
    saying what the way out is (a filled key in the accent colour) -- see HOTKEY_LATCH.
    """

    keys: tuple[str, ...]
    caption: str
    active: bool = False


class _LiveMode(NamedTuple):
    provider: LiveProvider
    label_template: str
    value_template: str
    interval_ms: int
    hint_templates: tuple[KeyHint, ...] = ()


def hint_width(key_px: list[int], caption_px: int, dpi: int) -> int:
    """Width of a keycap hint from the measured text widths of its keys and caption.

    Pure, like `live_size`, because it is half of the same round trip: the window reserves
    the widest template's width once and the paint must never need more than that.
    """
    if not key_px:
        return 0
    gap = _KEY_GAP * dpi // 96
    width = sum(w + 2 * (_KEY_PAD_X * dpi // 96) for w in key_px) + gap * (len(key_px) - 1)
    if caption_px:
        width += gap + caption_px
    return width


# ------------------------------------------------------------------ the glyph
# The microphone the recording line fills from the bottom, laid out in a _GLYPH_W x
# _GLYPH_H box in 96-dpi pixels and scaled per DPI by `glyph_rects`, so the shape is the
# same at 96, 120, 144 and 192 -- only bigger. Rendered and eyeballed at all four.
#
# It is four shapes, not an outline: a capsule body, the U-bracket around its lower half
# (an elliptic ring, clipped to the band below the body -- GDI has no arc *region*, so
# outer-minus-inner-then-intersect is how one is made), the stem and the wider foot.
# Keeping them as plain rectangles here, rather than inside `_build_glyph_region`, is what
# makes the arithmetic testable without a GDI handle in sight.
_GLYPH_W = 12  # px at 96 dpi
_GLYPH_H = 20  # px at 96 dpi

_GLYPH_BODY = (3, 0, 9, 9)  # the capsule; its corner ellipse is its own full width
_GLYPH_RING_OUTER = (0, 1, 12, 16)  # taller than it is wide, so the U has real arms
_GLYPH_RING_INNER = (2, 3, 10, 14)  # strictly inside the outer one, or there is no ring
_GLYPH_RING_BAND = (0, 9, 12, 16)  # the part of the ring that is kept: a U, not an O
# Deliberately started inside the bracket, not below it: GDI's elliptic region tapers to
# nothing over its last row or two, so a stem that began at the ring's nominal bottom edge
# left a one-pixel gap at 96 dpi. Overlapping is free -- the parts are unioned.
_GLYPH_STEM = (5, 13, 7, 18)
_GLYPH_FOOT = (2, 18, 10, 20)


class GlyphRects(NamedTuple):
    """Every shape the glyph region is combined out of, in device pixels."""

    body: tuple[int, int, int, int]
    ring_outer: tuple[int, int, int, int]
    ring_inner: tuple[int, int, int, int]
    ring_band: tuple[int, int, int, int]
    stem: tuple[int, int, int, int]
    foot: tuple[int, int, int, int]


def glyph_box(dpi: int) -> tuple[int, int]:
    """(width, height) of the whole glyph in device pixels at `dpi`."""
    return _GLYPH_W * dpi // 96, _GLYPH_H * dpi // 96


def glyph_rects(dpi: int) -> GlyphRects:
    """The glyph's parts, scaled to `dpi`, relative to the glyph's own top-left corner.

    The right edge is measured back from the right of the box rather than scaled outright.
    Every part is symmetric about the glyph's centre line in 96-dpi units, and scaling both
    edges the same way does not keep it that way: at 125% it truncated the bracket's left
    arm to 2 px and its right to 3, and a lopsided microphone is exactly what a strip this
    small shows up. Mirroring makes `x1 + x2 == width` hold at every DPI, by construction.
    """
    width, _height = glyph_box(dpi)

    def scale(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        x1, y1, x2, y2 = box
        return (x1 * dpi // 96, y1 * dpi // 96,
                width - (_GLYPH_W - x2) * dpi // 96, y2 * dpi // 96)

    return GlyphRects(scale(_GLYPH_BODY), scale(_GLYPH_RING_OUTER),
                      scale(_GLYPH_RING_INNER), scale(_GLYPH_RING_BAND),
                      scale(_GLYPH_STEM), scale(_GLYPH_FOOT))


def glyph_fill_height(height: int, progress: float) -> int:
    """How many of the glyph's `height` pixels, counted up from its bottom edge, are the
    filled part. Clamped, so a provider that overshoots cannot paint outside the box."""
    return int(height * max(0.0, min(progress, 1.0)))


def _build_glyph_region(dpi: int) -> int:
    """One HRGN for the whole glyph, at the origin -- the caller offsets it into place.

    Every intermediate is deleted here: a region is an ordinary GDI object, and this runs
    once per DPI precisely so that the ten repaints a second cost nothing but a clip
    select. Returns 0 if GDI refuses, which `_paint_glyph` treats as "draw nothing" rather
    than as a reason to fail a repaint.
    """
    r = glyph_rects(dpi)
    glyph = W.CreateRectRgn(0, 0, 0, 0)  # empty accumulator
    body = W.CreateRoundRectRgn(*r.body, r.body[2] - r.body[0], r.body[2] - r.body[0])
    outer = W.CreateEllipticRgn(*r.ring_outer)
    inner = W.CreateEllipticRgn(*r.ring_inner)
    band = W.CreateRectRgn(*r.ring_band)
    stem = W.CreateRectRgn(*r.stem)
    foot = W.CreateRectRgn(*r.foot)
    try:
        if not all((glyph, body, outer, inner, band, stem, foot)):
            if glyph:
                W.DeleteObject(glyph)
            return 0
        W.CombineRgn(outer, outer, inner, W.RGN_DIFF)  # a ring ...
        W.CombineRgn(outer, outer, band, W.RGN_AND)  # ... cut down to a U
        for part in (body, outer, stem, foot):
            W.CombineRgn(glyph, glyph, part, W.RGN_OR)
    finally:
        for handle in (body, outer, inner, band, stem, foot):
            if handle:
                W.DeleteObject(handle)
    return glyph


def live_size(label_px: tuple[int, int], value_px: tuple[int, int],
              dpi: int, hint_px: int = 0) -> tuple[int, int]:
    """The window size for a live line, from the measured (width, height) in pixels of the
    widest label and the widest value it can produce.

    One row: microphone, label, value, left to right. It was two -- the text above and the
    glyph on a reserved strip below it -- until 2026-08-29; the owner asked for the
    microphone on the same line as the counter, which is also what took the height of this
    window from `text + gap + glyph` down to `max(text, glyph)`.

    The glyph's space is reserved whether or not there is a fraction to draw in it, which
    is the invariant the two-row version had and this one keeps -- only now it is reserved
    horizontally. The level meter only appears once a real level sample exists, a tick or
    two into a recording, and a window that grew at that moment would jump on screen. This
    function has no way to break that, having no `progress` argument to consult.

    `hint_px` is the widest keycap hint the line may carry (`hint_width`), reserved at the
    right for the same reason: the hint changes from "lock" to "stop" mid-recording, and
    the window must not move when it does.
    """
    pad = _PADDING * dpi // 96
    glyph_w, glyph_h = glyph_box(dpi)
    width = (glyph_w + _GLYPH_GAP * dpi // 96 + label_px[0] + _LABEL_GAP * dpi // 96
             + value_px[0] + 2 * pad)
    if hint_px:
        width += _HINT_GAP * dpi // 96 + hint_px
    height = max(label_px[1], value_px[1], glyph_h) + 2 * pad
    return width, height


def live_text_left(dpi: int) -> int:
    """Where a live line's text band starts: past the padding and the glyph's reserved
    column. Unconditional, matching `live_size` -- the text must not shift sideways when
    the first level sample arrives and the microphone appears."""
    return _PADDING * dpi // 96 + glyph_box(dpi)[0] + _GLYPH_GAP * dpi // 96


def live_text_bottom(height: int, dpi: int) -> int:
    """Where the text band of a live line `height` px tall ends: the bottom padding, and
    nothing else. Kept as a function rather than inlined because it is half of the round
    trip with `live_size` that keeps the two in step, and the one place to look when the
    band is suspected of being wrong."""
    return height - _PADDING * dpi // 96


def glyph_top(height: int, dpi: int) -> int:
    """Where the glyph's box starts in a live line `height` px tall.

    Centred on the row rather than sitting on the bottom padding: on one line the
    microphone reads as part of the text, and a glyph shorter than the tallest face would
    otherwise hang below the digits. The `max` is a floor, not a centring rule -- it only
    matters if the window somehow came out shorter than the glyph, where the honest
    outcome is a glyph clipped at the *bottom* (still recognisable, still filling from
    where its foot should be) rather than one lifted off the padding.
    """
    return max(_PADDING * dpi // 96, (height - glyph_box(dpi)[1]) // 2)


def _text_extent(hdc: int, text: str) -> tuple[int, int]:
    """(width, height) of `text` in whichever font is already selected into `hdc`."""
    rect = W.RECT(0, 0, 0, 0)
    W.DrawTextW(hdc, text, -1, ctypes.byref(rect),
                W.DT_CALCRECT | W.DT_SINGLELINE | W.DT_NOPREFIX)
    return rect.right - rect.left, rect.bottom - rect.top


class StatusWindow:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._text = ""
        self._timeout = 0
        self._error = False
        self._progress: float | None = None
        self._fonts: dict[int, int] = {}
        self._mono_fonts: dict[int, int] = {}
        self._small_fonts: dict[int, int] = {}
        # The live line's keycap hint, swapped mid-run by `set_live_hint` without
        # re-measuring anything -- the window was sized for every template up front.
        self._hint: KeyHint | None = None
        self._glyphs: dict[int, int] = {}
        self._live: _LiveMode | None = None
        self._frame: LiveFrame | None = None
        # Where the live line was last put, and what it was measured for. Only the pump
        # thread touches these -- `_on_live_start`, `_follow` and `_on_dpi_changed` all
        # run there -- so they need no lock, unlike `_live`/`_frame`.
        self._live_size = (0, 0)
        self._live_dpi = 0
        self._live_point = (0, 0)
        self._proc = W.WNDPROC(self._wndproc)
        self._hwnd = self._create_window()
        self._bg_brush = W.CreateSolidBrush(W.rgb(cfg.OSD_BG))
        # The alert banner's background -- see `_on_paint`. A fourth brush rather than a
        # colour picked at paint time, for the same reason the other three are brushes:
        # `_on_paint` runs on the keyboard hook's own thread ten times a second while a
        # recording is up, and creating and destroying a GDI object per tick is both a
        # cost and a leak waiting for the one `DeleteObject` somebody forgets.
        self._alert_brush = W.CreateSolidBrush(W.rgb(cfg.OSD_BG_ALERT))
        self._track_brush = W.CreateSolidBrush(W.rgb(cfg.OSD_PROGRESS_BG))
        self._fill_brush = W.CreateSolidBrush(W.rgb(cfg.OSD_PROGRESS_FG))
        # The keycap outlines: one pen per state, built once like the brushes above.
        self._key_pen = W.CreatePen(W.PS_SOLID, 1, W.rgb(cfg.OSD_HINT_FG))
        self._key_active_pen = W.CreatePen(W.PS_SOLID, 1, W.rgb(cfg.OSD_PROGRESS_FG))

    # ------------------------------------------------------------------ window
    def _create_window(self) -> int:
        wc = W.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(W.WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
        wc.hInstance = W.GetModuleHandleW(None)
        wc.hCursor = W.LoadCursorW(None, W.int_resource(W.IDC_ARROW))
        wc.lpszClassName = _CLASS_NAME
        if not W.RegisterClassExW(ctypes.byref(wc)):
            W.raise_last_error("RegisterClassEx(OSD)")
        hwnd = W.CreateWindowExW(
            W.WS_EX_TOPMOST | W.WS_EX_TOOLWINDOW | W.WS_EX_NOACTIVATE
            | W.WS_EX_TRANSPARENT | W.WS_EX_LAYERED,
            _CLASS_NAME, _CLASS_NAME, W.WS_POPUP,
            0, 0, 10, 10, None, None, wc.hInstance, None,
        )
        if not hwnd:
            W.raise_last_error("CreateWindowEx(OSD)")
        W.SetLayeredWindowAttributes(hwnd, 0, cfg.OSD_ALPHA, W.LWA_ALPHA)
        return hwnd

    def _font(self, dpi: int) -> int:
        """A font per DPI, cached -- the OSD follows the pointer across monitors."""
        hfont = self._fonts.get(dpi)
        if hfont is None:
            height = -(cfg.OSD_FONT_PT * dpi) // 72
            hfont = W.CreateFontW(height, 0, 0, 0, 400, 0, 0, 0,
                                  1, 0, 0, 5, 0, cfg.OSD_FONT)  # DEFAULT_CHARSET, CLEARTYPE
            self._fonts[dpi] = hfont
        return hfont

    def _mono_font(self, dpi: int) -> int:
        """The face a live line's value is drawn in, cached per DPI exactly like `_font`
        -- a second cache of the same shape rather than a second scheme, so WM_DESTROY
        has one kind of thing to clean up."""
        hfont = self._mono_fonts.get(dpi)
        if hfont is None:
            height = -(cfg.OSD_FONT_PT * dpi) // 72
            hfont = W.CreateFontW(height, 0, 0, 0, 400, 0, 0, 0,
                                  1, 0, 0, 5, 0, cfg.OSD_FONT_MONO)
            self._mono_fonts[dpi] = hfont
        return hfont

    def _small_font(self, dpi: int) -> int:
        """The keycap hint's face: the line's own, a little smaller, cached per DPI."""
        hfont = self._small_fonts.get(dpi)
        if hfont is None:
            height = -((cfg.OSD_FONT_PT - _HINT_FONT_DELTA_PT) * dpi) // 72
            hfont = W.CreateFontW(height, 0, 0, 0, 400, 0, 0, 0,
                                  1, 0, 0, 5, 0, cfg.OSD_FONT)
            self._small_fonts[dpi] = hfont
        return hfont

    def _glyph(self, dpi: int) -> int:
        """The microphone region for this DPI, cached exactly like the two fonts.

        Built once and reused: `_on_paint` runs on the keyboard hook's own message-pump
        thread ten times a second for the whole length of a recording, so a region
        rebuilt per tick would be both a per-tick cost and, if anything ever forgot the
        `DeleteObject`, a per-tick leak. A failed build is cached as 0 so it is not
        retried at 10 Hz either.
        """
        rgn = self._glyphs.get(dpi)
        if rgn is None:
            rgn = _build_glyph_region(dpi)
            self._glyphs[dpi] = rgn
        return rgn

    # ------------------------------------------------------------------ public
    def show(self, text: str, timeout_ms: int = 1500, *, error: bool = False,
              progress: float | None = None) -> None:
        """Display `text`. timeout_ms=0 keeps it up until the next show()/hide().

        `progress`, 0..1, draws a filled bar under the text instead of just the number
        in it -- pass None (the default) for a plain status line with no bar.

        This also ends live mode, which is how a recording display gives way to
        "Transcribing ...", "Too short -- cancelled" or an error with nothing to change
        at the caller's end.
        """
        with self._lock:
            self._text = text
            self._timeout = timeout_ms
            self._error = error
            self._progress = progress
            self._hint = None
            # Dropped here rather than only in the wndproc, so a tick that fires between
            # this call and the posted message already finds live mode gone and stops
            # itself instead of polling a provider the caller has moved on from.
            self._live = None
            self._frame = None
        W.PostMessageW(self._hwnd, _WM_SHOW, 0, 0)

    def hide(self) -> None:
        with self._lock:
            self._hint = None
            self._live = None
            self._frame = None
        W.PostMessageW(self._hwnd, _WM_HIDE, 0, 0)

    def show_live(self, provider: LiveProvider, *, label_template: str,
                  value_template: str, interval_ms: int = cfg.REC_TICK_MS,
                  hint: KeyHint | None = None,
                  hint_templates: tuple[KeyHint, ...] = ()) -> None:
        """Drive the status line from `provider`, polled every `interval_ms` ms until the
        next ordinary `show()` or `hide()`.

        `provider()` returns `(label, value, progress, alert)`:

        * `label` is drawn in `cfg.OSD_FONT` ("REC", or a warning such as
          "REC -- no sound");
        * `value` is drawn right after it in `cfg.OSD_FONT_MONO`, so the part of the line
          that changes ten times a second sits in a fixed-advance face and its digits
          cannot shuffle sideways inside the fixed slot;
        * `progress`, 0..1, fills the microphone glyph at the left of the line from the
          bottom; `None` draws no microphone at all, which is what the first ticks of a
          recording want -- there is no level sample yet to show a fraction of, and a fake
          empty meter reads as a dead microphone. Its column is reserved either way, so
          nothing shifts when the first sample lands;
        * `alert` turns the whole line into a red banner -- `cfg.OSD_BG_ALERT` behind
          `cfg.OSD_FG_ON_ALERT`, not merely a different text colour. See `_on_paint`.

        **`provider()` runs on this window's message-pump thread, which is the keyboard
        hook's thread.** It must be fast and must not block: Windows silently unhooks a
        low-level keyboard hook whose callback overruns `LowLevelHooksTimeout` (300 ms by
        default) and the hotkey then dies with no error anywhere. Read a value somebody
        else has already computed; do not compute one here, and do no I/O. A provider that
        raises is logged once and live mode stops -- it is not retried at 10 Hz, and the
        exception never reaches the wndproc.

        Geometry is resolved **once**, when live mode starts: the window is measured
        against `label_template` + `value_template` -- the widest label and the widest
        value the caller promises to produce, e.g. "REC -- no sound" and "00:00.0" -- and
        placed once. A tick only invalidates; nothing is re-measured, re-placed or
        resized, because a window that changes width when the counter goes from 9.9s to
        10.1s, or that jumps when the label grows, is worse than no counter at all. The
        cost of that is that content wider than the templates is clipped rather than
        making room for itself. The one exception is `WM_DPICHANGED`, which is the
        opposite case: there, holding the pixel size is what would change the size on
        screen.

        `hint` is the keycap hint drawn at the right of the line, and `hint_templates`
        every hint `set_live_hint` may later swap in -- the window is sized for the widest
        of them, the same way the label and the value are sized for their templates.

        Safe to call from any thread: like `show()`, it stores state and posts a message,
        so the timer and every other Win32 call still happen on the pump thread.
        """
        templates = tuple(hint_templates) or ((hint,) if hint is not None else ())
        with self._lock:
            self._live = _LiveMode(provider, label_template, value_template, interval_ms,
                                   templates)
            self._frame = None
            self._hint = hint
        W.PostMessageW(self._hwnd, _WM_LIVE, 0, 0)

    def set_live_hint(self, hint: KeyHint | None) -> None:
        """Swap the live line's keycap hint. Any thread; it lands on the next tick.

        No message and no re-measure: the window was sized for every template when live
        mode started, and the tick repaints within `interval_ms` anyway. A call with no
        live line up is a no-op, so a hint can never resurrect a line that has gone.
        """
        with self._lock:
            if self._live is not None:
                self._hint = hint

    def destroy(self) -> None:
        if self._hwnd:
            W.DestroyWindow(self._hwnd)
            self._hwnd = 0

    # ------------------------------------------------------------------ layout
    def _measure(self, text: str, dpi: int, has_progress: bool) -> tuple[int, int]:
        pad = _PADDING * dpi // 96
        max_w = cfg.OSD_MAX_WIDTH * dpi // 96
        hdc = W.GetDC(self._hwnd)
        old = W.SelectObject(hdc, self._font(dpi))
        rect = W.RECT(0, 0, max_w - 2 * pad, 0)
        W.DrawTextW(hdc, text, -1, ctypes.byref(rect),
                    W.DT_CALCRECT | W.DT_WORDBREAK | W.DT_NOPREFIX)
        W.SelectObject(hdc, old)
        W.ReleaseDC(self._hwnd, hdc)
        height = rect.bottom
        if has_progress:
            height += (_BAR_GAP + _BAR_HEIGHT) * dpi // 96
        return rect.right + 2 * pad, height + 2 * pad

    def _measure_live(self, live: _LiveMode, dpi: int) -> tuple[int, int]:
        """The one measurement a live run gets. Each half is measured in the face it will
        actually be drawn in -- the same string is a different width in the two (46 px
        against 56 px for "00:00.0" at 11 pt/96 dpi, measured here), so measuring the
        whole line in one font would size the window wrong."""
        hdc = W.GetDC(self._hwnd)
        try:
            old = W.SelectObject(hdc, self._font(dpi))
            label_px = _text_extent(hdc, live.label_template)
            W.SelectObject(hdc, self._mono_font(dpi))
            value_px = _text_extent(hdc, live.value_template)
            W.SelectObject(hdc, self._small_font(dpi))
            hint_px = max((self._hint_extent(hdc, h, dpi) for h in live.hint_templates),
                          default=0)
            W.SelectObject(hdc, old)
        finally:
            W.ReleaseDC(self._hwnd, hdc)
        return live_size(label_px, value_px, dpi, hint_px)

    @staticmethod
    def _hint_extent(hdc: int, hint: KeyHint, dpi: int) -> int:
        """`hint_width` of `hint` in the font already selected into `hdc`."""
        return hint_width([_text_extent(hdc, k)[0] for k in hint.keys],
                          _text_extent(hdc, hint.caption)[0] if hint.caption else 0, dpi)

    def _target_monitor(self) -> tuple[W.POINT, int, int]:
        """Where this window is about to go, and at what scale: the pointer, its monitor,
        and that monitor's DPI.

        Resolved *before* anything is measured, which is the whole point. `dpi_for_window`
        answers for the monitor the window is on now -- and the OSD is created once, at
        (0, 0), and thereafter follows the pointer, so on a machine whose monitors run
        different scaling that is the DPI of wherever the *previous* line happened to be.
        Measuring at that scale and then moving the window somewhere else left the size
        and the painting disagreeing: with the paint DPI the higher of the two, a live
        line's text band came out shorter than its own text and `DT_VCENTER` centred the
        line at a negative y, so only the bottom half of the digits was on screen. That is
        BACKLOG item 23, reported from ordinary use and fixed here by asking the monitor
        the window is going to rather than the one it is leaving.
        """
        point = W.POINT()
        W.GetCursorPos(ctypes.byref(point))
        monitor = W.MonitorFromPoint(point, W.MONITOR_DEFAULTTONEAREST)
        return point, monitor, W.dpi_for_monitor(monitor)

    def _place(self, width: int, height: int, point: W.POINT,
               monitor: int) -> tuple[int, int]:
        info = W.MONITORINFO()
        info.cbSize = ctypes.sizeof(W.MONITORINFO)
        if not W.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return point.x + 16, point.y + 20
        work = info.rcWork
        if cfg.OSD_POSITION == "bottom-right":
            return work.right - width - 24, work.bottom - height - 24
        x, y = point.x + 16, point.y + 20
        # Keep the whole window on the monitor the pointer is on.
        x = max(work.left, min(x, work.right - width))
        y = max(work.top, min(y, work.bottom - height))
        return x, y

    # ------------------------------------------------------------------ wndproc
    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == _WM_SHOW:
                self._on_show(hwnd)
                return 0
            if msg == _WM_LIVE:
                self._on_live_start(hwnd)
                return 0
            if msg == W.WM_TIMER and wparam == _LIVE_TIMER_ID:
                self._on_live_tick(hwnd)
                return 0
            if msg in (_WM_HIDE, W.WM_TIMER):
                W.KillTimer(hwnd, _LIVE_TIMER_ID)
                W.KillTimer(hwnd, _TIMER_ID)
                W.ShowWindow(hwnd, W.SW_HIDE)
                return 0
            if msg == W.WM_DPICHANGED:
                self._on_dpi_changed(hwnd, wparam, lparam)
                return 0
            if msg == W.WM_PAINT:
                self._on_paint(hwnd)
                return 0
            if msg == W.WM_DESTROY:
                W.KillTimer(hwnd, _LIVE_TIMER_ID)
                with self._lock:
                    self._live = None
                    self._frame = None
                for handle in (*self._fonts.values(), *self._mono_fonts.values(),
                               *self._small_fonts.values(), *self._glyphs.values()):
                    if handle:
                        W.DeleteObject(handle)
                self._fonts.clear()
                self._mono_fonts.clear()
                self._small_fonts.clear()
                self._glyphs.clear()
                W.DeleteObject(self._bg_brush)
                W.DeleteObject(self._alert_brush)
                W.DeleteObject(self._track_brush)
                W.DeleteObject(self._fill_brush)
                W.DeleteObject(self._key_pen)
                W.DeleteObject(self._key_active_pen)
                return 0
        except Exception:
            log.exception("OSD wndproc failed (msg=0x%04X)", msg)
        return W.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_show(self, hwnd: int) -> None:
        # Only the timer, never `self._live`: `show()` has already dropped that under the
        # lock, and a `show()` immediately followed by a `show_live()` puts both messages
        # in the queue at once -- clearing the state here would wipe the live mode the
        # later call had already installed, and the recording line would never start.
        W.KillTimer(hwnd, _LIVE_TIMER_ID)
        with self._lock:
            text, timeout, progress = self._text, self._timeout, self._progress
        if not text:
            W.ShowWindow(hwnd, W.SW_HIDE)
            return
        point, monitor, dpi = self._target_monitor()
        width, height = self._measure(text, dpi, progress is not None)
        x, y = self._place(width, height, point, monitor)
        W.SetWindowPos(hwnd, W.HWND_TOPMOST, x, y, width, height, W.SWP_NOACTIVATE)
        W.ShowWindow(hwnd, W.SW_SHOWNOACTIVATE)
        W.InvalidateRect(hwnd, None, True)
        W.KillTimer(hwnd, _TIMER_ID)
        if timeout > 0:
            W.SetTimer(hwnd, _TIMER_ID, timeout, None)

    # ------------------------------------------------------------------ live mode
    def _on_live_start(self, hwnd: int) -> None:
        with self._lock:
            live = self._live
        if live is None:  # cancelled between show_live() and this message arriving
            return
        point, monitor, dpi = self._target_monitor()
        width, height = self._measure_live(live, dpi)
        # The first frame is fetched before the window is shown, so live mode never
        # flashes an empty box for one interval -- and a provider that is broken from the
        # start costs nothing on screen at all.
        if not self._poll(hwnd, live, repaint=False):
            return
        x, y = self._place(width, height, point, monitor)
        self._live_size, self._live_dpi = (width, height), dpi
        self._live_point = (point.x, point.y)
        W.SetWindowPos(hwnd, W.HWND_TOPMOST, x, y, width, height, W.SWP_NOACTIVATE)
        W.ShowWindow(hwnd, W.SW_SHOWNOACTIVATE)
        W.InvalidateRect(hwnd, None, True)
        W.KillTimer(hwnd, _TIMER_ID)  # a live line has no auto-hide of its own
        W.SetTimer(hwnd, _LIVE_TIMER_ID, live.interval_ms, None)

    def _on_dpi_changed(self, hwnd: int, wparam: int, lparam: int) -> None:
        """Windows has rescaled this window; re-measure the live line at the new DPI.

        The second half of the BACKLOG item 23 fix, and the one case where re-measuring a
        live line mid-run is right rather than the jitter `show_live` refuses to allow: a
        window whose scale has changed under it needs a different number of pixels to be
        the *same* size, so leaving the geometry frozen here is what would make it move.
        It cannot happen during an ordinary recording anyway -- the OSD is click-through
        and never dragged, so this arrives only when the display's own scaling changes or
        when `SetWindowPos` has just carried the window to another monitor, and in the
        second case `_target_monitor` has already measured for where it landed and this
        recomputes the same numbers.

        The position Windows suggests (lparam) is honoured and only the size recomputed:
        the suggestion is where the window has to be to stay on the new monitor, which is
        exactly what `_place` was trying to achieve.
        """
        with self._lock:
            live = self._live
        if live is None:
            return
        dpi = wparam & 0xFFFF or W.dpi_for_window(hwnd)
        width, height = self._measure_live(live, dpi)
        self._live_size, self._live_dpi = (width, height), dpi
        suggested = ctypes.cast(lparam, ctypes.POINTER(W.RECT))
        x, y = (suggested[0].left, suggested[0].top) if lparam else (0, 0)
        flags = W.SWP_NOACTIVATE | (W.SWP_NOMOVE if not lparam else 0)
        W.SetWindowPos(hwnd, W.HWND_TOPMOST, x, y, width, height, flags)
        W.InvalidateRect(hwnd, None, True)

    def _on_live_tick(self, hwnd: int) -> None:
        with self._lock:
            live = self._live
        if live is None:
            W.KillTimer(hwnd, _LIVE_TIMER_ID)  # a tick queued before the cancel landed
            return
        if self._poll(hwnd, live, repaint=True):
            self._follow(hwnd, live)

    def _follow(self, hwnd: int, live: _LiveMode) -> None:
        """Keep the live line under the pointer for as long as it is up.

        The owner's ask, 2026-08-29: the recording line was placed once, where the pointer
        happened to be when the key went down, and then stayed there for the whole
        recording, however far the mouse went afterwards. It follows now.

        This moves the window and does not resize it, which is the distinction the frozen
        geometry has always actually been about -- a box that changes width when the
        counter goes `9.9s` -> `10.1s` is unreadable, a box that follows the mouse is not.
        The one thing that *does* re-measure here is crossing onto a monitor at another
        scale, where holding the pixel size would change the size on screen; that is the
        same exception `WM_DPICHANGED` is, arrived at from the other direction, and it
        reuses the same two fields rather than inventing a second rule.

        Nothing happens at all while the pointer is still, which is the common case during
        a dictation -- you are talking, not moving the mouse. When it has moved, the cost
        on the keyboard hook's own thread is **23 us median, 115 us max**, measured here
        over 300 calls (`GetCursorPos` + `MonitorFromPoint` + `GetDpiForMonitor` +
        `GetMonitorInfo` + `SetWindowPos`), against that thread's 300 ms ceiling. The
        resolve half alone is 4.3 us, so the early return is nearly free.

        Under `OSD_POSITION = "bottom-right"` there is nothing to chase: the line is
        pinned to a corner of whichever monitor the pointer is on, so only a *monitor*
        change moves it -- which `_place` already decides from the same three inputs, so
        this needs no branch for it.
        """
        point, monitor, dpi = self._target_monitor()
        if (point.x, point.y) == self._live_point and dpi == self._live_dpi:
            return
        self._live_point = (point.x, point.y)
        if dpi != self._live_dpi:
            self._live_size, self._live_dpi = self._measure_live(live, dpi), dpi
        width, height = self._live_size
        x, y = self._place(width, height, point, monitor)
        W.SetWindowPos(hwnd, W.HWND_TOPMOST, x, y, width, height, W.SWP_NOACTIVATE)

    def _poll(self, hwnd: int, live: _LiveMode, *, repaint: bool) -> bool:
        """One provider call. False means live mode is over and its timer is gone."""
        try:
            frame = live.provider()
        except Exception:
            # Once, not once per tick: the timer stops here, so a provider that keeps
            # failing cannot fill the log at 10 Hz. The last frame stays on screen and the
            # window remains usable for an ordinary show().
            log.exception("OSD live provider failed -- live status line stopped")
            W.KillTimer(hwnd, _LIVE_TIMER_ID)
            with self._lock:
                # Identity-checked: if another thread has installed a *different* provider
                # since this poll began, its own _WM_LIVE is already on the way and must
                # not be cancelled by this one's failure.
                if self._live is live:
                    self._live = None
            return False
        with self._lock:
            self._frame = frame
        if repaint:
            # erase=False: _on_paint fills the whole client rect with the background brush
            # itself, so letting Windows erase first only adds a flicker on every tick.
            W.InvalidateRect(hwnd, None, False)
        return True

    # ------------------------------------------------------------------ paint
    def _on_paint(self, hwnd: int) -> None:
        with self._lock:
            text, error, progress = self._text, self._error, self._progress
            frame = self._frame
            hint = self._hint
        ps = W.PAINTSTRUCT()
        hdc = W.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            rect = W.RECT()
            W.GetClientRect(hwnd, ctypes.byref(rect))
            # The banner. `error` on a static line and `alert` on a live one are the
            # same signal to the person watching -- "this is not the normal course of
            # things" -- so they paint the same way, and the whole window changes colour
            # rather than just its text. Salmon-on-charcoal was what both used to be, and
            # it is not enough: the owner dictated three takes that recognised nothing
            # with the OSD in view the whole time and read it as an ordinary status line.
            # Resolved before the fill, because the fill is the part that has to know.
            alert = frame[3] if frame is not None else error
            W.FillRect(hdc, ctypes.byref(rect),
                       self._alert_brush if alert else self._bg_brush)
            dpi = W.dpi_for_window(hwnd)
            if frame is not None:
                self._paint_live(hdc, rect, dpi, frame)
                if hint is not None:
                    self._paint_hint(hdc, rect, dpi, hint, frame[3])
                return
            pad = _PADDING * dpi // 96
            bar_h = _BAR_HEIGHT * dpi // 96
            text_bottom = rect.bottom - pad
            if progress is not None:
                text_bottom -= bar_h + _BAR_GAP * dpi // 96
            old = W.SelectObject(hdc, self._font(dpi))
            W.SetBkMode(hdc, W.TRANSPARENT)
            W.SetTextColor(hdc, W.rgb(cfg.OSD_FG_ON_ALERT if error else cfg.OSD_FG))
            inner = W.RECT(pad, pad, rect.right - pad, text_bottom)
            W.DrawTextW(hdc, text, -1, ctypes.byref(inner),
                        W.DT_LEFT | W.DT_WORDBREAK | W.DT_NOPREFIX)
            W.SelectObject(hdc, old)
            self._paint_bar(hdc, rect, dpi, progress)
        finally:
            W.EndPaint(hwnd, ctypes.byref(ps))

    def _paint_live(self, hdc: int, rect: W.RECT, dpi: int, frame: LiveFrame) -> None:
        label, value, progress, alert = frame
        pad = _PADDING * dpi // 96
        band = W.RECT(live_text_left(dpi), pad, rect.right - pad,
                      live_text_bottom(rect.bottom, dpi))
        W.SetBkMode(hdc, W.TRANSPARENT)
        W.SetTextColor(hdc, W.rgb(cfg.OSD_FG_ON_ALERT if alert else cfg.OSD_FG))
        old = W.SelectObject(hdc, self._font(dpi))
        # Measured before it is drawn, so the value follows the label as it is on this
        # tick rather than the widest one the template allows for -- a plain "REC" would
        # otherwise sit alone with the counter pushed out to a warning's width.
        label_w, _height = _text_extent(hdc, label)
        W.DrawTextW(hdc, label, -1, ctypes.byref(band), _LIVE_TEXT_FLAGS)
        W.SelectObject(hdc, self._mono_font(dpi))
        value_rect = W.RECT(band.left + label_w + _LABEL_GAP * dpi // 96, band.top,
                            band.right, band.bottom)
        W.DrawTextW(hdc, value, -1, ctypes.byref(value_rect), _LIVE_TEXT_FLAGS)
        W.SelectObject(hdc, old)
        self._paint_glyph(hdc, rect, dpi, progress)

    def _paint_hint(self, hdc: int, rect: W.RECT, dpi: int, hint: KeyHint,
                    alert: bool) -> None:
        """The keycaps at the right of a live line, right-aligned in their reserved slot.

        An offered key is an outline with grey text; an active one is filled with the
        accent colour, which is what makes "you are latched, this is the way out" the
        loudest thing on the line short of a red banner. On a banner the grey becomes the
        banner's own text colour, because grey on red is unreadable. Pens and the null
        brush are cached or stock: this runs ten times a second on the hook's own thread.
        """
        pad = _PADDING * dpi // 96
        key_pad_x = _KEY_PAD_X * dpi // 96
        key_pad_y = _KEY_PAD_Y * dpi // 96
        gap = _KEY_GAP * dpi // 96
        radius = _KEY_RADIUS * dpi // 96
        old_font = W.SelectObject(hdc, self._small_font(dpi))
        try:
            key_w = [_text_extent(hdc, k)[0] for k in hint.keys]
            text_h = _text_extent(hdc, "Ag")[1]
            caption_w = _text_extent(hdc, hint.caption)[0] if hint.caption else 0
            x = rect.right - pad - hint_width(key_w, caption_w, dpi)
            mid = (rect.bottom - rect.top) // 2
            top = mid - text_h // 2 - key_pad_y
            bottom = mid + (text_h + 1) // 2 + key_pad_y
            dim = cfg.OSD_FG_ON_ALERT if alert else cfg.OSD_HINT_FG
            pen = self._key_active_pen if hint.active else self._key_pen
            brush = self._fill_brush if hint.active else W.GetStockObject(W.NULL_BRUSH)
            W.SetBkMode(hdc, W.TRANSPARENT)
            old_pen = W.SelectObject(hdc, pen)
            old_brush = W.SelectObject(hdc, brush)
            try:
                W.SetTextColor(hdc, W.rgb(cfg.OSD_HINT_ON_ACTIVE if hint.active else dim))
                for key, width in zip(hint.keys, key_w, strict=True):
                    right = x + width + 2 * key_pad_x
                    W.RoundRect(hdc, x, top, right, bottom, radius, radius)
                    cell = W.RECT(x, top, right, bottom)
                    W.DrawTextW(hdc, key, -1, ctypes.byref(cell), _KEY_TEXT_FLAGS)
                    x = right + gap
            finally:
                W.SelectObject(hdc, old_brush)
                W.SelectObject(hdc, old_pen)
            if hint.caption:
                bright = cfg.OSD_FG_ON_ALERT if alert else cfg.OSD_FG
                W.SetTextColor(hdc, W.rgb(bright if hint.active else dim))
                cell = W.RECT(x, rect.top, rect.right, rect.bottom)
                W.DrawTextW(hdc, hint.caption, -1, ctypes.byref(cell), _LIVE_TEXT_FLAGS)
        finally:
            W.SelectObject(hdc, old_font)

    def _paint_bar(self, hdc: int, rect: W.RECT, dpi: int, progress: float | None) -> None:
        """The transcribe line's fraction: a plain rectangle, unchanged. A decode
        percentage really is a bar; only the recording line's level is a microphone."""
        if progress is None:
            return
        pad = _PADDING * dpi // 96
        bar_h = _BAR_HEIGHT * dpi // 96
        bar = W.RECT(pad, rect.bottom - pad - bar_h, rect.right - pad, rect.bottom - pad)
        W.FillRect(hdc, ctypes.byref(bar), self._track_brush)
        fill_width = int((bar.right - bar.left) * max(0.0, min(progress, 1.0)))
        if fill_width > 0:
            fill = W.RECT(bar.left, bar.top, bar.left + fill_width, bar.bottom)
            W.FillRect(hdc, ctypes.byref(fill), self._fill_brush)

    def _paint_glyph(self, hdc: int, rect: W.RECT, dpi: int,
                     progress: float | None) -> None:
        """The recording line's level: a microphone filling from the bottom.

        Nothing at all until a real level sample exists (`progress is None`) -- the column
        stays reserved by `live_size` regardless, so the window does not grow and the text
        does not shift when the first sample lands. Otherwise the cached region becomes
        the clip and two
        `FillRect`s over the glyph's bounding box do the work: the track colour over the
        whole glyph, the fill colour over its bottom fraction. The clip is what makes the
        second rectangle look like the bottom of a microphone instead of a rectangle.

        Cost, measured here against a memory DC at 96 dpi with the cache warm: **23.0 us**
        per call, against the rectangle bar's 8.3 us -- the extra 15 us is the clip select
        and the offset. This runs on the keyboard hook's own message-pump thread ten times
        a second, which has a 300 ms ceiling before Windows silently unhooks it, so what
        matters is that the region is *cached*: building one is 90 us, and rebuilding it
        per tick would be both that cost and, on any slip, a leaked GDI handle per tick.
        """
        if progress is None:
            return
        rgn = self._glyph(dpi)
        if not rgn:
            return
        width, height = glyph_box(dpi)
        left = _PADDING * dpi // 96
        top = glyph_top(rect.bottom, dpi)
        # The region is cached at the origin and moved into place for the duration of the
        # paint, then moved back -- one region per DPI, not one per window position, and
        # `OffsetRgn` is cheaper than rebuilding it. The finally is not decoration: an
        # offset left behind would put the next tick's clip in the wrong place.
        W.OffsetRgn(rgn, left, top)
        try:
            saved = W.SaveDC(hdc)
            try:
                # RGN_AND, not SelectClipRgn: BeginPaint's DC already carries the update
                # region, and replacing it would let a partial repaint paint outside it.
                W.ExtSelectClipRgn(hdc, rgn, W.RGN_AND)
                box = W.RECT(left, top, left + width, top + height)
                W.FillRect(hdc, ctypes.byref(box), self._track_brush)
                filled = glyph_fill_height(height, progress)
                if filled > 0:
                    fill = W.RECT(left, top + height - filled, left + width, top + height)
                    W.FillRect(hdc, ctypes.byref(fill), self._fill_brush)
            finally:
                if saved:
                    W.RestoreDC(hdc, saved)
        finally:
            W.OffsetRgn(rgn, -left, -top)
