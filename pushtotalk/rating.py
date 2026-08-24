"""The F2 popup: rate the last dictation, and optionally record a correction.

Modeled directly on `osd.StatusWindow` -- same hand-painted GDI, same thread as the
keyboard hook -- because this is exactly the kind of small, fast, always-on-top widget
that file's docstring already justifies not building in Dear PyGui: a chooser window is
opened deliberately and stays up for seconds, this pops up unbidden after every dictation
and must never cost anything noticeable, let alone risk a second Dear PyGui context while
`micui.py` or `review.py` might already have one open.

Three differences from `StatusWindow` matter, all about *receiving* a click without
stealing focus from whatever window the user is actually correcting text in:

* `WS_EX_TRANSPARENT` is dropped -- the OSD is deliberately click-through, this is the
  opposite, it exists to be clicked.
* `WM_MOUSEACTIVATE` answers `MA_NOACTIVATE` unconditionally, so a click never brings this
  window (or this process) to the foreground. `WS_EX_NOACTIVATE` alone only stops
  `ShowWindow`/`SetWindowPos` from activating it; without answering this message a mouse
  click activates it anyway, which is the whole point of `WM_MOUSEACTIVATE` existing as a
  message Windows asks the window about before deciding.
* `WM_LBUTTONDOWN` hit-tests the three button rectangles built at `show()` time (via the
  real `PtInRect`, not hand-rolled arithmetic) and invokes the caller's callback.

The popup auto-hides on a timer if nothing is clicked (`MARK_POPUP_TIMEOUT_MS`), the same
`SetTimer`/`KillTimer` shape as the OSD's own timeout -- a rating nobody acts on must not
linger on screen forever.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable

from . import config as cfg
from . import winapi as W

log = logging.getLogger(__name__)

_WM_SHOW = W.WM_APP + 3
_TIMER_ID = 1
_CLASS_NAME = "PushToTalkRating"

_PADDING = 14  # px at 96 dpi, around the whole popup
_BUTTON_GAP = 8  # px at 96 dpi, between buttons
_BUTTON_PAD_X = 18  # px at 96 dpi, inside each button, either side of the label
_BUTTON_HEIGHT = 32  # px at 96 dpi

# (internal token, Russian label). The token is what ends up in <stem>.rating.txt via
# archive.write_rating -- English internal state, Russian-facing text, the same split
# archive.verdict already uses for unreviewed/confirmed/corrected.
LABELS: tuple[tuple[str, str], ...] = (
    ("ideal", "Идеально"),
    ("normal", "Нормально"),
    ("bad", "Плохо"),
)


def hit_test(point: tuple[int, int], rects: list[tuple[str, W.RECT]]) -> str | None:
    """Which of `rects` (token, RECT in the same coordinate space as `point`) contains
    it, or None. A thin wrapper over the real Win32 `PtInRect` -- pure geometry, no
    window needed, which is what makes this testable without faking GDI."""
    pt = W.POINT(point[0], point[1])
    for token, rect in rects:
        if W.PtInRect(ctypes.byref(rect), pt):
            return token
    return None


class RatingPopup:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._callback: Callable[[str], None] | None = None
        self._rects: list[tuple[str, W.RECT]] = []
        self._fonts: dict[int, int] = {}
        self._proc = W.WNDPROC(self._wndproc)
        self._hwnd = self._create_window()
        self._bg_brush = W.CreateSolidBrush(W.rgb(cfg.OSD_BG))
        self._button_brush = W.CreateSolidBrush(W.rgb(cfg.OSD_PROGRESS_BG))

    # ------------------------------------------------------------------ window
    def _create_window(self) -> int:
        wc = W.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(W.WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
        wc.hInstance = W.GetModuleHandleW(None)
        wc.hCursor = W.LoadCursorW(None, W.int_resource(W.IDC_ARROW))
        wc.lpszClassName = _CLASS_NAME
        if not W.RegisterClassExW(ctypes.byref(wc)):
            # Harmless if a previous RatingPopup in this same process already registered
            # it (there is normally only one, but tests construct several) -- anything
            # else is a real failure.
            if ctypes.get_last_error() != W.ERROR_CLASS_ALREADY_EXISTS:
                W.raise_last_error("RegisterClassEx(Rating)")
        # No WS_EX_TRANSPARENT: unlike the OSD, this window must receive clicks.
        hwnd = W.CreateWindowExW(
            W.WS_EX_TOPMOST | W.WS_EX_TOOLWINDOW | W.WS_EX_NOACTIVATE | W.WS_EX_LAYERED,
            _CLASS_NAME, _CLASS_NAME, W.WS_POPUP,
            0, 0, 10, 10, None, None, wc.hInstance, None,
        )
        if not hwnd:
            W.raise_last_error("CreateWindowEx(Rating)")
        W.SetLayeredWindowAttributes(hwnd, 0, cfg.OSD_ALPHA, W.LWA_ALPHA)
        return hwnd

    def _font(self, dpi: int) -> int:
        hfont = self._fonts.get(dpi)
        if hfont is None:
            height = -(cfg.OSD_FONT_PT * dpi) // 72
            hfont = W.CreateFontW(height, 0, 0, 0, 400, 0, 0, 0,
                                  1, 0, 0, 5, 0, cfg.OSD_FONT)  # DEFAULT_CHARSET, CLEARTYPE
            self._fonts[dpi] = hfont
        return hfont

    # ------------------------------------------------------------------ public
    def show(self, on_result: Callable[[str], None]) -> None:
        """Pop up near the cursor. `on_result` runs on this window's thread (the same
        thread as the keyboard hook) with one of "ideal"/"normal"/"bad" -- exactly once,
        and only if a button is actually clicked before the popup times out."""
        with self._lock:
            self._callback = on_result
        W.PostMessageW(self._hwnd, _WM_SHOW, 0, 0)

    def destroy(self) -> None:
        if self._hwnd:
            W.DestroyWindow(self._hwnd)
            self._hwnd = 0

    # ------------------------------------------------------------------ layout
    def _measure_label(self, hdc, dpi: int, text: str) -> int:
        rect = W.RECT(0, 0, 0, 0)
        W.DrawTextW(hdc, text, -1, ctypes.byref(rect), W.DT_CALCRECT | W.DT_NOPREFIX)
        return rect.right - rect.left

    def _layout(self, dpi: int) -> tuple[int, int, list[tuple[str, str, W.RECT]]]:
        """(width, height, [(token, label, RECT in client coordinates)])."""
        pad = _PADDING * dpi // 96
        gap = _BUTTON_GAP * dpi // 96
        pad_x = _BUTTON_PAD_X * dpi // 96
        button_h = _BUTTON_HEIGHT * dpi // 96

        hdc = W.GetDC(self._hwnd)
        old = W.SelectObject(hdc, self._font(dpi))
        widths = [self._measure_label(hdc, dpi, label) + 2 * pad_x for _t, label in LABELS]
        W.SelectObject(hdc, old)
        W.ReleaseDC(self._hwnd, hdc)

        buttons = []
        x = pad
        for (token, label), width in zip(LABELS, widths):
            rect = W.RECT(x, pad, x + width, pad + button_h)
            buttons.append((token, label, rect))
            x += width + gap
        total_width = x - gap + pad
        total_height = button_h + 2 * pad
        return total_width, total_height, buttons

    def _place(self, width: int, height: int) -> tuple[int, int]:
        """Near the cursor, clamped to the monitor it is on -- same idea as
        `osd.StatusWindow._place`'s cursor branch (this popup does not honour
        OSD_POSITION: it is meant to appear right where the click that dismisses it will
        happen, not pinned to a corner)."""
        point = W.POINT()
        W.GetCursorPos(ctypes.byref(point))
        info = W.MONITORINFO()
        info.cbSize = ctypes.sizeof(W.MONITORINFO)
        monitor = W.MonitorFromPoint(point, W.MONITOR_DEFAULTTONEAREST)
        if not W.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return point.x + 16, point.y + 20
        work = info.rcWork
        x, y = point.x + 16, point.y + 20
        x = max(work.left, min(x, work.right - width))
        y = max(work.top, min(y, work.bottom - height))
        return x, y

    # ------------------------------------------------------------------ wndproc
    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == W.WM_MOUSEACTIVATE:
                # Answered unconditionally: a click on this popup must never bring it (or
                # this process) to the foreground, or the point of WS_EX_NOACTIVATE would
                # only hold up until the first click.
                return W.MA_NOACTIVATE
            if msg == _WM_SHOW:
                self._on_show(hwnd)
                return 0
            if msg == W.WM_LBUTTONDOWN:
                self._on_click(lparam)
                return 0
            if msg == W.WM_TIMER:
                self._on_timeout(hwnd)
                return 0
            if msg == W.WM_PAINT:
                self._on_paint(hwnd)
                return 0
            if msg == W.WM_DESTROY:
                for hfont in self._fonts.values():
                    W.DeleteObject(hfont)
                self._fonts.clear()
                W.DeleteObject(self._bg_brush)
                W.DeleteObject(self._button_brush)
                return 0
        except Exception:
            log.exception("rating popup wndproc failed (msg=0x%04X)", msg)
        return W.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_show(self, hwnd: int) -> None:
        dpi = W.dpi_for_window(hwnd)
        width, height, buttons = self._layout(dpi)
        self._rects = [(token, rect) for token, _label, rect in buttons]
        x, y = self._place(width, height)
        W.SetWindowPos(hwnd, W.HWND_TOPMOST, x, y, width, height, W.SWP_NOACTIVATE)
        W.ShowWindow(hwnd, W.SW_SHOWNOACTIVATE)
        W.InvalidateRect(hwnd, None, True)
        W.KillTimer(hwnd, _TIMER_ID)
        W.SetTimer(hwnd, _TIMER_ID, cfg.MARK_POPUP_TIMEOUT_MS, None)

    def _on_click(self, lparam: int) -> None:
        x = lparam & 0xFFFF
        y = (lparam >> 16) & 0xFFFF
        token = hit_test((x, y), self._rects)
        if token is None:
            return
        W.KillTimer(self._hwnd, _TIMER_ID)
        W.ShowWindow(self._hwnd, W.SW_HIDE)
        with self._lock:
            callback, self._callback = self._callback, None
        if callback is not None:
            callback(token)

    def _on_timeout(self, hwnd: int) -> None:
        W.KillTimer(hwnd, _TIMER_ID)
        W.ShowWindow(hwnd, W.SW_HIDE)
        with self._lock:
            self._callback = None

    def _on_paint(self, hwnd: int) -> None:
        with self._lock:
            rects = list(self._rects)
        ps = W.PAINTSTRUCT()
        hdc = W.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            rect = W.RECT()
            W.GetClientRect(hwnd, ctypes.byref(rect))
            W.FillRect(hdc, ctypes.byref(rect), self._bg_brush)
            dpi = W.dpi_for_window(hwnd)
            old = W.SelectObject(hdc, self._font(dpi))
            W.SetBkMode(hdc, W.TRANSPARENT)
            W.SetTextColor(hdc, W.rgb(cfg.OSD_FG))
            labels = dict(LABELS)
            for token, button_rect in rects:
                W.FillRect(hdc, ctypes.byref(button_rect), self._button_brush)
                W.DrawTextW(hdc, labels[token], -1, ctypes.byref(button_rect),
                            W.DT_CENTER | W.DT_VCENTER | W.DT_SINGLELINE | W.DT_NOPREFIX)
            W.SelectObject(hdc, old)
        finally:
            W.EndPaint(hwnd, ctypes.byref(ps))
