"""More than one recogniser per dictation: who pastes, what is archived, what a failure
on either side costs.

Two engines run at the same time -- Whisper on the app's worker thread, every companion
on a thread of its own (see `app._CompanionRun` and CLAUDE.md's multi-engine decision).
Nothing here touches CUDA or onnxruntime: both engines are faked, which is exactly the
point -- the plumbing being tested is the plumbing, and the real pair was measured
end to end separately.
"""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from pushtotalk import archive
from pushtotalk import config as cfg
from pushtotalk import paste, settings
from pushtotalk.app import App


class _FakeWhisper:
    """Enough of asr.Engine for `_transcribe` to run without a GPU."""

    name = "whisper"

    def __init__(self) -> None:
        self.ready = True
        self.loads = 0
        self.unloads = 0

    def load(self) -> float:
        self.loads += 1
        self.ready = True
        return 0.0

    def unload(self) -> bool:
        was, self.ready = self.ready, False
        self.unloads += was
        return was

    def transcribe(self, audio, on_start=None, on_progress=None):
        if on_start is not None:
            on_start(len(audio) / cfg.SAMPLE_RATE, len(audio) / cfg.SAMPLE_RATE)
        return ["hello world"]

    def effective_options(self, overrides=None, *, vad=True):
        return {"compute_type": "float16", "speech_pad_ms": 400}


class _SilentWhisper(_FakeWhisper):
    def transcribe(self, audio, on_start=None, on_progress=None):
        super().transcribe(audio, on_start, on_progress)
        return []


class _BrokenWhisper(_FakeWhisper):
    def transcribe(self, audio, on_start=None, on_progress=None):
        raise RuntimeError("CUDA failed with error out of memory")


class _FakeCompanion:
    """Enough of engines.Engine for a companion run, with no onnxruntime in sight."""

    name = "gigaam-v3"

    def __init__(self, text="companion text", fail=None) -> None:
        self.ready = True
        self.loads = 0
        self.unloads = 0
        self._text = text
        self._fail = fail

    def load(self) -> float:
        self.loads += 1
        self.ready = True
        return 0.0

    def unload(self) -> bool:
        was, self.ready = self.ready, False
        self.unloads += was
        return was

    def transcribe(self, audio, **kwargs):
        if self._fail is not None:
            raise self._fail
        return [self._text]

    def effective_options(self, overrides=None, *, vad=True):
        return {"engine": self.name, "device": "cpu", "threads": 8}


@pytest.fixture
def pasted(monkeypatch) -> list[str]:
    out: list[str] = []
    monkeypatch.setattr(paste, "deliver",
                        lambda text, target: (out.append(text) or paste.Outcome.OK))
    return out


def _app(tmp_path, monkeypatch, *, running, paste_engine,
         companion=None, whisper=None) -> App:
    """An app with a scratch archive and a scratch settings.json, both engines faked.

    The scratch paths matter: the suite must never write into the archive this machine
    actually dictates into, nor into its raw-capture ring."""
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(tmp_path / "raw_captures"))
    monkeypatch.setattr(cfg, "FAILED_CAPTURE_DIR", str(tmp_path / "failed_captures"))
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    settings.set_engine_override(asr_engines=running, paste_engine=paste_engine)
    app = App()
    app._osd = None
    app._model_ready.set()
    app._engine = whisper or _FakeWhisper()
    app._companions["gigaam-v3"] = companion or _FakeCompanion()
    app._target_hwnd = 0
    return app


def _only_record(tmp_path):
    entries = archive.list_entries(tmp_path)
    assert len(entries) == 1
    return entries[0], archive.read_record(tmp_path, entries[0].stem)


def test_a_companion_transcript_is_archived_beside_the_whisper_decode(
        tmp_path, monkeypatch, pasted) -> None:
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    _entry, record = _only_record(tmp_path)
    assert [d["text"] for d in archive.iter_decodes(record)] == ["hello world"]
    companions = archive.iter_companions(record)
    assert [c["text"] for c in companions] == ["companion text"]
    assert companions[0]["engine"] == "gigaam-v3"
    assert companions[0]["settings"]["device"] == "cpu"
    assert companions[0]["asr_ms"] is not None


