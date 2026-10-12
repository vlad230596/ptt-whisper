"""Notification-area icon: the only always-visible sign that the app is alive.

Worth having because the failure mode of a background hotkey app is silence -- if the
hook dies you want something to look at. The tooltip carries the current state and the
right-click menu duplicates every hotkey command.

Three icons, not two: idle, recording, and idle-with-an-update-badge. The third one is
how "a new version exists" is visible without opening anything (see `set_update` and
CLAUDE.md's update-check decision); recording still wins over it, because that is the
question being asked while the key is held.

Lives on the same thread and message loop as the hook and the OSD.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import winapi as W

log = logging.getLogger(__name__)

_WM_TRAY = W.WM_APP + 3
_ICON_ID = 1
# Public: `service.py` finds the running instance by looking for this window class, and
# a window of this class exists exactly as long as the app is up.
CLASS_NAME = "PushToTalkTray"
_FIRST_CMD = 0x1000
# How often a tray icon that Explorer refused is offered again. Coarse on purpose: this
# only runs in the seconds before Explorer is up, and TaskbarCreated usually wins anyway.
_RETRY_TIMER_ID = 1
_RETRY_MS = 2000


@dataclass(slots=True)
class MenuItem:
    """One line of the tray menu.

    `enabled=False` greys the line out: Windows then refuses to return it from
    `TrackPopupMenu` at all, so such an item is a label and nothing else. That is what
    the build line at the top of the menu is -- something to read, not something to
    click -- and it is why a disabled item's `action` is never called.

    `label` may be a callable, evaluated each time the menu is opened. The menu is built
    once at startup and shown for the life of the app, so a plain string cannot carry
    anything that moves -- and the one thing that line most needs to carry, how long this
    instance has been running, moves every second.

    `enabled` may be a callable for the same reason and resolves the same way (see
    `is_enabled`). The update line needs it: with no newer release it is a greyed
    statement of fact, and the moment a check finds one the *same* item has to become
    clickable, in a menu that was built before the answer existed.
    """

    label: str | Callable[[], str]
    action: Callable[[], None]
    checked: Callable[[], bool] | None = None
    enabled: bool | Callable[[], bool] = True

    def text(self) -> str:
        """The label as it should appear right now.

        A callable that raises must not take the tray menu down with it -- the menu is
        the only way to reach Quit -- so a failure degrades to the marker below and the
        rest of the menu still opens.
        """
        if not callable(self.label):
            return self.label
        try:
            return self.label()
        except Exception:
            log.exception("tray menu label failed")
            return "(unavailable)"

    def is_enabled(self) -> bool:
        """Whether the line is clickable right now.

        A callable that raises degrades to *disabled* rather than to enabled: an item
        whose own precondition could not be evaluated must not be clickable, and greying
        it is the same outcome `text()` gives when a label fails.
        """
        if not callable(self.enabled):
            return self.enabled
        try:
            return bool(self.enabled())
        except Exception:
            log.exception("tray menu enabled-check failed")
            return False


class Tray:
    def __init__(
        self,
        tooltip: str,
        items: list[MenuItem],
        idle_icon: str | None = None,
        active_icon: str | None = None,
        update_icon: str | None = None,
        window_text: str | None = None,
    ) -> None:
        self._items = items
        self._window_text = window_text or CLASS_NAME
        self._status_lock = threading.Lock()
        self._proc = W.WNDPROC(self._wndproc)
        # Read by _wndproc, which already runs during CreateWindowEx below.
        self._taskbar_created = 0
        self._hwnd = self._create_window()
        # Icons we loaded ourselves have to be destroyed; the stock fallback is shared
        # and must not be.
        self._owned: set[int] = set()
        self._icons = {
            "idle": self._load_icon(idle_icon),
            "active": self._load_icon(active_icon),
        }
        # The badged variant, and the one place where "fall back to the stock Windows
        # icon" would be the wrong answer: the tray icon is the only always-visible sign
        # this app is alive, so an unbuilt badge must cost the *badge*, not the
        # microphone. Falls back to whatever "idle" resolved to -- which may itself
        # already be the stock icon, in which case nothing changes either way.
        self._icons["update"] = self._load_icon(update_icon,
                                               fallback=self._icons["idle"])
        # Set by set_update() from the update watchdog's thread. Not part of set_status()'s
        # arguments because the two callers of that know nothing about each other: the
        # recording ticker says "active", the worker says "idle", and neither should have
        # to carry news it did not fetch.
        self._update = False
        self._data = W.NOTIFYICONDATAW()
        self._data.cbSize = ctypes.sizeof(W.NOTIFYICONDATAW)
        self._data.hWnd = self._hwnd
        self._data.uID = _ICON_ID
        self._data.uFlags = W.NIF_MESSAGE | W.NIF_ICON | W.NIF_TIP
        self._data.uCallbackMessage = _WM_TRAY
        self._data.hIcon = self._icons["idle"]
        self._data.szTip = tooltip[:127]
        # A failed NIM_ADD is "not yet", never fatal. Started by the logon task, the app
        # routinely comes up before Explorer's notification area does, and NIM_ADD then
        # fails with E_FAIL -- which used to raise out of here and end the process, so the
        # machine booted with no dictation (2026-10-12). Now it retries on a timer and on
        # Explorer's TaskbarCreated broadcast, which is also what brings the icon back
        # after an Explorer restart.
        self._added = False
        self._taskbar_created = W.RegisterWindowMessageW("TaskbarCreated")
        if self._taskbar_created:
            W.ChangeWindowMessageFilterEx(self._hwnd, self._taskbar_created,
                                          W.MSGFLT_ALLOW, None)
        if not self._try_add():
            log.warning("tray icon could not be added yet (Explorer not ready?) -- "
                        "retrying every %d ms", _RETRY_MS)
            W.SetTimer(self._hwnd, _RETRY_TIMER_ID, _RETRY_MS, None)

    def _try_add(self) -> bool:
        """Add the icon with whatever tooltip and icon are current. True on success."""
        with self._status_lock:
            self._data.uFlags = W.NIF_MESSAGE | W.NIF_ICON | W.NIF_TIP
            self._added = bool(W.Shell_NotifyIconW(W.NIM_ADD, ctypes.byref(self._data)))
            return self._added

    def _load_icon(self, path: str | None, *, fallback: int | None = None) -> int:
        """The .ico if it is there, `fallback` (or the stock application icon) if not.

        A missing icon file must not stop the program from running -- it is cosmetic,
        and `tools/make_icon.py` regenerates it. `fallback` exists for the badged update
        icon, which should degrade to the ordinary microphone rather than to a generic
        Windows icon that would read as some other program entirely.
        """
        if path and Path(path).is_file():
            handle = W.LoadImageW(
                None, str(path), W.IMAGE_ICON,
                W.GetSystemMetrics(W.SM_CXSMICON), W.GetSystemMetrics(W.SM_CYSMICON),
                W.LR_LOADFROMFILE,
            )
            if handle:
                self._owned.add(handle)
                return handle
            log.warning("could not load the icon %s", path)
        else:
            log.info("icon %s not found; run tools/make_icon.py", path)
        if fallback is not None:
            return fallback
        return W.LoadIconW(None, W.int_resource(W.IDI_APPLICATION))

    def _create_window(self) -> int:
        wc = W.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(W.WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
        wc.hInstance = W.GetModuleHandleW(None)
        wc.lpszClassName = CLASS_NAME
        if not W.RegisterClassExW(ctypes.byref(wc)):
            W.raise_last_error("RegisterClassEx(tray)")
        # The window *text* is not decoration here: it is how `ptt status` learns which
        # build the running instance is, from a console, with no IPC and no PID file --
        # `service.instance_build()` reads it back. The window is still found by its
        # class name, which is what `service.find_instance()` matches on, so what goes in
        # the text is free.
        hwnd = W.CreateWindowExW(0, CLASS_NAME, self._window_text, 0, 0, 0, 0, 0,
                                 None, None, wc.hInstance, None)
        if not hwnd:
            W.raise_last_error("CreateWindowEx(tray)")
        return hwnd

    def set_status(self, text: str, *, active: bool = False) -> None:
        """Update the tooltip and the icon. Safe from any thread.

        The lock is what makes that sentence true rather than merely true-so-far. One
        `NOTIFYICONDATAW` is filled in and handed to the shell here, so two threads
        without it would interleave a field write with another thread's
        `Shell_NotifyIcon` and publish a tooltip belonging to neither. That became
        reachable when the recording tooltip ticker started calling this once a second
        while the worker thread can still call it for a state change.

        Held across the shell call on purpose, not just the field writes: the call reads
        the struct. It is an IPC to explorer.exe -- measured at a 1.1 ms median and a
        1.7 ms maximum on an idle machine here, but with no ceiling of its own, since a
        busy or restarting explorer answers when it answers. That unbounded tail is
        exactly why this is never called from the keyboard hook's thread; see
        `app._TrayTicker`.
        """
        with self._status_lock:
            self._data.szTip = text[:127]
            self._data.hIcon = self._icons[self._icon_key(active)]
            self._data.uFlags = W.NIF_TIP | W.NIF_ICON
            W.Shell_NotifyIconW(W.NIM_MODIFY, ctypes.byref(self._data))

    def _icon_key(self, active: bool) -> str:
        """Which of the three icons the tray should be showing.

        Recording wins over the update badge, and not by accident: the red microphone
        answers "is it listening to me right now", which is the question being asked
        while a key is held, and news about a release four hours old can wait the few
        seconds until the badge comes back.
        """
        if active:
            return "active"
        return "update" if self._update else "idle"

    def set_update(self, available: bool) -> None:
        """Badge (or un-badge) the icon. Safe from any thread, same lock as `set_status`.

        Called from the update watchdog's own daemon thread, which is neither the
        keyboard hook's nor the worker's -- see `app._UpdateWatcher` for why it has to be
        a thread with no latency budget: this ends in a `Shell_NotifyIcon`, a synchronous
        IPC to explorer.exe with no ceiling of its own.

        A no-op when the flag has not changed, so a check every four hours that finds the
        same answer costs nothing at all. Returns nothing: there is no failure here worth
        a caller's attention, an icon that did not change is an icon.
        """
        with self._status_lock:
            if self._update == available:
                return
            self._update = available
            self._data.hIcon = self._icons[self._icon_key(False)]
            # Only the icon: the tooltip is whatever the last set_status() left, and
            # rewriting it from here would need this to know the app's current state.
            self._data.uFlags = W.NIF_ICON
            W.Shell_NotifyIconW(W.NIM_MODIFY, ctypes.byref(self._data))

    def destroy(self) -> None:
        if self._hwnd:
            W.KillTimer(self._hwnd, _RETRY_TIMER_ID)
            W.Shell_NotifyIconW(W.NIM_DELETE, ctypes.byref(self._data))
            W.DestroyWindow(self._hwnd)
            self._hwnd = 0
        for handle in self._owned:
            W.DestroyIcon(handle)
        self._owned.clear()
        self._icons.clear()

    def _show_menu(self, hwnd: int) -> None:
        menu = W.CreatePopupMenu()
        try:
            for index, item in enumerate(self._items):
                label = item.text()
                if label == "-":
                    W.AppendMenuW(menu, W.MF_SEPARATOR, 0, None)
                    continue
                flags = W.MF_STRING
                if item.checked is not None and item.checked():
                    flags |= W.MF_CHECKED
                if not item.is_enabled():
                    flags |= W.MF_GRAYED
                W.AppendMenuW(menu, flags, _FIRST_CMD + index, label)
            point = W.POINT()
            W.GetCursorPos(ctypes.byref(point))
            # Required by TrackPopupMenu, or the menu never gets a chance to close.
            W.SetForegroundWindow(hwnd)
            chosen = W.TrackPopupMenu(menu, W.TPM_RIGHTBUTTON | W.TPM_RETURNCMD,
                                      point.x, point.y, 0, hwnd, None)
        finally:
            W.DestroyMenu(menu)
        if chosen >= _FIRST_CMD:
            item = self._items[chosen - _FIRST_CMD]
            # Windows does not return a greyed item from TrackPopupMenu, so this is a
            # belt to that brace -- cheap, and it keeps "a disabled item's action is never
            # called" true of this function rather than only of the shell.
            if item.is_enabled():
                item.action()

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == W.WM_TIMER and wparam == _RETRY_TIMER_ID:
                if self._try_add():
                    W.KillTimer(hwnd, _RETRY_TIMER_ID)
                    log.info("tray icon added")
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                # A new taskbar has no icons: add ours again, whether or not it was
                # there before. Keep the retry timer going if this attempt fails too.
                if self._try_add():
                    W.KillTimer(hwnd, _RETRY_TIMER_ID)
                    log.info("tray icon added after TaskbarCreated")
                else:
                    W.SetTimer(hwnd, _RETRY_TIMER_ID, _RETRY_MS, None)
                return 0
            if msg == _WM_TRAY and lparam in (W.WM_RBUTTONUP, W.WM_LBUTTONUP):
                self._show_menu(hwnd)
                return 0
            if msg == W.WM_CLOSE:
                # How `pushtotalk stop` asks the app to quit: this goes through the
                # normal shutdown path rather than terminating the process.
                W.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("tray wndproc failed")
        return W.DefWindowProcW(hwnd, msg, wparam, lparam)
