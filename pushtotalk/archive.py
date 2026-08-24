"""Archiving each utterance as an <stamp>.mp3 + <stamp>.txt pair, and reading that
archive back for the review window (`ptt review`, `pushtotalk/review.py`).

mp3 is encoded in-process with PyAV, which faster-whisper already depends on and which
bundles the FFmpeg libraries -- there is no external ffmpeg.exe in this program's path
any more. Measured 3.2 KB per second of 16 kHz mono audio at q:a 4.

The other half of the format -- reading it back -- did not exist anywhere in the repo
until the review window needed to replay and re-transcribe archived audio: `decode_mp3`
is the exact inverse of `encode_mp3`, proved out in a throwaway script before being
promoted here. `list_entries`/`verdict` are BACKLOG.md item 6's `.fixed.txt` scheme --
absent means not reviewed, identical to `.txt` means confirmed correct, differing means
a recorded correction -- read by both `ptt fix` (cli.py) and the review window, and
written by `confirm_correct`/`write_correction` so the two front ends over the same file
format do not duplicate the write path.

Two more optional sidecars, both added for the F2 rating flow (`app.py`/`rating.py`) and
the richer review table it motivated: `<stem>.meta.json` (`store()`'s `duration_s`/
`asr_ms` keyword arguments -- recording length and real decode time, neither of which was
archived anywhere before) and `<stem>.rating.txt` (`write_rating`, one of
`ideal`/`normal`/`bad`). Both are optional and both are read tolerantly (`read_meta`/
`read_rating` return None rather than raising), because every entry archived before this
was added has neither file and that is not an error -- it is "nothing recorded yet",
exactly like an absent `.fixed.txt` means "not reviewed yet".
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import av
import numpy as np

log = logging.getLogger(__name__)

MP3_QUALITY = 4  # libmp3lame VBR quality, same as the old `-q:a 4`

# The tokens write_rating() accepts and read_rating() returns -- English internal state,
# Russian-facing labels are rating.py's LABELS. Same split as Verdict below.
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


def write_last_capture(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    """Overwrite the single rolling debug capture at `path` with the *exact* float32
    samples that were just handed to `Engine.transcribe()` -- see config.py's
    `LAST_CAPTURE_PATH` for why this exists and why there is only ever one file.

    WAV with a `pcm_f32le` stream, not `encode_mp3`'s int16-then-mp3 path: the entire
    point is a lossless counterpart to the archived (lossy) mp3, so quantising it the
    same way would defeat the purpose. PyAV supports `pcm_f32le` in a WAV container
    directly (checked on this machine's PyAV before writing this), which also makes the
    result directly listenable/inspectable, unlike a bare `.npy` dump. Verified
    bit-identical round-trip: writing random float32 samples and decoding them back
    (no resampler needed -- same rate in, same rate out) returns the exact same array.

    Never raises, same reasoning as `store()` below: a debug convenience must not be able
    to break a live dictation.
    """
    try:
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
        log.info("last-capture debug file refreshed: %s", path)
    except Exception:
        log.exception("writing last-capture debug file %s failed", path)


def read_last_capture(path: Path) -> np.ndarray:
    """The inverse of `write_last_capture`: `path` decoded back to float32 mono, with no
    resampling (the file is always written at the rate it is later read at, so there is
    nothing for a resampler to do -- and skipping it is what keeps the round-trip exact).
    Used by tests and by manual comparison against the archived `.mp3` for the same
    recording; raises like any ordinary file read, unlike the tolerant `read_*` helpers
    below, because this is a deliberate debug lookup, not a sidecar that may legitimately
    not exist yet.
    """
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        for frame in container.decode(stream):
            chunks.append(frame.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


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
) -> None:
    """Persist one utterance. Never raises: a failed archive must not lose the paste.

    `raw_text` is written to a third file only when the hallucination filter actually
    changed the result -- that difference is the material for tuning the patterns.

    `duration_s`/`asr_ms` are optional and, when given, go into `<stem>.meta.json` --
    recording length and real decode time, neither of which was archived anywhere before
    this. Optional because `app.py` is the only caller that has them; a bare `.mp3` +
    `.txt` with no `.meta.json` is exactly as valid as before, so every entry archived
    before this was added reads back as "no metadata" (`read_meta` returns None) rather
    than as an error.
    """
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        encode_mp3(data_dir / f"{stem}.mp3", samples, sample_rate)
        # No BOM, so the .txt files stay clean for batch processing.
        (data_dir / f"{stem}.txt").write_text(text + "\n", encoding="utf-8")
        if raw_text.strip() != text:
            (data_dir / f"{stem}.raw.txt").write_text(raw_text + "\n", encoding="utf-8")
        if duration_s is not None or asr_ms is not None:
            meta = {"duration_s": duration_s, "asr_ms": asr_ms}
            (data_dir / f"{stem}.meta.json").write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8"
            )
    except Exception:
        log.exception("archiving %s failed", stem)


# ------------------------------------------------------------------ reading the archive back

_STAMP_RE = re.compile(r"^ptt_(\d{8})_(\d{6})_\d+$")

Verdict = Literal["unreviewed", "confirmed", "corrected"]


@dataclass(frozen=True)
class Entry:
    """One archived utterance. `raw_txt`/`fixed_txt`/`meta`/`rating` are None when that
    sibling file does not exist -- their presence is the whole signal (a hallucination
    was filtered, a verdict or a rating has been recorded, timing metadata was archived),
    so a missing file is not an error here. `meta`/`rating` are absent for every entry
    archived before this pair of files existed -- see `store()`/`write_rating()`."""

    stem: str
    mp3: Path
    txt: Path
    raw_txt: Path | None
    fixed_txt: Path | None
    timestamp: datetime | None  # None if the stem does not match the expected format
    meta: Path | None = None
    rating: Path | None = None


def _parse_timestamp(stem: str) -> datetime | None:
    match = _STAMP_RE.match(stem)
    if not match:
        return None
    date_part, time_part = match.groups()
    try:
        return datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
    except ValueError:
        return None


def entry_for(data_dir: Path, stem: str) -> Entry | None:
    """Build the `Entry` for one `stem` by checking which sibling files actually exist on
    disk, without globbing the rest of `data_dir`. None if the mandatory pair
    (`.mp3` + `.txt`) is not both there -- `store()` never raises, so a caller that just
    invoked it still has to allow for a partial write.

    Used by `list_entries()` below for every stem it finds, and by `app.py`'s F2 flow
    right after `archive.store()` to get the same `Entry` shape for the recording that
    was just archived, cheaper and more reliable than re-scanning `data_dir` for the
    newest file.
    """
    mp3 = data_dir / f"{stem}.mp3"
    txt = data_dir / f"{stem}.txt"
    if not (mp3.is_file() and txt.is_file()):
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
    )


def list_entries(data_dir: Path) -> list[Entry]:
    """Every archived pair in `data_dir`, newest first.

    An `.mp3` with no matching `.txt` -- `store()` failed partway, or something else put
    a stray file there -- is skipped rather than raising: `store()` never raises either,
    so a partial archive must not make the review window unusable.
    """
    entries = []
    for mp3 in data_dir.glob("ptt_*.mp3"):
        entry = entry_for(data_dir, mp3.stem)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda e: e.timestamp or datetime.min, reverse=True)
    return entries


def verdict(entry: Entry) -> Verdict:
    """BACKLOG.md item 6's scheme: absent `.fixed.txt` is "unreviewed"; identical to
    `.txt` (after the same whitespace normalisation the archive already applies) is
    "confirmed"; anything else is "corrected". This is the one place both `ptt fix` and
    the review window read to decide what to show."""
    if entry.fixed_txt is None:
        return "unreviewed"
    try:
        original = entry.txt.read_text(encoding="utf-8").strip()
        fixed = entry.fixed_txt.read_text(encoding="utf-8").strip()
    except OSError:
        return "unreviewed"
    return "confirmed" if fixed == original else "corrected"


def _fixed_path(entry: Entry) -> Path:
    return entry.txt.parent / f"{entry.stem}.fixed.txt"


def confirm_correct(entry: Entry) -> Path:
    """Copy `<stem>.txt` verbatim to `<stem>.fixed.txt` -- the verdict is "confirmed"
    as long as the two stay identical. Overwrites an existing `.fixed.txt`: calling this
    is always an explicit "mark it correct" action, never accidental."""
    fixed = _fixed_path(entry)
    fixed.write_text(entry.txt.read_text(encoding="utf-8"), encoding="utf-8")
    return fixed


def write_correction(entry: Entry, corrected_text: str) -> Path:
    """Write an edited transcript to `<stem>.fixed.txt` -- the verdict is "corrected" as
    long as it differs from `<stem>.txt`. One write path shared by the review window's
    "Save correction" button and (via `confirm_correct` when there is nothing to edit)
    `ptt fix`, so the two front ends over `.fixed.txt` cannot drift apart. The F2 rating
    flow (`app.py`'s `_mark_last`) reuses this exact function for the same reason: there
    must stay only one thing that writes `.fixed.txt`.
    """
    fixed = _fixed_path(entry)
    fixed.write_text(corrected_text if corrected_text.endswith("\n")
                     else corrected_text + "\n", encoding="utf-8")
    return fixed


# ------------------------------------------------------------------ rating (F2)
def _rating_path(entry: Entry) -> Path:
    return entry.txt.parent / f"{entry.stem}.rating.txt"


def write_rating(entry: Entry, rating: str) -> Path:
    """Write `<stem>.rating.txt` -- one of "ideal"/"normal"/"bad", the same tokens
    `rating.py`'s popup reports. Overwrites an existing rating: pressing F2 again after a
    misclick is meant to replace the previous verdict, not accumulate history."""
    if rating not in VALID_RATINGS:
        raise ValueError(f"rating must be one of {', '.join(VALID_RATINGS)}, not {rating!r}")
    path = _rating_path(entry)
    path.write_text(rating + "\n", encoding="utf-8")
    return path


def read_rating(entry: Entry) -> str | None:
    """The rating for `entry`, or None if there is none or the file is unreadable/does
    not hold one of the known tokens -- tolerant, like `read_meta`, because this only
    ever held a preference, not something dictation depends on."""
    if entry.rating is None:
        return None
    try:
        value = entry.rating.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if value in VALID_RATINGS else None


def read_meta(entry: Entry) -> dict | None:
    """The `{"duration_s": ..., "asr_ms": ...}` sidecar for `entry`, or None if it does
    not exist or fails to parse -- entries archived before `store()` grew this parameter
    have no `.meta.json` at all, which is not an error, just "nothing recorded"."""
    if entry.meta is None:
        return None
    try:
        raw = entry.meta.read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, ValueError):
        return None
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
