"""The status OSD, and in particular its live (self-updating) line.

`live_size`/`live_text_bottom` are pure geometry -- given two measured text extents they
answer how big the window has to be and where its text band ends, with no window
involved, so the "the bar's height is always reserved" rule is checkable directly rather
than by squinting at a screenshot.

Everything else here builds a real `StatusWindow` and pumps a real message loop, the same
way `tests/test_rating.py` drives the rating popup: the point of live mode is what Windows
actually does with a repeating `SetTimer` and a `WM_PAINT`, which a faked GDI surface
could never show. The window is `WS_EX_NOACTIVATE`, so nothing here steals focus, but it
does paint a small box next to the pointer for a second or two -- hence the integration
mark on that half.
"""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

import pytest

from pushtotalk import config as cfg
from pushtotalk import osd
from pushtotalk import winapi as W

# Only this test needs the real outer rectangle of a window (to prove it never moves or
# resizes), so the binding lives here rather than in winapi.py, which only declares what
# the application itself calls.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_GetWindowRect = _user32.GetWindowRect
_GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(W.RECT)]
_GetWindowRect.restype = wintypes.BOOL

# Reading a pixel back out of the OSD's own DC is the only way to tell "the glyph was
# painted" from "nothing threw", and in particular the only way to prove that the clip
# region really clips -- an unclipped FillRect would paint the whole bounding box and
# every assertion about the shape's *outside* would fail.
_GetPixel = _gdi32.GetPixel
_GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_GetPixel.restype = wintypes.COLORREF
_CLR_INVALID = 0xFFFFFFFF

# The leak check. GR_GDIOBJECTS (0) is this process's live GDI handle count, which is what
# a region created per repaint and never deleted would walk straight up: the recording
# line repaints ten times a second for as long as a recording lasts.
_GR_GDIOBJECTS = 0
_GetGuiResources = _user32.GetGuiResources
_GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_GetGuiResources.restype = wintypes.DWORD
_GetCurrentProcess = _kernel32.GetCurrentProcess
_GetCurrentProcess.argtypes = []
_GetCurrentProcess.restype = wintypes.HANDLE


def _gdi_objects() -> int:
    return _GetGuiResources(_GetCurrentProcess(), _GR_GDIOBJECTS)


# ------------------------------------------------------------------ pure geometry
def test_live_size_is_both_halves_plus_the_gap_and_the_padding() -> None:
    width, _height = osd.live_size((100, 20), (60, 18), 96)
    assert width == 100 + osd._LABEL_GAP + 60 + 2 * osd._PADDING


def test_live_size_reserves_the_glyph_strip_with_no_progress_anywhere_in_sight() -> None:
    """`live_size` has no way to be told whether there is a fraction to draw -- that is
    the point. The strip is there from the first tick, so the window cannot grow when the
    first level sample arrives.

    It is the microphone glyph's height that is reserved, not the transcribe bar's 4 px
    rule: the recording line draws a glyph, and the two are different sizes.
    """
    _width, height = osd.live_size((100, 20), (60, 18), 96)
    assert height == 20 + osd._BAR_GAP + osd._GLYPH_H + 2 * osd._PADDING
    assert osd._GLYPH_H > osd._BAR_HEIGHT, "a microphone that fits in a 4 px rule?"


def test_live_size_uses_the_taller_of_the_two_faces() -> None:
    """Segoe UI and Consolas do not have the same line height at the same point size
    (20 px against 18 px at 11 pt/96 dpi on this machine), so the band has to fit the
    taller one whichever way round the caller's templates measure."""
    _w1, tall_label = osd.live_size((100, 20), (60, 18), 96)
    _w2, tall_value = osd.live_size((100, 18), (60, 20), 96)
    assert tall_label == tall_value


def test_live_text_bottom_matches_the_band_live_size_allowed_for() -> None:
    """The round trip that keeps `_paint_live` honest: the band it draws into is exactly
    the text height `live_size` reserved, so the text sits in the same place whether or
    not the bar below it is being painted."""
    _width, height = osd.live_size((100, 20), (60, 18), 96)
    assert osd.live_text_bottom(height, 96) - osd._PADDING == 20


def test_live_geometry_scales_with_dpi() -> None:
    """The measured extents come from a DPI-specific font, so only the padding, gap and
    bar scale here -- but they must, or a 125% display gets a cramped box."""
    width, height = osd.live_size((200, 40), (120, 36), 192)
    assert width == 200 + 2 * osd._LABEL_GAP + 120 + 4 * osd._PADDING
    assert height == 40 + 2 * (osd._BAR_GAP + osd._GLYPH_H) + 4 * osd._PADDING
    assert osd.live_text_bottom(height, 192) - 2 * osd._PADDING == 40


