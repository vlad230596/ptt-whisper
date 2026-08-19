"""Archiving and reading the archive back.

`dataset/` itself is gitignored (the owner's voice) and cannot be relied on in CI, so the
round trip is tested against a synthetic tone, and `list_entries`/`verdict` against
hand-built fixtures in a tmp_path -- never against the real archive.
"""

from __future__ import annotations

import numpy as np
import pytest

from pushtotalk import archive


SAMPLE_RATE = 16000


def _tone(seconds: float, freq: float = 440.0) -> np.ndarray:
    t = np.linspace(0, seconds, int(seconds * SAMPLE_RATE), endpoint=False)
    return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


# ------------------------------------------------------------------ encode / decode round trip
def test_decode_mp3_recovers_roughly_the_same_length(tmp_path) -> None:
    samples = _tone(1.0)
    path = tmp_path / "tone.mp3"
    archive.encode_mp3(path, samples, SAMPLE_RATE)
    decoded = archive.decode_mp3(path, SAMPLE_RATE)
    # mp3 framing (1152 samples/frame) means the length is not exact; lossy encoding
    # means the samples are not exact either -- both are expected, see CLAUDE.md's
    # known-limitations note about the mp3 round trip moving borderline decodes.
    assert abs(len(decoded) - len(samples)) < SAMPLE_RATE * 0.2
    assert decoded.dtype == np.float32


def test_decode_mp3_at_a_different_rate_resamples(tmp_path) -> None:
    samples = _tone(1.0)
    path = tmp_path / "tone.mp3"
    archive.encode_mp3(path, samples, SAMPLE_RATE)
    decoded = archive.decode_mp3(path, 8000)
    assert abs(len(decoded) - 8000) < 8000 * 0.2


def test_decode_mp3_preserves_signal_energy(tmp_path) -> None:
    """Loose sanity check that this is not silence or noise: a 440 Hz tone at 0.5
    amplitude should decode back to something with real energy, not near-zero."""
    samples = _tone(1.0)
    path = tmp_path / "tone.mp3"
    archive.encode_mp3(path, samples, SAMPLE_RATE)
    decoded = archive.decode_mp3(path, SAMPLE_RATE)
    rms = float(np.sqrt(np.mean(np.square(decoded, dtype=np.float64))))
    assert rms > 0.2


# ------------------------------------------------------------------ list_entries / verdict
def _make_pair(data_dir, stem: str, text: str = "hello world",
              raw: str | None = None, fixed: str | None = None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / f"{stem}.mp3").write_bytes(b"not really mp3, list_entries never decodes it")
    (data_dir / f"{stem}.txt").write_text(text + "\n", encoding="utf-8")
    if raw is not None:
        (data_dir / f"{stem}.raw.txt").write_text(raw + "\n", encoding="utf-8")
    if fixed is not None:
        (data_dir / f"{stem}.fixed.txt").write_text(fixed + "\n", encoding="utf-8")


def test_list_entries_on_an_empty_directory(tmp_path) -> None:
    assert archive.list_entries(tmp_path) == []


def test_list_entries_skips_an_mp3_with_no_txt(tmp_path) -> None:
    (tmp_path / "ptt_20260819_120000_1.mp3").write_bytes(b"x")
    assert archive.list_entries(tmp_path) == []


def test_list_entries_pairs_up_the_optional_siblings(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hi", raw="subtitles by amara")
    entries = archive.list_entries(tmp_path)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.stem == "ptt_20260819_120000_1"
    assert entry.txt.is_file()
    assert entry.raw_txt is not None and entry.raw_txt.is_file()
    assert entry.fixed_txt is None


def test_list_entries_parses_the_timestamp_from_the_stem(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_143012_7")
    entry = archive.list_entries(tmp_path)[0]
    assert entry.timestamp is not None
    assert entry.timestamp.isoformat() == "2026-08-19T14:30:12"


def test_list_entries_tolerates_a_stem_that_does_not_match_the_format(tmp_path) -> None:
    # Must still start with "ptt_" -- that is what list_entries() globs on -- but not
    # otherwise match the <yyyymmdd>_<HHMMSS>_<seq> shape _parse_timestamp expects.
    _make_pair(tmp_path, "ptt_not_the_expected_shape")
    entry = archive.list_entries(tmp_path)[0]
    assert entry.timestamp is None


def test_list_entries_is_sorted_newest_first(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    _make_pair(tmp_path, "ptt_20260819_180000_1")
    _make_pair(tmp_path, "ptt_20260819_090000_1")
    stems = [e.stem for e in archive.list_entries(tmp_path)]
    assert stems == ["ptt_20260819_180000_1", "ptt_20260819_120000_1",
                     "ptt_20260819_090000_1"]


def test_verdict_unreviewed_with_no_fixed_txt(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    assert archive.verdict(entry) == "unreviewed"


def test_verdict_confirmed_when_fixed_matches_txt(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="same text", fixed="same text")
    entry = archive.list_entries(tmp_path)[0]
    assert archive.verdict(entry) == "confirmed"


def test_verdict_corrected_when_fixed_differs(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="wrong text", fixed="right text")
    entry = archive.list_entries(tmp_path)[0]
    assert archive.verdict(entry) == "corrected"


def test_verdict_ignores_surrounding_whitespace(tmp_path) -> None:
    """store() always writes a trailing newline; a verdict must not call that a
    correction."""
    data_dir = tmp_path
    data_dir.mkdir(parents=True, exist_ok=True)
    stem = "ptt_20260819_120000_1"
    (data_dir / f"{stem}.mp3").write_bytes(b"x")
    (data_dir / f"{stem}.txt").write_text("same text\n", encoding="utf-8")
    (data_dir / f"{stem}.fixed.txt").write_text("same text", encoding="utf-8")
    entry = archive.list_entries(data_dir)[0]
    assert archive.verdict(entry) == "confirmed"


# ------------------------------------------------------------------ confirm_correct / write_correction
def test_confirm_correct_copies_txt_verbatim(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hello world")
    entry = archive.list_entries(tmp_path)[0]
    fixed = archive.confirm_correct(entry)
    assert fixed == tmp_path / "ptt_20260819_120000_1.fixed.txt"
    assert fixed.read_text(encoding="utf-8") == entry.txt.read_text(encoding="utf-8")
    entry2 = archive.list_entries(tmp_path)[0]
    assert archive.verdict(entry2) == "confirmed"


def test_confirm_correct_overwrites_an_existing_fixed_txt(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hello world", fixed="old correction")
    entry = archive.list_entries(tmp_path)[0]
    archive.confirm_correct(entry)
    assert entry.fixed_txt.read_text(encoding="utf-8").strip() == "hello world"


def test_write_correction_writes_the_given_text(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="wrong")
    entry = archive.list_entries(tmp_path)[0]
    fixed = archive.write_correction(entry, "the actual correct text")
    assert fixed.read_text(encoding="utf-8") == "the actual correct text\n"
    entry2 = archive.list_entries(tmp_path)[0]
    assert archive.verdict(entry2) == "corrected"


def test_write_correction_does_not_double_the_trailing_newline(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    fixed = archive.write_correction(entry, "already has one\n")
    assert fixed.read_text(encoding="utf-8") == "already has one\n"
