"""Delivery into a real window, driven by real injected keystrokes.

The test builds its own top-level window with an EDIT control, hands it to
`paste.deliver()` as the target, and reads the control back. That exercises the parts
that only fail in the presence of an actual window manager: getting past the foreground
lock, Ctrl+V arriving as Ctrl+V under whatever layout is active, and the clipboard being
handed back afterwards.

It takes focus for about a second while it runs. Deselect with `-m "not integration"`.
"""

from __future__ import annotations

import ctypes
import threading
import time

import pytest

from pushtotalk import paste
from pushtotalk import winapi as W

pytestmark = pytest.mark.integration

WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VSCROLL = 0x00200000
ES_MULTILINE = 0x0004
SW_SHOW = 5
_CLASS_NAME = "PushToTalkPasteTarget"


# Module level, and deliberately so: the window class outlives any one Target, because
# RegisterClassExW is only ever called once for this name and later calls are a no-op.
# Holding the WNDPROC on the instance instead meant the *first* Target's callback was the
# one baked into the class, and collecting that Target freed it while the class still
# pointed at it -- so a later Target's CreateWindowExW jumped into freed memory and the
# whole pytest process died with 0xc000001d (illegal instruction), no traceback. It
# surfaced as a flaky crash whose trigger was whatever else in the suite happened to move
# the garbage collector.
_WNDPROC = W.WNDPROC(lambda h, m, wp, lp: W.DefWindowProcW(h, m, wp, lp))
_registered = False