# ------------------------------------------------------------------ the glyph, on paper
# The microphone is combined out of six rectangles (four shapes, two of which are the
# outer and inner ellipse of the bracket's ring). Those rectangles are pure arithmetic and
# are checked here without a GDI handle in sight; that the combined region then really
# fills from the bottom is what the pixel tests further down are for.
_DPIS = (96, 120, 144, 192)


@pytest.mark.parametrize("dpi", _DPIS)
def test_glyph_box_scales_with_dpi(dpi: int) -> None:
    assert osd.glyph_box(dpi) == (osd._GLYPH_W * dpi // 96, osd._GLYPH_H * dpi // 96)


@pytest.mark.parametrize("dpi", _DPIS)
def test_every_glyph_part_stays_inside_the_box(dpi: int) -> None:
    """Nothing may stick out: the fill rectangle is the box, so a part outside it would
    be clipped to nothing and the glyph would silently lose a limb."""
    width, height = osd.glyph_box(dpi)
    for name, (x1, y1, x2, y2) in osd.glyph_rects(dpi)._asdict().items():
        assert 0 <= x1 < x2 <= width, name
        assert 0 <= y1 < y2 <= height, name


@pytest.mark.parametrize("dpi", _DPIS)
def test_every_glyph_part_is_symmetric_about_the_centre_line(dpi: int) -> None:
    """Scaling both edges the same way does not survive a fractional scale -- at 125% it
    gave the bracket a 2 px left arm and a 3 px right one. `glyph_rects` measures the
    right edge back from the right of the box instead, which makes this hold exactly."""
    width, _height = osd.glyph_box(dpi)
    for name, (x1, _y1, x2, _y2) in osd.glyph_rects(dpi)._asdict().items():
        assert x1 + x2 == width, f"{name} is off centre at {dpi} dpi"


@pytest.mark.parametrize("dpi", _DPIS)
def test_the_bracket_ring_has_thickness_at_every_dpi(dpi: int) -> None:
    """The U is an outer ellipse minus an inner one. If the two ever met, the bracket
    would vanish and the glyph would read as a lollipop."""
    r = osd.glyph_rects(dpi)
    assert r.ring_outer[0] < r.ring_inner[0], "no left arm"
    assert r.ring_inner[2] < r.ring_outer[2], "no right arm"
    assert r.ring_inner[3] < r.ring_outer[3], "no bottom of the bracket"


@pytest.mark.parametrize("dpi", _DPIS)
def test_the_glyph_stacks_body_bracket_stem_foot_with_no_gaps(dpi: int) -> None:
    """Top to bottom, and joined: the stem deliberately starts *inside* the bracket
    because a GDI elliptic region tapers away over its last row or two, which left a
    one-pixel gap at 96 dpi when the stem began at the ring's nominal bottom edge."""
    _width, height = osd.glyph_box(dpi)
    r = osd.glyph_rects(dpi)
    assert r.body[3] <= r.ring_band[1], "the body hangs into the bracket's band"
    assert r.stem[1] < r.ring_outer[3], "the stem does not reach up into the bracket"
    assert r.stem[3] == r.foot[1], "a gap between the stem and the foot"
    assert r.foot[3] == height, "the foot is not the bottom of the glyph"
    assert r.stem[2] - r.stem[0] < r.foot[2] - r.foot[0], "the foot is not wider"


@pytest.mark.parametrize(("progress", "filled"), [
    (0.0, 0), (0.25, 5), (0.5, 10), (1.0, 20),
    (-1.0, 0), (2.0, 20),  # a provider that overshoots must not paint outside the box
])
def test_glyph_fill_height_is_clamped(progress: float, filled: int) -> None:
    assert osd.glyph_fill_height(20, progress) == filled


# ------------------------------------------------------------------ real window
def _pump(seconds: float) -> None:
    msg = W.MSG()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        pumped = False
        while W.PeekMessageW(ctypes.byref(msg), None, 0, 0, W.PM_REMOVE):
            W.TranslateMessage(ctypes.byref(msg))
            W.DispatchMessageW(ctypes.byref(msg))
            pumped = True
        if not pumped:
            time.sleep(0.005)


def _pump_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        _pump(0.02)
    return predicate()


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = W.RECT()
    assert _GetWindowRect(hwnd, ctypes.byref(rect)), "GetWindowRect failed"
    return rect.left, rect.top, rect.right, rect.bottom


class _Ticker:
    """A provider whose every frame differs from the last in the ways that would move a
    window that re-measured itself: the value gets wider, the label grows a warning, the
    bar appears and the alert colour flips."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> osd.LiveFrame:
        self.calls += 1
        n = self.calls
        label = "REC" if n % 3 else "REC - no sound"
        value = "0.1" if n == 1 else f"{n:02d}:{n:02d}.{n % 10}"
        progress = None if n < 3 else min(1.0, n / 12)
        return label, value, progress, n % 3 == 0


class _Boom:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> osd.LiveFrame:
        self.calls += 1
        raise RuntimeError("provider exploded")


@pytest.fixture(scope="module")
def _status_window():
    """One `StatusWindow` for the whole module.

    `StatusWindow._create_window` raises if `RegisterClassExW` fails, and the class stays
    registered for the life of the process even after `DestroyWindow` -- so a second
    instance, before or after the first is destroyed, cannot be created here at all. The
    application only ever builds one, for the life of the process, which is what this
    mirrors.
    """
    status = osd.StatusWindow()
    yield status
    status.destroy()
    _pump(0.1)  # let WM_DESTROY run, so the font/brush cleanup is exercised too


@pytest.fixture
def window(_status_window):
    """The shared window, with live mode off and hidden whatever the previous test left
    behind. Deliberately not autouse: the geometry tests above need no window at all, and
    CI (`-m "not integration"`) must never end up creating one."""
    _status_window.hide()
    _pump(0.1)
    return _status_window


@pytest.mark.integration
def test_show_live_ticks_repeatedly_without_moving_or_resizing_the_window(
    window, caplog,
) -> None:
    ticker = _Ticker()
    with caplog.at_level(logging.ERROR, logger="pushtotalk.osd"):
        window.show_live(ticker, label_template="REC - no sound",
                         value_template="00:00.0", interval_ms=30)
        assert _pump_until(lambda: ticker.calls >= 1), "the first frame never arrived"
        first = _window_rect(window._hwnd)
        seen = {first}
        deadline = time.monotonic() + 3.0
        while ticker.calls < 6 and time.monotonic() < deadline:
            _pump(0.02)
            seen.add(_window_rect(window._hwnd))

    assert ticker.calls >= 6, f"only {ticker.calls} ticks in 3 s at 30 ms"
    assert seen == {first}, f"the window moved or resized: {seen}"
    assert W.IsWindowVisible(window._hwnd)
    # WM_PAINT ran on frames with and without a bar, and with the alert colour -- a paint
    # that threw would have been swallowed and logged by the wndproc, not raised here.
    assert [r.getMessage() for r in caplog.records if r.name == "pushtotalk.osd"] == []


@pytest.mark.integration
def test_the_first_frame_is_fetched_before_the_window_appears(window) -> None:
    """Otherwise live mode would flash an empty box for a whole interval."""
    ticker = _Ticker()
    window.show_live(ticker, label_template="REC", value_template="00:00.0",
                     interval_ms=1000)
    assert _pump_until(lambda: W.IsWindowVisible(window._hwnd), 1.0)
    assert ticker.calls == 1, "the window was shown without polling the provider first"


@pytest.mark.integration
def test_an_ordinary_show_ends_live_mode(window) -> None:
    ticker = _Ticker()
    window.show_live(ticker, label_template="REC", value_template="00:00.0",
                     interval_ms=30)
    assert _pump_until(lambda: ticker.calls >= 2)

    window.show("Transcribing ...", 0)
    _pump(0.2)
    settled = ticker.calls
    _pump(0.4)  # more than ten ticks' worth, had the timer survived

    assert ticker.calls == settled
    assert window._live is None
    assert window._frame is None
    assert W.IsWindowVisible(window._hwnd), "the ordinary line should still be up"


@pytest.mark.integration
def test_hide_ends_live_mode(window) -> None:
    ticker = _Ticker()
    window.show_live(ticker, label_template="REC", value_template="00:00.0",
                     interval_ms=30)
    assert _pump_until(lambda: ticker.calls >= 2)

    window.hide()
    _pump(0.2)
    settled = ticker.calls
    _pump(0.4)

    assert ticker.calls == settled
    assert not W.IsWindowVisible(window._hwnd)


@pytest.mark.integration
def test_the_auto_hide_timer_does_not_stop_a_live_line(window) -> None:
    """The two timers have separate ids for this reason: a `show()` with a timeout left
    pending must not take the recording display down with it when it fires."""
    window.show("Recording failed to start", 60)  # fires almost immediately
    ticker = _Ticker()
    window.show_live(ticker, label_template="REC", value_template="00:00.0",
                     interval_ms=30)
    assert _pump_until(lambda: ticker.calls >= 1)
    _pump(0.3)  # well past the 60 ms auto-hide

    assert ticker.calls >= 4
    assert W.IsWindowVisible(window._hwnd)


@pytest.mark.integration
def test_a_raising_provider_is_logged_once_and_stops_the_timer(window, caplog) -> None:
    boom = _Boom()
    with caplog.at_level(logging.ERROR, logger="pushtotalk.osd"):
        window.show_live(boom, label_template="REC", value_template="00:00.0",
                         interval_ms=30)
        _pump(0.5)  # sixteen ticks' worth, had the timer survived the first failure

    assert boom.calls == 1
    failures = [r for r in caplog.records if r.name == "pushtotalk.osd"]
    assert len(failures) == 1, f"expected one log line, got {len(failures)}"
    assert "live status line stopped" in failures[0].getMessage()
    assert failures[0].exc_info is not None, "the traceback was not logged"
    assert window._live is None
    # Nothing was ever shown: the failure happened on the first poll, before the window
    # was placed, so live mode cost nothing on screen either.
    assert not W.IsWindowVisible(window._hwnd)

    # ... and the window is still usable afterwards.
    window.show("still alive", 0)
    assert _pump_until(lambda: W.IsWindowVisible(window._hwnd), 1.0)


@pytest.mark.integration
def test_show_live_defaults_to_the_configured_recording_tick(window) -> None:
    ticker = _Ticker()
    window.show_live(ticker, label_template="REC", value_template="00:00.0")
    started = time.monotonic()
    assert _pump_until(lambda: ticker.calls >= 4)
    elapsed = time.monotonic() - started

    # Four frames: one at show_live time plus three ticks. Only the lower bound is
    # asserted -- a Win32 timer may fire late under load, but it cannot fire early.
    assert elapsed >= 3 * cfg.REC_TICK_MS / 1000 * 0.9


# ------------------------------------------------------------------ the glyph, in pixels
class _Fixed:
    """A provider that repeats one frame, so a pixel can be read at a known `progress`."""

    def __init__(self, progress: float | None) -> None:
        self.progress = progress
        self.calls = 0

    def __call__(self) -> osd.LiveFrame:
        self.calls += 1
        return "REC", "00:01.0", self.progress, False


def _drain() -> None:
    msg = W.MSG()
    while W.PeekMessageW(ctypes.byref(msg), None, 0, 0, W.PM_REMOVE):
        W.TranslateMessage(ctypes.byref(msg))
        W.DispatchMessageW(ctypes.byref(msg))


def _client_size(hwnd: int) -> tuple[int, int]:
    rect = W.RECT()
    W.GetClientRect(hwnd, ctypes.byref(rect))
    return rect.right, rect.bottom


def _show_fixed(window, progress: float | None) -> _Fixed:
    """Put one frame on screen and leave it there -- the interval is long enough that no
    tick can repaint between the call and the pixels being read."""
    provider = _Fixed(progress)
    window.show_live(provider, label_template="REC - no sound",
                     value_template="00:00.0", interval_ms=60_000)
    assert _pump_until(lambda: W.IsWindowVisible(window._hwnd), 2.0)
    _pump(0.1)  # let the WM_PAINT that follows ShowWindow/InvalidateRect run
    return provider


def _grid(hwnd: int) -> tuple[dict[tuple[int, int], int], int, int, int, int]:
    """Every pixel of the glyph's bounding box, keyed by its offset within it, plus the
    box's own (left, top, width, height) in client coordinates."""
    dpi = W.dpi_for_window(hwnd)
    _client_w, client_h = _client_size(hwnd)
    gw, gh = osd.glyph_box(dpi)
    left = osd._PADDING * dpi // 96
    top = client_h - left - gh
    hdc = W.GetDC(hwnd)
    try:
        pixels = {(x, y): _GetPixel(hdc, left + x, top + y)
                  for y in range(gh) for x in range(gw)}
    finally:
        W.ReleaseDC(hwnd, hdc)
    if any(value == _CLR_INVALID for value in pixels.values()):
        pytest.skip("the OSD's DC cannot be read back on this desktop")
    return pixels, left, top, gw, gh


@pytest.mark.integration
def test_no_glyph_at_all_until_a_real_level_sample_exists(window) -> None:
    """`progress is None` draws nothing -- but `live_size` reserved the strip anyway, so
    the box is there, empty, and the window will not grow when the first sample lands."""
    _show_fixed(window, None)
    pixels, _left, _top, _gw, _gh = _grid(window._hwnd)

    assert set(pixels.values()) == {W.rgb(cfg.OSD_BG)}, "something was drawn with no level"


@pytest.mark.integration
@pytest.mark.parametrize("progress", [0.0, 0.5, 1.0])
def test_the_glyph_fills_from_the_bottom(window, progress: float) -> None:
    """The whole point of the change: the level rises through a microphone shape.

    Read as three populations -- the glyph's pixels above the fill line, the glyph's
    pixels below it, and everything in the bounding box that is not glyph at all.
    """
    _show_fixed(window, progress)
    pixels, _left, _top, gw, gh = _grid(window._hwnd)
    filled = osd.glyph_fill_height(gh, progress)
    fill_top = gh - filled

    track = {xy for xy, c in pixels.items() if c == W.rgb(cfg.OSD_PROGRESS_BG)}
    fill = {xy for xy, c in pixels.items() if c == W.rgb(cfg.OSD_PROGRESS_FG)}
    background = {xy for xy, c in pixels.items() if c == W.rgb(cfg.OSD_BG)}

    assert track | fill | background == set(pixels), "an unexpected colour was painted"
    assert fill == {xy for xy in track | fill if xy[1] >= fill_top}, (
        "the fill is not exactly the glyph below the fill line")
    if progress == 0.0:
        assert not fill and track, "the empty glyph should be all track and no fill"
    if progress == 1.0:
        assert fill and not track, "a full glyph should be all fill and no track"
    # The clip really clipped: the corners of the bounding box are outside the capsule and
    # outside the foot, so they must still be the window's background whatever the level.
    for corner in ((0, 0), (gw - 1, 0), (0, gh - 1), (gw - 1, gh - 1)):
        assert pixels[corner] == W.rgb(cfg.OSD_BG), f"{corner} was painted"
    assert len(background) > len(track | fill) // 4, (
        "the glyph filled nearly its whole box -- the clip region did not clip")


