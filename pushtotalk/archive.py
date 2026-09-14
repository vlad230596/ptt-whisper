"""Archiving each utterance as exactly two files -- `<stamp>.mp3` and `<stamp>.json` --
and reading that archive back for the review window (`ptt review`,
`pushtotalk/review.py`), `ptt fix` and the F2 rating flow.

mp3 is encoded in-process with PyAV, which faster-whisper already depends on and which
bundles the FFmpeg libraries -- there is no external ffmpeg.exe in this program's path
any more. Measured 3.2 KB per second of 16 kHz mono audio at q:a 4. `decode_mp3` is its
exact inverse, added when the review window needed to replay and re-transcribe archived
audio.

**The record is the other file, and it is the whole format now** -- see the block comment
above `SCHEMA` for its shape and `append_decode` for the contract a sweep depends on.
Until 2026-08-24 an utterance grew up to five more files beside the mp3 (`.txt`,
`.raw.txt`, `.meta.json`, `.fixed.txt`, `.rating.txt`), one per thing anybody wanted to
record about it, and adding the ASR settings that produced a decode (BACKLOG item 18)
would have made it six -- while still answering "which settings produced *this* text?"
only for the single most recent decode. The record replaces all of them, and keeps every
decode ever run against the recording, grouped by the settings that produced it.

**The legacy sidecars are still read, and are never written or deleted.** 160 entries
predate the record; `legacy_record()` reconstructs one from whatever of their files are
on disk, `migrate()` (`ptt migrate-archive`) writes those records out in bulk, and every
write path here rebuilds a missing record the same way before touching it, so a legacy
entry migrates itself the first time anything rates or corrects it. Reading falls back to
the sidecars per field (`entry_text`, `entry_correction`, `read_rating`, `read_meta`), so
an entry that has not been migrated behaves exactly like one that has.

`verdict()` is still BACKLOG.md item 6's scheme, only over the record's `correction`
field rather than a `.fixed.txt`: no correction means not reviewed, one identical to the
transcript means confirmed correct, a differing one means a recorded correction.
`confirm_correct`/`write_correction` remain the only two ways it is written, so `ptt fix`,
the review window and F2 cannot drift apart; `set_winner` is a front door over those two
that also records *which* answer the kept text was taken from (schema 4's `winner_from` --
see the SCHEMA comment, and `set_correction` for the one place stale provenance is
cleared). Everything tolerant here (`read_record`,
`read_meta`, `read_rating`) returns None rather than raising on a missing or corrupt
file: these only ever held a preference, unlike a decode result, which `append_decode`
will raise about rather than lose.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Literal

import av
import numpy as np

log = logging.getLogger(__name__)

MP3_QUALITY = 4  # libmp3lame VBR quality, same as the old `-q:a 4`

# The tokens write_rating() accepts and read_rating() returns -- English internal state,
# Russian-facing labels are review.py's RATING_BUTTONS. Same split as Verdict below.
Rating = Literal["ideal", "normal", "bad"]
VALID_RATINGS: tuple[str, ...] = ("ideal", "normal", "bad")


def encode_mp3(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    """Write float32 mono `samples` to `path` as mp3."""
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mp3", rate=sample_rate)
        # add_stream defaults to stereo; the encoder must match the frame we feed it.
        # Sample format conversion (s16 -> the encoder's planar format) and mp3's fixed
        # 1152-sample framing are both handled inside PyAV's encode().
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = sample_rate
        frame.pts = 0
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


def decode_mp3(path: Path, target_rate: int) -> np.ndarray:
    """The inverse of `encode_mp3`: `path` decoded to float32 mono at `target_rate`.

    Mirrors `recorder._resample`'s PyAV incantation -- decode through PyAV, resample
    through swresample (`av.AudioResampler`) to the target rate, flushing it at the end
    the same way a live capture's resample does. Used by the review window to replay a
    recording and to re-transcribe it with different settings.
    """
    resampler = av.AudioResampler(format="flt", layout="mono", rate=target_rate)
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
    for out in resampler.resample(None):
        chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def _write_wav_f32(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    """WAV with a `pcm_f32le` stream, not `encode_mp3`'s int16-then-mp3 path: the whole
    point of every caller of this is a lossless counterpart to the archived (lossy) mp3,
    so quantising it the same way would defeat the purpose. PyAV supports `pcm_f32le` in a
    WAV container directly (checked on this machine's PyAV before this was written), which
    also makes the result directly listenable/inspectable, unlike a bare `.npy` dump.
    Verified bit-identical round-trip: writing random float32 samples and decoding them
    back (no resampler needed -- same rate in, same rate out) returns the exact same
    array. Raises on failure; callers that must never raise (see `write_raw_capture`)
    wrap this themselves.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w", format="wav") as container:
        stream = container.add_stream("pcm_f32le", rate=sample_rate)
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(samples, dtype=np.float32).reshape(1, -1),
            format="flt", layout="mono",
        )
        frame.sample_rate = sample_rate
        frame.pts = 0
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


