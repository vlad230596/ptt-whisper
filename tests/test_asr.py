"""Engine.transcribe()'s live-apply claim: batch_above_sec/batch_size are read from
settings.json on every call, not just at process start. No GPU is involved -- `_model`
and `_batched` are replaced with fakes that just record how they were called.

Everything else Engine does (loading the real model, warm-up) needs a GPU and is
covered by `ptt doctor` on real hardware instead; see CLAUDE.md's "measure, don't
assume" rule for why that split exists.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest

from pushtotalk import asr
from pushtotalk import config as cfg
from pushtotalk import settings


@dataclass
class _Segment:
    text: str


class _FakeModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, audio, **options):
        self.calls.append({"kind": "sequential", **options})
        return [_Segment("sequential")], object()


class _FakeBatched:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, audio, batch_size, **options):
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


# ------------------------------------------------------------------ threshold, as configured
def test_short_audio_uses_the_sequential_path(engine: asr.Engine) -> None:
    engine.transcribe(_audio(1.0))
    assert len(engine._model.calls) == 1
    assert engine._batched.calls == []


def test_long_audio_uses_the_batched_path(engine: asr.Engine) -> None:
    duration = cfg.BATCH_ABOVE_SEC + 1
    engine.transcribe(_audio(duration))
    assert len(engine._batched.calls) == 1
    assert engine._model.calls == []


# ------------------------------------------------------------------ live-apply from settings.json
def test_lowering_batch_above_sec_takes_effect_on_the_next_call_no_restart(
    engine: asr.Engine, settings_file,
) -> None:
    """The whole point of reading it fresh per call: this must not require constructing
    a new Engine, only writing settings.json."""
    short = cfg.BATCH_ABOVE_SEC - 1
    engine.transcribe(_audio(short))
    assert engine._model.calls and not engine._batched.calls

    assert settings.set_asr_override(batch_above_sec=short - 0.5)
    engine.transcribe(_audio(short))
    assert len(engine._batched.calls) == 1


def test_raising_batch_above_sec_also_takes_effect_live(
    engine: asr.Engine, settings_file,
) -> None:
    long = cfg.BATCH_ABOVE_SEC + 1
    engine.transcribe(_audio(long))
    assert len(engine._batched.calls) == 1

    assert settings.set_asr_override(batch_above_sec=long + 10)
    engine.transcribe(_audio(long))
    assert len(engine._model.calls) == 1


def test_batch_size_override_is_passed_through_per_call(
    engine: asr.Engine, settings_file,
) -> None:
    assert settings.set_asr_override(batch_size=3)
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


def test_batch_mode_adaptive_is_the_config_default_and_keeps_the_threshold_behavior(
    engine: asr.Engine, settings_file,
) -> None:
    assert settings.effective_batch_mode() == (cfg.BATCH_MODE, settings.CONFIG_SOURCE)
    assert cfg.BATCH_MODE == "adaptive"

    engine.transcribe(_audio(cfg.BATCH_ABOVE_SEC - 1))
    assert len(engine._model.calls) == 1
    assert engine._batched.calls == []

    engine.transcribe(_audio(cfg.BATCH_ABOVE_SEC + 1))
    assert len(engine._batched.calls) == 1


def test_transcribe_drains_the_generator_and_returns_segment_texts(
    engine: asr.Engine,
) -> None:
    assert engine.transcribe(_audio(1.0)) == ["sequential"]


def test_transcribe_raises_before_the_model_is_loaded() -> None:
    with pytest.raises(RuntimeError):
        asr.Engine().transcribe(_audio(1.0))
