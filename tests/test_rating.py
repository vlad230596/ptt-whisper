"""The F2 rating popup.

`hit_test` is pure geometry (a thin wrapper over the real `PtInRect`) and needs no window
at all. Everything else here builds a real popup and drives it with real input, the same
way `tests/test_paste.py` drives `paste.deliver` -- a real click is what proves
`WM_MOUSEACTIVATE` actually keeps the foreground window it is supposed to, which a faked
GDI surface could never show.

Takes focus and moves the real mouse cursor for well under a second while it runs.
Deselect with `-m "not integration"`.
"""

from __future__ import annotations

import ctypes
import time

import pytest

from pushtotalk import rating
from pushtotalk import winapi as W

pytestmark = pytest.mark.integration

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
WS_OVERLAPPEDWINDOW = 0x00CF0000
SW_SHOW = 5
_CLASS_NAME = "PushToTalkRatingTestTarget"


# ------------------------------------------------------------------ pure hit test
def _rect(left: int, top: int, right: int, bottom: int) -> W.RECT:
    return W.RECT(left, top, right, bottom)


def test_hit_test_finds_the_containing_rect() -> None:
    rects = [
        ("ideal", _rect(0, 0, 10, 10)),
        ("normal", _rect(10, 0, 20, 10)),
        ("bad", _rect(20, 0, 30, 10)),
    ]
    assert rating.hit_test((5, 5), rects) == "ideal"
    assert rating.hit_test((15, 5), rects) == "normal"
    assert rating.hit_test((25, 5), rects) == "bad"


def test_hit_test_outside_every_rect_is_none() -> None:
    rects = [("ideal", _rect(0, 0, 10, 10))]
    assert rating.hit_test((50, 50), rects) is None


def test_hit_test_with_no_rects_is_none() -> None:
    assert rating.hit_test((0, 0), []) is None


# ------------------------------------------------------------------ real popup
def _pump(timeout: float = 2.0) -> None:
    msg = W.MSG()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pumped = False
        while W.PeekMessageW(ctypes.byref(msg), None, 0, 0, W.PM_REMOVE):
            W.TranslateMessage(ctypes.byref(msg))
            W.DispatchMessageW(ctypes.byref(msg))
            pumped = True
        if not pumped:
            time.sleep(0.01)


def _show_and_wait(popup: rating.RatingPopup, callback, timeout: float = 2.0) -> None:
    """`show()`, then pump messages until the *fresh* `_on_show()` has laid out the
    buttons. `_rects` is cleared first because `popup` is shared across tests in this
    module (see the fixture below) -- without clearing it, a test that runs after one
    that already populated `_rects` would see it non-empty immediately and never
    actually wait for its own `show()` to be processed."""
    popup._rects = []
    popup.show(callback)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not popup._rects:
        _pump(0.05)
    assert popup._rects, "the popup never laid out its buttons"


@pytest.fixture(scope="module")
def popup():
    """One `RatingPopup` for the whole module, not one per test.

    `RatingPopup` registers a Win32 window class and, like `osd.StatusWindow`, assumes
    there is exactly one live instance per process -- the class's `WNDPROC` is bound to
    whichever instance registered it first, and Windows has no notion of "this window
    uses a different callback than the others of its class". A second instance created
    after the first is destroyed would have its windows routed through the *first*
    instance's (by then possibly garbage-collected) trampoline -- an access violation,
    reproduced while writing this suite. Real usage (`app.py`) only ever constructs one,
    for the life of the process, which is exactly what this fixture mirrors.
    """
    window = rating.RatingPopup()
    yield window
    window.destroy()


def test_show_lays_out_three_buttons_and_wm_mouseactivate_answers_noactivate(popup) -> None:
    results: list[str] = []
    _show_and_wait(popup, results.append)
    assert [token for token, _rect in popup._rects] == ["ideal", "normal", "bad"]
    assert W.IsWindowVisible(popup._hwnd)

    # WM_MOUSEACTIVATE is answered directly by the wndproc, synchronously -- no window
    # manager round trip needed to observe the return value itself.
    answer = W.SendMessageW(popup._hwnd, W.WM_MOUSEACTIVATE, 0, 0)
    assert answer == W.MA_NOACTIVATE


