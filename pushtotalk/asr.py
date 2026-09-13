"""The recogniser, held in VRAM for the life of the process.

This is where the rewrite pays for itself. The subprocess engine mapped ~1.5 GB of DLLs
and a 3.09 GB model on *every* dictation (measured 11.0 s cold / 6.2 s warm before a
word was decoded). Here the model is constructed once and each utterance costs only
inference: re-measured on the same 35.4 s recording, 2.06 s sequential and 1.54 s
batched, against 20.9 s / 11.2 s through the exe.
"""

from __future__ import annotations

import gc
import logging
import time
from typing import TYPE_CHECKING, Callable

import numpy as np

from . import archive
from . import config as cfg
from . import cudalibs
from . import engines
from . import settings

if TYPE_CHECKING:
    from faster_whisper import BatchedInferencePipeline, WhisperModel

log = logging.getLogger(__name__)

# Before `winrt` (media pausing) or `dearpygui` (the two windows) can claim the MSVC
# runtime's base names with their own older bundled copies -- which crashes the model
# load with an access violation. `load()` is far too late for it, since a dictation has
# already paused the media session by then; see cudalibs.pin_msvc_runtime for the
# measurement. Importing this module is the narrowest thing that is always true of a
# process about to build a WhisperModel, so the pin happens here.
cudalibs.pin_msvc_runtime()

# A segment whose letters are mostly upper-case is the signature of the ALL-CAPS
# tail-degeneration bug (see CLAUDE.md's "Known limitations", 2026-08-17 addition):
# on a long, pause-free utterance the model has been seen to flip into upper-case,
# near-punctuation-free output for the remainder of the recording. `_DIAG_CAPS_*`
# is what flags a segment as part of that.
_DIAG_CAPS_MIN_LETTERS = 6
_DIAG_CAPS_UPPER_FRACTION = 0.8

# The sibling bug (same section of CLAUDE.md, discovered first) is a whole run-on,
# all-lower-case, essentially unpunctuated segment -- there the giveaway is not casing
# but a long segment with almost no punctuation at all. `_DIAG_FLAT_*` flags that
# shape too, so one mechanism catches both known failure modes instead of only the one
# that happened to be reported most recently.
_DIAG_FLAT_MIN_DURATION_SEC = 12.0
_DIAG_FLAT_MAX_PUNCT_PER_100_CHARS = 1.0
_PUNCTUATION = ".,!?;:-–—"

# Keys a caller may replace for one `transcribe()` call via `overrides=` -- see
# `Engine.effective_options`. This exists so a sweep tool can decode the same recording
# under many settings through *this* code path (the same VAD, prompt, batching and
# diagnostics a real dictation gets) without writing the real settings.json, which the
# live app re-reads on every dictation and would pick up mid-sweep. It is not a second
# settings mechanism: nothing persists it, nothing reads it from anywhere, and it lives
# only for the duration of one call (CLAUDE.md, "settings.json is the only file outside
# config.py the app writes to").
OVERRIDABLE = (
    "language",
    "multilingual",
    "hotwords",
    "initial_prompt",
    "vad_filter",
    "speech_pad_ms",
    "condition_on_previous_text",
    "temperature",
    "batch_mode",
    "batch_above_sec",
    "batch_size",
    "audio_source",
)

# Reported by `effective_options()` but *not* overridable per call: `Engine.load()`
# builds the WhisperModel from these, and a per-call override would silently do nothing
# to a model that is already resident. There *is* an `unload()` since 2026-09-07 (the
# model-lifetime policy), so these are no longer "fixed for the life of the process" --
# they are re-read by every `load()`, which under MODEL_POLICY="cached"/"per_dictation"
# happens again after each unload. They are still not per-call overrides. Listed
# separately from "unknown key" only so the error can say why.
LOAD_TIME_KEYS = ("compute_type", "model_dir")

