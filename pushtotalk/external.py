"""Transcripts of this dataset's recordings produced by something that is not this
project -- another ASR engine, benchmarked over the same `dataset/` and dropped here so
the review window can diff its answer against ours.

One `*.jsonl` file per engine in `cfg.EXTERNAL_DIR`; the file's own stem names the
source, and each line is one recording:

    {"stem": "ptt_20260911_222449_11", "text": "...", "ms": 1561}

`text` is the only required field beside `stem`. The decode time is optional and is read
from `ms`, `infer_ms` or `asr_ms`, whichever is present -- three spellings of one number
so that a benchmark file can be dropped in exactly as its own run wrote it (`infer_ms`),
and so that anything exported from this project's own records (`asr_ms`) reads too,
without a conversion step whose only job would be renaming a key.

**Deliberately not folded into the archive as decodes.** A record's `settings` block is
`asr.Engine.effective_options()` -- a Whisper decode's settings, of which a foreign
engine has none -- so a decode claiming to be one would mislead every reader of the
record: `varying_keys`, the runs table's Settings column, `tools/sweep.py`'s
`already_done`. And writing into hundreds of the owner's records is not undoable, whereas
deleting a file here is. The panes read this side by side with the real decodes and
nothing else in the project knows it exists.

**Nothing here raises.** A missing directory, an unreadable file, a malformed line or a
line for a recording that is not in `dataset/` all degrade to "this source has nothing
for that recording", which is the same answer a source that was never run gives. This is
a comparison aid, not a source of truth -- the house rule every other read-a-preference
path in this project already follows.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SUFFIX = ".jsonl"

# The spellings of the decode time accepted on a line, in the order they are tried.
_MS_KEYS = ("ms", "infer_ms", "asr_ms")


@dataclass(frozen=True)
class Entry:
    """One external engine's answer for one recording."""

    text: str
    ms: float | None = None


def label(name: str) -> str:
    """The pane-combo label for source `name`.

    Bracketed so it can never collide with the other two kinds of entry in that combo: a
    decode's label always begins with `#` (see `review.decode_label`, which has its own
    test for exactly this class of collision), and the two fixed entries are fixed
    strings.
    """
    return f"[{name}]"


def source_names(sources: dict[str, dict[str, Entry]]) -> list[str]:
    return sorted(sources)


def labels_for(sources: dict[str, dict[str, Entry]], stem: str | None) -> list[str]:
    """The labels of every source that has something for `stem`, in a stable order.

    A source with no line for this recording contributes no label rather than an empty
    pane: an entry that selects nothing is worse than no entry, because the pane it
    points at cannot say why it is blank.
    """
    if not stem:
        return []
    return [label(name) for name in source_names(sources) if stem in sources[name]]


def lookup(sources: dict[str, dict[str, Entry]], pane_label: str,
           stem: str | None) -> Entry | None:
    """The entry a pane label names for `stem`, or None if it names no source."""
    if not stem or not pane_label.startswith("[") or not pane_label.endswith("]"):
        return None
    return sources.get(pane_label[1:-1], {}).get(stem)


# What a *live* companion's source is called when a benchmark file of the same name is
# already on disk. The collision is real and not hypothetical: `logs/external/
# gigaam-v3.jsonl` is the 2026-09-11 benchmark of the very engine that now also runs
# beside every dictation, so on any recording covered by both there are two different
# answers from one engine name -- decoded from different bytes (the archived mp3 there,
# the untouched capture here) by different onnxruntime builds. Showing one and silently
# dropping the other would be the worst of the three options.
LIVE_SUFFIX = " (live)"


def overlay(sources: dict[str, dict[str, "Entry"]], stem: str | None,
            companions: dict[str, dict]) -> dict[str, dict[str, "Entry"]]:
    """`sources` plus this recording's own live companion transcripts.

    A per-selection view, not a mutation: the file sources are loaded once for the whole
    archive and companions belong to one record, so this is rebuilt each time a recording
    is selected and `sources` is never touched.

    A companion with no usable text -- one whose engine failed, which `make_companion`
    records with an `error` and an empty string -- contributes no source at all, the same
    rule `load()` applies to a file with no usable line: a combo entry that resolves to a
    blank pane is worse than no entry, because the pane cannot say why it is blank. The
    reason is in the record and in the log, which is where a failure belongs.
    """
    if not stem or not companions:
        return sources
    merged = dict(sources)
    for engine, companion in companions.items():
        text = companion.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        ms = companion.get("asr_ms")
        name = engine if engine not in sources else f"{engine}{LIVE_SUFFIX}"
        merged[name] = {stem: Entry(text=text, ms=_ms({"ms": ms}))}
    return merged


def _ms(row: dict) -> float | None:
    for key in _MS_KEYS:
        value = row.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _read_file(path: Path) -> dict[str, Entry]:
    out: dict[str, Entry] = {}
    bad = 0
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if not isinstance(row, dict):
                bad += 1
                continue
            stem, text = row.get("stem"), row.get("text")
            if not isinstance(stem, str) or not isinstance(text, str):
                bad += 1
                continue
            out[stem] = Entry(text=text, ms=_ms(row))
    if bad:
        log.info("%s: skipped %d unreadable line(s)", path.name, bad)
    return out


def load(dir_path: Path) -> dict[str, dict[str, Entry]]:
    """`{source name: {stem: Entry}}` for every `*.jsonl` in `dir_path`.

    A source whose file holds no usable line at all is left out entirely, so an empty or
    half-written file cannot put a label in the combo that resolves to nothing.
    """
    sources: dict[str, dict[str, Entry]] = {}
    try:
        paths = sorted(p for p in dir_path.glob(f"*{SUFFIX}") if p.is_file())
    except OSError:  # no directory, or one that cannot be listed
        return sources
    for path in paths:
        try:
            entries = _read_file(path)
        except OSError as exc:
            log.info("could not read %s: %s", path, exc)
            continue
        if entries:
            sources[path.stem] = entries
            log.info("external transcripts: %s, %d recording(s)", path.stem, len(entries))
    return sources
