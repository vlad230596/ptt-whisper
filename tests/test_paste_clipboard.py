"""`paste.deliver` with the clipboard and the keyboard faked: nothing on screen."""

from __future__ import annotations

import logging

import pytest

from pushtotalk import config as cfg
from pushtotalk import paste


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