def test_the_paste_engine_decides_what_reaches_the_caret(
        tmp_path, monkeypatch, pasted) -> None:
    """The owner's ask: which engine pastes is a field of its own -- not "the first one
    that finished" and not "the first in the list"."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="gigaam-v3")
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    assert pasted == ["companion text"]
    entry, record = _only_record(tmp_path)
    # The decode in `runs` is still Whisper's; `paste_engine` on the record is what keeps
    # every reader from naming it as the transcript.
    assert archive.iter_decodes(record)[0]["text"] == "hello world"
    assert record["paste_engine"] == "gigaam-v3"
    assert archive.entry_text(entry) == "companion text"


def test_a_machine_with_no_whisper_archives_the_audio_and_the_companion(
        tmp_path, monkeypatch, pasted) -> None:
    """`runs` is Whisper's by construction, so there is no decode to write: the mp3 is
    archived on its own and the transcript arrives as the companion."""
    app = _app(tmp_path, monkeypatch, running=["gigaam-v3"], paste_engine="gigaam-v3")
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    assert pasted == ["companion text"]
    entry, record = _only_record(tmp_path)
    assert (tmp_path / f"{entry.stem}.mp3").is_file()
    assert archive.iter_decodes(record) == []
    assert archive.entry_text(entry) == "companion text"
    # And nothing pulled 3 GB into VRAM for a model nothing was going to ask.
    assert app._engine.loads == 0


def test_a_whisper_failure_does_not_lose_a_dictation_a_companion_can_paste(
        tmp_path, monkeypatch, pasted) -> None:
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="gigaam-v3", whisper=_BrokenWhisper())
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    assert pasted == ["companion text"]
    entry, _record = _only_record(tmp_path)
    assert archive.entry_text(entry) == "companion text"
    assert list(Path(cfg.FAILED_CAPTURE_DIR).glob("*.wav")) == []


def test_a_whisper_failure_is_still_a_failure_when_whisper_pastes(
        tmp_path, monkeypatch) -> None:
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper", whisper=_BrokenWhisper())
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    assert archive.list_entries(tmp_path) == []
    assert len(list(Path(cfg.FAILED_CAPTURE_DIR).glob("*.wav"))) == 1


def test_a_companion_that_fails_costs_nothing_but_a_recorded_reason(
        tmp_path, monkeypatch, pasted) -> None:
    """A companion may never cost a dictation. Recorded rather than omitted, because a
    record with no companion is indistinguishable from one where none was configured."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper",
               companion=_FakeCompanion(fail=OSError("no model")))
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    assert pasted == ["hello world"]
    _entry, record = _only_record(tmp_path)
    companion = archive.iter_companions(record)[0]
    assert companion["text"] == "" and "no model" in companion["error"]


def test_a_take_that_recognised_nothing_archives_no_companion(
        tmp_path, monkeypatch) -> None:
    """There is no record for it to be written into, and inventing one would leave an
    entry in dataset/ with no audio beside it."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper", whisper=_SilentWhisper())
    app._transcribe(np.ones(16000, dtype=np.float32), elapsed_ms=1000.0)
    assert archive.list_entries(tmp_path) == []
    assert list(tmp_path.glob("ptt_*.json")) == []


def _wait_for(predicate, seconds: float = 2.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_key_down_loads_every_engine_in_the_set(tmp_path, monkeypatch) -> None:
    """A load is 2.4-2.7 s for Whisper and ~1.1 s for GigaAM against a dictation that is
    usually longer, so both start while the recording is still running."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    app._engine.ready = False
    app._companions["gigaam-v3"].ready = False
    app._begin_model_load()
    assert _wait_for(lambda: app._engine.loads and app._companions["gigaam-v3"].loads)
    assert app._engine.loads == 1
    assert app._companions["gigaam-v3"].loads == 1


def test_key_down_does_not_load_whisper_when_it_is_not_in_the_set(
        tmp_path, monkeypatch) -> None:
    app = _app(tmp_path, monkeypatch, running=["gigaam-v3"], paste_engine="gigaam-v3")
    app._engine.ready = False
    app._companions["gigaam-v3"].ready = False
    app._begin_model_load()
    assert _wait_for(lambda: app._companions["gigaam-v3"].loads)
    assert app._engine.loads == 0
    assert not app._preloading.is_set()


def test_the_idle_watchdog_sees_a_companion_holding_a_model(
        tmp_path, monkeypatch) -> None:
    """A machine running only GigaAM would otherwise never unload anything: the attribute
    the watchdog used to read is Whisper's, and it stays False forever."""
    app = _app(tmp_path, monkeypatch, running=["gigaam-v3"], paste_engine="gigaam-v3")
    app._engine.ready = False
    assert app._any_engine_ready() is True
    settings.set_model_override(gigaam_policy="cached", gigaam_idle_min=1)
    app._companion_used["gigaam-v3"] = time.monotonic() - 120
    assert app._model_is_idle() is True


