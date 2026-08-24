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


# ------------------------------------------------------------------ write_last_capture / read_last_capture
def test_write_last_capture_round_trips_bit_identical(tmp_path) -> None:
    samples = _tone(1.0)
    path = tmp_path / "last_capture.wav"
    archive.write_last_capture(path, samples, SAMPLE_RATE)
    decoded = archive.read_last_capture(path)
    # This is the whole point of the feature: unlike the lossy mp3 round trip above,
    # this must be exact, not approximate.
    assert decoded.dtype == np.float32
    assert decoded.shape == samples.shape
    assert np.array_equal(decoded, samples)


def test_write_last_capture_overwrites_the_previous_file(tmp_path) -> None:
    path = tmp_path / "last_capture.wav"
    archive.write_last_capture(path, _tone(1.0, freq=440.0), SAMPLE_RATE)
    second = _tone(0.5, freq=880.0)
    archive.write_last_capture(path, second, SAMPLE_RATE)
    decoded = archive.read_last_capture(path)
    assert np.array_equal(decoded, second)


def test_write_last_capture_never_raises_on_a_write_failure(tmp_path, monkeypatch, caplog) -> None:
    path = tmp_path / "last_capture.wav"

    def _boom(*args, **kwargs):
        raise OSError("disk is full")

    monkeypatch.setattr(archive.av, "open", _boom)
    with caplog.at_level("ERROR"):
        archive.write_last_capture(path, _tone(0.2), SAMPLE_RATE)  # must not raise
    assert "last-capture debug file" in caplog.text
    assert not path.exists()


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


# ------------------------------------------------------------------ store() metadata
def test_store_with_no_timing_writes_no_meta_json(tmp_path) -> None:
    archive.store(tmp_path, "ptt_20260819_120000_1", _tone(0.2), SAMPLE_RATE, "x", "x")
    assert not (tmp_path / "ptt_20260819_120000_1.meta.json").exists()


def test_store_with_timing_writes_meta_json(tmp_path) -> None:
    archive.store(tmp_path, "ptt_20260819_120000_1", _tone(0.2), SAMPLE_RATE, "x", "x",
                 duration_s=1.5, asr_ms=250.0)
    entry = archive.list_entries(tmp_path)[0]
    assert entry.meta is not None
    meta = archive.read_meta(entry)
    assert meta == {"duration_s": 1.5, "asr_ms": 250.0}


def test_read_meta_is_none_with_no_sidecar(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    assert entry.meta is None
    assert archive.read_meta(entry) is None


def test_read_meta_is_none_on_corrupt_json(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    (tmp_path / "ptt_20260819_120000_1.meta.json").write_text("not json", encoding="utf-8")
    entry = archive.list_entries(tmp_path)[0]
    assert archive.read_meta(entry) is None


# ------------------------------------------------------------------ rating
def test_write_rating_and_read_rating_round_trip(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    archive.write_rating(entry, "ideal")
    entry2 = archive.list_entries(tmp_path)[0]
    assert entry2.rating is not None
    assert archive.read_rating(entry2) == "ideal"


def test_write_rating_rejects_an_unknown_token(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    with pytest.raises(ValueError):
        archive.write_rating(entry, "excellent")


def test_write_rating_overwrites_an_existing_rating(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    archive.write_rating(entry, "bad")
    archive.write_rating(entry, "ideal")
    entry2 = archive.list_entries(tmp_path)[0]
    assert archive.read_rating(entry2) == "ideal"


def test_read_rating_is_none_with_no_sidecar(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    assert entry.rating is None
    assert archive.read_rating(entry) is None


def test_read_rating_is_none_for_an_unknown_token(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    (tmp_path / "ptt_20260819_120000_1.rating.txt").write_text("meh", encoding="utf-8")
    entry = archive.list_entries(tmp_path)[0]
    assert archive.read_rating(entry) is None


# ------------------------------------------------------------------ entry_for
def test_entry_for_matches_list_entries(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hi", raw="subtitles by amara")
    listed = archive.list_entries(tmp_path)[0]
    direct = archive.entry_for(tmp_path, "ptt_20260819_120000_1")
    assert direct == listed


def test_entry_for_is_none_with_no_txt(tmp_path) -> None:
    (tmp_path / "ptt_20260819_120000_1.mp3").write_bytes(b"x")
    assert archive.entry_for(tmp_path, "ptt_20260819_120000_1") is None


def test_entry_for_is_none_for_a_stem_that_does_not_exist(tmp_path) -> None:
    assert archive.entry_for(tmp_path, "ptt_20260819_120000_1") is None


# ------------------------------------------------------------------ looks_unpunctuated
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Привет, как дела? Всё хорошо.", False),
        ("Hello, this is a normal sentence.", False),
        ("привет как дела все хорошо приходи завтра", True),
        ("", False),
        ("   ", False),
        ("123 456", False),  # no letters to judge case from
        ("Однословный", False),  # no punctuation, but starts upper-case
    ],
)
def test_looks_unpunctuated(text, expected) -> None:
    assert archive.looks_unpunctuated(text) is expected
