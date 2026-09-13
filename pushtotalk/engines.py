"""Which recognisers exist, and how a dictation is shared between them.

Until 2026-09-13 this project had exactly one recogniser and the word "engine" meant
`asr.Engine`. GigaAM v3 changed that: it is a second, *complementary* recogniser -- it
runs on the CPU, it costs no VRAM, it finishes a median dictation about 1.5 s before
Whisper does, and it fails in different places (see GIGAAM.md for the 530-recording
measurement behind every one of those claims). Two engines that fail differently are
worth running together, which is what this module exists to make possible.

**The vocabulary, because three words could each mean all of this.**

* An **engine** is one recogniser: a name in `NAMES`, an object satisfying `Engine`
  below, and an entry in `SPECS` saying what it costs.
* The **engine set** (`settings.effective_engines`) is every engine a dictation is fed
  to. They run concurrently -- that is the entire point -- one of them on the app's
  worker thread and the rest on threads of their own; see `app.py`'s `_Companions`.
* The **paste engine** (`settings.effective_paste_engine`) is the one whose transcript
  is actually pasted. Every other engine in the set is a **companion**: its transcript
  is written into the recording's record (`archive.append_companion`) and shown in the
  review window's panes, and it reaches the caret in no way at all.

The paste engine is a field of its own rather than "the first of the list" because those
are two different questions and the owner asked for them separately. Running a second
engine to look at its answer later is a much smaller decision than handing it the caret,
and a settings file that cannot tell them apart would make the small decision carry the
big one.

**This module knows nothing about settings and nothing about threads.** It is names,
costs, and a factory; `settings.py` resolves the composition (and imports this for
`NAMES`), `app.py` runs it. `create()` imports the implementation lazily so that asking
what engines *exist* -- which `doctor`, `cli` and the chooser all do -- never pulls
CUDA, onnxruntime or a 3 GB model into the process.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    import numpy as np

# Nothing above is imported at run time beyond the standard library, and that is
# deliberate: `settings.py` imports this module for `NAMES`, and `cli.py` imports
# `settings` for every command including `ptt stop`. A module-level `import numpy` here
# would put ~150 ms of import in front of commands that never decode anything.

WHISPER = "whisper"
GIGAAM = "gigaam-v3"

# Every engine this build can run, in the order they are offered on screen. The order is
# Whisper first because it is the default and the one every existing machine is already
# using; it is not a ranking.
NAMES: tuple[str, ...] = (WHISPER, GIGAAM)


@dataclass(frozen=True)
class Spec:
    """What an engine is and what it competes for.

    `device` is the scarce thing it occupies while decoding, and it is the reason this
    field exists at all: two engines on the *same* device would serialise on it and buy
    nothing, whereas `cuda` + `cpu` genuinely overlap. Nothing enforces it today -- the
    engine set is whatever is configured -- but `settings.set_engine_override` warns when
    two engines share one, and the chooser says which is which.

    `label` is for humans; `blurb` is the one line the chooser and `ptt doctor` print
    under it. Both deliberately say what the engine is *good and bad at*, because the
    whole reason for running two is that the answer differs.
    """

    name: str
    label: str
    device: str
    blurb: str


SPECS: dict[str, Spec] = {
    WHISPER: Spec(
        name=WHISPER,
        label="faster-whisper large-v3",
        device="cuda",
        blurb=("GPU, ~3.1 GB VRAM. Keeps latin technical terms and digits; can lose all "
               "punctuation on a long pause-free utterance."),
    ),
    GIGAAM: Spec(
        name=GIGAAM,
        label="GigaAM v3 (Sber), ONNX int8",
        device="cpu",
        blurb=("CPU, ~500 MB RAM, no VRAM. Steadier punctuation and ~4x faster; spells "
               "latin terms phonetically and writes digits out as words."),
    ),
}


@runtime_checkable
class Engine(Protocol):
    """What `app.py` and the review window need of a recogniser.

    `asr.Engine` has had this shape since long before this protocol was written -- it is
    described here, not imposed, so that a second implementation has something exact to
    satisfy. `runtime_checkable` only checks that the attributes exist, which is all that
    is wanted: it is a description, and a class that passes `isinstance` but decodes
    nonsense is not a problem this can catch.
    """

    name: str

    @property
    def ready(self) -> bool:
        """Whether a decode can start right now with no load in front of it."""

    def load(self) -> float:
        """Bring the model into memory. Returns seconds taken."""

    def unload(self) -> bool:
        """Drop it again. True if there was one to drop. Never raises."""

    def transcribe(self, audio: "np.ndarray", **kwargs) -> list[str]:
        """The transcript as a list of segment texts, in order."""

    def effective_options(self) -> dict:
        """Every setting that was actually in force, for the record to carry."""


def is_known(name: str) -> bool:
    return name in SPECS


def spec(name: str) -> Spec:
    try:
        return SPECS[name]
    except KeyError:
        raise ValueError(
            f"unknown engine {name!r}; known: {', '.join(NAMES)}") from None


def devices(names) -> dict[str, list[str]]:
    """`{device: [engine, ...]}` for `names`, so a caller can see what shares what.

    Pure, and the only thing that answers "do these two actually run in parallel". A
    device with more than one engine on it is not refused anywhere -- it is a legitimate
    thing to ask for while comparing two GPU models -- but it is worth saying out loud,
    because the headline reason for a second engine is that it is free in wall-clock
    terms, and two on one device is exactly when it stops being.
    """
    out: dict[str, list[str]] = {}
    for name in names:
        if is_known(name):
            out.setdefault(SPECS[name].device, []).append(name)
    return out


def create(name: str) -> Engine:
    """A fresh, unloaded engine of that name.

    The implementation is imported here and nowhere else, which is what keeps this module
    free: importing `asr` runs `cudalibs.pin_msvc_runtime()` and importing `gigaam` pulls
    in onnxruntime, and neither should happen because something wanted to print a list of
    engine names.
    """
    if name == WHISPER:
        from . import asr

        return asr.Engine()
    if name == GIGAAM:
        from . import gigaam

        return gigaam.Engine()
    raise ValueError(f"unknown engine {name!r}; known: {', '.join(NAMES)}")
