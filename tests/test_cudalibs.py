"""The MSVC-runtime pin, which exists because a missing one crashed the app.

`MODEL_POLICY = "cached"` moved the first `Engine.load()` behind the first dictation,
and a dictation pauses the media session on the way in -- importing `winrt`, which
loads its own bundled `msvcp140.dll` and claims that base name for the process.
CTranslate2 then bound to the older copy and died inside the model load with
`0xC0000005`, no traceback, the log stopping mid-line. See
`cudalibs.pin_msvc_runtime`'s docstring for the measurement.

The load itself needs a GPU and is not reachable here, so what these tests pin is the
seam: the pin runs when `pushtotalk.asr` is imported (the one point guaranteed to
precede any `WhisperModel`), it is idempotent, it never raises, and it reports a name
it lost to a bundled copy instead of claiming a success it did not achieve.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pushtotalk import cudalibs


@pytest.fixture
def unpinned(monkeypatch):
    """Undo the module-level pin that importing `pushtotalk.asr` already performed."""
    monkeypatch.setattr(cudalibs, "_runtime_done", False)


def test_asr_pins_the_runtime_at_import_time() -> None:
    """The invariant that actually prevents the crash: by the time anything can build a
    WhisperModel, the pin has already run. `_runtime_done` is the flag it sets."""
    import pushtotalk.asr  # noqa: F401  -- the import *is* the thing under test

    assert cudalibs._runtime_done is True


def test_msvcp140_is_the_name_that_matters() -> None:
    """winrt bundles this one, and it is the copy the crash bound to."""
    assert "msvcp140.dll" in cudalibs._MSVC_RUNTIME


def test_pin_is_idempotent(unpinned, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(cudalibs.ctypes, "WinDLL", lambda p, *a, **k: calls.append(p) or _FakeDll())
    monkeypatch.setattr(cudalibs, "_system_dir", lambda: Path("C:/Windows/System32"))
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    monkeypatch.setattr(cudalibs, "_loaded_from", lambda name: None)

    cudalibs.pin_msvc_runtime()
    first = len(calls)
    cudalibs.pin_msvc_runtime()

    assert first == len(cudalibs._MSVC_RUNTIME)
    assert len(calls) == first, "the second call must not touch the loader again"


def test_a_load_failure_is_logged_and_does_not_raise(unpinned, monkeypatch, caplog) -> None:
    """Never raises: this runs at import of `asr`, so an exception here would take out
    every entry point in the package rather than one dictation."""

    def boom(path, *a, **k):
        raise OSError("nope")

    monkeypatch.setattr(cudalibs.ctypes, "WinDLL", boom)
    monkeypatch.setattr(cudalibs, "_system_dir", lambda: Path("C:/Windows/System32"))
    monkeypatch.setattr(Path, "is_file", lambda self: True)

    with caplog.at_level(logging.WARNING, logger="pushtotalk.cudalibs"):
        cudalibs.pin_msvc_runtime()

    assert "could not pin" in caplog.text


def test_a_missing_system_dll_is_skipped_quietly(unpinned, monkeypatch, caplog) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(cudalibs.ctypes, "WinDLL", lambda p, *a, **k: loaded.append(p) or _FakeDll())
    monkeypatch.setattr(cudalibs, "_system_dir", lambda: Path("C:/Windows/System32"))
    monkeypatch.setattr(Path, "is_file", lambda self: False)

    with caplog.at_level(logging.WARNING, logger="pushtotalk.cudalibs"):
        cudalibs.pin_msvc_runtime()

    assert loaded == []
    assert caplog.text == ""


def test_losing_a_name_to_a_bundled_copy_warns(unpinned, monkeypatch, caplog) -> None:
    """The honest-failure path: `LoadLibrary` with a full path still returns whatever is
    already loaded under that base name, so a pin that arrives late cannot be undone --
    it has to say so rather than log a success."""
    monkeypatch.setattr(cudalibs.ctypes, "WinDLL", lambda p, *a, **k: _FakeDll())
    monkeypatch.setattr(cudalibs, "_system_dir", lambda: Path("C:/Windows/System32"))
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    monkeypatch.setattr(
        cudalibs,
        "_loaded_from",
        lambda name: r"D:\Git\ptt-whisper\.venv\Lib\site-packages\winrt\MSVCP140.dll",
    )

    with caplog.at_level(logging.WARNING, logger="pushtotalk.cudalibs"):
        cudalibs.pin_msvc_runtime()

    assert "bundled" in caplog.text
    assert "winrt" in caplog.text


def test_the_interpreters_own_runtime_is_not_a_warning(unpinned, monkeypatch, caplog) -> None:
    """The usual outcome for the two vcruntime names -- CPython loads them before any of
    our code runs. That is not a stale bundle, and warning about it every startup would
    make the warning that matters unreadable."""
    monkeypatch.setattr(cudalibs.ctypes, "WinDLL", lambda p, *a, **k: _FakeDll())
    monkeypatch.setattr(cudalibs, "_system_dir", lambda: Path("C:/Windows/System32"))
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    monkeypatch.setattr(
        cudalibs,
        "_loaded_from",
        lambda name: r"C:\Users\someone\AppData\Local\Programs\Python\Python313\VCRUNTIME140.dll",
    )

    with caplog.at_level(logging.WARNING, logger="pushtotalk.cudalibs"):
        cudalibs.pin_msvc_runtime()

    assert caplog.text == ""


def test_system_dir_is_asked_of_windows_not_hardcoded() -> None:
    """Under WOW64 the 32-bit runtime lives in SysWOW64, and GetSystemDirectoryW is what
    knows that. Run for real -- it is a pure query with no side effect."""
    system = cudalibs._system_dir()

    assert system.is_dir()
    assert (system / "kernel32.dll").is_file()


def test_loaded_from_answers_for_a_module_that_is_certainly_loaded() -> None:
    """kernel32 is in every process, so this exercises the real ctypes plumbing --
    argtypes included, which is what a wrong signature would silently break on 64-bit."""
    assert (cudalibs._loaded_from("kernel32.dll") or "").lower().endswith("kernel32.dll")


def test_loaded_from_returns_none_for_something_not_loaded() -> None:
    assert cudalibs._loaded_from("ptt-definitely-not-a-module.dll") is None


# ---------------------------------------------------------------- the crash, catchable
# The crash itself needs a GPU, but its *precondition* does not: whether ctranslate2 is
# going to bind a stale runtime is decided entirely by which copy won the base name, and
# that is a question the loader answers in milliseconds with no model in sight. So these
# run the real import orders in a subprocess and ask. They fail on the bug and cost about
# a second each -- which is what makes them the tests that would have caught it before it
# shipped, where the GPU-only ones could not.
_PROBE = """
import json, sys, ctypes
sys.path.insert(0, %r)