def test_a_click_on_a_button_fires_the_callback_and_hides_the_popup(popup) -> None:
    results: list[str] = []
    _show_and_wait(popup, results.append)
    token, rect = popup._rects[0]
    x = (rect.left + rect.right) // 2
    y = (rect.top + rect.bottom) // 2
    lparam = (y << 16) | (x & 0xFFFF)

    # A direct WM_LBUTTONDOWN, same as what DispatchMessage would hand the wndproc after
    # a real click -- this is the hit-test/callback/hide logic under test, not Windows'
    # own routing of hardware input to the window under the cursor (that half is what the
    # real-click test below exercises).
    W.SendMessageW(popup._hwnd, W.WM_LBUTTONDOWN, 0, lparam)

    assert results == [token]
    assert not W.IsWindowVisible(popup._hwnd)


class _ForegroundTarget:
    """A plain top-level window, just to hold the foreground so the real-click test can
    tell whether clicking the rating popup stole it."""

    def __init__(self) -> None:
        self._proc = W.WNDPROC(lambda h, m, wp, lp: W.DefWindowProcW(h, m, wp, lp))
        wc = W.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(W.WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
        wc.hInstance = W.GetModuleHandleW(None)
        wc.hCursor = W.LoadCursorW(None, W.int_resource(W.IDC_ARROW))
        wc.lpszClassName = _CLASS_NAME
        W.RegisterClassExW(ctypes.byref(wc))  # harmless if already registered
        self.hwnd = W.CreateWindowExW(
            0, _CLASS_NAME, "PushToTalk rating test target", WS_OVERLAPPEDWINDOW,
            120, 120, 300, 200, None, None, wc.hInstance, None,
        )
        assert self.hwnd, "could not create the foreground target window"
        W.ShowWindow(self.hwnd, SW_SHOW)
        W.SetForegroundWindow(self.hwnd)

    def close(self) -> None:
        W.DestroyWindow(self.hwnd)


def _click_at(x: int, y: int) -> None:
    """A real mouse click at screen coordinates (x, y), via SendInput -- unlike
    SendMessage(WM_LBUTTONDOWN), this goes through the real window manager, which is
    what actually decides whether to send WM_MOUSEACTIVATE and whether to activate the
    window underneath."""
    screen_w = W.GetSystemMetrics(0)  # SM_CXSCREEN
    screen_h = W.GetSystemMetrics(1)  # SM_CYSCREEN
    nx = int(x * 65535 / max(screen_w - 1, 1))
    ny = int(y * 65535 / max(screen_h - 1, 1))

    def event(flags: int) -> W.INPUT:
        item = W.INPUT()
        item.type = INPUT_MOUSE
        item.mi.dx = nx
        item.mi.dy = ny
        item.mi.mouseData = 0
        item.mi.dwFlags = flags | MOUSEEVENTF_ABSOLUTE
        item.mi.time = 0
        item.mi.dwExtraInfo = 0
        return item

    events = [event(MOUSEEVENTF_MOVE), event(MOUSEEVENTF_LEFTDOWN), event(MOUSEEVENTF_LEFTUP)]
    array = (W.INPUT * len(events))(*events)
    sent = W.SendInput(len(events), array, ctypes.sizeof(W.INPUT))
    assert sent == len(events), "SendInput did not deliver the click"


def test_a_real_click_does_not_steal_the_foreground(popup) -> None:
    """The whole point of WS_EX_NOACTIVATE + answering WM_MOUSEACTIVATE: a real click on
    the popup must not bring it, or this process, to the foreground."""
    target = _ForegroundTarget()
    _pump(0.2)
    if W.GetForegroundWindow() != target.hwnd:
        target.close()
        pytest.skip("could not put the target window in the foreground (locked session?)")

    results: list[str] = []
    _show_and_wait(popup, results.append)
    _, rect = popup._rects[0]

    point = W.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    W.ClientToScreen(popup._hwnd, ctypes.byref(point))

    before = W.GetForegroundWindow()
    _click_at(point.x, point.y)
    _pump(0.5)

    try:
        assert results == ["ideal"], "the click did not land on the button at all"
        assert W.GetForegroundWindow() == before, "the click stole the foreground"
    finally:
        target.close()