def _read_wav_f32(path: Path) -> np.ndarray:
    """The inverse of `_write_wav_f32`, with no resampling (the file is always written
    at the rate it is later read at, so there is nothing for a resampler to do -- and
    skipping it is what keeps the round-trip exact). Raises like any ordinary file read:
    every caller of this is a deliberate debug lookup, not a sidecar that may legitimately
    not exist yet."""
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        for frame in container.decode(stream):
            chunks.append(frame.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


# ------------------------------------------------------------------ raw capture ring
# `<dir>/<stem>.raw.wav` -- the exact float32 samples handed to `Engine.transcribe()` for
# `stem`, most recent `keep` recordings only. See config.py's `RAW_CAPTURE_DIR`/
# `RAW_CAPTURE_KEEP` and CLAUDE.md's "audio_source / raw_capture_keep" decision for why
# this exists (BACKLOG item 21): telling apart a lossy mp3 round-trip from a genuinely
# nondeterministic GPU decode needs the *exact* bytes the model saw, and keyed by `stem`
# it can be matched back to that same recording's independently mp3-encoded
# dataset/<stem>.json entry -- a real matched raw/mp3 pair, for free, on every dictation
# with `keep > 0`.
_RAW_CAPTURE_SUFFIX = ".raw.wav"


def _raw_capture_path(dir_path: Path, stem: str) -> Path:
    return Path(dir_path) / f"{stem}{_RAW_CAPTURE_SUFFIX}"


def _ring_sort_key(path: Path) -> tuple[float, float, int]:
    """How "newest" is decided inside a raw-capture ring. Ascending, so `reverse=True`
    puts the newest first.

    The stem's own embedded timestamp (`_parse_timestamp`, the same regex `list_entries`
    sorts the dataset by) rather than the file's mtime, so every reader and the pruner
    agree on the order even if an mtime were touched by something else (a backup, a copy).
    A name that does not match the expected shape sorts *last*, by mtime, rather than
    crashing whatever is doing the sorting.

    **The trailing sequence number is part of the key, and it is not decoration.**
    `app.py`'s stems are `ptt_<date>_<time>_<seq>` and the `<seq>` exists for exactly one
    reason -- `_next_seq`'s docstring says it: to keep two recordings inside the same
    second apart. `_parse_timestamp` resolves to whole seconds and discards it, so without
    this the order of two same-second files was whatever `glob` happened to return, and
    "newest" was undefined precisely where the stem carries the answer. In life that is
    two dictations a second apart; the reason it is worth fixing is that the pruner then
    deletes an arbitrary one of them, which for `FAILED_CAPTURE_DIR` could be the very
    recording somebody is about to run `ptt recover` on.
    """
    stem = path.name[: -len(_RAW_CAPTURE_SUFFIX)]
    timestamp = _parse_timestamp(stem)
    if timestamp is None:
        return (0.0, _mtime(path), 0)
    tail = stem.rsplit("_", 1)[-1]
    return (1.0, timestamp.timestamp(), int(tail) if tail.isdigit() else 0)


def _prune_raw_captures(dir_path: Path, keep: int) -> None:
    """Keep only the newest `keep` files in the ring, oldest deleted first. Newest is
    `_ring_sort_key`'s answer -- see it for why the sequence number is in there."""
    files = sorted(dir_path.glob(f"*{_RAW_CAPTURE_SUFFIX}"), key=_ring_sort_key,
                   reverse=True)
    for stale in files[keep:]:
        with contextlib.suppress(OSError):
            stale.unlink()


def write_raw_capture(
    dir_path: Path, stem: str, samples: np.ndarray, sample_rate: int, keep: int,
) -> Path | None:
    """Write `stem`'s exact float32 capture into the raw-capture ring at `dir_path`, then
    prune the ring down to the newest `keep` files. Returns the path written, or None if
    `keep <= 0` (nothing is written at all -- opting out of this costs nothing on disk)
    or the write failed.

    Called unconditionally, before transcription -- see app.py's `_transcribe()` -- so a
    raw capture exists even for a dictation that ultimately looks like silence and gets no
    dataset entry at all. Never raises, same reasoning as `store()` below: a debug
    convenience must not be able to break a live dictation.
    """
    if keep <= 0:
        return None
    dir_path = Path(dir_path)
    path = _raw_capture_path(dir_path, stem)
    try:
        _write_wav_f32(path, samples, sample_rate)
        _prune_raw_captures(dir_path, keep)
        log.info("raw capture written: %s (keep=%d)", path, keep)
        return path
    except Exception:
        log.exception("writing raw capture %s failed", path)
        return None


def raw_capture_path_if_exists(dir_path: Path, stem: str) -> Path | None:
    """`stem`'s file in the raw-capture ring at `dir_path`, or None if there is not one.

    The non-raising counterpart to `read_raw_capture`'s "deliberate lookup" contract
    (that one raises on a miss, the same way `_read_wav_f32` does) -- this one exists for
    a caller that has to *decide whether to offer the option at all* before ever trying to
    read it, which is a legitimate "maybe it's there" question rather than a bug if it
    isn't. `read_raw_capture(dir_path, stem)` is still the way to actually read the bytes;
    this only answers whether that call would succeed.
    """
    path = _raw_capture_path(Path(dir_path), stem)
    return path if path.is_file() else None


def list_raw_captures(dir_path: Path) -> list[str]:
    """The stems in the ring at `dir_path`, newest first. Empty if there is no such
    directory -- a ring nothing has ever been written to is "nothing kept", not an error,
    the same tolerance `list_entries` extends to an empty `dataset/`.

    `_ring_sort_key`, the same key `_prune_raw_captures` uses, so "newest" means the same
    thing to a reader as it does to the pruner -- `ptt recover` decoding a different file
    from the one the ring considers newest would be a small and thoroughly confusing bug.
    """
    dir_path = Path(dir_path)
    if not dir_path.is_dir():
        return []
    files = sorted(dir_path.glob(f"*{_RAW_CAPTURE_SUFFIX}"), key=_ring_sort_key,
                   reverse=True)
    return [path.name[: -len(_RAW_CAPTURE_SUFFIX)] for path in files]


def read_raw_capture(dir_path: Path, stem: str | None = None) -> np.ndarray:
    """The inverse of `write_raw_capture`: `stem`'s file in the ring at `dir_path`, or --
    when `stem` is None -- the newest file currently in the ring. Raises like any ordinary
    file read (including when the ring is empty), the same deliberate-lookup contract
    `_read_wav_f32` documents.
    """
    dir_path = Path(dir_path)
    if stem is None:
        candidates = sorted(dir_path.glob(f"*{_RAW_CAPTURE_SUFFIX}"), key=_ring_sort_key,
                            reverse=True)
        if not candidates:
            raise FileNotFoundError(f"no raw captures in {dir_path}")
        path = candidates[0]
    else:
        path = _raw_capture_path(dir_path, stem)
    return _read_wav_f32(path)


def mp3_roundtrip(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """`samples` after an mp3 encode+decode -- what `audio_source="mp3"` (the new default,
    see config.py's `AUDIO_SOURCE`) feeds the model instead of the untouched capture.

    Reuses `encode_mp3`/`decode_mp3` back-to-back through a temp file rather than
    reimplementing the codec path: those two are already the tested, trusted way this
    project round-trips audio through mp3 (it is exactly what `dataset/<stem>.mp3` itself
    goes through), and a temp file is the simplest way to chain them -- both are
    path-based today, and an in-memory buffer would be new, unverified ground for
    something that would then run on every single dictation. Cleans up the temp file
    unconditionally.
    """
    handle, temp_name = tempfile.mkstemp(suffix=".mp3")
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        encode_mp3(temp_path, samples, sample_rate)
        return decode_mp3(temp_path, sample_rate)
    finally:
        with contextlib.suppress(OSError):
            temp_path.unlink()


# ------------------------------------------------------------------ the per-utterance record
# One JSON per recording, next to the .mp3 -- `dataset/ptt_<stamp>.json`. It replaces the
# pile of sidecars this module used to write (`.txt`, `.raw.txt`, `.meta.json`,
# `.fixed.txt`, `.rating.txt`): a newly archived recording is now exactly two files, the
# audio and this. The old files are still *read* (see `legacy_record` below) because 160
# entries were archived before this existed and none of them may be lost; nothing writes
# them any more except `ptt fix`'s editor scratch file, which is a deliberate exception
# documented in cli.py.
#
# Shape, schema 2:
#
#     {"schema": 2, "stem": ..., "recorded_at": ..., "duration_s": ...,
#      "rating": null, "correction": null,
#      "runs": [{"preset": ... | null,
#                "settings": {...} | null,
#                "attempts": [{"at": ..., "source": "live"|"sweep"|"review",
#                              "repeat": 0, "text": ..., "raw_text": ...,
#                              "asr_ms": ...}]}]}
#
# The record is append-only, and that is the point of the whole format: a sweep decodes
# the same recording under many settings for hours and appends every result here, so a
# later decode never overwrites an earlier one, and `settings` records what was
# *actually* in effect for that particular decode rather than what was requested. A null
# `settings` means genuinely unknown -- only migrated historical entries have one, and it
# stays visibly null rather than being back-filled from today's settings.json, which is
# the exact guesswork BACKLOG item 18 asked to end.
#
# **Schema 2 groups; schema 1 repeated.** Until 2026-08-25 the record held one flat
# `decodes` list and every element carried its own full `settings` block -- so decoding
# one recording eight times under the same preset wrote that same ~14-key dict eight
# times, and the interesting part of the file (which repeat produced which text) was
# buried in it. Schema 2 keeps exactly the same information and writes the settings once:
# a *run* is one (preset, settings) pair, and its `attempts` are the individual decodes
# under it. Repeating a decode with settings that are already on file therefore adds one
# `attempts` row and nothing else.
#
# The grouping is storage only. A *decode* is still the unit every caller works in --
# `make_decode()` builds one flat dict and `append_decode()` folds it into the right run;
# `iter_decodes()` unfolds them back, each with its run's `preset`/`settings` merged in,
# so a reader never has to know which schema the file on disk was written in.
# Schema 3 (2026-09-13) adds one top-level list, `companions`: what a *second*
# recogniser made of this same recording, when the engine set had one (see engines.py).
# Purely additive -- no existing field changed meaning and no existing reader of `runs`
# had to learn anything -- which is the whole reason it is a list of its own rather than
# `runs` gaining an `engine` field. Two arguments decided that:
#
# * A run's `settings` block *is* `asr.Engine.effective_options()`. Another engine's
#   options are a different set of keys entirely, so a run claiming to be one would
#   mislead every reader that assumes Whisper's: `varying_keys`, the review window's
#   "Settings that differ here" column, `tools/sweep.py`'s `already_done`. Each of those
#   would have had to grow an engine filter, and each of them forgetting to would be a
#   quiet wrong answer rather than a loud one.
# * The grouping `runs` exists for buys a companion nothing. It is there so that eight
#   repeats of one preset do not write the same fourteen-key settings dict eight times --
#   and GigaAM, the engine this was built for, has *no decoding parameters at all*
#   (greedy RNN-T: no beam, no temperature, no hotwords). A flat list is the honest
#   shape for something with nothing to group by.
#
# This is also the distinction `external.py` draws, and it still holds: a transcript
# *benchmarked* from outside stays a file in logs/external/, because backfilling hundreds
# of the owner's records is not undoable. A companion here is different in kind -- this
# app produced it, for this dictation, at the moment the record was created.
#
# Schema 4 (2026-09-14) adds one top-level key, `winner_from`: *which answer* the kept
# text was taken from. The text itself is not new and does not move -- it is still
# `correction`, still written only by `confirm_correct`/`write_correction`, still what
# `verdict` reads and what `ptt fix` edits. What the record could not answer before is
# where that text came from, and the owner's own framing is why it is worth a key: "я
# редактирую какой-то из вариантов... раз я полез его редактировать, то определения не
# буду делать хуже" -- the kept answer is essentially always one of the answers already on
# file (a Whisper decode, or a companion engine's transcript), taken as-is or taken and
# then edited by hand. So the record names it:
#
#     "winner_from": null
#                  | {"kind": "decode",    "at": "<the decode's own `at`>"}
#                  | {"kind": "companion", "engine": "<name>", "at": "<its own `at`>"}
#
# Additive exactly the way `companions` was: no existing field changed meaning and no
# existing reader had to learn anything. `at` is the identity because `make_decode` and
# `make_companion` already stamp a microsecond timestamp on every answer and
# `review.decode_index_at` already resolves a decode by it -- an index would be invalidated
# by the next append, and the text itself would be ambiguous the moment two answers agreed.
#
# **null means "nothing recorded", and that covers two different things on purpose**: every
# record written before this existed, and a genuinely hand-typed correction that did not
# come from any answer on file. Both are honestly "no origin", and the window says
# "unknown" rather than guessing.
#
# **What is deliberately not stored: how much of the answer was edited.** Both texts are
# already here -- the origin answer and the kept text -- so the counts are a pure function
# of two strings and are recomputed on read (`textdiff.edit_counts`). A stored number can
# drift from the texts it describes; a derived one cannot.
SCHEMA = 4

VALID_SOURCES: tuple[str, ...] = ("live", "sweep", "review")

# What bytes a `source="review"` decode was actually handed: the archived (once-lossy)
# mp3, or the true lossless raw-capture-ring file for the same stem, when one still exists
# (see `raw_capture_path_if_exists` / config.py's `RAW_CAPTURE_KEEP` -- most stems have no
# raw capture left, since the ring keeps only a few). Deliberately not named
# "audio_source": that word is already `asr.OVERRIDABLE`'s own mp3/raw *preprocessing*
# knob (whether Engine.transcribe() round-trips whatever audio it is given through mp3 one
# more time) -- a completely different question from "which file supplied the audio in the
# first place." None means "not recorded" -- every decode before this existed, and every
# non-review decode (a live dictation is never read back from either file; a sweep always
# reads the archived mp3), leaves this unset rather than guessing "archived_mp3".
VALID_CAPTURE_SOURCES: tuple[str, ...] = ("archived_mp3", "raw_capture")

# Descriptive, not enforced: the keys `app.py` puts in a live decode's `settings`, so a
# sweep and any later reader agree on the spelling. A record with more keys (a future
# option) or fewer (an older writer) is still valid -- nothing validates the contents of
# `settings`, deliberately, or every new ASR option would need a schema bump.
DECODE_SETTINGS_KEYS: tuple[str, ...] = (
    "compute_type", "model_dir", "batch_mode", "batch_above_sec", "batch_size",
    "speech_pad_ms", "hotwords", "multilingual", "condition_on_previous_text",
    "temperature", "language", "vad_filter", "audio_source",
)

# Cross-process serialisation. A sweep may run for hours in its own process while the app
# is live and dictating, and both append to the same file, so an in-process lock is not
# enough on its own -- but it is still needed too, because a file lock held by this
# process does not exclude another *thread* of it.
#
# The file lock is an advisory `O_CREAT|O_EXCL` sentinel next to the record, polled until
# a deadline. On timeout the write goes ahead anyway and says so in the log: the
# alternative is discarding a decode that may represent minutes of GPU time, and the worst
# case of going ahead is a lost *append* (last writer wins), never a corrupt or truncated
# file -- every write is a whole-file temp + os.replace. A sentinel older than
# `_LOCK_STALE_S` is treated as abandoned (a killed sweep) and removed.
_LOCK_TIMEOUT_S = 10.0
_LOCK_STALE_S = 60.0
_LOCK_POLL_S = 0.02
_thread_lock = threading.RLock()

# os.replace onto a path another process happens to have open for reading fails on Windows
# with PermissionError (CPython's open() does not pass FILE_SHARE_DELETE), and a reader is
# deliberately not required to take the lock. Reads are microseconds, so a few short
# retries close that window.
_REPLACE_ATTEMPTS = 8
_REPLACE_RETRY_S = 0.02


def record_path(data_dir: Path, stem: str) -> Path:
    return Path(data_dir) / f"{stem}.json"


def _acquire_file_lock(lock: Path) -> bool:
    deadline = time.monotonic() + _LOCK_TIMEOUT_S
    while True:
        try:
            handle = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pass
        except OSError as exc:
            log.warning("could not create the lock file %s (%s); writing unlocked",
                        lock, exc)
            return False
        else:
            os.close(handle)
            return True
        try:
            age = time.time() - lock.stat().st_mtime
        except OSError:
            age = 0.0
        if age > _LOCK_STALE_S:
            log.warning("removing the stale lock file %s (%.0f s old)", lock, age)
            with contextlib.suppress(OSError):
                lock.unlink()
            continue
        if time.monotonic() >= deadline:
            log.warning("timed out waiting for %s after %.0f s; writing unlocked -- a "
                        "concurrent append may be lost", lock, _LOCK_TIMEOUT_S)
            return False
        time.sleep(_LOCK_POLL_S)


@contextlib.contextmanager
def _record_lock(path: Path) -> Iterator[None]:
    lock = path.parent / (path.name + ".lock")
    with _thread_lock:
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
        held = _acquire_file_lock(lock)
        try:
            yield
        finally:
            if held:
                with contextlib.suppress(OSError):
                    lock.unlink()


def _replace_with_retry(temp_name: str, path: Path) -> None:
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(temp_name, path)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_RETRY_S)


def _write_record(path: Path, record: dict) -> None:
    """Whole-file write through a temp file in the same directory, fsynced before the
    rename -- settings.py's shape, for its reason and one more: an interrupted write here
    must leave the *previous* content intact, because that content may be several
    completed sweep passes.

    What is not fsynced is the directory entry itself; Windows offers no portable way to
    do that from Python. A power cut in the moment between the fsync and the rename can
    therefore still lose the newest append. A killed process cannot.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".rec-",
                                         suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temp_name).unlink()
        raise


def _read_json(path: Path) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def read_record(data_dir: Path, stem: str) -> dict | None:
    """The record for `stem`, or None if there is none or it is unreadable.

    Tolerant on purpose, the same house style as `read_meta`/`read_rating`: a missing
    record is the normal state for every entry archived before this format existed, and a
    corrupt one must degrade the review table rather than break it. The *write* path
    treats corruption differently -- see `_quarantine_corrupt`.
    """
    value = _read_json(record_path(data_dir, stem))
    return upgrade(value) if isinstance(value, dict) else None


def new_record(stem: str, *, duration_s: float | None = None) -> dict:
    """An empty record for `stem`. `recorded_at` comes from the stem itself -- that stamp
    is what the name *is* -- so nothing has to pass it in and a migrated entry gets the
    same value a live one would."""
    timestamp = _parse_timestamp(stem)
    return {
        "schema": SCHEMA,
        "stem": stem,
        "recorded_at": timestamp.isoformat() if timestamp else None,
        "duration_s": duration_s,
        "rating": None,
        "correction": None,
        "winner_from": None,
        "runs": [],
        "companions": [],
    }


def make_decode(
    text: str,
    *,
    raw_text: str | None = None,
    source: str = "live",
    preset: str | None = None,
    repeat: int = 0,
    asr_ms: float | None = None,
    settings: dict | None = None,
    at: str | None = None,
    capture_source: str | None = None,
) -> dict:
    """One element of `decodes`. `raw_text` only means anything when the hallucination
    filter actually changed something, so passing the unfiltered text is fine: it is
    stored as None when it matches `text`, the same "its presence is the signal" rule
    `.raw.txt` had.

    `settings` must be what was *in effect* for this decode, never what was requested;
    None means genuinely unknown (a migrated historical entry).

    `capture_source` is one of `VALID_CAPTURE_SOURCES` or None -- see that constant for
    why it exists and why it is not folded into `settings`. Deliberately an attempt-level
    field, like `raw_text`, not part of what makes two decodes the same *run* (`settings`,
    `preset`): the review window's Run button only ever varies it as a one-off toggle
    alongside a settings change, not as a systematic sweep axis, so folding it into run
    identity was judged not worth the complexity it would add to `_run_key`/`next_repeat`.
    The accepted cost, named rather than hidden: repeating a Run under identical settings
    but a different capture source lands in the same run's `attempts` and shares its
    `repeat` numbering with the other capture source, so "attempt 2 of this run" does not
    by itself say which bytes it decoded -- `capture_source` on the attempt itself is what
    answers that.
    """
    if source not in VALID_SOURCES:
        raise ValueError(
            f"source must be one of {', '.join(VALID_SOURCES)}, not {source!r}")
    if capture_source is not None and capture_source not in VALID_CAPTURE_SOURCES:
        raise ValueError(
            f"capture_source must be one of {', '.join(VALID_CAPTURE_SOURCES)}, "
            f"not {capture_source!r}"
        )
    if raw_text is not None and raw_text.strip() == text.strip():
        raw_text = None
    return {
        "at": at or datetime.now().isoformat(),
        "source": source,
        "preset": preset,
        "repeat": repeat,
        "text": text,
        "raw_text": raw_text,
        "asr_ms": asr_ms,
        "settings": settings,
        "capture_source": capture_source,
    }


# ------------------------------------------------------------------ runs: fold and unfold
# The one place that knows schema 2's grouping. Everything above and below works in flat
# decode dicts (`make_decode`'s shape); these three functions are the only translation.

# Keys of a flat decode that belong to the *run* rather than to the attempt. Two decodes
# agreeing on both are the same run and share one stored `settings` block; anything else
# about them (when, by what, how long it took, what it produced) stays per attempt.
_RUN_KEYS = ("preset", "settings")


def _run_key(preset: Any, settings: Any) -> str:
    """A comparable, order-insensitive identity for one run.

    JSON rather than the dicts themselves because `settings` is nested and holds a
    sequence (`temperature`): `sort_keys` makes key order irrelevant, and the dump turns
    the tuple `effective_options()` reports into the list the file will hold, so a decode
    recorded from a tuple and one re-read from disk fold into the same run instead of
    silently starting a second identical block.
    """
    return json.dumps([preset, settings], sort_keys=True, ensure_ascii=False, default=str)


def _fold_decode(record: dict, decode: dict) -> None:
    """Append one flat decode to `record`, into the run it belongs to.

    Creates the run when its (preset, settings) pair is new. Never reorders or rewrites
    an existing attempt -- `append_decode`'s whole contract -- and never rewrites an
    existing run's `settings`, because by construction they are equal to the incoming
    ones or this would be a different run.
    """
    attempt = {k: v for k, v in decode.items() if k not in _RUN_KEYS}
    key = _run_key(decode.get("preset"), decode.get("settings"))
    for run in record["runs"]:
        if _run_key(run.get("preset"), run.get("settings")) == key:
            run.setdefault("attempts", []).append(attempt)
            return
    record["runs"].append({
        "preset": decode.get("preset"),
        "settings": decode.get("settings"),
        "attempts": [attempt],
    })


def iter_decodes(record: dict | None) -> list[dict]:
    """Every decode in `record` as a flat dict -- `make_decode`'s shape, with the run's
    `preset`/`settings` merged back into each one.

    This is what every reader outside this section uses, so nothing else has to know that
    the file groups. Order is run order, then attempt order within a run: append order for
    anything written under one set of settings, which is what a repeat comparison wants.
    Sort on `at` if chronological order across runs is what matters.
    """
    if not isinstance(record, dict):
        return []
    out: list[dict] = []
    for run in record.get("runs") or []:
        if not isinstance(run, dict):
            continue
        for attempt in run.get("attempts") or []:
            if isinstance(attempt, dict):
                out.append({**attempt, "preset": run.get("preset"),
                            "settings": run.get("settings")})
    return out


def next_repeat(record: dict | None, preset: Any, settings: Any) -> int:
    """How many decodes `record` already has under exactly this (preset, settings) --
    i.e. the `repeat` number the next one should carry.

    The review window's Run button numbers its attempts with this, so pressing Run twice
    without touching anything gives repeat 0 and 1 rather than two identical rows. It
    reads the same run identity `append_decode` folds on, so the answer and the placement
    cannot disagree.
    """
    if not isinstance(record, dict):
        return 0
    key = _run_key(preset, settings)
    for run in record.get("runs") or []:
        if isinstance(run, dict) and _run_key(run.get("preset"), run.get("settings")) == key:
            return len(run.get("attempts") or [])
    return 0


# ------------------------------------------------------------- companions: another engine
# Schema 3's one addition -- see the comment on SCHEMA for why this is a flat list beside
# `runs` rather than a kind of run. Everything here is small on purpose: a companion has
# no presets, no repeats and no run identity, because the engine it comes from has
# nothing to vary.

# Descriptive, not enforced, the same standing `DECODE_SETTINGS_KEYS` has: the keys a
# companion's `settings` block is expected to carry, so that a reader knows what to look
# for. A different engine will have different ones, and that is the point -- nothing
# validates the contents.
COMPANION_SETTINGS_KEYS: tuple[str, ...] = ("engine", "model_dir", "device", "threads")


def make_companion(
    engine: str,
    text: str,
    *,
    raw_text: str | None = None,
    source: str = "live",
    asr_ms: float | None = None,
    settings: dict | None = None,
    at: str | None = None,
    error: str | None = None,
) -> dict:
    """One element of `companions`: what `engine` made of this recording.

    `error` is the field that makes this worth having over simply not writing anything.
    A companion that failed -- a model that is not installed, an onnxruntime that could
    not start -- is a fact about this dictation, and a record that silently has no
    companion is indistinguishable from one where the engine was never enabled. So a
    failure is recorded with `text=""` and the reason in words, and the review window can
    say why the pane is empty instead of not offering it.

    `raw_text` follows `make_decode`'s rule exactly: it is stored only when the
    hallucination filter actually changed something, so passing the unfiltered text is
    always safe.
    """
    if source not in VALID_SOURCES:
        raise ValueError(
            f"source must be one of {', '.join(VALID_SOURCES)}, not {source!r}")
    if not isinstance(engine, str) or not engine.strip():
        raise ValueError("a companion needs the name of the engine that produced it")
    if raw_text is not None and raw_text.strip() == text.strip():
        raw_text = None
    return {
        "at": at or datetime.now().isoformat(),
        "engine": engine.strip(),
        "source": source,
        "text": text,
        "raw_text": raw_text,
        "asr_ms": asr_ms,
        "settings": settings,
        "error": error,
    }


def iter_companions(record: dict | None) -> list[dict]:
    """Every companion transcript in `record`, in the order they were appended.

    Tolerant of a record written by an older build (no `companions` key at all) and of a
    malformed element, for the same reason every reader here is: this is a comparison
    aid, and a half-written list must cost the panes that one entry rather than the
    window.
    """
    if not isinstance(record, dict):
        return []
    return [c for c in (record.get("companions") or []) if isinstance(c, dict)]


def latest_companions(record: dict | None) -> dict[str, dict]:
    """`{engine: its newest companion}` for `record`.

    Newest by append order rather than by `at`, deliberately: `append_companion` never
    reorders, so append order *is* chronological here, and unlike `runs` there is no
    grouping that could make a later entry land earlier in the list. One entry per engine
    is what the review window's pane combo wants -- an engine that ran three times on one
    recording (a repeat from the repair bench, one day) is still one thing to look at.
    """
    out: dict[str, dict] = {}
    for companion in iter_companions(record):
        engine = companion.get("engine")
        if isinstance(engine, str) and engine:
            out[engine] = companion
    return out


def append_companion(
    data_dir: Path, stem: str, companion: dict, *, duration_s: float | None = None,
) -> None:
    """Append one companion transcript to `stem`'s record, creating the record if needed.

    Same durability, same locking and the same raises-on-failure contract as
    `append_decode` -- it goes through the identical whole-file temp + fsync + rename
    under the identical cross-process lock, because a companion arriving while a sweep is
    appending to the same record is exactly the case that lock exists for.

    It does *not* create the mp3. A companion is only ever appended after `store()` has
    archived the recording, so in the normal case the record is already there; the
    create-if-missing path exists so that a companion which lands after a failed
    `store()` is kept rather than dropped, and a record with a transcript and no audio is
    still better than neither.
    """
    path = record_path(data_dir, stem)
    with _record_lock(path):
        record = _load_for_update(data_dir, stem)
        if duration_s is not None and record.get("duration_s") is None:
            record["duration_s"] = duration_s
        if not isinstance(record.get("companions"), list):
            record["companions"] = []
        record["companions"].append(companion)
        _write_record(path, record)


# ------------------------------------------------------------- the winner and its origin
# Schema 4's one addition. The *text* the owner kept is not here -- it is `correction`,
# where it has always been, written only by `confirm_correct`/`write_correction` and read
# by `verdict` and `ptt fix`. What is here is the answer that text was taken from: a
# Whisper decode in `runs`, or a companion engine's transcript in `companions`, identified
# by its own `at` (see the SCHEMA comment for the shape and for why `at` and not an index).
#
# Everything in this group is pure and works in records, not `Entry`s. The one write path
# is `set_winner`, further down beside the two functions it is a front door over.

VALID_WINNER_KINDS: tuple[str, ...] = ("decode", "companion")


def winner_origin(decode_or_companion: dict, *, engine: str | None = None) -> dict:
    """The `winner_from` value naming one answer -- `make_decode`'s or
    `make_companion`'s dict in, a small identifying dict out.

    A companion already carries the name of the engine that produced it; a decode does
    not, because every decode in `runs` is Whisper's by construction (see the SCHEMA
    comment). So the kind is decided by whether an engine name is known at all -- from the
    answer itself, or from `engine`, which lets a caller name one for an answer that does
    not carry it. Should a future engine ever file into `runs`, its answers are still
    identified by `at` among `iter_decodes` and must be recorded *without* an engine name,
    or this would call them companions and `resolve_winner_origin` would look in the wrong
    list.

    Raises when there is no usable `at`, the same way `make_companion` raises on a missing
    engine name: an origin that cannot identify anything is not worth storing, and a
    caller handing one over has a bug rather than a preference. Every answer this module
    builds has an `at`, including the one a migrated legacy record carries (`legacy_record`
    dates it to the recording's own stamp).
    """
    if not isinstance(decode_or_companion, dict):
        raise ValueError("a winner's origin is built from one answer dict")
    at = decode_or_companion.get("at")
    if not isinstance(at, str) or not at.strip():
        raise ValueError("that answer carries no `at` to identify it by")
    name = engine if engine is not None else decode_or_companion.get("engine")
    if isinstance(name, str) and name.strip():
        return {"kind": "companion", "engine": name.strip(), "at": at}
    return {"kind": "decode", "at": at}


def _normalise_origin(value: Any) -> dict | None:
    """`value` as a usable `winner_from`, or None when it cannot identify an answer.

    The one definition of what that key may hold, shared by the tolerant read below and by
    `set_winner`'s refusal to write something unusable. A missing `kind` is inferred from
    whether an engine is named rather than rejected -- the two shapes are distinguishable
    without it, and a hand-edited file that omits it means something perfectly clear.
    """
    if not isinstance(value, dict):
        return None
    at = value.get("at")
    if not isinstance(at, str) or not at.strip():
        return None
    engine = value.get("engine")
    engine = engine.strip() if isinstance(engine, str) and engine.strip() else None
    kind = value.get("kind")
    if kind not in VALID_WINNER_KINDS:
        kind = "companion" if engine else "decode"
    if kind == "companion":
        return {"kind": "companion", "at": at} if engine is None else {
            "kind": "companion", "engine": engine, "at": at}
    return {"kind": "decode", "at": at}


def read_winner_from(record: dict | None) -> dict | None:
    """Which answer `record`'s kept text was taken from, or None when nothing is recorded.

    Tolerant like every other read here: a missing key (every record written before schema
    4), a non-dict, or a dict with no usable `at` all answer None. None is also what a
    genuinely hand-typed correction stores, and the two are deliberately the same answer --
    "no origin" is the honest description of both.
    """
    if not isinstance(record, dict):
        return None
    return _normalise_origin(record.get("winner_from"))


def resolve_winner_origin(record: dict | None) -> dict | None:
    """The answer `record`'s `winner_from` points at -- one of `iter_decodes` /
    `iter_companions` -- or None when there is no origin recorded or it is not there.

    **Not finding it is a legitimate state, not an error.** The record is allowed to name
    an answer a corrupt or hand-edited file no longer holds, and the window says "unknown"
    rather than guessing at a different one: pointing confidently at the wrong answer is
    worse than admitting the link is broken.
    """
    origin = read_winner_from(record)
    if origin is None:
        return None
    at = origin["at"]
    if origin["kind"] == "companion":
        engine = origin.get("engine")
        for companion in iter_companions(record):
            if companion.get("at") == at and (engine is None
                                              or companion.get("engine") == engine):
                return companion
        return None
    for decode in iter_decodes(record):
        if decode.get("at") == at:
            return decode
    return None


def upgrade(record: dict) -> dict:
    """`record` in the current schema. Schema 1's flat `decodes` list is folded into
    schema 2's runs, preserving order, schema 3's `companions` list is added empty and
    schema 4's `winner_from` is added as None; anything already current is returned
    unchanged.

    Every one of those is a `setdefault`, never an assignment: a record an older build
    appended to must not lose what it already holds, which is the same reason the flat
    `decodes` list below is folded *onto* whatever runs are there rather than replacing
    them. A `winner_from` already on file therefore survives an upgrade untouched, and
    only a record that has never had one gets the None.

    In memory only -- `read_record` upgrades what it hands out so no reader ever sees a
    schema 1 record, and `_load_for_update` upgrades before every write so an entry
    rewrites itself into the current shape the first time anything touches it. `ptt
    migrate-archive` does the whole archive in one go.
    """
    if not isinstance(record, dict):
        return record
    if "decodes" not in record:
        record.setdefault("runs", [])
        record.setdefault("companions", [])
        record.setdefault("winner_from", None)
        record["schema"] = SCHEMA
        return record
    record.setdefault("companions", [])
    record.setdefault("winner_from", None)
    decodes = record.pop("decodes")
    # Not `= []`: a record can legitimately hold both, if an instance still running
    # pre-schema-2 code appended to a record this one had already grouped. Its flat
    # decodes are folded in on top of the runs rather than replacing them.
    if not isinstance(record.get("runs"), list):
        record["runs"] = []
    for decode in decodes if isinstance(decodes, list) else []:
        if isinstance(decode, dict):
            _fold_decode(record, decode)
    record["schema"] = SCHEMA
    return record


def _quarantine_corrupt(path: Path) -> None:
    """Move an unreadable record aside instead of overwriting it. Whatever is in there may
    be the only copy of hours of sweep output, and a parse error is not proof that it is
    worthless -- it is proof a human should look at it."""
    target = path.parent / (path.name + ".corrupt")
    index = 1
    while target.exists():
        index += 1
        target = path.parent / f"{path.name}.corrupt.{index}"
    try:
        os.replace(path, target)
        log.error("%s is not a readable record; moved it to %s and started a new one",
                  path, target)
    except OSError as exc:
        log.error("%s is not a readable record and could not be moved aside (%s)",
                  path, exc)


def _load_for_update(data_dir: Path, stem: str) -> dict:
    """The record to modify: the one on disk, or one rebuilt from the legacy sidecars, or
    a fresh empty one. Only ever called inside `_record_lock`, which is what makes the
    read-modify-write atomic against anything else going through this module."""
    path = record_path(data_dir, stem)
    if path.exists():
        value = _read_json(path)
        if isinstance(value, dict):
            value = upgrade(value)
            if not isinstance(value.get("runs"), list):
                value["runs"] = []
            if not isinstance(value.get("companions"), list):
                value["companions"] = []
            return value
        _quarantine_corrupt(path)
    legacy = legacy_record(data_dir, stem)
    return legacy if legacy is not None else new_record(stem)


def append_decode(
    data_dir: Path, stem: str, decode: dict, *, duration_s: float | None = None,
    paste_engine: str | None = None,
) -> None:
    """Append one decode to `stem`'s record, creating the record if it does not exist.

    `decode` is a flat dict (`make_decode`'s shape); where it lands is `_fold_decode`'s
    business -- a decode whose (preset, settings) pair is already on file adds one row to
    that run instead of writing the settings out a second time.

    Never rewrites or reorders an attempt that is already there -- a sweep's whole
    contract is that a pass which finished is a pass that is on disk. Durable per call:
    the whole
    record is written to a temp file, fsynced and renamed into place before this returns,
    so stopping a sweep after six passes leaves six passes in the file. Raises on a write
    failure rather than swallowing it (unlike `store()`), because a sweep that silently
    loses results is worse than one that stops.

    `duration_s` fills the record-level field only when it is not already set: a decode
    never changes the length of the recording it decoded. `paste_engine` (see `store`)
    is set when given and left alone otherwise, so a later sweep appending to this record
    cannot erase what the live dictation recorded about itself.
    """
    path = record_path(data_dir, stem)
    with _record_lock(path):
        record = _load_for_update(data_dir, stem)
        if duration_s is not None and record.get("duration_s") is None:
            record["duration_s"] = duration_s
        if paste_engine is not None:
            record["paste_engine"] = paste_engine
        _fold_decode(record, decode)
        _write_record(path, record)


def _update_record(data_dir: Path, stem: str, **fields: Any) -> None:
    path = record_path(data_dir, stem)
    with _record_lock(path):
        record = _load_for_update(data_dir, stem)
        record.update(fields)
        _write_record(path, record)


def set_rating(data_dir: Path, stem: str, rating: str | None) -> None:
    """Record (or clear, with None) the F2 verdict -- one of "ideal"/"normal"/"bad".
    Overwrites: pressing F2 again after a misclick replaces the verdict, it does not
    accumulate history."""
    if rating is not None and rating not in VALID_RATINGS:
        raise ValueError(
            f"rating must be one of {', '.join(VALID_RATINGS)}, not {rating!r}")
    _update_record(data_dir, stem, rating=rating)


def set_correction(data_dir: Path, stem: str, text: str | None, *,
                   winner_from: dict | None = None) -> None:
    """Record the text as it should have been -- what `<stem>.fixed.txt` used to hold.
    Stored stripped, because the old file always carried a trailing newline the archived
    text did not, and a round trip through the review window must not turn that into a
    "correction".

    **This is the choke point for `winner_from`, and its default clears.** The provenance
    describes *this* text; text arriving by any route that did not say where it came from
    has no origin, so leaving a previous one in place would leave the record pointing at
    an answer this text was not taken from. Stale provenance is worse than none -- it
    reads as a fact. That is why the clearing lives here rather than in each caller:
    `confirm_correct`, `write_correction`, `set_winner` and `ptt fix` (which calls the
    first two directly, see cli.py) all pass through this one function, and none of them
    can forget. A caller that *does* know the origin passes it and it is written in the
    same locked update as the text, so a record can never hold new text beside stale
    provenance -- not even for the width of a write.
    """
    _update_record(data_dir, stem,
                   correction=text if text is None else text.strip(),
                   winner_from=winner_from)


def primary_decode(record: dict | None) -> dict | None:
    """The decode a human means by "the transcription of this recording": the first live
    one, or failing that the first of any kind. Sweep and review decodes are appended
    alongside it and must never displace it in the review table."""
    decodes = iter_decodes(record)
    if not decodes:
        return None
    for decode in decodes:
        if decode.get("source") == "live":
            return decode
    return decodes[0]


# ------------------------------------------------------------------ legacy sidecars, read only
def _read_text_file(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def legacy_record(data_dir: Path, stem: str) -> dict | None:
    """Build a record for `stem` out of whatever legacy sidecars are on disk, or None if
    there is not even a `.txt`. This is the migration, per entry: `.txt` becomes the one
    decode (source "live", `settings` null -- what was in effect back then is
    genuinely unknown and must not be guessed), `.raw.txt` its `raw_text`, `.meta.json`
    the `duration_s`/`asr_ms`, `.fixed.txt` the `correction`, `.rating.txt` the `rating`.

    Reads only. The sidecars are left exactly where they are, by all of this module.
    """
    data_dir = Path(data_dir)
    text = _read_text_file(data_dir / f"{stem}.txt")
    if text is None:
        return None
    meta = _read_json(data_dir / f"{stem}.meta.json")
    if not isinstance(meta, dict):
        meta = {}
    record = new_record(stem, duration_s=meta.get("duration_s"))
    raw = _read_text_file(data_dir / f"{stem}.raw.txt")
    _fold_decode(record, make_decode(
        text.strip(),
        raw_text=None if raw is None else raw.strip(),
        source="live",
        asr_ms=meta.get("asr_ms"),
        settings=None,
        # The recording's own stamp, not "now": that decode happened when it was
        # archived, and dating it to the migration would be a small lie in the one field
        # a sweep sorts its results on.
        at=record["recorded_at"],
    ))
    fixed = _read_text_file(data_dir / f"{stem}.fixed.txt")
    if fixed is not None:
        record["correction"] = fixed.strip()
    rating = _read_text_file(data_dir / f"{stem}.rating.txt")
    if rating is not None and rating.strip() in VALID_RATINGS:
        record["rating"] = rating.strip()
    return record


@dataclass
class MigrationReport:
    """What `migrate()` found and did. `mp3_without_text`/`text_without_mp3` are reported
    rather than silently skipped -- an unpaired file in `dataset/` is either a partial
    `store()` or something worth knowing about, never noise."""

    scanned: int = 0
    created: int = 0
    already: int = 0
    upgraded: int = 0
    corrections: int = 0
    ratings: int = 0
    with_meta: int = 0
    failed: list[str] = field(default_factory=list)
    mp3_without_text: list[str] = field(default_factory=list)
    text_without_mp3: list[str] = field(default_factory=list)


def legacy_text_stems(data_dir: Path) -> list[str]:
    """Every stem with a plain `<stem>.txt` -- the `.raw`/`.fixed`/`.rating` variants are
    not transcripts and are excluded by name, the same way `list_entries` has always
    treated them as siblings rather than as entries."""
    return sorted({
        p.name[: -len(".txt")] for p in Path(data_dir).glob("ptt_*.txt")
        if not p.name.endswith((".raw.txt", ".fixed.txt", ".rating.txt"))
    })


def migrate(data_dir: Path, *, dry_run: bool = False) -> MigrationReport:
    """Bring every entry in `data_dir` up to the current record format.

    Two jobs, both idempotent. A stem with no `<stem>.json` gets one built from whatever
    legacy sidecars it has. A stem whose record is an older schema is rewritten in the
    current one -- schema 1's flat `decodes` folded into schema 2's runs (`upgrade`),
    which is a pure regrouping: the same decodes, the same order, the same texts, with
    each distinct (preset, settings) pair stored once instead of once per repeat.

    A record already in the current schema is counted and left completely alone, so
    running this twice cannot duplicate anything. No sidecar is deleted or modified --
    they stay as the safety net, and removing them is a separate, deliberate decision.
    """
    data_dir = Path(data_dir)
    report = MigrationReport()
    stems = sorted({p.stem for p in data_dir.glob("ptt_*.mp3")})
    report.text_without_mp3 = [s for s in legacy_text_stems(data_dir)
                               if s not in set(stems)]
    for stem in stems:
        report.scanned += 1
        path = record_path(data_dir, stem)
        if path.exists():
            existing = _read_json(path)
            if not isinstance(existing, dict) or "decodes" not in existing:
                report.already += 1
                continue
            # An older schema on disk: regroup it in place. `upgrade` never invents or
            # drops a decode, so this is safe to run over the whole archive repeatedly.
            if dry_run:
                report.upgraded += 1
                continue
            try:
                with _record_lock(path):
                    current = _read_json(path)
                    if not isinstance(current, dict) or "decodes" not in current:
                        report.already += 1
                        continue
                    _write_record(path, upgrade(current))
            except OSError:
                log.exception("upgrading %s failed", stem)
                report.failed.append(stem)
                continue
            report.upgraded += 1
            continue
        record = legacy_record(data_dir, stem)
        if record is None:
            report.mp3_without_text.append(stem)
            continue
        if record.get("correction") is not None:
            report.corrections += 1
        if record.get("rating") is not None:
            report.ratings += 1
        first = iter_decodes(record)[0]
        if record.get("duration_s") is not None or first.get("asr_ms") is not None:
            report.with_meta += 1
        if dry_run:
            report.created += 1
            continue
        try:
            with _record_lock(path):
                if path.exists():  # written by someone else while this was scanning
                    report.already += 1
                    continue
                _write_record(path, record)
        except OSError:
            log.exception("migrating %s failed", stem)
            report.failed.append(stem)
            continue
        report.created += 1
    return report


def store(
    data_dir: Path,
    stem: str,
    samples: np.ndarray,
    sample_rate: int,
    text: str,
    raw_text: str,
    *,
    duration_s: float | None = None,
    asr_ms: float | None = None,
    asr_settings: dict | None = None,
    paste_engine: str | None = None,
) -> None:
    """Persist one utterance as exactly two files: `<stem>.mp3` and `<stem>.json`.

    Never raises: a failed archive must not lose the paste. (`append_decode` does raise,
    on purpose -- see there -- which is why the call is inside the same try.)

    Everything that used to be a sidecar is now a field of the record: `raw_text` (only
    kept when the hallucination filter actually changed the result -- see `make_decode`),
    `duration_s`/`asr_ms` (what `<stem>.meta.json` held), and `asr_settings`, which is
    new: the ASR options that were *in effect* for this decode, so a later investigation
    does not have to reconstruct them from settings.json's current state and log
    timestamps the way BACKLOG item 18 had to. None when the caller does not know them,
    and it stays null rather than being guessed.

    `paste_engine` names the engine whose text actually reached the caret (schema 3). It
    matters only on a machine running more than one recogniser: with
    `asr_engines: ["whisper", "gigaam-v3"]` and `paste_engine: "gigaam-v3"` the decode
    written here is Whisper's and the pasted text is a companion's, and without this field
    `entry_text` would confidently report the wrong one as "what this recording
    transcribed to". None means "the primary decode" -- which is what every record written
    before 2026-09-13 means too.
    """
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        encode_mp3(data_dir / f"{stem}.mp3", samples, sample_rate)
        append_decode(
            data_dir, stem,
            make_decode(text, raw_text=raw_text, source="live", repeat=0,
                        asr_ms=asr_ms, settings=asr_settings),
            duration_s=duration_s, paste_engine=paste_engine,
        )
    except Exception:
        log.exception("archiving %s failed", stem)


def store_audio(
    data_dir: Path,
    stem: str,
    samples: np.ndarray,
    sample_rate: int,
    *,
    duration_s: float | None = None,
    paste_engine: str | None = None,
) -> None:
    """`store()`'s audio half, for a dictation Whisper had no part in.

    A machine whose engine set does not include Whisper (`asr_engines: ["gigaam-v3"]`)
    has no decode to write into `runs` -- that list is Whisper's by construction, see the
    SCHEMA comment -- so the mp3 is archived here and the transcript arrives moments later
    as a companion (`append_companion`, which creates or updates the same record under the
    same lock). `entry_text` reads it back from there.

    Never raises, exactly like `store()`: a failed archive must not lose the paste.
    """
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        encode_mp3(data_dir / f"{stem}.mp3", samples, sample_rate)
        path = record_path(data_dir, stem)
        with _record_lock(path):
            record = _load_for_update(data_dir, stem)
            if duration_s is not None and record.get("duration_s") is None:
                record["duration_s"] = duration_s
            if paste_engine is not None:
                record["paste_engine"] = paste_engine
            _write_record(path, record)
    except Exception:
        log.exception("archiving %s failed", stem)


# ------------------------------------------------------------------ reading the archive back

_STAMP_RE = re.compile(r"^ptt_(\d{8})_(\d{6})_\d+$")

Verdict = Literal["unreviewed", "confirmed", "corrected"]


@dataclass(frozen=True)
class Entry:
    """One archived utterance, and where to find every part of it.

    `record` is the `<stem>.json` (see `read_record`) read once when the entry is built,
    or None for a legacy entry that has not been migrated yet. It is the authoritative
    source for the transcript, the rating and the correction; the sidecar paths below are
    the fallback for entries archived before the record existed, and are still filled in
    (when the file is there) so nothing has to guess at what a legacy entry has.

    `txt`/`raw_txt`/`fixed_txt`/`meta`/`rating` are therefore all "the old file, if it is
    still on disk" -- `txt` in particular may not exist at all for a recording archived
    after the two-file change, which is why nothing may read it directly any more: use
    `entry_text()`.
    """

    stem: str
    mp3: Path
    txt: Path
    raw_txt: Path | None
    fixed_txt: Path | None
    timestamp: datetime | None  # None if the stem does not match the expected format
    meta: Path | None = None
    rating: Path | None = None
    # compare=False keeps Entry both comparable and hashable with a dict on board.
    record: dict | None = field(default=None, compare=False)


def _parse_timestamp(stem: str) -> datetime | None:
    match = _STAMP_RE.match(stem)
    if not match:
        return None
    date_part, time_part = match.groups()
    try:
        return datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
    except ValueError:
        return None


# What a stem's files looked like at a moment in time: enough to tell "nothing has
# changed here" from "this recording has a new decode in it" without opening anything.
# A tuple per file rather than only the record's mtime, so a legacy sidecar (`.fixed.txt`,
# `.rating.txt`) counts as a change too -- those are still read as a fallback, and a
# signature that ignored them would leave `ptt fix` invisible to an open review window.
Signature = tuple[tuple[str, int, int], ...]


def scan_stems(data_dir: Path) -> dict[str, Signature]:
    """Every archived recording in `data_dir` and a signature of its files, from **one**
    `os.scandir` and no file reads at all.

    This is the cheap half of `list_entries`: the stems, their order (the timestamp is in
    the name) and whether anything about them has changed since the last look -- for
    557 recordings, **1.2 ms against `list_entries`'s 223 ms**, because `list_entries`
    parses all 9.8 MB of records to answer any question at all. Windows fills in
    `DirEntry.stat()` from the directory listing itself, so the mtimes are free.

    A stem is everything before the first dot (`ptt_x.raw.txt` belongs to `ptt_x`, which
    `Path.stem` would answer as `ptt_x.raw`), and a stem with no `.mp3` is not a
    recording -- the same condition `entry_for` applies, checked here without a `stat`
    per candidate.

    Never raises: a directory that is not there, or that vanishes mid-scan, is "no
    recordings", the same answer `list_entries` gives for it.
    """
    files: dict[str, list[tuple[str, int, int]]] = {}
    have_mp3: set[str] = set()
    try:
        entries = list(os.scandir(data_dir))
    except OSError as exc:
        log.info("could not scan %s (%s)", data_dir, exc)
        return {}
    for item in entries:
        name = item.name
        if not name.startswith("ptt_"):
            continue
        stem, _, suffix = name.partition(".")
        try:
            if not item.is_file():
                continue
            info = item.stat()
        except OSError:
            continue  # deleted between the listing and the stat
        files.setdefault(stem, []).append((suffix, info.st_mtime_ns, info.st_size))
        if suffix == "mp3":
            have_mp3.add(stem)
    return {stem: tuple(sorted(parts))
            for stem, parts in files.items() if stem in have_mp3}


def stems_newest_first(stems) -> list[str]:
    """`stems` ordered the way `list_entries` orders its entries -- newest first, by the
    timestamp embedded in the name, with an unparseable stem sorting last.

    Ordering without reading anything is what lets the review window decide *which*
    records to read first, and read the rest later.
    """
    return sorted(stems, key=lambda s: (_parse_timestamp(s) or datetime.min, s),
                  reverse=True)


def entry_for(data_dir: Path, stem: str) -> Entry | None:
    """Build the `Entry` for one `stem` by checking which files actually exist on disk,
    without globbing the rest of `data_dir`. None unless there is an `.mp3` *and*
    something holding its transcript -- the `<stem>.json` record, or a legacy
    `<stem>.txt`. `store()` never raises, so a caller that just invoked it still has to
    allow for a partial write.

    Used by `list_entries()` below for every stem it finds, and by `app.py`'s F2 flow
    right after `archive.store()` to get the same `Entry` shape for the recording that
    was just archived, cheaper and more reliable than re-scanning `data_dir` for the
    newest file.
    """
    mp3 = data_dir / f"{stem}.mp3"
    txt = data_dir / f"{stem}.txt"
    record = read_record(data_dir, stem)
    if not mp3.is_file():
        return None
    if record is None and not txt.is_file():
        return None
    raw_txt = data_dir / f"{stem}.raw.txt"
    fixed_txt = data_dir / f"{stem}.fixed.txt"
    meta = data_dir / f"{stem}.meta.json"
    rating = data_dir / f"{stem}.rating.txt"
    return Entry(
        stem=stem, mp3=mp3, txt=txt,
        raw_txt=raw_txt if raw_txt.is_file() else None,
        fixed_txt=fixed_txt if fixed_txt.is_file() else None,
        timestamp=_parse_timestamp(stem),
        meta=meta if meta.is_file() else None,
        rating=rating if rating.is_file() else None,
        record=record,
    )


def list_entries(data_dir: Path) -> list[Entry]:
    """Every archived recording in `data_dir`, newest first.

    An `.mp3` with neither a record nor a `.txt` -- `store()` failed partway, or something
    else put a stray file there -- is skipped rather than raising: `store()` never raises
    either, so a partial archive must not make the review window unusable.
    """
    entries = []
    for mp3 in data_dir.glob("ptt_*.mp3"):
        entry = entry_for(data_dir, mp3.stem)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda e: e.timestamp or datetime.min, reverse=True)
    return entries


# ------------------------------------------------------------------ one entry's contents
# Everything below reads the record first and the legacy sidecar only as a fallback. The
# record is authoritative wherever it has an answer, which is what lets a migrated entry
# and a freshly archived one behave identically to `ptt review`, `ptt fix` and F2 without
# any of them knowing which kind they are looking at.

def entry_record(entry: Entry) -> dict | None:
    """The record for `entry` -- the copy read when the entry was built, or a fresh read
    for an `Entry` constructed by hand (tests, and `app.py`'s own bookkeeping)."""
    if entry.record is not None:
        return entry.record
    return read_record(entry.mp3.parent, entry.stem)


def entry_text(entry: Entry) -> str:
    """The archived transcript: the record's primary decode (see `primary_decode`), or a
    companion's, or the legacy `<stem>.txt`, or "" when none is readable. The one place
    anything is allowed to ask "what did this recording transcribe to" -- `entry.txt` is
    not it any more, because a recording archived after the two-file change has no `.txt`
    at all.

    **The companion fallback is not a nicety, it is the only answer for one real
    configuration.** `runs` holds Whisper decodes and nothing else (see the SCHEMA
    comment), so a machine whose engine set does not include Whisper at all -- a
    legitimate setting since 2026-09-13, `asr_engines: ["gigaam-v3"]` -- archives every
    recording with an empty `runs` and one companion. Without this, the review table, the
    verdict, the run-on flag and `ptt fix` would every one of them read that recording as
    having transcribed to nothing. The *newest* companion wins for the same reason the
    primary decode does: it is the one the paste came from.
    """
    record = entry_record(entry)
    # What actually reached the caret, when the record says (see `store`). Only ever set
    # on a machine running more than one engine, and only consulted when it names a
    # companion: with Whisper pasting -- every record before 2026-09-13 and every
    # single-engine machine since -- this falls straight through to the primary decode.
    if isinstance(record, dict):
        pasted = record.get("paste_engine")
        if isinstance(pasted, str) and pasted:
            companion = latest_companions(record).get(pasted)
            if companion is not None and isinstance(companion.get("text"), str):
                return companion["text"].strip()
    decode = primary_decode(record)
    if decode is not None and isinstance(decode.get("text"), str):
        return decode["text"].strip()
    for companion in reversed(iter_companions(record)):
        text = companion.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return (_read_text_file(entry.txt) or "").strip()


def entry_raw_text(entry: Entry) -> str | None:
    """The unfiltered transcript, when the hallucination filter actually dropped
    something for this entry, else None -- the `[raw]` flag in the review table and the
    material for tuning `HALLUCINATIONS`."""
    record = entry_record(entry)
    if record is not None:
        decode = primary_decode(record)
        raw = decode.get("raw_text") if decode else None
        return raw if isinstance(raw, str) else None
    raw = _read_text_file(entry.raw_txt)
    return None if raw is None else raw.strip()


def _mtime(path: Path | None) -> float:
    if path is None:
        return -1.0
    try:
        return path.stat().st_mtime
    except OSError:
        return -1.0


def entry_correction(entry: Entry) -> str | None:
    """The text as it should have been, or None if nobody has said.

    The record wins, with one deliberate exception: `ptt fix` hands a plain
    `<stem>.fixed.txt` to the system editor, because that is the only way to let an
    ordinary Ctrl+S record a correction (see cli.py) -- and it seeds that file *and* the
    record with the same text at the same moment, so the two are equal by construction
    until somebody edits one of them. Whichever was written last is therefore the later
    intent, and that is what this returns. Nothing else writes `.fixed.txt`.
    """
    record = entry_record(entry)
    from_record = record.get("correction") if isinstance(record, dict) else None
    if not isinstance(from_record, str):
        from_record = None
    legacy = _read_text_file(entry.fixed_txt)
    legacy = None if legacy is None else legacy.strip()
    if legacy is None:
        return from_record
    if from_record is None:
        return legacy
    json_path = record_path(entry.mp3.parent, entry.stem)
    return legacy if _mtime(entry.fixed_txt) > _mtime(json_path) else from_record


def verdict(entry: Entry) -> Verdict:
    """BACKLOG.md item 6's scheme, now over the record: no correction is "unreviewed";
    a correction equal to the transcript (after the same whitespace normalisation the
    archive already applies) is "confirmed"; anything else is "corrected". This is the
    one place both `ptt fix` and the review window read to decide what to show."""
    correction = entry_correction(entry)
    if correction is None:
        return "unreviewed"
    return "confirmed" if correction.strip() == entry_text(entry).strip() else "corrected"


def confirm_correct(entry: Entry, *, winner_from: dict | None = None) -> Path:
    """Record the transcript as correct as it stands -- the verdict is "confirmed" as
    long as the two stay identical. Overwrites an existing correction: calling this is
    always an explicit "mark it correct" action, never accidental. Returns the record it
    wrote, which is `<stem>.json` now rather than `<stem>.fixed.txt`.

    `winner_from` is `winner_origin()`'s dict when the caller knows which answer this
    came from, and defaults to None, which **clears** any origin already on file -- see
    `set_correction` for why that default is the safe one. `set_winner` is the front door
    that fills it in."""
    return write_correction(entry, entry_text(entry), winner_from=winner_from)


def write_correction(entry: Entry, corrected_text: str, *,
                     winner_from: dict | None = None) -> Path:
    """Write an edited transcript into `<stem>.json`'s `correction` -- the verdict is
    "corrected" as long as it differs from the transcript. One write path shared by the
    review window's "Save correction" button, `ptt fix` and the F2 rating flow
    (`app.py`'s `_apply_rating`), so the front ends over one field cannot drift apart.

    `winner_from` behaves exactly as it does in `confirm_correct`: given, it records which
    answer this text was taken from; omitted -- which is what `ptt fix` and every caller
    written before schema 4 does -- it clears whatever origin was there, because text that
    arrived without saying where it came from must not inherit somebody else's."""
    set_correction(entry.mp3.parent, entry.stem, corrected_text, winner_from=winner_from)
    return record_path(entry.mp3.parent, entry.stem)


def set_winner(entry: Entry, text: str, origin: dict | None) -> Path:
    """Record `text` as the answer the owner kept for this recording, and `origin` as the
    answer it was taken from. Returns the record it wrote.

    The front door over `confirm_correct`/`write_correction`, not a replacement for them
    and not a second way to record a verdict: which of the two it goes through is decided
    exactly the way the review window's own "Make this the reference" decides it -- text
    equal to what the recording already transcribed to (after the same whitespace
    normalisation `verdict` applies) is `confirm_correct`, anything else is
    `write_correction`. That branch is what keeps `verdict`'s three states meaning what
    they mean: keeping the transcript itself is "confirmed", keeping a different answer is
    "corrected", and reaching the first by the second route would land the same bytes in
    the same field by a way that does not say which of the two happened.

    `origin` is `winner_origin()`'s dict, or None for a genuinely hand-typed winner that
    came from no answer on file. None **clears** any previous origin rather than leaving
    it -- see `set_correction`, the single choke point that does the clearing.

    One locked update, not two: the text and the provenance are written together, so the
    record can never be left holding one without the other.
    """
    normalised = None if origin is None else _normalise_origin(origin)
    if origin is not None and normalised is None:
        raise ValueError(
            "a winner's origin must identify one answer -- build it with winner_origin(), "
            f"not {origin!r}")
    if text.strip() == entry_text(entry).strip():
        return confirm_correct(entry, winner_from=normalised)
    return write_correction(entry, text, winner_from=normalised)


# ------------------------------------------------------------------ rating (F2)
def write_rating(entry: Entry, rating: str) -> Path:
    """Write the rating -- one of "ideal"/"normal"/"bad", the same tokens review.py's
    popup reports -- into `<stem>.json`. Overwrites an existing rating: pressing F2 again
    after a misclick is meant to replace the verdict, not to accumulate history."""
    set_rating(entry.mp3.parent, entry.stem, rating)
    return record_path(entry.mp3.parent, entry.stem)


def read_rating(entry: Entry) -> str | None:
    """The rating for `entry`, or None if there is none, or it is unreadable, or it does
    not hold one of the known tokens -- tolerant, like `read_meta`, because this only ever
    held a preference, not something dictation depends on."""
    record = entry_record(entry)
    if isinstance(record, dict):
        value = record.get("rating")
        if isinstance(value, str) and value in VALID_RATINGS:
            return value
        if value is not None or entry.rating is None:
            return None
    value = (_read_text_file(entry.rating) or "").strip()
    return value if value in VALID_RATINGS else None


def read_meta(entry: Entry) -> dict | None:
    """`{"duration_s": ..., "asr_ms": ...}` for `entry`, or None when neither is
    recorded. Reads the record's `duration_s` and its primary decode's `asr_ms`, falling
    back to the legacy `<stem>.meta.json`; entries archived before either existed have
    no timing at all, which is not an error, just "nothing recorded"."""
    record = entry_record(entry)
    if isinstance(record, dict):
        decode = primary_decode(record) or {}
        meta = {"duration_s": record.get("duration_s"), "asr_ms": decode.get("asr_ms")}
        if meta["duration_s"] is not None or meta["asr_ms"] is not None:
            return meta
    value = _read_json(entry.meta) if entry.meta is not None else None
    return value if isinstance(value, dict) else None


# ------------------------------------------------------------------ heuristics
# No sentence punctuation anywhere, and the transcript does not even start with a capital
# letter -- the exact shape of the unpunctuated/all-lower-case run-on CLAUDE.md's "Known
# limitations" describes. A heuristic, not a detector: it flags the *shape* of that bug,
# not every instance of it, and a short transcript that legitimately has no punctuation
# (a single word, a name) can false-positive -- that is an acceptable cost for something
# meant to catch the eye while scrolling the review table, not to gate anything.
_PUNCTUATION_RE = re.compile(r"[.,!?;:—-]")


def looks_unpunctuated(text: str) -> bool:
    """True if `text` has no sentence punctuation at all and does not start with a
    capital letter -- promoted out of ad hoc review-window logic so the heuristic has one
    definition, shared by the review table and any future regression tooling."""
    stripped = text.strip()
    if not stripped:
        return False
    if _PUNCTUATION_RE.search(stripped):
        return False
    first = stripped[0]
    return first.isalpha() and not first.isupper()
