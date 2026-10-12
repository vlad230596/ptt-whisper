"""The tray menu's item flags.

`Tray.__init__` registers a window class and talks to explorer, so these build the object
without it and drive `_show_menu` against a stubbed `winapi` -- the flags are the part
with a decision in them, and the Win32 calls around them are exercised for real every
time the app starts.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pushtotalk import tray
from pushtotalk import winapi as W
from pushtotalk.tray import MenuItem, Tray


@pytest.fixture
def appended(monkeypatch):
    """Every AppendMenuW call `_show_menu` makes, as (flags, command_id, label)."""
    calls: list[tuple[int, int, str | None]] = []
    monkeypatch.setattr(W, "CreatePopupMenu", lambda: 1)
    monkeypatch.setattr(W, "AppendMenuW",
                        lambda menu, flags, cmd, label: calls.append((flags, cmd, label)))
    monkeypatch.setattr(W, "GetCursorPos", lambda point: 1)
    monkeypatch.setattr(W, "SetForegroundWindow", lambda hwnd: 1)
    monkeypatch.setattr(W, "TrackPopupMenu", lambda *a: 0)
    monkeypatch.setattr(W, "DestroyMenu", lambda menu: 1)
    return calls


def _tray_with(items: list[MenuItem]) -> Tray:
    instance = Tray.__new__(Tray)
    instance._items = items
    return instance


def test_a_disabled_item_is_greyed(appended) -> None:
    """This is what the build line at the top of the menu is: something to read. Windows
    will not return a greyed item from TrackPopupMenu, so its action is unreachable --
    which is the point, rather than a menu entry that does nothing when clicked."""
    _tray_with([MenuItem("PushToTalk v1.2.3", lambda: None, enabled=False)])._show_menu(0)
    flags, _cmd, label = appended[0]
    assert flags & W.MF_GRAYED
    assert label == "PushToTalk v1.2.3"


def test_ordinary_items_are_not_greyed(appended) -> None:
    _tray_with([MenuItem("Quit", lambda: None)])._show_menu(0)
    assert not appended[0][0] & W.MF_GRAYED


def test_checked_and_disabled_compose(appended) -> None:
    _tray_with([MenuItem("x", lambda: None, checked=lambda: True,
                         enabled=False)])._show_menu(0)
    flags = appended[0][0]
    assert flags & W.MF_CHECKED and flags & W.MF_GRAYED


def test_separators_still_carry_no_command(appended) -> None:
    _tray_with([MenuItem("-", lambda: None),
                MenuItem("Quit", lambda: None)])._show_menu(0)
    assert appended[0] == (W.MF_SEPARATOR, 0, None)
    # The command id is the item's index, so a separator must not shift the ones after
    # it -- `_show_menu` maps the chosen id straight back into `self._items`.
    assert appended[1][1] == tray._FIRST_CMD + 1


def test_a_callable_label_is_evaluated_when_the_menu_opens(appended) -> None:
    """The menu is built once at startup and shown for the life of the app, so the one
    thing the build line most needs to carry -- how long this instance has been running
    -- cannot be a string fixed at construction."""
    ticks = iter(["running 1m", "running 2m"])
    item = MenuItem(lambda: next(ticks), lambda: None, enabled=False)
    _tray_with([item])._show_menu(0)
    _tray_with([item])._show_menu(0)
    assert [call[2] for call in appended] == ["running 1m", "running 2m"]


def test_a_label_that_raises_does_not_take_the_menu_down(appended) -> None:
    """The menu is the only way to reach Quit; a broken label must cost the label."""
    def boom() -> str:
        raise RuntimeError("no clock")

    _tray_with([MenuItem(boom, lambda: None, enabled=False),
                MenuItem("Quit", lambda: None)])._show_menu(0)
    assert appended[0][2] == "(unavailable)"
    assert appended[1][2] == "Quit"


def test_a_callable_can_produce_a_separator(appended) -> None:
    """`text()` is what `_show_menu` compares against "-", not the raw label, or a
    callable would silently become a menu entry reading "-"."""
    _tray_with([MenuItem(lambda: "-", lambda: None)])._show_menu(0)
    assert appended[0] == (W.MF_SEPARATOR, 0, None)


def test_window_text_is_what_reaches_createwindow(monkeypatch) -> None:
    """The build string has to survive as far as the real CreateWindowEx call: it is the
    only thing `service.instance_build()` -- and therefore `ptt status` -- has to read.
    """
    seen: dict[str, str] = {}

    def fake_create(ex, cls, name, *rest):
        seen["name"] = name
        return 7

    monkeypatch.setattr(W, "RegisterClassExW", lambda ref: 1)
    monkeypatch.setattr(W, "GetModuleHandleW", lambda name: 1)
    monkeypatch.setattr(W, "CreateWindowExW", fake_create)
    monkeypatch.setattr(W, "LoadIconW", lambda inst, res: 1)
    monkeypatch.setattr(W, "Shell_NotifyIconW", lambda op, data: 1)

    Tray("tip", [], window_text="PushToTalk v1.2.3")
    assert seen["name"] == "PushToTalk v1.2.3"

    Tray("tip", [])
    assert seen["name"] == tray.CLASS_NAME


# ------------------------------------------------------------ Explorer not ready yet
@pytest.fixture
def shell(monkeypatch):
    """A fake Explorer whose NIM_ADD answers from `state["accept"]`."""
    state = {"accept": False, "adds": 0, "timers": set(), "filtered": []}

    def notify(op, data):
        if op == W.NIM_ADD:
            state["adds"] += 1
            return int(state["accept"])
        return 1

    monkeypatch.setattr(W, "RegisterClassExW", lambda ref: 1)
    monkeypatch.setattr(W, "GetModuleHandleW", lambda name: 1)
    monkeypatch.setattr(W, "CreateWindowExW", lambda *a: 7)
    monkeypatch.setattr(W, "LoadIconW", lambda inst, res: 1)
    monkeypatch.setattr(W, "Shell_NotifyIconW", notify)
    monkeypatch.setattr(W, "RegisterWindowMessageW", lambda name: 0xC123)
    monkeypatch.setattr(W, "ChangeWindowMessageFilterEx",
                        lambda hwnd, msg, action, info: state["filtered"].append(msg) or 1)
    monkeypatch.setattr(W, "SetTimer",
                        lambda hwnd, tid, ms, fn: state["timers"].add(tid) or tid)
    monkeypatch.setattr(W, "KillTimer",
                        lambda hwnd, tid: state["timers"].discard(tid) or 1)
    monkeypatch.setattr(W, "DefWindowProcW", lambda *a: 0)
    return state


def test_a_refused_nim_add_does_not_raise(shell) -> None:
    """The 2026-10-12 failure: started by the logon task before Explorer's notification
    area existed, NIM_ADD failed and the constructor raised, ending the app at boot."""
    instance = Tray("tip", [])
    assert not instance._added
    assert tray._RETRY_TIMER_ID in shell["timers"]


def test_the_retry_timer_adds_the_icon_and_stops(shell) -> None:
    instance = Tray("tip", [])
    instance._wndproc(7, W.WM_TIMER, tray._RETRY_TIMER_ID, 0)
    assert not instance._added and tray._RETRY_TIMER_ID in shell["timers"]
    shell["accept"] = True
    instance._wndproc(7, W.WM_TIMER, tray._RETRY_TIMER_ID, 0)
    assert instance._added
    assert tray._RETRY_TIMER_ID not in shell["timers"]


def test_the_retry_carries_the_latest_tooltip(shell) -> None:
    """A status set while the icon was missing must be what appears, not "starting"."""
    instance = Tray("PushToTalk — starting", [])
    instance.set_status("PushToTalk — idle")
    shell["accept"] = True
    instance._wndproc(7, W.WM_TIMER, tray._RETRY_TIMER_ID, 0)
    assert instance._data.szTip == "PushToTalk — idle"
    assert instance._data.uFlags & W.NIF_MESSAGE


def test_taskbar_created_adds_the_icon_again(shell) -> None:
    """Also how the icon survives an Explorer restart."""
    shell["accept"] = True
    instance = Tray("tip", [])
    adds = shell["adds"]
    instance._wndproc(7, 0xC123, 0, 0)
    assert shell["adds"] == adds + 1 and instance._added


def test_taskbar_created_is_let_through_uipi(shell) -> None:
    """The logon task runs elevated; without the filter a non-elevated Explorer's
    broadcast never reaches the window."""
    Tray("tip", [])
    assert shell["filtered"] == [0xC123]

# ------------------------------------------------------------------ enabled callables
def test_a_callable_enabled_decides_when_the_menu_opens(appended) -> None:
    """The update line needs this: the menu is built once, seconds before the first check
    has been made, so whether that line does anything has to be resolved at open time --
    the same argument the callable label already made."""
    available = [False]
    item = MenuItem("Update available", lambda: None, enabled=lambda: available[0])
    _tray_with([item])._show_menu(0)
    available[0] = True
    _tray_with([item])._show_menu(0)
    assert appended[0][0] & W.MF_GRAYED
    assert not appended[1][0] & W.MF_GRAYED


def test_an_enabled_check_that_raises_greys_the_item(appended, caplog) -> None:
    """Disabled, not enabled: an item whose own precondition could not be evaluated must
    not be clickable."""
    def boom() -> bool:
        raise RuntimeError("no answer yet")

    _tray_with([MenuItem("Update", lambda: None, enabled=boom),
                MenuItem("Quit", lambda: None)])._show_menu(0)
    assert appended[0][0] & W.MF_GRAYED
    assert not appended[1][0] & W.MF_GRAYED  # and the rest of the menu still opens


def test_a_disabled_items_action_is_never_called(monkeypatch, appended) -> None:
    """Windows does not return a greyed item from TrackPopupMenu, so this is a belt to
    that brace -- and it keeps the promise true of `_show_menu` rather than only of the
    shell."""
    clicks: list[str] = []
    monkeypatch.setattr(W, "TrackPopupMenu", lambda *a: tray._FIRST_CMD)
    _tray_with([MenuItem("Update", lambda: clicks.append("x"),
                         enabled=lambda: False)])._show_menu(0)
    assert clicks == []
    monkeypatch.setattr(W, "TrackPopupMenu", lambda *a: tray._FIRST_CMD)
    _tray_with([MenuItem("Update", lambda: clicks.append("x"),
                         enabled=lambda: True)])._show_menu(0)
    assert clicks == ["x"]


def test_the_update_line_changes_its_text_and_its_clickability_together(
        appended, monkeypatch) -> None:
    """The Update item is the one place both callables matter at once, and they have to
    agree: the *same* MenuItem is a greyed statement of fact before the first check and a
    clickable action naming the commit count afterwards. Driven through the real
    `_show_menu` (`AppendMenuW` + the greyed flag), so the two are resolved the way
    Windows will see them rather than only in isolation.
    """
    status: dict = {"behind": 0}

    def label() -> str:
        if not status["behind"]:
            return "No new version"
        return f"Update - {status['behind']} commits behind origin/main"

    item = MenuItem(label, lambda: None, enabled=lambda: bool(status["behind"]))
    _tray_with([item])._show_menu(0)
    status["behind"] = 3
    _tray_with([item])._show_menu(0)

    flags_before, _cmd, text_before = appended[0]
    flags_after, _cmd, text_after = appended[1]
    assert flags_before & W.MF_GRAYED and text_before == "No new version"
    assert not flags_after & W.MF_GRAYED
    assert text_after == "Update - 3 commits behind origin/main"


def test_a_click_on_the_update_line_only_queues(appended, monkeypatch) -> None:
    """The tray's whole contribution to the update: put a string on the action queue.
    Everything that could block -- a `git status`, a spawn -- belongs on the worker
    thread, because this runs on the same thread as the keyboard hook and its 300 ms
    ceiling."""
    queued: list[str] = []
    monkeypatch.setattr(W, "TrackPopupMenu", lambda *a: tray._FIRST_CMD)
    _tray_with([MenuItem("Update - 3 commits behind origin/main",
                         lambda: queued.append("update"),
                         enabled=lambda: True)])._show_menu(0)
    assert queued == ["update"]


# ------------------------------------------------------------------ the update badge
@pytest.fixture
def tray_with_icons(monkeypatch, tmp_path):
    """A real `Tray` with every Win32 call stubbed, and three distinguishable icons.

    `LoadImageW` answers a different handle per path so the assertions can tell which of
    the three the shell was actually handed -- which is the whole question here.
    """
    handles = {}
    modified: list[int] = []

    for name in ("idle.ico", "rec.ico", "update.ico"):
        (tmp_path / name).write_bytes(b"not really an icon, but it is a file")

    def fake_load_image(inst, path, kind, cx, cy, flags):
        return handles.setdefault(Path(path).name, 100 + len(handles))

    def fake_notify(op, data):
        # Only the count matters here; what was published is read back off `_data`,
        # which the call holds by reference anyway.
        modified.append(op)
        return 1

    monkeypatch.setattr(W, "RegisterClassExW", lambda ref: 1)
    monkeypatch.setattr(W, "GetModuleHandleW", lambda name: 1)
    monkeypatch.setattr(W, "CreateWindowExW", lambda *a: 7)
    monkeypatch.setattr(W, "LoadImageW", fake_load_image)
    monkeypatch.setattr(W, "LoadIconW", lambda inst, res: 99)
    monkeypatch.setattr(W, "GetSystemMetrics", lambda which: 16)
    monkeypatch.setattr(W, "Shell_NotifyIconW", fake_notify)
    monkeypatch.setattr(W, "DestroyIcon", lambda handle: 1)
    monkeypatch.setattr(W, "DestroyWindow", lambda hwnd: 1)

    def build(update_icon: str | None):
        return Tray("tip", [], idle_icon=str(tmp_path / "idle.ico"),
                    active_icon=str(tmp_path / "rec.ico"), update_icon=update_icon),                handles, modified
    return build


def test_the_badged_icon_is_used_only_when_an_update_is_waiting(tray_with_icons,
                                                                tmp_path) -> None:
    instance, handles, _modified = tray_with_icons(str(tmp_path / "update.ico"))
    assert instance._icon_key(active=False) == "idle"
    instance.set_update(True)
    assert instance._icon_key(active=False) == "update"
    assert instance._data.hIcon == handles["update.ico"]
    instance.set_update(False)
    assert instance._data.hIcon == handles["idle.ico"]


def test_recording_wins_over_the_badge(tray_with_icons, tmp_path) -> None:
    """The red microphone answers "is it listening right now", which is the question being
    asked while the key is held; news about a release four hours old can wait."""
    instance, handles, _modified = tray_with_icons(str(tmp_path / "update.ico"))
    instance.set_update(True)
    instance.set_status("recording", active=True)
    assert instance._data.hIcon == handles["rec.ico"]
    instance.set_status("idle")
    assert instance._data.hIcon == handles["update.ico"]


def test_a_missing_badge_file_degrades_to_the_microphone_not_to_a_generic_icon(
        tray_with_icons, tmp_path) -> None:
    """The tray icon is the only always-visible sign this app is alive, so an unbuilt
    badge must cost the badge -- not turn the app into a generic Windows icon."""
    instance, handles, _modified = tray_with_icons(str(tmp_path / "does-not-exist.ico"))
    instance.set_update(True)
    assert instance._data.hIcon == handles["idle.ico"]
    assert instance._icons["update"] == instance._icons["idle"]


def test_no_badge_path_at_all_still_leaves_a_usable_icon(tray_with_icons) -> None:
    instance, handles, _modified = tray_with_icons(None)
    instance.set_update(True)
    assert instance._data.hIcon == handles["idle.ico"]


def test_setting_the_same_badge_state_twice_costs_nothing(tray_with_icons,
                                                          tmp_path) -> None:
    """A check every four hours that finds the same answer must not talk to explorer."""
    instance, _handles, modified = tray_with_icons(str(tmp_path / "update.ico"))
    before = len(modified)
    instance.set_update(False)
    assert len(modified) == before
    instance.set_update(True)
    instance.set_update(True)
    assert len(modified) == before + 1


def test_the_badge_does_not_rewrite_the_tooltip(tray_with_icons, tmp_path) -> None:
    """`set_update` runs on the update watchdog's thread, which does not know what the app
    is currently doing -- so it touches the icon and leaves the text to `set_status`."""
    instance, _handles, _modified = tray_with_icons(str(tmp_path / "update.ico"))
    instance.set_status("PushToTalk — idle")
    instance.set_update(True)
    assert instance._data.szTip == "PushToTalk — idle"
    assert not instance._data.uFlags & W.NIF_TIP


def test_the_badge_icon_is_destroyed_exactly_once(tray_with_icons, tmp_path,
                                                   monkeypatch) -> None:
    """`_owned` is a set, and the fallback case makes "update" the *same* handle as
    "idle" -- destroying it twice would be a double free of a shared object."""
    destroyed: list[int] = []
    instance, handles, _modified = tray_with_icons(str(tmp_path / "does-not-exist.ico"))
    monkeypatch.setattr(W, "DestroyIcon", lambda handle: destroyed.append(handle) or 1)
    instance.destroy()
    assert destroyed.count(handles["idle.ico"]) == 1