def test_unloading_drops_the_companions_too(tmp_path, monkeypatch) -> None:
    """A lifetime policy says when a model is in memory at all, and ~500 MB of RAM on a
    machine that dictates twice a day is the same complaint it was built for."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    settings.set_model_override(model_policy="cached", model_idle_min=1,
                                gigaam_policy="cached", gigaam_idle_min=1)
    app._model_used = time.monotonic() - 120
    app._companion_used["gigaam-v3"] = time.monotonic() - 120
    app._unload_model()
    assert app._engine.unloads == 1
    assert app._companions["gigaam-v3"].unloads == 1


# ------------------------------------------------------------------ one policy each
# Added 2026-09-14. The two models had one policy between them for a day, which could not
# be right for both: Whisper is 3.1 GB of VRAM and 2.5 s to reload, GigaAM ~500 MB of RAM
# and a reload that holds the GIL for ~0.9 s -- three times Windows' LowLevelHooksTimeout,
# so the keyboard hook cannot run and the dictation key's auto-repeat reaches the focused
# window instead. See config.py's GIGAAM_POLICY and BACKLOG item 31.
def test_each_engine_answers_to_its_own_policy(tmp_path, monkeypatch) -> None:
    """The shipped default in miniature: Whisper lazy, GigaAM resident. An idle stretch
    long enough for both drops exactly one of them."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    settings.set_model_override(model_policy="cached", model_idle_min=1,
                                gigaam_policy="always")
    app._model_used = time.monotonic() - 120
    app._companion_used["gigaam-v3"] = time.monotonic() - 120
    app._unload_model()
    assert app._engine.unloads == 1
    assert app._companions["gigaam-v3"].unloads == 0


def test_a_resident_whisper_does_not_keep_a_cached_companion_loaded(
        tmp_path, monkeypatch) -> None:
    """The mirror case, and the one the single clock got wrong: each engine's idle
    stretch is measured from its own last use, so a Whisper kept resident under "always"
    says nothing about whether GigaAM is still in use."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    settings.set_model_override(model_policy="always",
                                gigaam_policy="cached", gigaam_idle_min=1)
    app._model_used = time.monotonic()
    app._companion_used["gigaam-v3"] = time.monotonic() - 120
    assert app._model_is_idle() is True
    app._unload_model()
    assert app._engine.unloads == 0
    assert app._companions["gigaam-v3"].unloads == 1


def test_dropping_a_companion_does_not_clear_whispers_ready_event(
        tmp_path, monkeypatch) -> None:
    """`_model_ready` is Whisper's own "there is a model to decode with", which
    `_ensure_model` waits on. Clearing it because a companion went would be a lie about a
    model still sitting in VRAM."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    settings.set_model_override(model_policy="always",
                                gigaam_policy="cached", gigaam_idle_min=1)
    app._companion_used["gigaam-v3"] = time.monotonic() - 120
    app._model_ready.set()
    app._unload_model()
    assert app._companions["gigaam-v3"].unloads == 1
    assert app._model_ready.is_set()


def test_per_dictation_is_per_engine_too(tmp_path, monkeypatch) -> None:
    """The end of a dictation asks the same per-engine question the watchdog does."""
    app = _app(tmp_path, monkeypatch, running=["whisper", "gigaam-v3"],
               paste_engine="whisper")
    settings.set_model_override(model_policy="per_dictation", gigaam_policy="always")
    app._release_model_if_per_dictation()
    assert app._engine.unloads == 1
    assert app._companions["gigaam-v3"].unloads == 0


def test_a_companion_load_restarts_that_companions_clock(tmp_path, monkeypatch) -> None:
    """The bug this split up. The one shared clock was only ever touched by Whisper's
    load and decode, so on a machine where Whisper cannot run -- the owner's, after a
    sleep took its CUDA context -- it stood still at process start, every tick read "idle
    for hours", and GigaAM was dropped 30 s after each dictation and reloaded on the next
    one, freezing the keyboard hook each time."""
    app = _app(tmp_path, monkeypatch, running=["gigaam-v3"], paste_engine="gigaam-v3")
    app._engine.ready = False
    app._companions["gigaam-v3"].ready = False
    settings.set_model_override(gigaam_policy="cached", gigaam_idle_min=1)
    app._model_used = time.monotonic() - 86400  # Whisper's clock, stale forever
    app._begin_companion_load("gigaam-v3")
    assert _wait_for(lambda: app._companions["gigaam-v3"].loads)
    assert app._model_is_idle() is False