def _register_once() -> int:
    global _registered
    instance = W.GetModuleHandleW(None)
    if not _registered:
        wc = W.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(W.WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(_WNDPROC, ctypes.c_void_p)
        wc.hInstance = instance
        wc.hCursor = W.LoadCursorW(None, W.int_resource(W.IDC_ARROW))
        wc.lpszClassName = _CLASS_NAME
        W.RegisterClassExW(ctypes.byref(wc))
        _registered = True
    return instance


class Target:
    """A throwaway window with a focused edit control."""

    def __init__(self) -> None:
        instance = _register_once()
        self.hwnd = W.CreateWindowExW(
            0, _CLASS_NAME, "PushToTalk paste target", WS_OVERLAPPEDWINDOW,
            120, 120, 520, 240, None, None, instance, None,
        )
        assert self.hwnd, "could not create the target window"
        self.edit = W.CreateWindowExW(
            0, "EDIT", "", WS_CHILD | WS_VISIBLE | ES_MULTILINE | WS_VSCROLL,
            0, 0, 500, 200, self.hwnd, None, instance, None,
        )
        assert self.edit, "could not create the edit control"
        W.ShowWindow(self.hwnd, SW_SHOW)
        W.SetForegroundWindow(self.hwnd)
        W.SetFocus(self.edit)

    def pump(self) -> None:
        msg = W.MSG()
        while W.PeekMessageW(ctypes.byref(msg), None, 0, 0, W.PM_REMOVE):
            W.TranslateMessage(ctypes.byref(msg))
            W.DispatchMessageW(ctypes.byref(msg))

    def read(self) -> str:
        buffer = ctypes.create_unicode_buffer(4096)
        W.SendMessageW(self.edit, W.WM_GETTEXT, len(buffer),
                       ctypes.cast(buffer, ctypes.c_void_p).value)
        return buffer.value

    def close(self) -> None:
        W.DestroyWindow(self.hwnd)
        self.pump()


def run_pumping(work, timeout: float = 15.0):
    """Run `work` on a thread while pumping this thread's messages.

    Both halves are needed: `deliver` blocks on focus changes that only happen if the
    target's thread -- this one -- keeps dispatching messages.
    """
    result: dict[str, object] = {}
    thread = threading.Thread(target=lambda: result.update(value=work()))
    thread.start()
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        target_pump()
        time.sleep(0.01)
    thread.join(timeout=1.0)
    assert "value" in result, "the delivery thread did not finish"
    return result["value"]


target_pump = lambda: None  # replaced per-test by the fixture


@pytest.fixture
def target():
    global target_pump
    window = Target()
    target_pump = window.pump
    # Let the window actually become foreground before anything is pasted into it.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and W.GetForegroundWindow() != window.hwnd:
        window.pump()
        time.sleep(0.02)
    if W.GetForegroundWindow() != window.hwnd:
        # `Target.__init__` asks with a plain SetForegroundWindow, which Windows refuses
        # whenever some *other* process holds the foreground -- which is the normal state
        # of a machine somebody is working on, and it made this whole file skip itself
        # rather than only doing so on a locked desktop. `paste.activate` is the
        # attach-to-the-input-queue dance the app itself uses for exactly this, so ask
        # again through it before giving up. A genuinely locked session still fails here
        # and still skips.
        run_pumping(lambda: paste.activate(window.hwnd, timeout=3.0), timeout=6.0)
        W.SetFocus(window.edit)
        window.pump()
    if W.GetForegroundWindow() != window.hwnd:
        window.close()
        pytest.skip("could not put the test window in the foreground (locked session?)")
    yield window
    window.close()
    target_pump = lambda: None


@pytest.fixture(autouse=True)
def preserve_clipboard():
    try:
        original = paste.snapshot()
    except paste.ClipboardBusy:
        pytest.skip("the clipboard is held by another application")
    yield
    paste.restore(original)


def test_text_arrives_in_the_target_window(target: Target) -> None:
    payload = "Проверка вставки в целевое окно"
    outcome = run_pumping(lambda: paste.deliver(payload, target.hwnd))
    assert outcome is paste.Outcome.OK
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and target.read() != payload:
        target.pump()
        time.sleep(0.05)
    assert target.read() == payload


def test_multiline_text_arrives_intact(target: Target) -> None:
    payload = "первая строка\r\nвторая строка"
    outcome = run_pumping(lambda: paste.deliver(payload, target.hwnd))
    assert outcome is paste.Outcome.OK
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and target.read() != payload:
        target.pump()
        time.sleep(0.05)
    assert target.read() == payload


def _clipboard_text() -> str:
    with paste._clipboard():
        handle = W.GetClipboardData(W.CF_UNICODETEXT)
        if not handle:
            return ""
        try:
            return ctypes.wstring_at(W.GlobalLock(handle))
        finally:
            W.GlobalUnlock(handle)


def test_the_dictation_keeps_the_clipboard(target: Target) -> None:
    """Nothing is restored afterwards -- that timer is what caused the paste race."""
    paste.set_text("моё содержимое буфера")
    run_pumping(lambda: paste.deliver("продиктованный текст", target.hwnd))
    # Well past the 600 ms the old restore timer used to fire at.
    time.sleep(1.2)
    assert _clipboard_text() == "продиктованный текст"


def test_a_slow_target_still_receives_the_dictation(target: Target) -> None:
    """Regression: under load the target pasted the *previous* clipboard contents.

    The target window belongs to this process, so its Ctrl+V is only acted on when this
    thread pumps messages. Not pumping is an exact stand-in for an application that is
    loaded and has not reached its message queue yet. With the old 600 ms restore timer
    this pasted "СТАРЫЙ" at stalls of 900 ms and above; it must now paste the dictation
    no matter how late the target gets round to it.
    """
    paste.set_text("СТАРЫЙ")
    outcome = paste.deliver("новая продиктованная строка", target.hwnd)
    assert outcome is paste.Outcome.OK

    time.sleep(1.5)  # the target is busy and has not read the clipboard yet
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and target.read() != "новая продиктованная строка":
        target.pump()
        time.sleep(0.05)
    assert target.read() == "новая продиктованная строка"


def test_a_copy_made_after_a_dictation_is_not_clobbered(target: Target) -> None:
    """The old restore also overwrote whatever you copied while it was pending."""
    paste.set_text("СТАРЫЙ")
    run_pumping(lambda: paste.deliver("продиктованное", target.hwnd))
    paste.set_text("то, что скопировал пользователь")
    time.sleep(1.2)  # past the old timer
    assert _clipboard_text() == "то, что скопировал пользователь"


def test_a_dead_target_leaves_the_text_on_the_clipboard() -> None:
    """Losing the window must not lose the dictation."""
    payload = "текст для исчезнувшего окна"
    window = Target()
    hwnd = window.hwnd
    window.close()
    outcome = paste.deliver(payload, hwnd)
    assert outcome is paste.Outcome.TARGET_GONE
    with paste._clipboard():
        handle = W.GetClipboardData(W.CF_UNICODETEXT)
        assert handle, "the text was not left on the clipboard"
        try:
            assert ctypes.wstring_at(W.GlobalLock(handle)) == payload
        finally:
            W.GlobalUnlock(handle)


# ------------------------------------------------------------------ F2's Ctrl+C / read
EM_SETSEL = 0x00B1


def _set_edit_text(target: Target, text: str) -> None:
    buf = ctypes.create_unicode_buffer(text)
    W.SendMessageW(target.edit, W.WM_SETTEXT, 0, ctypes.cast(buf, ctypes.c_void_p).value)


def _select_all(target: Target) -> None:
    # wParam=0, lParam=-1 selects from the start to the end of the text (EM_SETSEL).
    W.SendMessageW(target.edit, EM_SETSEL, 0, -1)


def _collapse_selection(target: Target) -> None:
    W.SendMessageW(target.edit, EM_SETSEL, 0, 0)


def test_send_ctrl_c_copies_a_real_selection(target: Target) -> None:
    payload = "скопированный текст"
    _set_edit_text(target, payload)
    _select_all(target)
    target.pump()

    before = W.GetClipboardSequenceNumber()
    run_pumping(paste.send_ctrl_c)

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and W.GetClipboardSequenceNumber() == before:
        target.pump()
        time.sleep(0.05)
    assert W.GetClipboardSequenceNumber() != before
    assert paste.read_clipboard_text() == payload


def test_send_ctrl_c_with_nothing_selected_leaves_the_clipboard_alone(target: Target) -> None:
    """The F2 flow (app.py's `_capture_selection`) tells "nothing was selected" apart
    from "the copy has not landed yet" by watching this exact sequence number -- most
    applications, this edit control included, leave the clipboard completely alone when
    Ctrl+C fires with no selection."""
    _set_edit_text(target, "не выделено")
    _collapse_selection(target)
    target.pump()
    paste.set_text("маркер")
    before = W.GetClipboardSequenceNumber()

    run_pumping(paste.send_ctrl_c)
    time.sleep(0.5)
    target.pump()

    assert W.GetClipboardSequenceNumber() == before
    assert paste.read_clipboard_text() == "маркер"


def test_read_clipboard_text_round_trips_set_text() -> None:
    paste.set_text("текст для чтения буфера")
    assert paste.read_clipboard_text() == "текст для чтения буфера"


def test_read_clipboard_text_is_none_with_no_text_on_the_clipboard() -> None:
    with paste._clipboard():
        W.EmptyClipboard()
    assert paste.read_clipboard_text() is None


# --------------------------------------- F2's select-back-verify-replace round trip
# The repair loop, against a real window: paste something, go back and select exactly it,
# read it back to prove it is still there, and paste a replacement over that selection.
# See app.py's `_arm_paste_target`/`_apply_text` for the decisions this exercises the
# mechanism of, and config.py's SELECT_BACK_MAX_CHARS for what it costs.
EM_GETSEL = 0x00B0


def _selection(target: Target) -> tuple[int, int]:
    start, stop = ctypes.c_ulong(), ctypes.c_ulong()
    W.SendMessageW(target.edit, EM_GETSEL,
                   ctypes.cast(ctypes.byref(start), ctypes.c_void_p).value,
                   ctypes.cast(ctypes.byref(stop), ctypes.c_void_p).value)
    return start.value, stop.value


def _wait_for(read, expected, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and read() != expected:
        target_pump()
        time.sleep(0.02)


def _deliver_and_settle(target: Target, payload: str, prefix: str = "") -> None:
    """Paste `payload` into the control, after `prefix` is already there."""
    _set_edit_text(target, prefix)
    W.SendMessageW(target.edit, EM_SETSEL, len(prefix), len(prefix))
    target.pump()
    assert run_pumping(lambda: paste.deliver(payload, target.hwnd)) is paste.Outcome.OK
    _wait_for(target.read, prefix + payload)
    assert target.read() == prefix + payload


def test_select_back_finds_exactly_what_was_pasted(target: Target) -> None:
    """The assumption the whole feature rests on: after a paste the caret sits at the end
    of it, so the last len(text) characters are the paste. Nothing sets the caret here --
    `paste.deliver` leaves it where a real dictation does."""
    payload = "продиктованный текст с git и numpy"
    _deliver_and_settle(target, payload, prefix="Уже было. ")

    copied = run_pumping(lambda: (paste.select_back(len(payload)),
                                  paste.copy_selection(2.0))[1])

    assert copied == payload
    # And it changed nothing: Shift and the arrows only move a selection.
    assert target.read() == "Уже было. " + payload


def test_select_back_reports_a_mismatch_once_the_text_has_changed(target: Target) -> None:
    """The owner typed since pressing F2 -- what comes back is not what was pasted, and
    app.py's job is then to collapse and arm nothing rather than guess."""
    payload = "продиктованный текст"
    _deliver_and_settle(target, payload)
    _set_edit_text(target, payload[:-4] + "ИНОЕ")
    W.SendMessageW(target.edit, EM_SETSEL, len(payload), len(payload))
    target.pump()

    copied = run_pumping(lambda: (paste.select_back(len(payload)),
                                  paste.copy_selection(2.0))[1])

    assert copied is not None and copied != payload


def test_copy_selection_is_none_when_there_is_no_selection(target: Target) -> None:
    """Told apart from "the copy is late" by GetClipboardSequenceNumber -- an application
    with nothing selected leaves the clipboard alone. This is what makes "the caret is
    not in a text field" a distinguishable answer."""
    _set_edit_text(target, "ничего не выделено")
    _collapse_selection(target)
    target.pump()
    paste.set_text("маркер")

    assert run_pumping(lambda: paste.copy_selection(0.6)) is None
    assert paste.read_clipboard_text() == "маркер"


def test_collapse_selection_puts_the_caret_back_where_it_was(target: Target) -> None:
    """A plain Right, not a symmetric Shift+Right x N: it lands on the right-hand end of
    whatever is selected, which is where the caret was, even when the selection came up
    short."""
    payload = "текст для выделения"
    _deliver_and_settle(target, payload)
    end = len(payload)

    run_pumping(lambda: paste.select_back(8))
    _wait_for(lambda: _selection(target), (end - 8, end))
    assert _selection(target) == (end - 8, end)

    run_pumping(paste.collapse_selection)
    _wait_for(lambda: _selection(target), (end, end))

    assert _selection(target) == (end, end)
    assert target.read() == payload


def test_collapse_stays_put_even_when_the_selection_ran_out_of_text(target: Target) -> None:
    """The case a Shift+Right x N undo would get wrong: asking for more characters than
    there are clamps at the start, and Right still collapses to the caret's own end."""
    payload = "короткий"
    _deliver_and_settle(target, payload)
    end = len(payload)

    run_pumping(lambda: paste.select_back(end + 20))
    _wait_for(lambda: _selection(target), (0, end))
    assert _selection(target) == (0, end)

    run_pumping(paste.collapse_selection)
    _wait_for(lambda: _selection(target), (end, end))
    assert _selection(target) == (end, end)


def test_a_bad_paste_is_selected_verified_and_replaced_in_place(target: Target) -> None:
    """The whole loop end to end: a dictation lands wrong, F2 selects and verifies it,
    Apply pastes the repaired text over that selection -- and only over it, which is what
    the untouched prefix proves."""
    prefix = "Заголовок. "
    bad = "плохо распознанный текст"
    good = "правильный текст"
    _deliver_and_settle(target, bad, prefix=prefix)

    copied = run_pumping(lambda: (paste.select_back(len(bad)),
                                  paste.copy_selection(2.0))[1])
    assert copied == bad, "the verification step must see exactly what was pasted"

    assert run_pumping(lambda: paste.deliver(good, target.hwnd)) is paste.Outcome.OK
    _wait_for(target.read, prefix + good)
    assert target.read() == prefix + good

    # And the second round works from there, with no second F2: the paste collapsed the
    # selection and left the caret at the end of `good`.
    copied_again = run_pumping(lambda: (paste.select_back(len(good)),
                                        paste.copy_selection(2.0))[1])
    assert copied_again == good
