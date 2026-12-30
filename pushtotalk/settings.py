"""The one file the app writes settings to, and the only exception to "everything is
in config.py".

config.py is still the file you edit by hand, and it still holds the default for every
tunable. What it cannot be is the destination of a *runtime* choice: picking a
microphone from a list and then having to open Python to make the choice stick is not a
setting flow, and a program that rewrites its own source is worse than a program with
two settings files. So `settings.json` holds the handful of values the app changes about
itself, and overrides the matching name in config.py.

Twenty-six keys live here now, not one: `mic`, four engine keys (`asr_engines`,
`paste_engine`, `gigaam_model_dir`, `gigaam_threads` -- `_ENGINE_KEYS`, added 2026-09-13:
which recognisers a dictation is fed to, which one's text is pasted, and where the second
one's weights live; see engines.py and GIGAAM.md), eight ASR settings that are genuinely
per-machine because they depend on the GPU installed, or are worth trying out live
before committing to them -- `compute_type`, `model_dir`, `batch_mode`,
`batch_above_sec`, `batch_size`, `hotwords`, `speech_pad_ms`, `audio_source` --
one small group of its own, `raw_capture_keep`, four model-lifetime keys -- one pair per
engine, `model_policy`/`model_idle_min` for Whisper and `gigaam_policy`/`gigaam_idle_min`
for GigaAM -- two hotkey overrides, `hotkey_rec`/`hotkey_review`,
three for the experimental cleanup layer, `llm_model`/`llm_models_dir`/
`llamacpp_dir`, one for pasting into Remote Desktop, `remote_clipboard_delay`
(`_PASTE_KEYS`, read fresh before each such paste), and two for the update check, `update_check`/`update_check_hours`
(`_UPDATE_KEYS`, added 2026-09-07 -- the switch on the one outbound network request this
program makes, see updater.py). `float16` is mandatory on this machine's RTX
5080 (sm_120 has no int8
kernels -- see config.py), but a different GPU may support int8 just fine, and
hand-editing Python to change it on a second machine is exactly the friction this file
already removes for the microphone. `batch_mode` exists because a huge `batch_above_sec`
was being used as a hack to force pure sequential decoding on a second machine -- a magic
number is not a real setting, so `batch_mode` says "sequential"/"batched"/"adaptive"
outright. `hotwords` exists so the review window (`ptt review`) can change the project
vocabulary and re-transcribe a recording immediately, to see whether a tweak actually
helps, without restarting the whole app -- see `initial_prompt_for()` below for the other
half of that: the prompt has to be recomputed from whichever hotwords are in effect, not
read from a module-level constant computed once at import. `speech_pad_ms` exists for the
same "try it live before committing" reason as `hotwords`, added 2026-08-24 after a
session found `speech_pad_ms=500` (faster-whisper's own default is 400) fixed a run-on/
unpunctuated decoding bug on one long recording -- see config.py's own comment and
BACKLOG item 16 for why that fix stays opt-in rather than the new project default.
`audio_source` (`"mp3"`/`"raw"`, added 2026-08-25) is the newest ASR key and, unlike
every other one here, its `config.py` default (`"mp3"`) is a deliberate owner call made
*after* seeing the analysis -- see BACKLOG item 21 and CLAUDE.md's "audio_source /
raw_capture_keep" decision: repeated evidence found the raw float32 capture more prone to
Whisper's decode-degeneration bug than the same audio after an mp3 round-trip.
`raw_capture_keep` is not an ASR decoding option at all -- it does not reach
`Engine.transcribe()`, it only tells `app.py` how many recent raw captures to keep on disk
for investigating exactly that question (see `archive.write_raw_capture`) -- so it lives
in its own small key group, `_CAPTURE_KEYS`, rather than folded into `_ASR_KEYS`, the same
reasoning `_HOTKEY_KEYS` is already kept separate for. The four model-lifetime keys
(added 2026-09-07, `_MODEL_KEYS`) are separate again for the same shape of reason: they
say *when* a model is in memory at all, not how it decodes -- see MODEL_POLICY in
config.py, and CLAUDE.md's "The model does not have to stay in VRAM" for what a load and
an unload actually cost here. There is a pair per engine rather than one for the process
(2026-09-14): `effective_engine_lifetime()` is the mapping, and GIGAAM_POLICY in
config.py is why the second pair's default is "always" where the first's is "cached".

Restart semantics differ by key. Changing `compute_type` or `model_dir` needs a restart
under the default-since-forever `model_policy = "always"`, same as editing config.py
directly would -- `Engine.load()` reads them, and under "always" it runs once at startup.
(Under "cached"/"per_dictation" there *is* a later load, after each unload, so those two
do reach the running process eventually; the chooser's hint still says "restart" because
that is the answer that is true under every policy.) `batch_mode`, `batch_above_sec`,
`batch_size`, `hotwords`, `speech_pad_ms` and `audio_source` are read fresh on every
transcription, so they apply to the very next dictation -- `raw_capture_keep` likewise
applies to the very next dictation, read fresh by `app.py` before every raw-capture write.
The two `hotkey_*` keys are a third restart tier of their own: `app.py` reads them once at
startup to build the keyboard hook, so a change here needs a restart same as
`compute_type`/`model_dir` do, but for a different reason -- there is no live
teardown/reinstall of `WH_KEYBOARD_LL` (that is real, separate work, tracked in
BACKLOG.md), not because the model is resident. `model_policy`/`model_idle_min` are the
live-apply kind: app.py re-reads both on every dictation and on every idle-watchdog
tick, so the only part of a policy change that a restart decides is whether "always" got
to preload. `update_check`/`update_check_hours` are live-apply too, re-read by the update
watchdog on every one of its (coarse, ten-minute) ticks, so switching the check off stops
the next one without a restart. Settings and Quit have no chord at all
(tray-click only, see app.py); the hotkeys tab that used to also expose
`hotkey_mic`/`hotkey_quit` shrank to match -- there is nothing left to override for
actions that have no chord. `hotkey_review` is F2, and since 2026-08-28 it opens (and
hides) the review window rather than rating the last dictation, which is why the key it
replaced -- `hotkey_mark` -- is still read as a fallback below.

Two rules make the split debuggable rather than confusing:

* every `effective_*()` accessor returns the value *and* where it came from, and app.py
  logs the microphone one at startup while `ptt devices` prints it. "Why is it recording
  from the wrong device" is then one line in the log instead of a guess between two
  files.
* nothing here raises. A settings.json that is missing, empty, truncated by a power cut
  or hand-edited into invalid JSON degrades to the config.py default and says so in the
  log. Dictation must not become unstartable because of a file that only exists to hold
  a preference.

There is no config.py default for the microphone any more (see config.py for why); a
fresh machine with nothing in settings.json and nothing in config.py gets `(None,
UNCONFIGURED_SOURCE)` rather than a device name that belongs to someone else's machine.
Callers must be ready for `None`.

Writes go through a temporary file and `os.replace`, so an interrupted save leaves the
previous settings intact rather than a half-written file that then fails to parse.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from . import config as cfg
from . import engines
from . import hotkeys as hk

log = logging.getLogger(__name__)

CONFIG_SOURCE = "config.py"
SETTINGS_SOURCE = "settings.json"
UNCONFIGURED_SOURCE = "unconfigured"

# CTranslate2's own set -- see the "float16 is mandatory" decision in CLAUDE.md for why
# the default here is float16 and not one of the others.
VALID_COMPUTE_TYPES = ("float16", "float32", "int8", "int8_float16", "int8_float32")

# The three values transcribe() understands -- see BATCH_MODE in config.py for what
# each one does.
VALID_BATCH_MODES = ("adaptive", "sequential", "batched")

# What Engine.transcribe() actually feeds the model -- see AUDIO_SOURCE in config.py.
VALID_AUDIO_SOURCES = ("mp3", "raw")

# How long the model stays in VRAM -- see MODEL_POLICY in config.py for what each one
# costs. "always" is what this project did before the policy existed.
VALID_MODEL_POLICIES = ("always", "cached", "per_dictation")

_ASR_KEYS = ("compute_type", "model_dir", "batch_mode", "batch_above_sec", "batch_size",
            "hotwords", "speech_pad_ms", "audio_source")

# Parallel to _ASR_KEYS but kept separate on purpose: hotkeys are not an ASR setting,
# they are read once at startup rather than fresh per transcription, and their
# validation (parse_chord + the cross-key duplicate check) has nothing to do with the
# ASR one. Folding them into set_asr_override would blur a distinction that matters --
# see the module docstring.
_HOTKEY_KEYS = ("hotkey_rec", "hotkey_review")
_HOTKEY_CFG_NAMES = {
    "hotkey_rec": "HOTKEY_REC",
    "hotkey_review": "HOTKEY_REVIEW",
}

# `hotkey_review` was called `hotkey_mark` for the eight days F2 rated the last dictation
# instead of opening the review window (2026-08-20 to 2026-08-28). A file written in that
# window would otherwise go silently unread, which is the one thing this file must never
# do -- so the old key is still honoured when the new one is absent, and says so in the
# log. Read-only: `set_hotkeys` never writes it back, so the first save in the chooser
# retires it.
_LEGACY_HOTKEY_KEYS = {"hotkey_review": "hotkey_mark"}

# Also parallel to _ASR_KEYS, and kept separate for the same shape of reason as
# _HOTKEY_KEYS: `raw_capture_keep` never reaches Engine.transcribe(), it only tells
# app.py how many recent raw captures to keep on disk (see archive.write_raw_capture) --
# it is not a decoding option, so folding it into the ASR group would misdescribe it. One
# key today; a group of one is still a group, not a special case, so a second capture-only
# setting has somewhere to go without inventing a fourth mechanism.
_CAPTURE_KEYS = ("raw_capture_keep",)

# How the finished text is delivered, which is neither decoding nor capture. The right
# wait depends on the network and the machine at the far end, hence not config.py alone.
_PASTE_KEYS = ("remote_clipboard_delay",)
# The wait holds the worker thread, so a slip of the finger must not hang dictation.
MAX_REMOTE_CLIPBOARD_DELAY = 5000

# A fifth group, same reasoning once more: none of these reaches `Engine.transcribe()`
# or the keyboard hook. They say *when* a model is in memory at all -- each `*_policy` is
# one of VALID_MODEL_POLICIES and each `*_idle_min` is how long "cached" waits before
# dropping that model (see MODEL_POLICY/GIGAAM_POLICY in config.py and CLAUDE.md's "The
# model does not have to stay in VRAM"). They are a lifetime setting, not a decoding one:
# `compute_type`/`model_dir` decide *what* gets loaded and are already `_ASR_KEYS`, so
# folding these in beside them would put two different questions under one save call and
# one hint line.
#
# **One pair per engine since 2026-09-14, not one pair for the process**, which is why
# `gigaam_policy` is here rather than in `_ENGINE_KEYS` beside `gigaam_model_dir`: the
# question it answers is this group's ("when is a model in memory"), not that group's
# ("which recognisers run and where their weights live"). They were a single pair for a
# day, and a single pair cannot be right for both -- one model is 3.1 GB of VRAM and
# 2.5 s to reload, the other ~500 MB of RAM and a reload that freezes the keyboard hook
# past Windows' 300 ms ceiling (config.py's GIGAAM_POLICY has the measurement).
#
# `_LIFETIME_ACCESSORS` at the bottom of this section is what maps an engine name onto
# its pair, and there is a test that every member of `engines.NAMES` is in it -- so a
# third engine fails the suite and asks for a decision here instead of silently
# inheriting Whisper's policy.
_MODEL_KEYS = ("model_policy", "model_idle_min", "gigaam_policy", "gigaam_idle_min")

# And a sixth group, on the same reasoning again: these two reach neither
# `Engine.transcribe()` nor the keyboard hook. They configure the *experimental* cleanup
# layer in the review window's Cleanup tab -- which model to load and where
# llama-server.exe lives -- and nothing on the dictation path reads them. `llm_model` has
# no config.py default on purpose: there is no sensible one, since it names a multi-gigabyte
# file that has to be installed first, and "nothing chosen yet" is a legitimate first-run
# state exactly the way an unconfigured microphone is.
_LLM_KEYS = ("llm_model", "llm_models_dir", "llamacpp_dir")

# A seventh group, and the last one that will fit the same argument: neither key reaches
# `Engine.transcribe()`, the keyboard hook, or anything on the dictation path. They govern
# the one outbound network request this program makes -- whether to ask GitHub for the
# newest release at all, and how often (see updater.py and config.py's UPDATE_CHECK).
# Kept out of `_ASR_KEYS` for the reason every group here is: a save call and a hint line
# should answer one question. `update_check` is also the only *boolean* in this file,
# which is why it needs an accessor of its own -- see `_effective_bool`.
#
# What is deliberately *not* here: the last-checked timestamp and which version has
# already been announced. That is bookkeeping the feature keeps about itself, not a
# preference anybody chose, so it lives beside the log in `updater.State` --
# config.py's UPDATE_STATE_FILE. Writing it here would mean rewriting the file that holds
# the microphone every four hours.
_UPDATE_KEYS = ("update_check", "update_check_hours")

# An eighth group, added 2026-09-13 with the multi-engine work, and the argument for
# keeping it apart is the same one every group above rests on: a save call and a hint
# line should answer one question. This one's question is *which recognisers run at all*
# -- `asr_engines` is the set a dictation is fed to and `paste_engine` is the one whose
# text reaches the caret (see engines.py for why those are two fields and not one) --
# plus where the second recogniser's weights live and how many threads it may use.
#
# Not folded into `_ASR_KEYS`, even though `gigaam_model_dir` rhymes with `model_dir`:
# every key in that group is an argument to *faster-whisper's* `transcribe()` or to the
# `WhisperModel` constructor, and none of these four is. `asr_engines` decides whether
# that engine is even asked; `gigaam_*` configures a model with no decoding parameters at
# all (see gigaam.py -- greedy RNN-T has no beam, no temperature and no hotwords), so it
# could not share `_ASR_FIELDS`' restart/live-apply split either.
#
# `asr_engines` is the only *list* in this file, which is why it needs an accessor of its
# own (`_effective_engine_list`). A list is the honest shape -- the set is ordered, since
# the first engine is the one the worker thread runs -- and the alternative, a
# comma-separated string, would have invented a parser for something JSON already has.
_ENGINE_KEYS = ("asr_engines", "paste_engine", "gigaam_model_dir", "gigaam_threads")


def path(override: str | Path | None = None) -> Path:
    return Path(override) if override is not None else Path(cfg.SETTINGS_FILE)


def load(override: str | Path | None = None) -> dict[str, Any]:
    """Everything in the settings file, or {} if there is nothing usable there."""
    file = path(override)
    try:
        raw = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        log.warning("could not read %s (%s); using the config.py defaults", file, exc)
        return {}
    if not raw.strip():
        return {}
    try:
        values = json.loads(raw)
    except ValueError as exc:
        log.warning("%s is not valid JSON (%s); using the config.py defaults", file, exc)
        return {}
    if not isinstance(values, dict):
        log.warning("%s does not contain a JSON object; using the config.py defaults", file)
        return {}
    return values


def save(values: dict[str, Any], override: str | Path | None = None) -> bool:
    """Merge `values` into the settings file. False if it could not be written.

    Merging rather than replacing means a key this version does not know about -- one
    written by a newer build, or by hand -- survives a save from here.
    """
    file = path(override)
    merged = load(override) | values
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        # Same directory, so os.replace is an atomic rename rather than a copy.
        handle, temp_name = tempfile.mkstemp(dir=str(file.parent), prefix=".settings-",
                                             suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(merged, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, file)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
    except OSError as exc:
        log.error("could not write %s (%s)", file, exc)
        return False
    log.info("wrote %s: %s", file, ", ".join(sorted(values)))
    return True


def _clear_keys(keys: tuple[str, ...], override: str | Path | None = None) -> bool:
    values = load(override)
    if not any(key in values for key in keys):
        return True
    for key in keys:
        values.pop(key, None)
    file = path(override)
    try:
        file.write_text(json.dumps(values, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    except OSError as exc:
        log.error("could not write %s (%s)", file, exc)
        return False
    return True


# ------------------------------------------------------------------ microphone
def effective_mic(override: str | Path | None = None) -> tuple[str | None, str]:
    """(device name, which file it came from) -- name is None if nothing is configured.

    A blank or non-string value in the settings file is treated as "not set" rather
    than as "match every device": an empty MIC would resolve to the first input in the
    list, which is exactly the silent wrong-device failure this is meant to prevent.

    There is deliberately no config.py default any more: a device name baked into the
    source belongs to whichever machine wrote it, which is exactly the friction this
    file exists to remove. A fresh machine with no choice made yet is `UNCONFIGURED_SOURCE`,
    a legitimate first-run state rather than an error.
    """
    chosen = load(override).get("mic")
    if isinstance(chosen, str) and chosen.strip():
        return chosen.strip(), SETTINGS_SOURCE
    if chosen is not None:
        log.warning("ignoring mic=%r in %s: not a non-empty string", chosen, path(override))
    default = getattr(cfg, "MIC", None)
    if isinstance(default, str) and default.strip():
        return default, CONFIG_SOURCE
    return None, UNCONFIGURED_SOURCE


def set_mic(name: str, override: str | Path | None = None) -> bool:
    name = name.strip()
    if not name:
        raise ValueError("the microphone name must not be empty")
    return save({"mic": name}, override)


def clear_mic(override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says (or "unconfigured" if it says nothing)."""
    return _clear_keys(("mic",), override)


