"""Engine.transcribe()'s live-apply claim: batch_above_sec/batch_size are read from
settings.json on every call, not just at process start. No GPU is involved -- `_model`
and `_batched` are replaced with fakes that just record how they were called.

Everything else Engine does (loading the real model, warm-up) needs a GPU and is
covered by `ptt doctor` on real hardware instead; see CLAUDE.md's "measure, don't
assume" rule for why that split exists.
"""

from __future__ import annotations

from dataclasses import dataclass

import json

import numpy as np
import pytest

from pushtotalk import asr
from pushtotalk import config as cfg
from pushtotalk import settings


@dataclass
class _Segment:
    """Fake faster-whisper segment -- enough fields for `_Diagnostics` (start/end,
    avg_logprob, no_speech_prob, compression_ratio, temperature) plus `text`, all with
    innocuous defaults so tests that don't care about diagnostics don't have to know
    about them."""

    text: str
    start: float = 0.0
    end: float = 1.0
    avg_logprob: float = -0.1
    no_speech_prob: float = 0.0
    compression_ratio: float = 1.0
    temperature: float = 0.0


class _FakeModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        # Kept apart from `calls`, which existing tests assert the exact key set of --
        # see audio_source's tests below for why the actual audio array matters too.
        self.audios: list[np.ndarray] = []

    def transcribe(self, audio, **options):
        self.audios.append(audio)
        self.calls.append({"kind": "sequential", **options})
        return [_Segment("sequential")], object()


class _FakeBatched:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.audios: list[np.ndarray] = []

    def transcribe(self, audio, batch_size, **options):
        self.audios.append(audio)
        self.calls.append({"kind": "batched", "batch_size": batch_size, **options})
        return [_Segment("batched")], object()


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(path))
    return path


@pytest.fixture
def engine(settings_file) -> asr.Engine:
    """An Engine with fake model/pipeline, never touching CUDA or the real weights."""
    engine = asr.Engine()
    engine._model = _FakeModel()
    engine._batched = _FakeBatched()
    return engine


def _audio(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * cfg.SAMPLE_RATE), dtype=np.float32)


# ------------------------------------------------------------------ threshold, under "adaptive"
# BATCH_MODE's config.py default is "sequential" (see BACKLOG item 10), so these two
# force "adaptive" explicitly to exercise the threshold behavior itself.
def test_short_audio_uses_the_sequential_path(engine: asr.Engine, settings_file) -> None:
    settings.set_asr_override(batch_mode="adaptive")
    engine.transcribe(_audio(1.0))
    assert len(engine._model.calls) == 1
    assert engine._batched.calls == []


def test_long_audio_uses_the_batched_path(engine: asr.Engine, settings_file) -> None:
    settings.set_asr_override(batch_mode="adaptive")
    duration = cfg.BATCH_ABOVE_SEC + 1
    engine.transcribe(_audio(duration))
    assert len(engine._batched.calls) == 1
    assert engine._model.calls == []


# ------------------------------------------------------------------ live-apply from settings.json
def test_lowering_batch_above_sec_takes_effect_on_the_next_call_no_restart(
    engine: asr.Engine, settings_file,
) -> None:
    """The whole point of reading it fresh per call: this must not require constructing
    a new Engine, only writing settings.json. `batch_mode` is forced to "adaptive" so
    `batch_above_sec` is actually consulted -- the config.py default is "sequential"
    (BACKLOG item 10), which would bypass the threshold entirely."""
    assert settings.set_asr_override(batch_mode="adaptive")
    short = cfg.BATCH_ABOVE_SEC - 1
    engine.transcribe(_audio(short))
    assert engine._model.calls and not engine._batched.calls

    assert settings.set_asr_override(batch_above_sec=short - 0.5)
    engine.transcribe(_audio(short))
    assert len(engine._batched.calls) == 1


def test_raising_batch_above_sec_also_takes_effect_live(
    engine: asr.Engine, settings_file,
) -> None:
    assert settings.set_asr_override(batch_mode="adaptive")
    long = cfg.BATCH_ABOVE_SEC + 1
    engine.transcribe(_audio(long))
    assert len(engine._batched.calls) == 1

    assert settings.set_asr_override(batch_above_sec=long + 10)
    engine.transcribe(_audio(long))
    assert len(engine._model.calls) == 1


