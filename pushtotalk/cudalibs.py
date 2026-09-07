"""Make the pip-installed CUDA libraries findable by CTranslate2.

CTranslate2 resolves cuBLAS and cuDNN with a bare `LoadLibrary("cublas64_12.dll")` at
the moment of the first encoder call, and that lookup does not consult the directories
added by `os.add_dll_directory` -- verified on this machine: with the directories added
and nothing else, model construction succeeds and the first `encode()` still fails with
"Library cublas64_12.dll is not found or cannot be loaded", while loading the very same
file by absolute path through ctypes succeeds.

So the libraries are loaded here explicitly, by absolute path, before faster_whisper is
imported. Once a module is in the process, a later LoadLibrary for the same base name
resolves to it and no search happens at all.

Call `preload()` exactly once, before importing faster_whisper.

The same first-loader-wins rule bites a second time, one layer down, and that one is
`pin_msvc_runtime()`: two packages in this venv ship their own older copy of the MSVC
C++ runtime next to their extension modules, and whichever of them is imported first
claims the base name for the whole process. CTranslate2 then binds to *that* copy.
"""

from __future__ import annotations

import ctypes
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

# Order matters: cublas statically imports cublasLt, and cudnn64_9 pulls in the
# cudnn_* engine libraries that sit beside it.
_PRELOAD = ("cublasLt64_12.dll", "cublas64_12.dll", "cudnn64_9.dll")

# The runtime DLLs that a package in this venv ships its own, older copy of and that
# ctranslate2.dll also needs: winrt bundles msvcp140.dll (14.29) and dearpygui bundles
# vcruntime140_1.dll (14.28), against 14.51 in System32 here. Measured -- see
# pin_msvc_runtime.
#
# Only msvcp140.dll is actually ever won here, and that is worth knowing rather than
# tidying: `vcruntime140.dll` and `vcruntime140_1.dll` are already loaded from the
# interpreter's own installation by the time any of our code runs (numpy pulls the
# second one in), so dearpygui's copy never gets the name either and there is nothing
# left to claim. They stay in the list because winning them costs one no-op call and
# losing them is not a problem -- the interpreter's own runtime is not a stale bundle.
_MSVC_RUNTIME = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")

_done = False
_runtime_done = False


def _nvidia_root() -> Path | None:
    try:
        import nvidia
    except ImportError:
        return None
    paths = list(getattr(nvidia, "__path__", []))
    return Path(paths[0]) if paths else None


def preload() -> None:
    """Load the CUDA libraries shipped in the venv. Idempotent, never raises.

    Missing libraries are logged and left alone: CTranslate2 reports them far more
    precisely than a guess here could, and on a machine where CUDA is installed
    system-wide the pip packages are not needed at all.
    """
    global _done
    if _done:
        return
    _done = True

    root = _nvidia_root()
    if root is None:
        log.info("nvidia-* packages not installed; relying on the system CUDA libraries")
        return

    # Belt and braces for any dependency that *is* resolved through the search path.
    for entry in sorted(root.iterdir()):
        bindir = entry / "bin"
        if bindir.is_dir():
            os.add_dll_directory(str(bindir))

    for name in _PRELOAD:
        match = next(root.rglob(name), None)
        if match is None:
            log.warning("%s not found under %s", name, root)
            continue
        try:
            ctypes.WinDLL(str(match))
            log.debug("preloaded %s", match)
        except OSError as exc:
            log.warning("could not preload %s: %s", match, exc)


def _loaded_from(name: str) -> str | None:
    """The full path of the module already loaded under this base name, or None.

    `GetModuleHandleW` rather than a scan of the module list: the loader keys modules by
    base name, which is precisely the thing being asked about here.
    """
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    k32.GetModuleHandleW.restype = ctypes.c_void_p
    k32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong]
    k32.GetModuleFileNameW.restype = ctypes.c_ulong
    handle = k32.GetModuleHandleW(name)
    if not handle:
        return None
    buf = ctypes.create_unicode_buffer(1024)
    if not k32.GetModuleFileNameW(handle, buf, len(buf)):
        return None
    return buf.value


def _system_dir() -> Path:
    """Windows' own answer, not a hardcoded System32 path -- it is also the correct
    answer under WOW64, where the 32-bit runtime lives in SysWOW64 instead."""
    buf = ctypes.create_unicode_buffer(260)
    ctypes.WinDLL("kernel32").GetSystemDirectoryW(buf, len(buf))
    return Path(buf.value)


def pin_msvc_runtime() -> None:
    """Bind the MSVC C++ runtime to the system copy, before anything else claims it.

    Idempotent, never raises. Must run before `winrt` or `dearpygui` is imported, which
    is why `asr.py` calls it at module import: a process cannot construct a
    `WhisperModel` without importing that module first, so this is the narrowest point
    that is guaranteed to come earlier than the load.

    **This is a crash that shipped, not a precaution.** `MODEL_POLICY = "cached"` moved
    the first `Engine.load()` from startup to the first dictation -- and a dictation
    pauses the media session on the way in, which imports `winrt`, which loads its own
    bundled `msvcp140.dll` (14.29 here) and thereby claims that base name for the whole
    process. `ctranslate2.dll` then binds to 14.29 instead of System32's 14.51 and dies
    inside the model load with an access violation: `0xC0000005` at `MSVCP140.dll`
    +0x13080, no Python traceback, the log ending mid-line on "Loading the model into
    VRAM ...". Reproduced deliberately in both directions -- winrt first crashes the
    load every time, the system copy pinned first loads it in 7.8 s -- and every working
    session in the log before it had preloaded the model at startup, i.e. had won this
    race by accident. `dearpygui`'s bundled `vcruntime140_1.dll` (14.28) is the same trap
    on the review window's own local-decode path.

    Newest-wins is the safe direction and was checked, not assumed: with System32's
    14.51 pinned first, `winrt` and `dearpygui` both load and work against it. The
    redistributable is backward compatible; the older copies are not forward compatible.

    A pin that arrives too late cannot be undone -- `LoadLibrary` with a full path still
    returns the module already loaded under that base name -- so this verifies where each
    name actually ended up and warns rather than reporting a success it did not achieve.
    """
    global _runtime_done
    if _runtime_done:
        return
    _runtime_done = True

    system = _system_dir()
    for name in _MSVC_RUNTIME:
        path = system / name
        if not path.is_file():
            log.debug("%s not in %s; leaving it to the loader", name, system)
            continue
        try:
            ctypes.WinDLL(str(path))
        except OSError as exc:
            log.warning("could not pin %s: %s", path, exc)
            continue
        actual = _loaded_from(name)
        if actual and "site-packages" in actual.lower():
            log.warning(
                "%s was already claimed by the copy bundled in %s -- ctranslate2 will "
                "bind to that one; something imported it before pushtotalk.asr",
                name,
                actual,
            )
        elif actual and Path(actual).parent != system:
            # The interpreter's own runtime, not a package's stale bundle. Fine, and the
            # usual outcome for the two vcruntime names -- see _MSVC_RUNTIME.
            log.debug("%s already loaded from %s", name, actual)
        else:
            log.debug("pinned %s", path)