# ------------------------------------------------------------------ ASR settings
def _effective_str(
    key: str, cfg_name: str, *,
    valid: tuple[str, ...] | None = None, override: str | Path | None = None,
) -> tuple[str, str]:
    data = load(override)
    value = data.get(key)
    legacy = _LEGACY_HOTKEY_KEYS.get(key)
    if value is None and legacy is not None and data.get(legacy) is not None:
        log.info("%s is not set in %s; using the retired %s instead",
                 key, path(override), legacy)
        value = data.get(legacy)
    if isinstance(value, str) and value.strip():
        candidate = value.strip()
        if valid is None or candidate in valid:
            return candidate, SETTINGS_SOURCE
        log.warning("ignoring %s=%r in %s: not one of %s",
                    key, value, path(override), ", ".join(valid))
    elif value is not None:
        log.warning("ignoring %s=%r in %s: not a non-empty string",
                    key, value, path(override))
    return getattr(cfg, cfg_name), CONFIG_SOURCE


def _effective_positive_number(
    key: str, cfg_name: str, *, integer: bool, override: str | Path | None = None,
) -> tuple[float, str]:
    value = load(override).get(key)
    # bool is a subclass of int in Python, and json.dumps({"batch_size": true}) is a
    # value someone could plausibly hand-write, so it is rejected rather than treated
    # as 1 or 0.
    valid_type = int if integer else (int, float)
    if not isinstance(value, bool) and isinstance(value, valid_type) and value > 0:
        return value, SETTINGS_SOURCE
    if value is not None:
        log.warning("ignoring %s=%r in %s: not a positive %s",
                    key, value, path(override), "integer" if integer else "number")
    return getattr(cfg, cfg_name), CONFIG_SOURCE


