"""`paste.deliver` with the clipboard and the keyboard faked: nothing on screen."""

from __future__ import annotations

import logging

import pytest

from pushtotalk import config as cfg
from pushtotalk import paste, settings


@pytest.fixture(autouse=True)
def settings_file(tmp_path, monkeypatch):
    """Never this machine's own settings.json."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(path))
    return path


class _Clipboard:
    """A clipboard another program overwrites the first `thefts` times it is read."""

    def __init__(self, thefts: int) -> None:
        self.thefts, self.text, self.writes = thefts, "", 0

    def set(self, text: str) -> None:
        self.text = text
        self.writes += 1

    def read(self) -> str:
        if self.thefts:
            self.thefts -= 1
            self.text = "the previous dictation"
        return self.text


def _deliver(monkeypatch: pytest.MonkeyPatch, thefts: int):
    clip, pasted = _Clipboard(thefts), []
    monkeypatch.setattr(paste, "set_text", clip.set)
    monkeypatch.setattr(paste, "read_clipboard_text", clip.read)
    monkeypatch.setattr(paste, "send_ctrl_v", lambda: pasted.append(clip.text))
    monkeypatch.setattr(paste.W, "GetForegroundWindow", lambda: 0)
    monkeypatch.setattr(cfg, "PASTE_DELAY", 0)
    return paste.deliver("dictated", 0), pasted, clip


def test_an_untouched_clipboard_is_written_once(monkeypatch) -> None:
    outcome, pasted, clip = _deliver(monkeypatch, 0)
    assert (outcome, pasted, clip.writes) == (paste.Outcome.OK, ["dictated"], 1)


def test_a_replaced_clipboard_is_written_back_before_ctrl_v(monkeypatch) -> None:
    outcome, pasted, _clip = _deliver(monkeypatch, 1)
    assert (outcome, pasted) == (paste.Outcome.OK, ["dictated"])


def test_somebody_elses_text_is_never_pasted(monkeypatch) -> None:
    outcome, pasted, _clip = _deliver(monkeypatch, 2)
    assert (outcome, pasted) == (paste.Outcome.CLIPBOARD_BUSY, [])


def test_the_log_says_where_the_paste_went(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO)
    _deliver(monkeypatch, 0)
    assert "pasting 8 chars into" in caplog.text


# --------------------------------------------------------------- remote desktop
def _deliver_to(monkeypatch: pytest.MonkeyPatch, window_class: str, *, thefts: int = 0,
                focus: tuple[int, ...] = (7,), activates: bool = True):
    """Deliver to window 7, recording writes, sleeps, activations and pastes in order."""
    clip, events, seen = _Clipboard(thefts), [], list(focus)

    def write(text: str) -> None:
        clip.set(text)
        events.append("write")

    def activate(hwnd: int, timeout: float = 0) -> bool:
        events.append(f"activate {hwnd}")
        return activates

    monkeypatch.setattr(paste, "set_text", write)
    monkeypatch.setattr(paste, "read_clipboard_text", clip.read)
    monkeypatch.setattr(paste, "send_ctrl_v", lambda: events.append("paste"))
    monkeypatch.setattr(paste, "activate", activate)
    monkeypatch.setattr(paste.time, "sleep", lambda s: s and events.append(round(s * 1000)))
    monkeypatch.setattr(paste.W, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(paste.W, "window_class", lambda hwnd: window_class)
    monkeypatch.setattr(paste.W, "window_title", lambda hwnd: "")
    monkeypatch.setattr(paste.W, "GetForegroundWindow",
                        lambda: seen.pop(0) if len(seen) > 1 else seen[0])
    monkeypatch.setattr(cfg, "PASTE_DELAY", 0)
    monkeypatch.setattr(cfg, "FOCUS_SETTLE", 0)
    monkeypatch.setattr(cfg, "RESTORE_FOCUS", False)
    monkeypatch.setattr(cfg, "REMOTE_CLIPBOARD_DELAY", 300)
    return paste.deliver("dictated", 7), events


def test_a_remote_desktop_window_gets_time_for_its_clipboard(monkeypatch) -> None:
    outcome, events = _deliver_to(monkeypatch, "TscShellContainerClass")
    assert (outcome, events) == (paste.Outcome.OK, ["write", 300, "paste"])


def test_an_ordinary_window_is_not_slowed_down(monkeypatch) -> None:
    outcome, events = _deliver_to(monkeypatch, "Notepad")
    assert (outcome, events) == (paste.Outcome.OK, ["write", "paste"])


def test_a_rewritten_clipboard_is_given_the_time_again(monkeypatch) -> None:
    _outcome, events = _deliver_to(monkeypatch, "TscShellContainerClass", thefts=1)
    assert events == ["write", 300, "write", 300, "paste"]


def test_focus_lost_during_the_wait_is_taken_back(monkeypatch) -> None:
    outcome, events = _deliver_to(monkeypatch, "TscShellContainerClass", focus=(7, 9, 7))
    assert (outcome, events) == (paste.Outcome.OK, ["write", 300, "activate 7", "paste"])


def test_nothing_is_pasted_if_focus_cannot_be_taken_back(monkeypatch) -> None:
    outcome, events = _deliver_to(monkeypatch, "TscShellContainerClass", focus=(7, 9),
                                  activates=False)
    assert outcome is paste.Outcome.NO_FOCUS and "paste" not in events


def test_the_wait_is_read_from_settings_before_each_paste(monkeypatch) -> None:
    settings.set_paste_override(remote_clipboard_delay=700)
    assert _deliver_to(monkeypatch, "TscShellContainerClass")[1] == ["write", 700, "paste"]
    settings.set_paste_override(remote_clipboard_delay=0)
    assert _deliver_to(monkeypatch, "TscShellContainerClass")[1] == ["write", "paste"]