k32 = ctypes.WinDLL("kernel32")
k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
k32.GetModuleHandleW.restype = ctypes.c_void_p
k32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong]


def resolved(name):
    handle = k32.GetModuleHandleW(name)
    if not handle:
        return None
    buf = ctypes.create_unicode_buffer(1024)
    k32.GetModuleFileNameW(handle, buf, len(buf))
    return buf.value


for step in sys.argv[1:]:
    if step == "app":
        import pushtotalk.app  # noqa: F401
    elif step == "review":
        import pushtotalk.review  # noqa: F401
    elif step == "winrt":
        # What media.py does on the way into every dictation (its own imports are lazy,
        # inside the functions) -- the import alone is what claims the DLL, and it does
        # so whether or not anything is actually playing.
        from winrt.windows.media.control import (  # noqa: F401
            GlobalSystemMediaTransportControlsSessionManager,
        )
    elif step == "dearpygui":
        import dearpygui.dearpygui  # noqa: F401

print(json.dumps({
    "msvcp140": resolved("msvcp140.dll"),
    "vcruntime140_1": resolved("vcruntime140_1.dll"),
    "winrt_imported": any(m.startswith("winrt") for m in sys.modules),
    "dpg_imported": any(m.startswith("dearpygui") for m in sys.modules),
}))
"""


def _probe(*steps: str) -> dict:
    """Run the import steps in a fresh interpreter and report what the loader resolved.

    A subprocess because import order is the whole subject: this test process has long
    since imported everything, and the pin is a once-per-process event.
    """
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run(
        [sys.executable, "-c", _PROBE % str(root), *steps],
        cwd=root, capture_output=True, text=True, timeout=180,
    )
    assert out.returncode == 0, f"probe failed:\n{out.stdout}\n{out.stderr}"
    return json.loads(out.stdout.strip().splitlines()[-1])


def _bundled(path: str | None) -> bool:
    return path is not None and "site-packages" in path.lower()


def test_the_dictation_import_order_leaves_the_runtime_on_a_system_copy() -> None:
    """**The regression test for the crash.** `MODEL_POLICY = "cached"` put the first
    model load behind the first dictation, and a dictation imports winrt on the way in,
    which claimed `msvcp140.dll` with its own 14.29 copy. ctranslate2 then bound to that
    and died with 0xC0000005 inside the load.

    Fails on the unfixed code in well under a second, with no GPU and no model.
    """
    seen = _probe("app", "winrt")

    assert seen["winrt_imported"] is True, "the probe did not actually reach winrt"
    assert not _bundled(seen["msvcp140"]), (
        f"ctranslate2 would bind the copy bundled at {seen['msvcp140']}"
    )


def test_importing_the_app_pins_the_runtime_before_anything_can_claim_it() -> None:
    """The property that makes the pin work at all: `pushtotalk.asr` is imported (and so
    the pin has run) while winrt and dearpygui are still untouched. Hoisting either one
    to module level ahead of `asr` would lose the name again, and that is what this
    catches."""
    seen = _probe("app")

    assert seen["winrt_imported"] is False, "app.py must not import winrt at module level"
    assert seen["dpg_imported"] is False, "app.py must not import dearpygui at module level"
    assert not _bundled(seen["msvcp140"])


def test_the_review_windows_own_import_order_is_safe_too() -> None:
    """`review.py` can load a model of its own when the running app has none to lend,
    and it builds a dearpygui window first -- the same trap one package over."""
    seen = _probe("review", "dearpygui")

    assert seen["dpg_imported"] is True, "the probe did not actually reach dearpygui"
    assert not _bundled(seen["msvcp140"])


def test_a_bundled_runtime_copy_that_nobody_has_looked_at_fails_the_build() -> None:
    """The generalisation, and the part that guards the *next* one of these: any package
    in the venv that ships an exact-named copy of the MSVC runtime is a candidate for
    winning that base name, so every such name has to be one `_MSVC_RUNTIME` pins. A new
    dependency (or a new version of an old one) that brings its own
    `msvcp140_1.dll` fails here and asks for a decision, rather than crashing on a GPU
    months later.

    numpy's copy is deliberately *not* a finding: it ships
    `msvcp140-<hash>.dll`, a private name that no other consumer can resolve to, which is
    the correct way to bundle one.
    """
    family = re.compile(r"^(msvcp140|vcruntime140|concrt140)(_\d+)?\.dll$", re.I)
    site = Path(cudalibs.__file__).resolve().parent.parent / ".venv" / "Lib" / "site-packages"
    if not site.is_dir():  # an installed release rather than a checkout
        pytest.skip(f"no site-packages at {site}")

    contested = {
        dll.name.lower(): str(dll)
        for dll in site.rglob("*.dll")
        if family.match(dll.name)
    }
    unhandled = set(contested) - {name.lower() for name in cudalibs._MSVC_RUNTIME}

    assert not unhandled, (
        "a package bundles its own copy of a runtime DLL that is not pinned: "
        + ", ".join(sorted(contested[name] for name in unhandled))
    )


def test_the_two_copies_this_venv_actually_ships_are_the_ones_on_record() -> None:
    """Keeps the docstrings honest: winrt's msvcp140 and dearpygui's vcruntime140_1 are
    named in `cudalibs` and in CLAUDE.md as the two that exist here. Skipped rather than
    failed if either package stops shipping one, which is a fix upstream, not a bug."""
    site = Path(cudalibs.__file__).resolve().parent.parent / ".venv" / "Lib" / "site-packages"
    if not site.is_dir():
        pytest.skip(f"no site-packages at {site}")
    for package, name in (("winrt", "msvcp140.dll"), ("dearpygui", "vcruntime140_1.dll")):
        bundled = site / package / name
        if not bundled.is_file():
            pytest.skip(f"{package} no longer ships {name}")
        assert name in {n.lower() for n in cudalibs._MSVC_RUNTIME}


class _FakeDll:
    """Stands in for a `ctypes.WinDLL` handle; nothing here calls into it."""