def test_batch_size_override_is_passed_through_per_call(
    engine: asr.Engine, settings_file,
) -> None:
    assert settings.set_asr_override(batch_size=3, batch_mode="adaptive")
    duration = cfg.BATCH_ABOVE_SEC + 1
    engine.transcribe(_audio(duration))
    assert engine._batched.calls[-1]["batch_size"] == 3

    assert settings.set_asr_override(batch_size=5)
    engine.transcribe(_audio(duration))
    assert engine._batched.calls[-1]["batch_size"] == 5


# ------------------------------------------------------------------ explicit batch_mode
def test_batch_mode_sequential_always_uses_the_plain_model(
    engine: asr.Engine, settings_file,
) -> None:
    """"sequential" bypasses the threshold entirely, even for audio well past it."""
    assert settings.set_asr_override(batch_mode="sequential")
    long = cfg.BATCH_ABOVE_SEC + 1
    engine.transcribe(_audio(long))
    assert len(engine._model.calls) == 1
    assert engine._batched.calls == []


def test_batch_mode_batched_always_uses_the_batched_pipeline(
    engine: asr.Engine, settings_file,
) -> None:
    """"batched" bypasses the threshold entirely, even for audio well under it -- and
    batch_size is still read fresh in this path."""
    assert settings.set_asr_override(batch_mode="batched", batch_size=3)
    short = cfg.BATCH_ABOVE_SEC - 1
    engine.transcribe(_audio(short))
    assert engine._model.calls == []
    assert len(engine._batched.calls) == 1
    assert engine._batched.calls[-1]["batch_size"] == 3

    assert settings.set_asr_override(batch_size=5)
    engine.transcribe(_audio(short))
    assert engine._batched.calls[-1]["batch_size"] == 5


def test_batch_mode_default_is_sequential_and_bypasses_the_threshold(
    engine: asr.Engine, settings_file,
) -> None:
    """`BATCH_MODE`'s config.py default is `"sequential"`, not `"adaptive"` -- see
    BACKLOG item 10 for the 44-file measurement that changed it. Both a short and a long
    clip stay on the plain model with nothing configured."""
    assert settings.effective_batch_mode() == (cfg.BATCH_MODE, settings.CONFIG_SOURCE)
    assert cfg.BATCH_MODE == "sequential"

    engine.transcribe(_audio(cfg.BATCH_ABOVE_SEC - 1))
    assert len(engine._model.calls) == 1
    assert engine._batched.calls == []

    engine.transcribe(_audio(cfg.BATCH_ABOVE_SEC + 1))
    assert len(engine._model.calls) == 2
    assert engine._batched.calls == []


def test_batch_mode_adaptive_keeps_the_threshold_behavior(
    engine: asr.Engine, settings_file,
) -> None:
    """"adaptive" is still available as a per-machine override (chooser -> "Model" tab)
    and still means what it always did: batch above the threshold, sequential below."""
    assert settings.set_asr_override(batch_mode="adaptive")

    engine.transcribe(_audio(cfg.BATCH_ABOVE_SEC - 1))
    assert len(engine._model.calls) == 1
    assert engine._batched.calls == []

    engine.transcribe(_audio(cfg.BATCH_ABOVE_SEC + 1))
    assert len(engine._batched.calls) == 1


# ------------------------------------------------------------------ speech_pad_ms
def test_speech_pad_ms_default_is_passed_through_via_vad_parameters(
    engine: asr.Engine, settings_file,
) -> None:
    engine.transcribe(_audio(1.0))
    assert engine._model.calls[-1]["vad_parameters"] == {"speech_pad_ms": cfg.SPEECH_PAD_MS}


def test_speech_pad_ms_override_is_passed_through_per_call(
    engine: asr.Engine, settings_file,
) -> None:
    """The whole point of reading it fresh per call: no restart, only settings.json."""
    assert settings.set_asr_override(speech_pad_ms=500)
    engine.transcribe(_audio(1.0))
    assert engine._model.calls[-1]["vad_parameters"] == {"speech_pad_ms": 500}

    assert settings.set_asr_override(speech_pad_ms=600)
    engine.transcribe(_audio(1.0))
    assert engine._model.calls[-1]["vad_parameters"] == {"speech_pad_ms": 600}


