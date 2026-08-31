"""The tray menu's item flags.

`Tray.__init__` registers a window class and talks to explorer, so these build the object
without it and drive `_show_menu` against a stubbed `winapi` -- the flags are the part
with a decision in them, and the Win32 calls around them are exercised for real every
time the app starts.
"""

from __future__ import annotations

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
