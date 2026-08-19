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
"""

from __future__ import annotations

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


def store(
    data_dir: Path,
    stem: str,
    samples: np.ndarray,
    sample_rate: int,
    text: str,
    raw_text: str,
) -> None:
    """Persist one utterance. Never raises: a failed archive must not lose the paste.

    `raw_text` is written to a third file only when the hallucination filter actually
    changed the result -- that difference is the material for tuning the patterns.
    """
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        encode_mp3(data_dir / f"{stem}.mp3", samples, sample_rate)
        # No BOM, so the .txt files stay clean for batch processing.
        (data_dir / f"{stem}.txt").write_text(text + "\n", encoding="utf-8")
        if raw_text.strip() != text:
            (data_dir / f"{stem}.raw.txt").write_text(raw_text + "\n", encoding="utf-8")
    except Exception:
        log.exception("archiving %s failed", stem)


# ------------------------------------------------------------------ reading the archive back

_STAMP_RE = re.compile(r"^ptt_(\d{8})_(\d{6})_\d+$")

Verdict = Literal["unreviewed", "confirmed", "corrected"]


@dataclass(frozen=True)
class Entry:
    """One archived utterance. `raw_txt`/`fixed_txt` are None when that sibling file
    does not exist -- their presence is the whole signal (a hallucination was filtered,
    a verdict has been recorded), so a missing file is not an error here."""

    stem: str
    mp3: Path
    txt: Path
    raw_txt: Path | None
    fixed_txt: Path | None
    timestamp: datetime | None  # None if the stem does not match the expected format


def _parse_timestamp(stem: str) -> datetime | None:
    match = _STAMP_RE.match(stem)
    if not match:
        return None
    date_part, time_part = match.groups()
    try:
        return datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
    except ValueError:
        return None


def list_entries(data_dir: Path) -> list[Entry]:
    """Every archived pair in `data_dir`, newest first.

    An `.mp3` with no matching `.txt` -- `store()` failed partway, or something else put
    a stray file there -- is skipped rather than raising: `store()` never raises either,
    so a partial archive must not make the review window unusable.
    """
    entries = []
    for mp3 in data_dir.glob("ptt_*.mp3"):
        stem = mp3.stem
        txt = mp3.with_suffix(".txt")
        if not txt.is_file():
            continue
        raw_txt = mp3.with_name(f"{stem}.raw.txt")
        fixed_txt = mp3.with_name(f"{stem}.fixed.txt")
        entries.append(Entry(
            stem=stem, mp3=mp3, txt=txt,
            raw_txt=raw_txt if raw_txt.is_file() else None,
            fixed_txt=fixed_txt if fixed_txt.is_file() else None,
            timestamp=_parse_timestamp(stem),
        ))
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
    `ptt fix`, so the two front ends over `.fixed.txt` cannot drift apart."""
    fixed = _fixed_path(entry)
    fixed.write_text(corrected_text if corrected_text.endswith("\n")
                     else corrected_text + "\n", encoding="utf-8")
    return fixed