@pytest.mark.integration
def test_the_glyph_is_a_microphone_and_not_a_rectangle(window) -> None:
    """A shape check rather than a pixel check: the widest row of a filled glyph is its
    foot at the very bottom, and the row just above the foot (the stem) is much narrower.
    A rectangle -- what this change replaces -- would have every row the same width."""
    _show_fixed(window, 1.0)
    pixels, _left, _top, gw, gh = _grid(window._hwnd)
    painted = {xy for xy, c in pixels.items() if c != W.rgb(cfg.OSD_BG)}
    rows = [len({x for x, y in painted if y == row}) for row in range(gh)]

    assert rows[gh - 1] == max(rows), "the widest row is not the foot"
    assert rows[0] < rows[gh - 1], "the top of the glyph is as wide as its foot"
    stem_row = osd.glyph_rects(W.dpi_for_window(window._hwnd)).foot[1] - 1
    assert rows[stem_row] * 2 < rows[gh - 1], "no waist between the bracket and the foot"
    assert max(rows) < gw, "some row spans the whole box -- that is a rectangle"


@pytest.mark.integration
def test_repainting_the_glyph_leaks_no_gdi_objects(window, monkeypatch) -> None:
    """The single most likely defect in a region-based painter. The regions are cached per
    DPI and destroyed in WM_DESTROY; every intermediate shape `_build_glyph_region`
    combines is deleted there and then. If any of that were wrong, this process's GDI
    handle count would climb once per repaint -- ten times a second, all recording long.
    """
    _show_fixed(window, 0.5)
    painted = []
    real = window._paint_glyph

    def counted(*args, **kwargs):
        painted.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(window, "_paint_glyph", counted)

    _drain()
    before = _gdi_objects()
    assert before, "GetGuiResources returned nothing to compare against"
    for _ in range(400):
        W.InvalidateRect(window._hwnd, None, False)
        _drain()
    after = _gdi_objects()

    assert len(painted) >= 400, f"only {len(painted)} repaints actually happened"
    # Measured flat at 9 handles over 1000 repaints here; the two-handle slack is only so
    # that an unrelated cache (a font, a region for a second monitor's DPI) cannot make
    # this flaky. It cannot hide the defect it is here for: dropping the per-DPI cache and
    # rebuilding the region each time reads +400 over the same 400 repaints, measured.
    assert after <= before + 2, f"GDI objects grew {before} -> {after} over 400 repaints"
