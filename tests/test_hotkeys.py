"""Hotkey parsing and the hook's classification rules.

The hook callback is tested directly rather than through Windows: it is a pure function
of (vk, direction, modifier state), and `_classify` is where the precedence rule that
matters lives -- Ctrl+Alt+F8 must stay a command and not start a dictation.
"""

from __future__ import annotations

import pytest

from pushtotalk.hotkeys import Chord, HookListener, parse_chord

VK_F8 = 0x77
VK_T = ord("T")


def test_parse_plain_key() -> None:
    assert parse_chord("F8") == Chord(vk=VK_F8)


def test_parse_chord_with_modifiers() -> None:
    assert parse_chord("Ctrl+Alt+F8") == Chord(vk=VK_F8, ctrl=True, alt=True)


def test_parse_is_case_insensitive_and_ignores_spacing() -> None:
    assert parse_chord("ctrl + shift + q") == Chord(vk=ord("Q"), ctrl=True, shift=True)


def test_parse_win_and_punctuation_keys() -> None:
    assert parse_chord("Win+.") == Chord(vk=0xBE, win=True)


@pytest.mark.parametrize("spec", ["", "Ctrl+", "Meta+F8", "Ctrl+Alt+NotAKey"])
def test_parse_rejects_nonsense(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_chord(spec)


def _listener(modifiers: dict[str, bool]) -> HookListener:
    listener = HookListener(
        ptt_key="F8",
        commands={"Ctrl+Alt+F8": "list_devices", "Ctrl+Alt+T": "test_mode"},
        sink=lambda _action: None,
    )
    # _classify reads the live modifier state; pin it for the test.
    import pushtotalk.hotkeys as module

    module._current_modifiers = lambda: modifiers  # type: ignore[assignment]
    return listener


NO_MODS = {"ctrl": False, "alt": False, "shift": False, "win": False}
CTRL_ALT = {"ctrl": True, "alt": True, "shift": False, "win": False}


def test_bare_key_starts_dictation() -> None:
    listener = _listener(NO_MODS)
    assert listener._classify(VK_F8, down=True) == HookListener.PTT_DOWN
    assert listener._classify(VK_F8, down=False) == HookListener.PTT_UP


def test_command_chord_wins_over_dictation_on_the_same_key() -> None:
    listener = _listener(CTRL_ALT)
    assert listener._classify(VK_F8, down=True) == "list_devices"


def test_command_chord_on_another_key() -> None:
    listener = _listener(CTRL_ALT)
    assert listener._classify(VK_T, down=True) == "test_mode"
    # Releasing a command key is not an action of its own.
    assert listener._classify(VK_T, down=False) is None


def test_unrelated_keys_are_ignored() -> None:
    listener = _listener(NO_MODS)
    assert listener._classify(ord("A"), down=True) is None
    assert listener._classify(ord("A"), down=False) is None


def test_release_of_dictation_key_reports_even_with_modifiers_held() -> None:
    """Ctrl+Alt+F8 while recording must still end the recording, not strand it."""
    listener = _listener(CTRL_ALT)
    assert listener._classify(VK_F8, down=False) == HookListener.PTT_UP


# ------------------------------------------------------------------ the latch
# Driven through the real `_callback` with a real KBDLLHOOKSTRUCT, because what matters
# is the sequence -- which presses and releases reach the app, and which are swallowed
# rather than reaching the focused window -- not any one classification on its own.
VK_SPACE = 0x20
VK_ESC = 0x1B
PASSED = 7  # what the faked CallNextHookEx returns: "this key went through"


class _Keys:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import ctypes

        import pushtotalk.hotkeys as module

        self._ctypes = ctypes
        self._module = module
        monkeypatch.setattr(module, "_current_modifiers", lambda: dict(NO_MODS))
        monkeypatch.setattr(module.W, "CallNextHookEx", lambda *_args: PASSED)
        # Never the real thing: that would take Esc and F1 away from the whole desktop.
        self.net: dict[int, int] = {}
        monkeypatch.setattr(module.W, "RegisterHotKey",
                            lambda _h, i, _m, vk: self.net.update({i: vk}) or True)
        monkeypatch.setattr(module.W, "UnregisterHotKey",
                            lambda _h, i: self.net.pop(i, None) is not None)
        self.hooks = 0
        monkeypatch.setattr(module.W, "SetWindowsHookExW", self._install)
        monkeypatch.setattr(module.W, "UnhookWindowsHookEx", lambda _h: True)
        monkeypatch.setattr(module.W, "GetForegroundWindow", lambda: 4242)
        self.reported: list[str] = []
        self.listener = HookListener(ptt_key="F1", commands={"F2": "review"},
                                     sink=self.reported.append,
                                     latch_key="Space", stop_key="Esc")

    def _install(self, *_args) -> int:
        self.hooks += 1
        return self.hooks

    def press(self, vk: int, down: bool) -> bool:
        """One key event. True if it was swallowed."""
        W = self._module.W
        info = W.KBDLLHOOKSTRUCT()
        info.vkCode = vk
        wparam = W.WM_KEYDOWN if down else W.WM_KEYUP
        result = self.listener._callback(0, wparam, self._ctypes.addressof(info))
        return result == 1

    def tap(self, vk: int) -> tuple[bool, bool]:
        return self.press(vk, True), self.press(vk, False)


VK_F1 = 0x70


def test_space_while_holding_the_dictation_key_latches(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    assert keys.press(VK_F1, True)
    assert keys.press(VK_SPACE, True), "the latch press must not type a space"
    assert keys.press(VK_SPACE, True), "nor may its auto-repeat"
    assert keys.press(VK_SPACE, False), "nor its release"
    assert keys.press(VK_F1, False), "the release after latching is swallowed"
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.LATCH]
    assert keys.listener.latched


def test_escape_ends_a_latched_recording_and_is_swallowed(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.tap(VK_SPACE)
    keys.press(VK_F1, False)
    assert keys.tap(VK_ESC) == (True, True)
    assert keys.reported[-1] == HookListener.LATCH_STOP
    assert not keys.listener.latched
    assert keys.tap(VK_ESC) == (False, False), "Esc is only ever taken while latched"


def test_the_dictation_key_also_ends_a_latched_recording(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.tap(VK_SPACE)
    keys.press(VK_F1, False)
    assert keys.press(VK_F1, True)
    assert keys.press(VK_F1, True), "auto-repeat of the stopping press"
    assert keys.press(VK_F1, False)
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.LATCH,
                             HookListener.LATCH_STOP]
    # And the next dictation is an ordinary one again.
    keys.press(VK_F1, True)
    keys.press(VK_F1, False)
    assert keys.reported[-2:] == [HookListener.PTT_DOWN, HookListener.PTT_UP]


def test_escape_while_the_latch_press_is_still_held(monkeypatch) -> None:
    """Latch and stop without ever letting go of F1: its release must not reach the app."""
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.tap(VK_SPACE)
    keys.tap(VK_ESC)
    assert keys.press(VK_F1, False)
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.LATCH,
                             HookListener.LATCH_STOP]


def test_space_and_escape_pass_through_when_not_dictating(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    assert keys.tap(VK_SPACE) == (False, False)
    assert keys.tap(VK_ESC) == (False, False)
    assert keys.reported == []


def test_without_a_latch_hold_to_talk_is_unchanged(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.press(VK_F1, False)
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.PTT_UP]
    assert not keys.listener.latched


def test_unlatch_gives_escape_back(monkeypatch) -> None:
    """The app's way of refusing a latch that landed on no recording."""
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.tap(VK_SPACE)
    keys.listener.unlatch()
    assert keys.press(VK_F1, False), "the held key's release is still reported"
    assert keys.reported[-1] == HookListener.PTT_UP
    assert keys.tap(VK_ESC) == (False, False)


def test_a_disabled_latch_leaves_space_alone(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.listener = HookListener(ptt_key="F1", commands={}, sink=keys.reported.append)
    keys.press(VK_F1, True)
    assert keys.tap(VK_SPACE) == (False, False)
    keys.press(VK_F1, False)
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.PTT_UP]


# ------------------------------------------------------------------ the safety net
# RegisterHotKey underneath the hook: a key the hook was too late to swallow is stopped by
# Windows instead of opening Help (F1) or taking focus out of a chat box (Esc).
def test_the_dictation_key_is_caught_for_as_long_as_the_hook_is_installed(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    with keys.listener:
        assert list(keys.net.values()) == [VK_F1]
    assert keys.net == {}


def test_escape_is_only_caught_while_latched(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    assert VK_ESC not in keys.net.values(), "Esc belongs to everybody else"
    keys.tap(VK_SPACE)
    assert VK_ESC in keys.net.values()
    keys.press(VK_F1, False)
    keys.tap(VK_ESC)
    assert VK_ESC not in keys.net.values()


def test_a_latch_dropped_by_the_app_releases_escape_before_it_is_needed(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.tap(VK_SPACE)
    keys.press(VK_F1, False)
    keys.listener.unlatch()  # from the worker thread, which cannot unregister
    assert not keys.press(VK_ESC, True), "the hook passes it on ..."
    assert VK_ESC not in keys.net.values(), "... and by then nothing is waiting for it"


def test_a_late_hook_does_not_report_the_press_twice(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.listener.install()
    keys.press(VK_F1, True)
    keys.press(VK_F1, False)
    keys.listener.on_hotkey(1)  # dispatched after the late callbacks have run
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.PTT_UP]
    assert keys.hooks == 1


def test_a_hook_windows_dropped_is_put_back_and_the_press_still_counts(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.listener.install()
    keys.listener.on_hotkey(1)  # the callback never saw this key
    assert keys.hooks == 2
    keys.press(VK_F1, False)
    assert keys.reported == [HookListener.PTT_DOWN, HookListener.PTT_UP]


def test_a_dropped_hook_does_not_leave_a_latched_recording_running(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    keys.tap(VK_SPACE)
    keys.press(VK_F1, False)
    keys.listener.on_hotkey(2)
    assert keys.reported[-1] == HookListener.LATCH_STOP
    assert VK_ESC not in keys.net.values()


def test_a_key_somebody_else_registered_only_costs_the_net(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    monkeypatch.setattr(keys._module.W, "RegisterHotKey", lambda *_args: False)
    keys.listener.install()
    assert keys.press(VK_F1, True)


def test_the_target_is_the_window_focused_at_key_down(monkeypatch) -> None:
    keys = _Keys(monkeypatch)
    keys.press(VK_F1, True)
    monkeypatch.setattr(keys._module.W, "GetForegroundWindow", lambda: 7)
    keys.press(VK_F1, True)  # an auto-repeat must not move it
    assert keys.listener.ptt_target == 4242