# faster-whisper's own documented defaults for the two options this project has never
# passed (verified against faster_whisper/transcribe.py 1.2.1: both
# `WhisperModel.transcribe` and `BatchedInferencePipeline.transcribe` declare
# `condition_on_previous_text: bool = True` and
# `temperature = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]`).
#
# They are reported by `effective_options()` like everything else, but forwarded to the
# model *only when the effective value differs from the default recorded here*. That is
# what keeps an un-overridden call byte-identical to what it was before overrides
# existed -- the kwargs dict is unchanged, not merely equivalent -- while still making
# both settings reachable. Both are implicated in the tail-degeneration bugs (CLAUDE.md
# "Known limitations", BACKLOG items 14/16/17: a temperature fallback poisons the
# context that `condition_on_previous_text` then carries forward), and neither had ever
# been testable here.
LIBRARY_DEFAULTS = {
    "condition_on_previous_text": True,
    "temperature": (0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
}


# ------------------------------------------------- a CUDA context that is not coming back
# The failure this exists for, from 2026-09-09 and reported from ordinary use: the machine
# slept at 03:07 and resumed at 09:08 (Kernel-Power 42/107 in the System log), the app had
# been running since 23:26 the night before with CUDA already initialised, and the first
# dictation after the resume -- 57 seconds of it -- died on
#
#     RuntimeError: CUDA failed with error unknown error
#
# inside `WhisperModel(...)`. A suspend invalidates every CUDA context in every live
# process, and there is no in-process way back: the context is destroyed, not merely
# faulted, and CTranslate2 exposes nothing that could rebuild it (a `cudaDeviceReset()`
# would not help either -- the primary context of a process that has lost one stays
# unusable). A *new* process is fine, which is exactly why the GPU looked perfectly
# healthy afterwards, and why the only honest advice is "restart PushToTalk".
#
# Telling this apart from an ordinary CUDA error is what earns the class its place. Before
# this, every one of them read the same way -- the raw library message in a red banner,
# and a retry two seconds later that could never work -- so a lost context was
# indistinguishable from a transient failure, and the app went on offering to try again
# for the rest of the session.
#
# **Only "unknown error" above is observed here.** The rest of the list is the same class
# of failure named by CUDA's own error taxonomy (each string is `cudaGetErrorString()` of
# a context/driver-state error, which is what CTranslate2 interpolates into its message),
# included because a machine that sleeps can produce any of them and because being wrong
# in this direction costs a restart suggestion rather than a lost dictation.
#
# What is deliberately *not* here matters just as much:
#
# * `out of memory` -- transient and genuinely retryable; another process freeing VRAM
#   fixes it, a restart of this one need not.
# * `CUBLAS_STATUS_NOT_SUPPORTED` -- the sm_120 int8 kernel gap (see CLAUDE.md's "float16
#   is mandatory on this GPU"). A configuration problem: restarting reproduces it exactly.
# * `no CUDA-capable device is detected` -- says the GPU or driver is missing, which is a
#   different sentence to say to somebody than "it slept".
_CUDA_CONTEXT_LOST = (
    "cuda failed with error unknown error",
    "cuda failed with error initialization error",
    "cuda failed with error invalid device context",
    "cuda failed with error context is destroyed",
    "cuda failed with error all cuda-capable devices are busy or unavailable",
    "cuda failed with error os call failed or operation not supported on this os",
    "cublas_status_not_initialized",
)

# The banner and log line for it. One string, in this module, because the advice is a
# property of the failure rather than of whichever caller happened to meet it -- `load()`
# meets it under a lazy model policy and `transcribe()` meets it under "always", and both
# have to say the same thing.
CUDA_LOST_MESSAGE = (
    "the GPU context of this PushToTalk process is gone — most likely the machine slept "
    "since it started. It cannot be rebuilt without restarting: tray menu → Restart, or "
    "`ptt restart` in a console."
)


class CudaContextLost(RuntimeError):
    """A CUDA failure that this process cannot recover from, only a new one can.

    A `RuntimeError` subclass on purpose: it replaces one, so anything that was already
    catching what CTranslate2 raises keeps catching this. What it adds is that the
    *caller* can now tell the unrecoverable case apart -- see `App._cuda_lost`, which
    stops offering loads that are guaranteed to fail and says what to do instead.
    """


def is_cuda_context_lost(exc: BaseException) -> bool:
    """Whether `exc` is a CUDA failure that only a process restart can clear.

    Pure and matched on the message, because that is all there is: CTranslate2 raises a
    plain `RuntimeError` with `cudaGetErrorString()` interpolated into it, carrying no
    error code a caller could switch on. Case-insensitive and substring-matched, so the
    wrapping text around the error string does not matter.

    Deliberately narrow -- see `_CUDA_CONTEXT_LOST` above for the three families of CUDA
    error kept *out* of it, each of which would be actively misdiagnosed by the advice
    this returning True triggers.
    """
    message = str(exc).lower()
    return any(marker in message for marker in _CUDA_CONTEXT_LOST)


def _reraise_cuda_loss(exc: Exception) -> None:
    """Raise `CudaContextLost` in place of `exc` if that is what it is; otherwise do
    nothing and let the caller re-raise the original.

    A helper rather than a decorator or a context manager so that the two call sites read
    as what they are -- `except Exception as exc: _reraise_cuda_loss(exc); raise` -- and
    so that nothing wraps the *whole* of `transcribe()`, most of which cannot produce a
    CUDA error at all.
    """
    if isinstance(exc, CudaContextLost):
        raise exc
    if is_cuda_context_lost(exc):
        raise CudaContextLost(CUDA_LOST_MESSAGE) from exc


class _Diagnostics:
    """Cheap per-segment bookkeeping, collected while draining the same generator
    `transcribe()` already has to drain to build the transcript -- no extra decoding.

    Added 2026-08-17 after two look-alike bugs (CLAUDE.md's "Known limitations"): an
    occasional run-on, unpunctuated, all-lower-case tail on the batched path, and a
    separate occurrence of an all-caps, near-unpunctuated tail on the *sequential*
    path (`ptt_20260817_230856_13`, 162.5 s, no >=2 s pause anywhere, batching was not
    in effect on this machine at the time -- see BACKLOG item 14 -- so batching's
    already-documented root cause does not apply).
    Both looked, from the log alone, like an ordinary successful transcription -- the
    only trace was the archived transcript itself. This exists so the *next*
    occurrence leaves evidence in `pushtotalk.log` without needing the dataset clip
    re-decoded from scratch.

    Logged unconditionally, once per real (`vad=True`) utterance: a one-line summary,
    proportional to the one `"%d chars | rec ...s | asr ...s"` line `app.py` already
    logs for every dictation. The full per-segment breakdown is only logged when one of
    the two shapes above is actually detected -- which should be rare -- so this does
    not turn into per-utterance log spam.
    """

    __slots__ = ("segments", "caps", "flat")

    def __init__(self) -> None:
        self.segments: list = []
        self.caps: list[tuple[int, float, float]] = []
        self.flat: list[tuple[int, float, float]] = []

    def add(self, segment) -> None:
        i = len(self.segments)
        self.segments.append(segment)
        text = segment.text
        letters = [c for c in text if c.isalpha()]
        if (
            len(letters) >= _DIAG_CAPS_MIN_LETTERS
            and sum(1 for c in letters if c.isupper()) / len(letters)
            > _DIAG_CAPS_UPPER_FRACTION
        ):
            self.caps.append((i, segment.start, segment.end))
        duration = segment.end - segment.start
        if duration >= _DIAG_FLAT_MIN_DURATION_SEC:
            punct = sum(1 for c in text if c in _PUNCTUATION)
            punct_per_100 = 100 * punct / max(len(text), 1)
            if punct_per_100 < _DIAG_FLAT_MAX_PUNCT_PER_100_CHARS:
                self.flat.append((i, segment.start, segment.end))

    def log(self, pipeline: str) -> None:
        if not self.segments:
            return
        min_avg_logprob = min(s.avg_logprob for s in self.segments)
        max_no_speech = max(s.no_speech_prob for s in self.segments)
        max_compression_ratio = max(s.compression_ratio for s in self.segments)
        fallbacks = sum(1 for s in self.segments if s.temperature > 0)
        log.info(
            "pipeline=%s segments=%d min_avg_logprob=%.3f max_no_speech_prob=%.3f "
            "max_compression_ratio=%.2f temperature_fallbacks=%d",
            pipeline, len(self.segments), min_avg_logprob, max_no_speech,
            max_compression_ratio, fallbacks,
        )
        if not self.caps and not self.flat:
            return
        log.warning(
            "possible decoding degeneration (see CLAUDE.md 'Known limitations', "
            "run-on lower/upper-case tail): caps_segments=%s flat_segments=%s",
            [(i, f"{a:.1f}-{b:.1f}") for i, a, b in self.caps],
            [(i, f"{a:.1f}-{b:.1f}") for i, a, b in self.flat],
        )
        for i, s in enumerate(self.segments):
            log.warning(
                "  segment %2d %6.1f-%6.1f avg_logprob=%+.3f no_speech=%.3f "
                "temperature=%.1f compression_ratio=%.2f: %r",
                i, s.start, s.end, s.avg_logprob, s.no_speech_prob, s.temperature,
                s.compression_ratio, s.text,
            )


class Engine:
    # Its name in `engines.SPECS`, and the only thing about this class the multi-engine
    # plumbing in app.py reads directly. A class attribute rather than a lookup so that
    # an engine object always knows what it is called -- which is what ends up in the
    # record when a companion transcript is archived.
    name = engines.WHISPER

    def __init__(self) -> None:
        self._model: WhisperModel | None = None
        self._batched: BatchedInferencePipeline | None = None
        self.compute_type = cfg.COMPUTE_TYPE
        self.compute_type_source = settings.CONFIG_SOURCE
        # Recorded for `effective_options()` to report: the sweep tools that read it
        # need to know which weights produced a result, and reconstructing that after
        # the fact is the exact failure mode BACKLOG item 18 is about.
        self.model_dir = cfg.MODEL_DIR
        self.model_dir_source = settings.CONFIG_SOURCE
        self.batch_mode = cfg.BATCH_MODE
        self.batch_mode_source = settings.CONFIG_SOURCE

    @property
    def ready(self) -> bool:
        return self._model is not None

    def load(self) -> float:
        """Construct the model. Returns seconds taken.

        `model_dir`/`compute_type` are read here rather than through `cfg` directly, so
        a settings.json override (chooser -> "ASR (this machine)") is what actually gets
        loaded. Unlike `batch_mode` (read fresh in `transcribe()` below), a change to
        either only reaches a model that is *already* resident on the next `load()` --
        which under MODEL_POLICY="always" means the next process start, and under
        "cached"/"per_dictation" means the next load after an `unload()`. Safe to call
        again after `unload()`: measured, a reload takes 2.4-2.7 s with a warm file cache
        and decodes the same audio to byte-identical text (see `unload()`).
        """
        started = time.monotonic()
        model_dir, dir_source = settings.effective_model_dir()
        compute_type, type_source = settings.effective_compute_type()
        # Imported here, and only after the CUDA libraries have been pulled into the
        # process, so import order in the rest of the program cannot break CUDA.
        from . import cudalibs

        cudalibs.preload()
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        # settings.json overrides COMPUTE_TYPE per machine -- see settings.py and
        # CLAUDE.md ("float16 is mandatory, int8 is broken"). float16 is a hardware fact
        # only on the reference RTX 5080; a GPU with real int8 support (e.g. Turing)
        # can be switched here without touching config.py.
        self.compute_type, self.compute_type_source = compute_type, type_source
        self.model_dir, self.model_dir_source = model_dir, dir_source
        # The one statement in this module that has been seen to meet a CUDA context the
        # machine's own sleep destroyed -- see `_CUDA_CONTEXT_LOST` above. Classified here
        # rather than by the caller so that `load()`'s contract is the same under every
        # model policy: whoever asked for a model gets told it is unreachable until this
        # process is replaced, instead of a library message and a retry that cannot work.
        try:
            self._model = WhisperModel(
                model_dir, device=cfg.DEVICE, compute_type=compute_type
            )
            self._batched = BatchedInferencePipeline(model=self._model)
        except Exception as exc:
            # Neither attribute is left half-set: `ready` is `self._model is not None`, so
            # a `BatchedInferencePipeline` that failed after the model was built would
            # otherwise leave an engine that claims to be ready and has no batched
            # pipeline for `transcribe()` to use.
            self._model = None
            self._batched = None
            _reraise_cuda_loss(exc)
            raise
        self.batch_mode, self.batch_mode_source = settings.effective_batch_mode()
        took = time.monotonic() - started
        log.info("model loaded from %s (%s) in %.1f s, compute_type=%s (%s), "
                 "batch_mode=%s (%s)",
                 model_dir, dir_source, took, compute_type, type_source,
                 self.batch_mode, self.batch_mode_source)
        return took

    def unload(self) -> bool:
        """Drop the model and give its VRAM back. True if there was one to drop.

        The counterpart to `load()`, added 2026-09-07 for the model-lifetime policy (see
        MODEL_POLICY in config.py): a machine that dictates twice a day should not hold
        ~3 GB of VRAM all session. Until this existed CLAUDE.md said outright that
        unloading was untested territory -- "unclear whether the old model's CUDA/VRAM
        handles would even be released" -- so it was measured before anything was built
        on it, `llmclean.gpu_used_mib()` (nvidia-smi) around a real load / decode /
        unload / reload cycle on the reference RTX 5080, decoding an archived 36.7 s
        dictation. The baseline is not zero because the owner's own PushToTalk was
        running throughout, holding its own copy:

            idle 5105 -> load 8198 -> after a real decode 8344 -> unload 5240 MiB

        3104 of the 3239 MiB come back, the reload takes 2.4-2.7 s (warm file cache)
        against 0.04 s to unload, and four load/decode/unload rounds in one process
        produced byte-identical transcripts. What does *not* come back is ~8 MiB per
        round, linear over 30 rounds with no plateau -- see CLAUDE.md's "The model does
        not have to stay in VRAM" and BACKLOG item 25 for where that comes from (the
        first decode after each load; neither load/unload without decoding nor ten
        decodes on one resident model creep at all).

        `gc.collect()` is here as insurance and is *not* what frees the memory: measured,
        dropping the two attributes alone already returned it (5240 MiB before the
        collect and 5240 MiB after), because CPython refcounting reaches CTranslate2's
        C++ destructor immediately when the last reference goes. It stays because the
        objects do reference each other (`BatchedInferencePipeline.model` is the
        `WhisperModel`), so a traceback or a stray frame holding one of them is exactly
        the cycle a collection breaks, and the whole call costs 0.04 s.

        Never raises. It is called from the worker thread -- by the idle watchdog and at
        the end of a `per_dictation` dictation -- and a failed unload must cost a line in
        the log, never a dictation. Note which half is inside the `try`: dropping the two
        references cannot fail and is what actually frees the memory, so it happens
        unconditionally and the return value is `True` once it has; only the insurance
        collection is guarded.
        """
        if self._model is None and self._batched is None:
            return False
        started = time.monotonic()
        self._batched = None
        self._model = None
        try:
            gc.collect()
        except Exception:  # noqa: BLE001 -- a leak is better than a lost dictation
            log.warning("the collection after unloading the model failed", exc_info=True)
        log.info("model unloaded in %.2f s", time.monotonic() - started)
        return True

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

    def effective_options(self, overrides: dict | None = None, *,
                          vad: bool = True) -> dict:
        """Every setting that will actually be in force for a `transcribe()` call.

        One function resolves them and `transcribe()` builds its kwargs from what this
        returns, so the values *reported* cannot drift from the values *used*. That is
        the whole point: BACKLOG item 18 is a list of investigations that each had to
        reconstruct, after the fact and from a `settings.json` that had since changed,
        which settings produced a given transcript. A result recorded next to the
        settings this returns needs no reconstruction.

        `overrides` replaces individual resolved values for this one call. Keys must be
        in `OVERRIDABLE`; an unknown key raises rather than being ignored, because a
        sweep that believes it tested something it did not is worse than one that fails.
        `compute_type`/`model_dir` are reported but rejected as overrides: `load()`
        builds the WhisperModel from them, so a per-call override would silently do
        nothing to the model that is already resident (see LOAD_TIME_KEYS).

        Nothing here persists. This is a per-call argument, not a competing settings
        mechanism -- `settings.json` remains the only file the app writes preferences to.
        """
        if overrides:
            unknown = set(overrides) - set(OVERRIDABLE)
            load_time = unknown & set(LOAD_TIME_KEYS)
            if load_time:
                raise ValueError(
                    f"{', '.join(sorted(load_time))} cannot be overridden per call: the "
                    "model is built from them once in load() and there is no reload path"
                )
            if unknown:
                raise ValueError(
                    f"unknown override(s): {', '.join(sorted(unknown))}. "
                    f"Overridable: {', '.join(OVERRIDABLE)}"
                )
        overrides = dict(overrides or {})

        # Resolved fresh here, exactly as they were resolved inline before, so a
        # settings.json edit still reaches the very next dictation with no restart.
        hotwords = overrides.get("hotwords")
        if hotwords is None:
            hotwords, _ = settings.effective_hotwords()
        speech_pad_ms = overrides.get("speech_pad_ms")
        if speech_pad_ms is None:
            speech_pad_ms, _ = settings.effective_speech_pad_ms()
        batch_mode = overrides.get("batch_mode")
        if batch_mode is None:
            batch_mode, _ = settings.effective_batch_mode()
        batch_above_sec = overrides.get("batch_above_sec")
        if batch_above_sec is None:
            batch_above_sec, _ = settings.effective_batch_above_sec()
        batch_size = overrides.get("batch_size")
        if batch_size is None:
            batch_size, _ = settings.effective_batch_size()
        audio_source = overrides.get("audio_source")
        if audio_source is None:
            audio_source, _ = settings.effective_audio_source()

        return {
            "language": overrides.get("language", cfg.LANGUAGE),
            "multilingual": overrides.get("multilingual", True),
            "hotwords": hotwords,
            # Derived from whichever hotwords won, not from cfg: overriding the word
            # list without the prompt would be half an override, since the prompt is
            # what teaches casing (CLAUDE.md, "initial_prompt built from HOTWORDS").
            # An explicit initial_prompt override still wins over the derivation.
            "initial_prompt": overrides.get(
                "initial_prompt", settings.initial_prompt_for(hotwords)),
            "vad_filter": overrides.get("vad_filter", vad),
            "speech_pad_ms": speech_pad_ms,
            "condition_on_previous_text": overrides.get(
                "condition_on_previous_text",
                LIBRARY_DEFAULTS["condition_on_previous_text"]),
            "temperature": overrides.get(
                "temperature", LIBRARY_DEFAULTS["temperature"]),
            "batch_mode": batch_mode,
            "batch_above_sec": batch_above_sec,
            "batch_size": batch_size,
            # What the model actually decodes -- see config.py's AUDIO_SOURCE. Audio
            # preprocessing, not a faster-whisper kwarg, so it does not appear in
            # _model_kwargs(); transcribe() applies it to `audio` itself before either
            # pipeline sees it.
            "audio_source": audio_source,
            # Fixed at load() time -- reported so a recorded result says which weights
            # and precision produced it, not overridable for the reason in the docstring.
            "compute_type": self.compute_type,
            "model_dir": str(self.model_dir),
        }

    @staticmethod
    def _model_kwargs(effective: dict) -> dict:
        """The subset of `effective_options()` that faster-whisper is actually called
        with, in the shape it wants.

        `condition_on_previous_text`/`temperature` are forwarded **only when they differ
        from the library's own defaults** (see LIBRARY_DEFAULTS). This project never
        passed them, and an un-overridden call must keep sending byte-identical kwargs
        rather than merely equivalent ones -- so the un-overridden path stays exactly
        what it was before overrides existed, and only a deliberate override changes it.
        """
        kwargs = {
            "language": effective["language"],
            "multilingual": effective["multilingual"],
            "hotwords": effective["hotwords"],
            "initial_prompt": effective["initial_prompt"],
            "vad_filter": effective["vad_filter"],
            # Only speech_pad_ms is overridden; faster-whisper's own VadOptions defaults
            # (threshold, min_silence_duration_ms, etc.) apply to everything else.
            "vad_parameters": {"speech_pad_ms": effective["speech_pad_ms"]},
        }
        for key, default in LIBRARY_DEFAULTS.items():
            value = effective[key]
            if value != default:
                kwargs[key] = list(value) if key == "temperature" else value
        return kwargs

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        vad: bool = True,
        overrides: dict | None = None,
        on_start: Callable[[float, float], None] | None = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> list[str]:
        """Return the transcript as a list of segment texts, in order.

        `vad=False` is only for the warm-up; see the note on vad_filter below.

        `on_start`, if given, is called once VAD and language detection are done --
        cheap, and before any decoding -- with `(duration, duration_after_vad)` in
        seconds. The latter is how much of the recording is actual speech once
        silence is discarded, which is what decode time actually scales with.

        `on_progress`, if given, is called with the fraction (0..1) of the recording
        covered so far, after each decoded segment -- faster-whisper decodes
        lazily, so this is free. But CTranslate2's `generate()` call underneath is
        atomic: every segment belonging to one ~30 s window (sequential mode) or one
        batch of windows (batched mode, see BATCH_SIZE) becomes available in a single
        burst the moment that call returns, not smoothly during it. A recording short
        or continuous enough to fit in one window/batch -- the common case here --
        means this callback only fires once, at the very end.
        """
        if self._model is None or self._batched is None:
            raise RuntimeError("the model is not loaded yet")

        duration = len(audio) / cfg.SAMPLE_RATE
        # One resolution of everything, reported and used from the same dict -- see
        # effective_options(). Still read fresh on every call, which is the entire
        # mechanism that makes a settings.json change apply to the very next dictation
        # instead of needing a restart. `vad_filter` is not optional and not a library
        # default: without it an accidental tap on a quiet room produces a confident
        # hallucination -- measured on 2.5 s of silence and on 2.5 s of room noise, both
        # gave "Subtitles by the Amara.org community". With it, both come back empty. On
        # real speech it changes nothing: the same 35 s utterance decoded to a
        # byte-identical 526 characters either way.
        effective = self.effective_options(overrides, vad=vad)
        options = self._model_kwargs(effective)

        # audio_source="mp3" (the default -- see config.py's AUDIO_SOURCE and BACKLOG
        # item 21) round-trips the capture through the same lossy mp3 encode+decode
        # dataset/<stem>.mp3 itself gets before decoding: repeated evidence found the raw
        # float32 capture more prone to Whisper's decode-degeneration bug than the same
        # audio after that round-trip. `decode_audio` is a distinct local, never `audio`
        # mutated in place -- the caller's own array must stay untouched, since app.py
        # archives it independently (and must never archive this already-round-tripped
        # copy; see CLAUDE.md).
        if effective["audio_source"] == "mp3":
            decode_audio = archive.mp3_roundtrip(audio, cfg.SAMPLE_RATE)
        else:
            decode_audio = audio

        # batch_mode picks the strategy outright: "sequential"/"batched" bypass the
        # threshold entirely; "adaptive" -- and anything unrecognised, as a safe
        # fallback -- consults batch_above_sec below. Default is "sequential" (see
        # BATCH_MODE in config.py and BACKLOG item 10): the measured speed win did not
        # hold up against real usage, and batching can lose punctuation on a long,
        # pause-free utterance.
        mode = effective["batch_mode"]
        if mode == "sequential":
            batched = False
        elif mode == "batched":
            batched = True
        else:
            # Only worth batching once the utterance is long enough to contain several
            # VAD chunks; on a short clip there is nothing to parallelise and it is
            # slower.
            batched = duration > effective["batch_above_sec"]
        pipeline = "batched" if batched else "sequential"
        # From here to the end of the decode is the part that touches the GPU, so it is
        # the part wrapped: under MODEL_POLICY="always" a model built before the machine
        # slept is still `ready` afterwards and it is the *decode* that meets the dead
        # context, not the load. Everything above -- reading settings, the mp3 round-trip,
        # choosing a pipeline -- cannot raise a CUDA error and is deliberately outside.
        try:
            if batched:
                segments, info = self._batched.transcribe(
                    decode_audio, batch_size=effective["batch_size"], **options
                )
            else:
                segments, info = self._model.transcribe(decode_audio, **options)
            if on_start is not None:
                on_start(info.duration, info.duration_after_vad)
            # faster-whisper decodes lazily; the generator must be drained here, inside
            # the call the caller timed -- which is also why the drain is inside this
            # `try` and not after it: with a lost context the failure surfaces on the
            # first `generate()`, i.e. while this loop pulls, not at the call above.
            # Cheap per-segment diagnostics are collected in the same pass -- see
            # `_Diagnostics`'s docstring for why and what they are for.
            texts = []
            diag = _Diagnostics() if vad else None
            for segment in segments:
                texts.append(segment.text)
                if diag is not None:
                    diag.add(segment)
                if on_progress is not None and info.duration:
                    on_progress(min(segment.end / info.duration, 1.0))
        except Exception as exc:
            _reraise_cuda_loss(exc)
            raise
        if diag is not None:
            diag.log(pipeline)
        return texts