def _effective_bool(
    key: str, cfg_name: str, *, override: str | Path | None = None,
) -> tuple[bool, str]:
    """Same shape as its neighbours, for the one boolean this file holds.

    Strictly a JSON `true`/`false`. Not 0/1, and emphatically not the strings "true" and
    "false": every non-empty string is truthy in Python, so accepting them would turn a
    hand-written `"update_check": "false"` -- the most likely way to get this wrong -- into
    the exact opposite of what was meant. Rejecting it degrades to the config.py default
    and says so in the log, which is at least visible.
    """
    value = load(override).get(key)
    if isinstance(value, bool):
        return value, SETTINGS_SOURCE
    if value is not None:
        log.warning("ignoring %s=%r in %s: not true or false",
                    key, value, path(override))
    return getattr(cfg, cfg_name), CONFIG_SOURCE


def _effective_nonnegative_int(
    key: str, cfg_name: str, *, override: str | Path | None = None,
) -> tuple[int, str]:
    """Same shape as `_effective_positive_number`, but for a setting where 0 is a
    legitimate value -- `speech_pad_ms=0` means "no padding at all", not "unset", unlike
    `batch_above_sec`/`batch_size` where 0 has no sensible meaning and is rejected."""
    value = load(override).get(key)
    if not isinstance(value, bool) and isinstance(value, int) and value >= 0:
        return value, SETTINGS_SOURCE
    if value is not None:
        log.warning("ignoring %s=%r in %s: not a non-negative integer",
                    key, value, path(override))
    return getattr(cfg, cfg_name), CONFIG_SOURCE