def test_speech_pad_ms_override_reaches_the_batched_pipeline_too(
    engine: asr.Engine, settings_file,
) -> None:
    assert settings.set_asr_override(speech_pad_ms=500, batch_mode="batched")
    engine.transcribe(_audio(1.0))
    assert engine._batched.calls[-1]["vad_parameters"] == {"speech_pad_ms": 500}


def test_transcribe_drains_the_generator_and_returns_segment_texts(
    engine: asr.Engine,
) -> None:
    assert engine.transcribe(_audio(1.0)) == ["sequential"]


def test_transcribe_raises_before_the_model_is_loaded() -> None:
    with pytest.raises(RuntimeError):
        asr.Engine().transcribe(_audio(1.0))


# ------------------------------------------------------------------ unload
# The VRAM side of this cannot be faked, and it is the part that matters, so it was
# measured on the real GPU instead of asserted here: 3104 of 3239 MiB come back per
# unload, a reload takes 2.4-2.7 s against 0.04 s to unload, four load/decode/unload
# rounds in one process gave byte-identical transcripts, and ~8 MiB per round does not
# come back (BACKLOG item 25). See Engine.unload()'s docstring and CLAUDE.md's "The model
# does not have to stay in VRAM". What is testable without a GPU is the state machine
# around it, which is what these do.
def test_unload_drops_both_references_and_reports_that_it_did(engine: asr.Engine) -> None:
    assert engine.ready is True
    assert engine.unload() is True
    assert engine._model is None and engine._batched is None
    assert engine.ready is False


def test_unloading_twice_is_a_no_op_rather_than_an_error(engine: asr.Engine) -> None:
    """The idle watchdog and `per_dictation` can both reach it with nothing loaded, and
    neither may raise on the worker thread."""
    engine.unload()
    assert engine.unload() is False


def test_unload_on_an_engine_that_never_loaded_is_a_no_op() -> None:
    assert asr.Engine().unload() is False


def test_transcribe_after_an_unload_raises_rather_than_decoding_nothing(
    engine: asr.Engine,
) -> None:
    """app.py's `_ensure_model` is what stops this happening; if it ever did not, the
    failure has to be loud rather than an empty transcript."""
    engine.unload()
    with pytest.raises(RuntimeError):
        engine.transcribe(_audio(1.0))


