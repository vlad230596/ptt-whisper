"""The recogniser, held in VRAM for the life of the process.

This is where the rewrite pays for itself. The subprocess engine mapped ~1.5 GB of DLLs
and a 3.09 GB model on *every* dictation (measured 11.0 s cold / 6.2 s warm before a
word was decoded). Here the model is constructed once and each utterance costs only
inference: re-measured on the same 35.4 s recording, 2.06 s sequential and 1.54 s
batched, against 20.9 s / 11.2 s through the exe.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import numpy as np

from . import config as cfg
from . import settings

if TYPE_CHECKING:
    from faster_whisper import BatchedInferencePipeline, WhisperModel

log = logging.getLogger(__name__)


class Engine:
    def __init__(self) -> None:
        self._model: WhisperModel | None = None
        self._batched: BatchedInferencePipeline | None = None

    @property
    def ready(self) -> bool:
        return self._model is not None

    def load(self) -> float:
        """Construct the model. Returns seconds taken.

        `model_dir`/`compute_type` are read once here rather than through `cfg`
        directly, so a settings.json override (chooser -> "ASR (this machine)") is what
        actually gets loaded. Unlike batching below, this only takes effect on the next
        process start -- there is no reload path for a model already resident in VRAM.
        """
        started = time.monotonic()
        model_dir, dir_source = settings.effective_model_dir()
        compute_type, type_source = settings.effective_compute_type()
        # Imported here, and only after the CUDA libraries have been pulled into the
        # process, so import order in the rest of the program cannot break CUDA.
        from . import cudalibs

        cudalibs.preload()
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        self._model = WhisperModel(
            model_dir, device=cfg.DEVICE, compute_type=compute_type
        )
        self._batched = BatchedInferencePipeline(model=self._model)
        took = time.monotonic() - started
        log.info("model loaded from %s (%s) in %.1f s, compute_type=%s (%s)",
                 model_dir, dir_source, took, compute_type, type_source)
        return took

    def warm_up(self) -> float:
        """Decode 0.3 s of silence so the first real utterance is not the slow one.

        The cost being paid here is CUDA kernel selection plus faulting the model in
        from the file cache: measured 2.3 s warm, 8.9 s on a cold cache.
        """
        silence = np.zeros(int(0.3 * cfg.SAMPLE_RATE), dtype=np.float32)
        started = time.monotonic()
        # VAD must be off here, or it throws the silence away and nothing is decoded --
        # the warm-up then "takes" 0.0 s and the first real utterance pays the cost
        # instead, which is the whole thing this is meant to avoid.
        self.transcribe(silence, vad=False)
        took = time.monotonic() - started
        log.info("warm-up transcription took %.1f s", took)
        return took

    def transcribe(self, audio: np.ndarray, *, vad: bool = True) -> list[str]:
        """Return the transcript as a list of segment texts, in order.

        `vad=False` is only for the warm-up; see the note on vad_filter below.
        """
        if self._model is None or self._batched is None:
            raise RuntimeError("the model is not loaded yet")

        duration = len(audio) / cfg.SAMPLE_RATE
        # Read fresh on every call, like the batching pair below -- a settings.json
        # `hotwords` override (the review window, `ptt review`) has to change both the
        # word list *and* the prompt that teaches casing, or the override would be half
        # applied. cfg.HOTWORDS/cfg.INITIAL_PROMPT are only the defaults now.
        hotwords, _ = settings.effective_hotwords()
        options = dict(
            language=cfg.LANGUAGE,
            multilingual=True,
            hotwords=hotwords,
            initial_prompt=settings.initial_prompt_for(hotwords),
            # Not optional, and not a default: faster-whisper's Python API leaves
            # vad_filter off, while the bundled engine had it on. Without it an
            # accidental tap on a quiet room produces a confident hallucination --
            # measured on 2.5 s of silence and on 2.5 s of room noise, both gave
            # "Subtitles by the Amara.org community", and earlier runs echoed the
            # initial prompt's term list back as a sentence. With it, both come back
            # empty. On real speech it changes nothing: the same 35 s utterance
            # decoded to a byte-identical 526 characters either way.
            vad_filter=vad,
        )
        # Read fresh on every call (unlike load() above) -- this is the entire mechanism
        # that makes a settings.json change apply to the very next dictation instead of
        # needing a restart. batch_mode picks the strategy outright: "sequential"/
        # "batched" bypass the threshold entirely; "adaptive" -- and anything
        # unrecognised, as a safe fallback -- is today's threshold behaviour.
        mode, _ = settings.effective_batch_mode()
        if mode == "sequential":
            segments, _info = self._model.transcribe(audio, **options)
        elif mode == "batched":
            batch_size, _ = settings.effective_batch_size()
            segments, _info = self._batched.transcribe(
                audio, batch_size=batch_size, **options
            )
        else:
            # Only worth batching once the utterance is long enough to contain several
            # VAD chunks; on a short clip there is nothing to parallelise and it is
            # slower.
            batch_above_sec, _ = settings.effective_batch_above_sec()
            if duration > batch_above_sec:
                batch_size, _ = settings.effective_batch_size()
                segments, _info = self._batched.transcribe(
                    audio, batch_size=batch_size, **options
                )
            else:
                segments, _info = self._model.transcribe(audio, **options)
        # faster-whisper decodes lazily; the generator must be drained here, inside the
        # call the caller timed.
        return [segment.text for segment in segments]