def effective_compute_type(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("compute_type", "COMPUTE_TYPE",
                          valid=VALID_COMPUTE_TYPES, override=override)


def effective_model_dir(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("model_dir", "MODEL_DIR", override=override)


def effective_batch_mode(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("batch_mode", "BATCH_MODE",
                          valid=VALID_BATCH_MODES, override=override)


def effective_batch_above_sec(override: str | Path | None = None) -> tuple[float, str]:
    return _effective_positive_number("batch_above_sec", "BATCH_ABOVE_SEC",
                                      integer=False, override=override)


def effective_batch_size(override: str | Path | None = None) -> tuple[int, str]:
    return _effective_positive_number("batch_size", "BATCH_SIZE",
                                      integer=True, override=override)


def effective_hotwords(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("hotwords", "HOTWORDS", override=override)


def effective_speech_pad_ms(override: str | Path | None = None) -> tuple[int, str]:
    return _effective_nonnegative_int("speech_pad_ms", "SPEECH_PAD_MS", override=override)


def effective_audio_source(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("audio_source", "AUDIO_SOURCE",
                          valid=VALID_AUDIO_SOURCES, override=override)


def initial_prompt_for(hotwords: str) -> str:
    """The `initial_prompt` formula: the same terms, comma-joined, with the framing that
    teaches the model to spell them the way they are written.

    Deliberately a pure function of `hotwords` and nothing else -- `INITIAL_PROMPT` in
    config.py used to be a module-level constant computed once from `HOTWORDS` at import
    time, which is exactly what made a `hotwords` override in settings.json silently
    inert: the prompt never got recomputed. asr.py now calls this with whatever
    `effective_hotwords()` returns, on every transcription, so a hotwords change applies
    to the very next one.

    Not imported into config.py to compute *its* `INITIAL_PROMPT`: config.py has no
    dependency on settings.py today, and this module already imports config.py, so that
    would be a circular import. config.py keeps its own copy of this one-line formula
    instead -- duplicating an expression this small costs less than the alternative.

    No terms at all returns "", not "Термины проекта: ." -- the latter is a real prompt
    with no actual content, which is not the same thing as no prompt, and would defeat
    the point of testing with the dictionary genuinely emptied (see config.py's HOTWORDS).
    """
    words = hotwords.split()
    if not words:
        return ""
    return "Термины проекта: " + ", ".join(words) + "."


def set_asr_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save whichever of compute_type/model_dir/batch_mode/batch_above_sec/
    batch_size/hotwords/speech_pad_ms/audio_source are passed, in one write.

    Unknown keys are a programming error, not a user one, so they raise rather than
    being silently dropped like an invalid *value* is elsewhere in this module.
    """
    unknown = set(kwargs) - set(_ASR_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json ASR key: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    if "compute_type" in kwargs:
        compute_type = str(kwargs["compute_type"]).strip()
        if compute_type not in VALID_COMPUTE_TYPES:
            raise ValueError(
                f"compute_type must be one of {', '.join(VALID_COMPUTE_TYPES)}, "
                f"not {kwargs['compute_type']!r}"
            )
        values["compute_type"] = compute_type
    if "model_dir" in kwargs:
        model_dir = str(kwargs["model_dir"]).strip()
        if not model_dir:
            raise ValueError("model_dir must not be empty")
        values["model_dir"] = model_dir
    if "batch_mode" in kwargs:
        batch_mode = str(kwargs["batch_mode"]).strip()
        if batch_mode not in VALID_BATCH_MODES:
            raise ValueError(
                f"batch_mode must be one of {', '.join(VALID_BATCH_MODES)}, "
                f"not {kwargs['batch_mode']!r}"
            )
        values["batch_mode"] = batch_mode
    if "batch_above_sec" in kwargs:
        batch_above_sec = kwargs["batch_above_sec"]
        if isinstance(batch_above_sec, bool) or not isinstance(batch_above_sec, (int, float)) \
                or batch_above_sec <= 0:
            raise ValueError("batch_above_sec must be a positive number")
        values["batch_above_sec"] = batch_above_sec
    if "batch_size" in kwargs:
        batch_size = kwargs["batch_size"]
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
            raise ValueError("batch_size must be a positive integer")
        values["batch_size"] = batch_size
    if "hotwords" in kwargs:
        hotwords = str(kwargs["hotwords"]).strip()
        if not hotwords:
            raise ValueError("hotwords must not be empty")
        values["hotwords"] = hotwords
    if "speech_pad_ms" in kwargs:
        speech_pad_ms = kwargs["speech_pad_ms"]
        if isinstance(speech_pad_ms, bool) or not isinstance(speech_pad_ms, int) \
                or speech_pad_ms < 0:
            raise ValueError("speech_pad_ms must be a non-negative integer")
        values["speech_pad_ms"] = speech_pad_ms
    if "audio_source" in kwargs:
        audio_source = str(kwargs["audio_source"]).strip()
        if audio_source not in VALID_AUDIO_SOURCES:
            raise ValueError(
                f"audio_source must be one of {', '.join(VALID_AUDIO_SOURCES)}, "
                f"not {kwargs['audio_source']!r}"
            )
        values["audio_source"] = audio_source
    if not values:
        return True
    return save(values, override)


def clear_asr_override(*keys: str, override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says for the given ASR keys (all eight if none
    given)."""
    unknown = set(keys) - set(_ASR_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json ASR key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _ASR_KEYS, override)


# ------------------------------------------------------------------ raw capture ring
def effective_raw_capture_keep(override: str | Path | None = None) -> tuple[int, str]:
    return _effective_nonnegative_int("raw_capture_keep", "RAW_CAPTURE_KEEP",
                                      override=override)


def set_capture_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save `raw_capture_keep`, the one key in `_CAPTURE_KEYS` today --
    same shape as `set_asr_override`, kept as a separate function because this group is
    not an ASR setting (see the module docstring)."""
    unknown = set(kwargs) - set(_CAPTURE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json capture key: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    if "raw_capture_keep" in kwargs:
        raw_capture_keep = kwargs["raw_capture_keep"]
        if isinstance(raw_capture_keep, bool) or not isinstance(raw_capture_keep, int) \
                or raw_capture_keep < 0:
            raise ValueError("raw_capture_keep must be a non-negative integer")
        values["raw_capture_keep"] = raw_capture_keep
    if not values:
        return True
    return save(values, override)


def clear_capture_override(*keys: str, override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says for the given capture keys (the one there is,
    if none given)."""
    unknown = set(keys) - set(_CAPTURE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json capture key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _CAPTURE_KEYS, override)


# ------------------------------------------------------------------ pasting
def effective_remote_clipboard_delay(
    override: str | Path | None = None,
) -> tuple[int, str]:
    """Milliseconds between the clipboard write and Ctrl+V in a Remote Desktop window."""
    value, source = _effective_nonnegative_int(
        "remote_clipboard_delay", "REMOTE_CLIPBOARD_DELAY", override=override)
    if source == SETTINGS_SOURCE and value > MAX_REMOTE_CLIPBOARD_DELAY:
        log.warning("ignoring remote_clipboard_delay=%r in %s: over %d ms",
                    value, path(override), MAX_REMOTE_CLIPBOARD_DELAY)
        return cfg.REMOTE_CLIPBOARD_DELAY, CONFIG_SOURCE
    return value, source


def set_paste_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save `remote_clipboard_delay` -- `set_capture_override`'s shape."""
    unknown = set(kwargs) - set(_PASTE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json paste key: {', '.join(sorted(unknown))}")
    if not kwargs:
        return True
    delay = kwargs["remote_clipboard_delay"]
    if isinstance(delay, bool) or not isinstance(delay, int) \
            or not 0 <= delay <= MAX_REMOTE_CLIPBOARD_DELAY:
        raise ValueError("remote_clipboard_delay must be a whole number of milliseconds "
                         f"from 0 to {MAX_REMOTE_CLIPBOARD_DELAY}")
    return save({"remote_clipboard_delay": delay}, override)


# ------------------------------------------------------------------ model lifetime
def effective_model_policy(override: str | Path | None = None) -> tuple[str, str]:
    """How long the model stays in VRAM: "always"/"cached"/"per_dictation".

    Read fresh by app.py -- on every dictation and on every idle-watchdog tick -- so a
    change here applies without a restart. The one thing it cannot undo retroactively is
    "always"'s preload: by the time the file is edited, startup has either loaded the
    model or it has not.
    """
    return _effective_str("model_policy", "MODEL_POLICY",
                          valid=VALID_MODEL_POLICIES, override=override)


def effective_model_idle_min(override: str | Path | None = None) -> tuple[float, str]:
    """Idle minutes before "cached" drops the model. Positive, and 0 is rejected rather
    than read as "unload immediately" -- that is exactly what `per_dictation` already
    says, and a policy spelled as a number nobody would recognise is the magic-number
    mistake `batch_mode` was invented to undo (see the module docstring)."""
    return _effective_positive_number("model_idle_min", "MODEL_IDLE_MIN",
                                      integer=False, override=override)


def effective_gigaam_policy(override: str | Path | None = None) -> tuple[str, str]:
    """How long the GigaAM model stays in RAM: "always"/"cached"/"per_dictation".

    The same three values and the same watchdog as `effective_model_policy`, on a key of
    its own -- see config.py's GIGAAM_POLICY for why its default is "always" where
    Whisper's is "cached", and why that one is a correctness call rather than a taste.
    """
    return _effective_str("gigaam_policy", "GIGAAM_POLICY",
                          valid=VALID_MODEL_POLICIES, override=override)


def effective_gigaam_idle_min(override: str | Path | None = None) -> tuple[float, str]:
    """Idle minutes before `gigaam_policy = "cached"` drops the GigaAM model. Positive,
    and 0 rejected, for the reason `effective_model_idle_min` gives."""
    return _effective_positive_number("gigaam_idle_min", "GIGAAM_IDLE_MIN",
                                      integer=False, override=override)


# Which lifetime pair belongs to which engine. A lookup rather than an `if name ==
# WHISPER`, so that adding an engine is a decision taken here rather than a default
# inherited silently -- `test_settings_engines.py` asserts every `engines.NAMES` member
# is a key, which is what turns "forgot to think about it" into a failing test.
_LIFETIME_ACCESSORS: dict[str, tuple[Any, Any]] = {
    engines.WHISPER: (effective_model_policy, effective_model_idle_min),
    engines.GIGAAM: (effective_gigaam_policy, effective_gigaam_idle_min),
}


def effective_engine_lifetime(
    name: str, override: str | Path | None = None,
) -> tuple[str, str, float, str]:
    """`(policy, policy source, idle minutes, idle source)` for one engine's model.

    The one place that knows which keys govern which engine, so `app.py`'s watchdog,
    `ptt doctor` and `ptt devices` cannot describe the same machine differently. Raises
    `KeyError` for an engine this build does not know -- every caller iterates a set that
    `effective_engines` has already filtered down to `engines.NAMES`, so an unknown name
    here means the registry and this table have drifted apart, which is a bug to see
    rather than a default to fall back on.
    """
    policy_of, idle_of = _LIFETIME_ACCESSORS[name]
    policy, policy_source = policy_of(override)
    idle_min, idle_source = idle_of(override)
    return policy, policy_source, idle_min, idle_source


def set_model_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save any of the model-lifetime keys, in one write. A separate
    function from `set_asr_override` for the reason `_MODEL_KEYS` gives: these decide
    when a model is resident, not how it decodes.

    The two engines' pairs are validated by the same loop rather than by two copies of
    it: they mean the same thing about different models, so a rule that held for one and
    not the other would be a bug, not a feature.
    """
    unknown = set(kwargs) - set(_MODEL_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json model key: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    for key in ("model_policy", "gigaam_policy"):
        if key in kwargs:
            policy = str(kwargs[key]).strip()
            if policy not in VALID_MODEL_POLICIES:
                raise ValueError(
                    f"{key} must be one of {', '.join(VALID_MODEL_POLICIES)}, "
                    f"not {kwargs[key]!r}"
                )
            values[key] = policy
    for key in ("model_idle_min", "gigaam_idle_min"):
        if key in kwargs:
            idle_min = kwargs[key]
            if isinstance(idle_min, bool) \
                    or not isinstance(idle_min, (int, float)) or idle_min <= 0:
                raise ValueError(f"{key} must be a positive number of minutes")
            values[key] = idle_min
    if not values:
        return True
    return save(values, override)


def clear_model_override(*keys: str, override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says for the given model-lifetime keys (both if
    none given)."""
    unknown = set(keys) - set(_MODEL_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json model key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _MODEL_KEYS, override)


# ------------------------------------------------------------------ experimental cleanup
def effective_llm_model(override: str | Path | None = None) -> tuple[str | None, str]:
    """Which .gguf the Cleanup tab should load, or (None, "unconfigured").

    Unlike every other accessor here there is no config.py fallback -- see `_LLM_KEYS`.
    Callers must treat None as a normal state and say so, not raise.
    """
    value = load(override).get("llm_model")
    if isinstance(value, str) and value.strip():
        return value.strip(), SETTINGS_SOURCE
    if value is not None:
        log.warning("ignoring llm_model=%r in %s: not a non-empty string",
                    value, path(override))
    return None, "unconfigured"


def effective_llm_models_dir(override: str | Path | None = None) -> tuple[str, str]:
    """Where the .gguf files live. Overridable because a machine that already downloaded
    tens of gigabytes elsewhere should not have to copy them next to the Whisper model."""
    return _effective_str("llm_models_dir", "LLM_MODELS_DIR", override=override)


def effective_llamacpp_dir(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("llamacpp_dir", "LLAMACPP_DIR", override=override)


def set_llm_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save the experimental-cleanup keys. Separate from the ASR family for
    the reason `_LLM_KEYS` gives: nothing on the dictation path reads these."""
    unknown = set(kwargs) - set(_LLM_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json cleanup key: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    for key in _LLM_KEYS:
        if key not in kwargs:
            continue
        value = kwargs[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string")
        values[key] = value.strip()
    if not values:
        return True
    return save(values, override)


def clear_llm_override(*keys: str, override: str | Path | None = None) -> bool:
    unknown = set(keys) - set(_LLM_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json cleanup key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _LLM_KEYS, override)


# ------------------------------------------------------------------ update check
def effective_update_check(override: str | Path | None = None) -> tuple[bool, str]:
    """Whether to ask GitHub about newer releases at all.

    Read fresh by the update watchdog on every tick, so switching it off stops the next
    check without a restart -- and switching it on starts checking again without one
    either. Off means off: nothing in updater.py is called, so no request leaves the
    machine.
    """
    return _effective_bool("update_check", "UPDATE_CHECK", override=override)


def effective_update_check_hours(override: str | Path | None = None) -> tuple[float, str]:
    """Hours between checks. Positive; 0 is rejected rather than read as "every tick",
    because "never" is what `update_check = false` already says, and a rate limit shared
    with everything else on the IP is not a thing to spend on a magic number (see
    config.py's UPDATE_CHECK_HOURS)."""
    return _effective_positive_number("update_check_hours", "UPDATE_CHECK_HOURS",
                                      integer=False, override=override)


def set_update_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save `update_check`/`update_check_hours`, in one write. Same
    write-strictly / read-tolerantly split as every other group here."""
    unknown = set(kwargs) - set(_UPDATE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json update key: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    if "update_check" in kwargs:
        update_check = kwargs["update_check"]
        if not isinstance(update_check, bool):
            raise ValueError("update_check must be true or false")
        values["update_check"] = update_check
    if "update_check_hours" in kwargs:
        hours = kwargs["update_check_hours"]
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
            raise ValueError("update_check_hours must be a positive number of hours")
        values["update_check_hours"] = hours
    if not values:
        return True
    return save(values, override)


def clear_update_override(*keys: str, override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says for the given update keys (both if none
    given)."""
    unknown = set(keys) - set(_UPDATE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json update key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _UPDATE_KEYS, override)


# ------------------------------------------------------------------ engines
def _effective_engine_list(override: str | Path | None = None) -> tuple[list[str], str]:
    """The engine set: which recognisers every dictation is fed to, in order.

    Read tolerantly like everything else here, but with one extra step worth naming: an
    *unknown* name is dropped and logged rather than failing the whole key, because the
    likeliest way to meet one is a settings.json written by a newer build and read by an
    older one, and losing one engine there is a much better outcome than losing the
    microphone-and-everything-else fallback to config.py. If dropping leaves nothing, the
    config.py default wins -- an empty engine set would mean a dictation that decodes
    with nothing at all.

    Duplicates are collapsed, order preserved: the first entry is the engine the app's
    worker thread runs, so order is meaningful and a `sorted()` here would quietly
    change which engine holds the thread.
    """
    value = load(override).get("asr_engines")
    if value is not None:
        if isinstance(value, list) and all(isinstance(n, str) for n in value):
            seen: list[str] = []
            for name in (n.strip() for n in value):
                if not engines.is_known(name):
                    log.warning("ignoring unknown engine %r in %s; known: %s",
                                name, path(override), ", ".join(engines.NAMES))
                    continue
                if name not in seen:
                    seen.append(name)
            if seen:
                return seen, SETTINGS_SOURCE
            log.warning("ignoring asr_engines=%r in %s: no usable engine left in it",
                        value, path(override))
        else:
            log.warning("ignoring asr_engines=%r in %s: not a list of engine names",
                        value, path(override))
    return list(cfg.ASR_ENGINES), CONFIG_SOURCE


def effective_engines(override: str | Path | None = None) -> tuple[list[str], str]:
    return _effective_engine_list(override)


def effective_paste_engine(override: str | Path | None = None) -> tuple[str, str]:
    """Which engine's transcript is actually pasted.

    Cross-checked against the engine set rather than validated on its own: a
    `paste_engine` naming an engine that is not being run would leave the app with
    nothing to paste, so it degrades to the set's first member and says so. That check
    is here, on the *read* side, and not only in `set_engine_override`, because the two
    keys can be edited by hand one at a time and the file is allowed to be briefly
    inconsistent -- what must never happen is the app resolving the inconsistency
    silently.
    """
    running, _source = effective_engines(override)
    value, source = _effective_str("paste_engine", "PASTE_ENGINE",
                                   valid=engines.NAMES, override=override)
    if value in running:
        return value, source
    log.warning("paste_engine=%r is not in asr_engines=%s; pasting %r instead",
                value, ", ".join(running), running[0])
    return running[0], source


def effective_gigaam_model_dir(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_str("gigaam_model_dir", "GIGAAM_DIR", override=override)


def effective_gigaam_threads(override: str | Path | None = None) -> tuple[int, str]:
    """onnxruntime's `intra_op_num_threads`; 0 means "decide from the machine".

    Non-negative rather than positive, which is the same distinction `speech_pad_ms`
    draws: 0 is a real answer here ("let gigaam.py use min(8, cpu_count)"), not "unset".
    """
    return _effective_nonnegative_int("gigaam_threads", "GIGAAM_THREADS",
                                      override=override)


def set_engine_override(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save whichever of the four engine keys are passed, in one write.

    Strict on the write side, like every other `set_*` here. Two checks are specific to
    this group:

    * **The pair has to be consistent after the write, not just inside it.** Passing only
      `paste_engine` is checked against whatever `asr_engines` is already on file, and
      passing only `asr_engines` is checked against the `paste_engine` already on file --
      so neither key can be saved into a state where the app would have to guess. The
      chooser always sends both, but a caller need not.
    * **Two engines on one device is a warning, never a refusal.** It is a legitimate
      thing to ask for (comparing two GPU models), it just stops being free: they
      serialise on the device instead of overlapping. See `engines.devices`.
    """
    unknown = set(kwargs) - set(_ENGINE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json engine key: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    if "asr_engines" in kwargs:
        names = kwargs["asr_engines"]
        if isinstance(names, str) or not isinstance(names, (list, tuple)):
            raise ValueError("asr_engines must be a list of engine names")
        cleaned: list[str] = []
        for name in names:
            if not isinstance(name, str) or not engines.is_known(name.strip()):
                raise ValueError(
                    f"not a known engine: {name!r}; known: {', '.join(engines.NAMES)}")
            if name.strip() not in cleaned:
                cleaned.append(name.strip())
        if not cleaned:
            raise ValueError("asr_engines must name at least one engine")
        values["asr_engines"] = cleaned
    if "paste_engine" in kwargs:
        paste = str(kwargs["paste_engine"]).strip()
        if not engines.is_known(paste):
            raise ValueError(
                f"not a known engine: {paste!r}; known: {', '.join(engines.NAMES)}")
        values["paste_engine"] = paste
    if "gigaam_model_dir" in kwargs:
        directory = str(kwargs["gigaam_model_dir"]).strip()
        if not directory:
            raise ValueError("gigaam_model_dir must be a non-empty path")
        values["gigaam_model_dir"] = directory
    if "gigaam_threads" in kwargs:
        threads = kwargs["gigaam_threads"]
        if isinstance(threads, bool) or not isinstance(threads, int) or threads < 0:
            raise ValueError(
                "gigaam_threads must be a non-negative integer (0 = decide from the "
                "machine)")
        values["gigaam_threads"] = threads
    if not values:
        return True
    # The consistency check, against the state the file would be left in -- what is being
    # written, falling back to what is already effective for whichever half was not.
    running = values.get("asr_engines") or effective_engines(override)[0]
    paste = values.get("paste_engine")
    if paste is None:
        paste = _effective_str("paste_engine", "PASTE_ENGINE",
                               valid=engines.NAMES, override=override)[0]
    if paste not in running:
        raise ValueError(
            f"paste_engine {paste!r} is not in asr_engines ({', '.join(running)}): the "
            "engine whose text is pasted has to be one of the engines that run"
        )
    shared = {device: names for device, names in engines.devices(running).items()
              if len(names) > 1}
    for device, names in shared.items():
        log.warning("%s all run on the %s: they will not overlap, they will add up",
                    " and ".join(names), device)
    return save(values, override)


def clear_engine_override(*keys: str, override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says for the given engine keys (all four if none
    given)."""
    unknown = set(keys) - set(_ENGINE_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json engine key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _ENGINE_KEYS, override)


# ------------------------------------------------------------------ hotkeys
def _effective_hotkey(key: str, cfg_name: str,
                      override: str | Path | None = None) -> tuple[str, str]:
    """Same shape as `_effective_str`, but "valid" here means "parses as a chord" rather
    than "is one of a fixed list" -- there is no closed set of hotkey specs the way there
    is for compute_type or batch_mode."""
    data = load(override)
    value = data.get(key)
    legacy = _LEGACY_HOTKEY_KEYS.get(key)
    if value is None and legacy is not None and data.get(legacy) is not None:
        log.info("%s is not set in %s; using the retired %s instead",
                 key, path(override), legacy)
        value = data.get(legacy)
    if isinstance(value, str) and value.strip():
        candidate = value.strip()
        try:
            hk.parse_chord(candidate)
        except ValueError as exc:
            log.warning("ignoring %s=%r in %s: %s", key, value, path(override), exc)
        else:
            return candidate, SETTINGS_SOURCE
    elif value is not None:
        log.warning("ignoring %s=%r in %s: not a non-empty string",
                    key, value, path(override))
    return getattr(cfg, cfg_name), CONFIG_SOURCE


def effective_hotkey_rec(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_hotkey("hotkey_rec", "HOTKEY_REC", override)


def effective_hotkey_review(override: str | Path | None = None) -> tuple[str, str]:
    return _effective_hotkey("hotkey_review", "HOTKEY_REVIEW", override)


def set_hotkeys(override: str | Path | None = None, **kwargs: Any) -> bool:
    """Validate and save whichever of hotkey_rec/hotkey_review are passed, in one write.
    View-and-restart only: nothing here touches the live keyboard hook, which app.py
    builds once at startup from these same two `effective_hotkey_*()` accessors -- see
    the module docstring and CLAUDE.md for why live re-registration is separate, open
    work.

    Each provided spec must parse via `hotkeys.parse_chord`, exactly like an invalid
    compute_type is rejected in `set_asr_override`. On top of that, the two *resulting*
    effective hotkeys (the one being changed here, plus whichever of the other one is
    not) must not collide: two chords are compared as parsed `Chord` objects, not as raw
    strings, so "Ctrl+Alt+M" and "Alt+Ctrl+M" collide (same Chord) while "F1" and
    "Ctrl+Alt+F1" do not (HOTKEY_REC's own documented exception -- a chord on the same key
    as HOTKEY_REC intentionally wins over dictation when its modifiers are held).
    """
    unknown = set(kwargs) - set(_HOTKEY_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json hotkey key: {', '.join(sorted(unknown))}")

    accessors = {
        "hotkey_rec": effective_hotkey_rec,
        "hotkey_review": effective_hotkey_review,
    }

    values: dict[str, Any] = {}
    resulting_chords: dict[str, hk.Chord] = {}
    for key in _HOTKEY_KEYS:
        if key in kwargs:
            spec = str(kwargs[key]).strip()
            if not spec:
                raise ValueError(f"{key} must not be empty")
            try:
                chord = hk.parse_chord(spec)
            except ValueError as exc:
                raise ValueError(f"{key}: {exc}") from exc
            values[key] = spec
            resulting_chords[key] = chord
        else:
            current, _source = accessors[key](override)
            resulting_chords[key] = hk.parse_chord(current)

    seen: dict[hk.Chord, str] = {}
    for key in _HOTKEY_KEYS:
        chord = resulting_chords[key]
        clash = seen.get(chord)
        if clash is not None:
            raise ValueError(f"{key} and {clash} would both be bound to the same chord")
        seen[chord] = key

    if not values:
        return True
    return save(values, override)


def clear_hotkeys(*keys: str, override: str | Path | None = None) -> bool:
    """Go back to whatever config.py says for the given hotkey keys (both if none
    given)."""
    unknown = set(keys) - set(_HOTKEY_KEYS)
    if unknown:
        raise ValueError(f"not a settings.json hotkey key: {', '.join(sorted(unknown))}")
    return _clear_keys(keys or _HOTKEY_KEYS, override)