def test_a_failed_collection_does_not_fail_the_unload(engine: asr.Engine,
                                                      monkeypatch) -> None:
    """The references are what free the memory -- measured, the collection changed
    nothing (5240 MiB either side of it) and is only insurance against a reference cycle.
    So a collection that blows up must not be reported as a failed unload, and above all
    must not raise on the worker thread."""
    import gc as gc_module

    monkeypatch.setattr(gc_module, "collect",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no")))
    assert engine.unload() is True
    assert engine.ready is False


# ------------------------------------------------------- per-call option overrides
# The kwargs faster-whisper was called with *before* `overrides` existed, taken from the
# version in git rather than from the current source, so this cannot drift into
# describing whatever the code happens to do now. Exactly these six keys, no others.
_KWARGS_BEFORE_OVERRIDES = {
    "language", "multilingual", "hotwords", "initial_prompt",
    "vad_filter", "vad_parameters",
}


def test_an_un_overridden_call_sends_exactly_the_kwargs_it_always_did(
    engine: asr.Engine,
) -> None:
    """The whole `overrides` mechanism must be invisible when unused: byte-identical
    kwargs, not merely equivalent ones. In particular `condition_on_previous_text` and
    `temperature` -- which this project has never passed -- must still not be passed, so
    faster-whisper's own defaults keep applying exactly as before."""
    engine.transcribe(_audio(2.0))
    call = engine._model.calls[0]
    assert set(call) - {"kind"} == _KWARGS_BEFORE_OVERRIDES
    assert call["language"] == cfg.LANGUAGE
    assert call["multilingual"] is True
    assert call["vad_filter"] is True


def test_overrides_reach_the_model(engine: asr.Engine) -> None:
    engine.transcribe(_audio(2.0), overrides={
        "condition_on_previous_text": False,
        "temperature": [0.0],
        "multilingual": False,
        "speech_pad_ms": 600,
    })
    call = engine._model.calls[0]
    assert call["condition_on_previous_text"] is False
    assert call["temperature"] == [0.0]
    assert call["multilingual"] is False
    assert call["vad_parameters"] == {"speech_pad_ms": 600}


def test_overriding_hotwords_also_moves_the_initial_prompt(engine: asr.Engine) -> None:
    """Half an override would be worse than none: the prompt is what teaches casing."""
    engine.transcribe(_audio(2.0), overrides={"hotwords": "Blackwell CTranslate2"})
    call = engine._model.calls[0]
    assert call["hotwords"] == "Blackwell CTranslate2"
    assert call["initial_prompt"] == settings.initial_prompt_for("Blackwell CTranslate2")


def test_an_explicit_initial_prompt_override_wins_over_the_derivation(
    engine: asr.Engine,
) -> None:
    engine.transcribe(_audio(2.0), overrides={
        "hotwords": "one two", "initial_prompt": "something else entirely"})
    assert engine._model.calls[0]["initial_prompt"] == "something else entirely"


def test_passing_the_library_default_explicitly_still_sends_nothing(
    engine: asr.Engine,
) -> None:
    """Equivalent to not overriding at all -- the point is that the kwargs stay clean,
    not that the override was refused."""
    engine.transcribe(_audio(2.0), overrides={
        "condition_on_previous_text": True,
        "temperature": asr.LIBRARY_DEFAULTS["temperature"],
    })
    assert set(engine._model.calls[0]) - {"kind"} == _KWARGS_BEFORE_OVERRIDES


def test_an_unknown_override_raises_rather_than_being_ignored(
    engine: asr.Engine,
) -> None:
    """A sweep that believes it tested something it did not is worse than one that
    fails loudly."""
    with pytest.raises(ValueError, match="unknown override"):
        engine.transcribe(_audio(2.0), overrides={"beam_size": 10})


def test_load_time_settings_are_rejected_as_per_call_overrides(
    engine: asr.Engine,
) -> None:
    """The model is built from them once and there is no reload path, so accepting one
    would silently do nothing -- the worst possible outcome for a sweep."""
    with pytest.raises(ValueError, match="cannot be overridden per call"):
        engine.transcribe(_audio(2.0), overrides={"compute_type": "int8"})


def test_overrides_do_not_leak_into_the_next_call(engine: asr.Engine) -> None:
    """The live app shares one Engine with anything else using it; a sweep call must
    not change the next real dictation."""
    engine.transcribe(_audio(2.0), overrides={"multilingual": False})
    engine.transcribe(_audio(2.0))
    assert set(engine._model.calls[1]) - {"kind"} == _KWARGS_BEFORE_OVERRIDES
    assert engine._model.calls[1]["multilingual"] is True


def test_effective_options_reports_what_transcribe_actually_used(
    engine: asr.Engine,
) -> None:
    """The reported values cannot drift from the used ones -- that is the entire reason
    both come from one function (BACKLOG item 18)."""
    overrides = {"speech_pad_ms": 600, "batch_mode": "batched", "multilingual": False}
    effective = engine.effective_options(overrides)
    engine.transcribe(_audio(2.0), overrides=overrides)
    call = engine._batched.calls[0]
    assert call["vad_parameters"]["speech_pad_ms"] == effective["speech_pad_ms"]
    assert call["multilingual"] == effective["multilingual"]
    assert call["batch_size"] == effective["batch_size"]


def test_effective_options_reports_the_load_time_settings_too(
    engine: asr.Engine,
) -> None:
    """A recorded result has to say which weights and precision produced it."""
    effective = engine.effective_options()
    assert effective["compute_type"] == engine.compute_type
    assert effective["model_dir"] == str(engine.model_dir)


def test_effective_options_is_json_serialisable(engine: asr.Engine) -> None:
    """It goes straight into dataset/<stem>.json as the settings snapshot, so a value
    json cannot encode would fail at archive time, long after the decode is paid for."""
    json.dumps(engine.effective_options())


# ------------------------------------------------------------------ audio_source
# The default is "mp3" (config.py's AUDIO_SOURCE, BACKLOG item 21), so every other test
# in this file already exercises the round-trip through a real, un-mocked
# archive.mp3_roundtrip on every call -- these are the ones that check the mechanism
# itself rather than merely relying on it not blowing up.
def test_audio_source_default_is_mp3_and_round_trips_the_audio(
    engine: asr.Engine, settings_file, monkeypatch,
) -> None:
    sentinel = np.ones(10, dtype=np.float32)
    calls: list[tuple] = []

    def fake_roundtrip(samples, rate):
        calls.append((samples, rate))
        return sentinel

    monkeypatch.setattr(asr.archive, "mp3_roundtrip", fake_roundtrip)
    audio = _audio(1.0)
    engine.transcribe(audio)

    assert len(calls) == 1
    assert calls[0][0] is audio
    assert calls[0][1] == cfg.SAMPLE_RATE
    # The model received the round-tripped array, not the caller's original one.
    assert engine._model.audios[-1] is sentinel


def test_audio_source_raw_override_skips_the_round_trip(
    engine: asr.Engine, settings_file, monkeypatch,
) -> None:
    def fail(*a, **kw):
        raise AssertionError("mp3_roundtrip must not run for audio_source='raw'")

    monkeypatch.setattr(asr.archive, "mp3_roundtrip", fail)
    audio = _audio(1.0)
    engine.transcribe(audio, overrides={"audio_source": "raw"})
    assert engine._model.audios[-1] is audio


def test_audio_source_setting_json_override_reaches_the_round_trip_too(
    engine: asr.Engine, settings_file, monkeypatch,
) -> None:
    """No restart, only settings.json -- read fresh on every call, same as
    batch_mode/speech_pad_ms."""
    calls: list[tuple] = []
    monkeypatch.setattr(asr.archive, "mp3_roundtrip",
                        lambda samples, rate: calls.append(1) or samples)

    assert settings.set_asr_override(audio_source="raw")
    engine.transcribe(_audio(1.0))
    assert not calls

    assert settings.set_asr_override(audio_source="mp3")
    engine.transcribe(_audio(1.0))
    assert calls


def test_audio_source_mp3_reaches_the_batched_pipeline_too(
    engine: asr.Engine, settings_file, monkeypatch,
) -> None:
    sentinel = np.ones(10, dtype=np.float32)
    monkeypatch.setattr(asr.archive, "mp3_roundtrip", lambda samples, rate: sentinel)
    assert settings.set_asr_override(batch_mode="batched")
    engine.transcribe(_audio(1.0))
    assert engine._batched.audios[-1] is sentinel


def test_effective_options_reports_audio_source(engine: asr.Engine, settings_file) -> None:
    assert engine.effective_options()["audio_source"] == cfg.AUDIO_SOURCE
    assert engine.effective_options({"audio_source": "raw"})["audio_source"] == "raw"


# --------------------------------------------------- a CUDA context that is not coming back
# The 2026-09-09 failure: the machine slept, and the first dictation after the resume died
# on `RuntimeError: CUDA failed with error unknown error` inside `WhisperModel(...)`. A
# suspend invalidates every CUDA context in every live process and there is no way back in
# that process -- so the only useful thing to say about it is "restart", which needs the
# failure told apart from an ordinary one first. Classified on the message because that is
# all CTranslate2 gives: a plain RuntimeError with cudaGetErrorString() interpolated in,
# no error code to switch on. Needs no GPU to test, which is the point -- whether a
# restart is the answer is decided by the string, in microseconds.
@pytest.mark.parametrize("message", [
    # The one actually observed here, from logs/pushtotalk.log at 09:19:28 on 2026-09-09.
    "CUDA failed with error unknown error",
    "CUDA failed with error initialization error",
    "CUDA failed with error invalid device context",
    "CUDA failed with error context is destroyed",
    "CUDA failed with error all CUDA-capable devices are busy or unavailable",
    "CUDA failed with error OS call failed or operation not supported on this OS",
    "cuBLAS error: CUBLAS_STATUS_NOT_INITIALIZED",
    # The wrapping text around the error string must not matter.
    "Failed to load model: CUDA failed with error unknown error (device 0)",
])
def test_a_destroyed_context_is_recognised(message: str) -> None:
    assert asr.is_cuda_context_lost(RuntimeError(message))


@pytest.mark.parametrize("message", [
    # Transient: another process freeing VRAM fixes it, so it must stay retryable.
    "CUDA failed with error out of memory",
    # The sm_120 int8 kernel gap (CLAUDE.md, "float16 is mandatory on this GPU"). A
    # configuration problem -- a restart reproduces it exactly.
    "cuBLAS error: CUBLAS_STATUS_NOT_SUPPORTED",
    # Says the GPU or the driver is missing, which is a different sentence to say to
    # somebody than "it slept".
    "CUDA failed with error no CUDA-capable device is detected",
    "Library cublas64_12.dll is not found",
    "model.bin is not a valid CTranslate2 model",
])
def test_an_ordinary_failure_is_not_mistaken_for_it(message: str) -> None:
    """The narrowness is the safety property: every one of these would be actively
    misdiagnosed by the "restart PushToTalk" advice a True here triggers, and two of them
    would have their real fix hidden by it."""
    assert not asr.is_cuda_context_lost(RuntimeError(message))


def test_a_lost_context_during_a_decode_is_reraised_as_such(engine: asr.Engine) -> None:
    """`transcribe()` and not only `load()`, because under MODEL_POLICY="always" a model
    built before the machine slept is still `ready` afterwards -- there is no load left to
    fail, and the dead context surfaces on the decode instead."""
    def boom(audio, **options):
        raise RuntimeError("CUDA failed with error unknown error")

    engine._model.transcribe = boom

    with pytest.raises(asr.CudaContextLost):
        engine.transcribe(_audio(1.0))


def test_a_lost_context_while_the_generator_drains_is_reraised_too(
    engine: asr.Engine,
) -> None:
    """faster-whisper decodes lazily, so with a dead context the failure surfaces on the
    first `generate()` -- i.e. while `transcribe()` pulls the generator, not at the call
    that created it. That is why the drain is inside the handler and not after it."""
    def lazy(audio, **options):
        def segments():
            raise RuntimeError("CUDA failed with error unknown error")
            yield  # pragma: no cover -- makes this a generator function

        return segments(), object()

    engine._model.transcribe = lazy

    with pytest.raises(asr.CudaContextLost):
        engine.transcribe(_audio(1.0))


def test_an_ordinary_decode_failure_keeps_its_own_type(engine: asr.Engine) -> None:
    def boom(audio, **options):
        raise ValueError("something else entirely")

    engine._model.transcribe = boom

    with pytest.raises(ValueError, match="something else entirely"):
        engine.transcribe(_audio(1.0))


def test_the_message_says_what_to_do_rather_than_what_failed() -> None:
    """"CUDA failed with error unknown error" is true and useless. The one thing somebody
    can act on is that this process has to be replaced, and there are two ways to do it."""
    assert "restart" in asr.CUDA_LOST_MESSAGE.lower()
    assert "ptt restart" in asr.CUDA_LOST_MESSAGE


def test_a_failed_load_leaves_no_half_built_engine(engine: asr.Engine, monkeypatch) -> None:
    """`ready` is `self._model is not None`, so a pipeline that failed *after* the model
    was built would otherwise leave an engine claiming to be ready with no batched
    pipeline for `transcribe()` to use."""
    engine._model = None
    engine._batched = None

    def boom(*args, **kwargs):
        raise RuntimeError("CUDA failed with error unknown error")

    # Stand in for the faster_whisper import inside load(), which needs no GPU to refuse.
    monkeypatch.setattr(asr.cudalibs, "preload", lambda: None)
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper",
                        type("m", (), {"WhisperModel": boom,
                                       "BatchedInferencePipeline": boom})())

    with pytest.raises(asr.CudaContextLost):
        engine.load()
    assert engine.ready is False
