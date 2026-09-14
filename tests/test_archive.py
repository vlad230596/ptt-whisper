"""Archiving and reading the archive back.

`dataset/` itself is gitignored (the owner's voice) and cannot be relied on in CI, so the
round trip is tested against a synthetic tone, and `list_entries`/`verdict` against
hand-built fixtures in a tmp_path -- never against the real archive.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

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


# ------------------------------------------------------------------ write_raw_capture / read_raw_capture
# CHANGED 2026-08-25 from a single always-overwritten file (write_last_capture/
# read_last_capture) to an N-deep ring keyed by stem -- see CLAUDE.md's "audio_source /
# raw_capture_keep" decision and BACKLOG item 21. Stems below use the real
# `ptt_<date>_<time>_<seq>` shape so `_parse_timestamp` (what pruning sorts by) can
# actually parse them.
def test_write_raw_capture_round_trips_bit_identical(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    samples = _tone(1.0)
    stem = "ptt_20260101_000001_1"
    written = archive.write_raw_capture(dir_path, stem, samples, SAMPLE_RATE, keep=2)
    assert written == dir_path / f"{stem}.raw.wav"
    decoded = archive.read_raw_capture(dir_path, stem)
    # This is the whole point of the feature: unlike the lossy mp3 round trip above,
    # this must be exact, not approximate.
    assert decoded.dtype == np.float32
    assert decoded.shape == samples.shape
    assert np.array_equal(decoded, samples)


def test_write_raw_capture_keep_zero_writes_nothing(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    written = archive.write_raw_capture(dir_path, "ptt_20260101_000001_1", _tone(0.1),
                                        SAMPLE_RATE, keep=0)
    assert written is None
    assert not dir_path.exists()


def test_write_raw_capture_keeps_only_the_newest_keep_files(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    stems = ["ptt_20260101_000001_1", "ptt_20260101_000002_1", "ptt_20260101_000003_1"]
    for stem in stems:
        archive.write_raw_capture(dir_path, stem, _tone(0.1), SAMPLE_RATE, keep=2)
    remaining = sorted(p.name for p in dir_path.glob("*.raw.wav"))
    assert remaining == [f"{stems[1]}.raw.wav", f"{stems[2]}.raw.wav"]


def test_write_raw_capture_prunes_by_sequence_within_the_same_second(tmp_path) -> None:
    """`_parse_timestamp` resolves to whole seconds and throws the trailing `_<seq>` away,
    so before `_ring_sort_key` the order of two same-second stems was whatever `glob`
    returned -- and the pruner then deleted an arbitrary one of them. The sequence number
    exists for precisely this (`App._next_seq`), and for FAILED_CAPTURE_DIR the file it
    could have picked is the one somebody is about to run `ptt recover` on."""
    dir_path = tmp_path / "raw_captures"
    same_second = [f"ptt_20260101_000001_{n}" for n in (1, 2, 3)]
    for stem in same_second:
        archive.write_raw_capture(dir_path, stem, _tone(0.1), SAMPLE_RATE, keep=2)
    remaining = sorted(p.name for p in dir_path.glob("*.raw.wav"))
    assert remaining == [f"{same_second[1]}.raw.wav", f"{same_second[2]}.raw.wav"]
    # And the listing agrees with the pruner, which is the other half of the same rule.
    assert archive.list_raw_captures(dir_path) == [same_second[2], same_second[1]]


def test_list_raw_captures_is_newest_first(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    stems = ["ptt_20260101_000001_1", "ptt_20260101_000002_1", "ptt_20260101_000003_1"]
    for stem in stems:
        archive.write_raw_capture(dir_path, stem, _tone(0.1), SAMPLE_RATE, keep=10)
    assert archive.list_raw_captures(dir_path) == list(reversed(stems))


def test_list_raw_captures_tolerates_a_directory_that_was_never_written_to(
        tmp_path) -> None:
    """A ring nothing has been written to is "nothing kept", not an error -- the normal
    state of FAILED_CAPTURE_DIR on a machine where every dictation has worked, which is
    what `ptt recover` asks first."""
    assert archive.list_raw_captures(tmp_path / "never") == []


def test_write_raw_capture_prunes_by_stem_timestamp_not_write_order(tmp_path) -> None:
    """Writing out of chronological order must still prune to the newest *stems*, not the
    newest *files on disk* -- the whole reason pruning parses the embedded timestamp
    instead of trusting mtime."""
    dir_path = tmp_path / "raw_captures"
    older, newer, newest = ("ptt_20260101_000001_1", "ptt_20260101_000002_1",
                            "ptt_20260101_000003_1")
    archive.write_raw_capture(dir_path, newest, _tone(0.1), SAMPLE_RATE, keep=2)
    archive.write_raw_capture(dir_path, older, _tone(0.1), SAMPLE_RATE, keep=2)
    archive.write_raw_capture(dir_path, newer, _tone(0.1), SAMPLE_RATE, keep=2)
    remaining = sorted(p.name for p in dir_path.glob("*.raw.wav"))
    assert remaining == sorted([f"{newer}.raw.wav", f"{newest}.raw.wav"])


def test_write_raw_capture_never_raises_on_a_write_failure(tmp_path, monkeypatch, caplog) -> None:
    dir_path = tmp_path / "raw_captures"

    def _boom(*args, **kwargs):
        raise OSError("disk is full")

    monkeypatch.setattr(archive.av, "open", _boom)
    with caplog.at_level("ERROR"):
        result = archive.write_raw_capture(dir_path, "ptt_20260101_000001_1", _tone(0.2),
                                           SAMPLE_RATE, keep=2)  # must not raise
    assert result is None
    assert "raw capture" in caplog.text


def test_read_raw_capture_with_no_stem_reads_the_newest(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    older, newer = "ptt_20260101_000001_1", "ptt_20260101_000002_1"
    archive.write_raw_capture(dir_path, older, _tone(0.1, freq=440.0), SAMPLE_RATE, keep=5)
    newer_samples = _tone(0.1, freq=880.0)
    archive.write_raw_capture(dir_path, newer, newer_samples, SAMPLE_RATE, keep=5)
    decoded = archive.read_raw_capture(dir_path)
    assert np.array_equal(decoded, newer_samples)


def test_read_raw_capture_raises_when_the_ring_is_empty(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    dir_path.mkdir()
    with pytest.raises(FileNotFoundError):
        archive.read_raw_capture(dir_path)


def test_read_raw_capture_with_an_unknown_stem_raises(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    dir_path.mkdir()
    with pytest.raises(FileNotFoundError):
        archive.read_raw_capture(dir_path, "ptt_20260101_000001_1")


# ------------------------------------------------------------------ raw_capture_path_if_exists
def test_raw_capture_path_if_exists_finds_a_written_capture(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    stem = "ptt_20260101_000001_1"
    archive.write_raw_capture(dir_path, stem, _tone(0.1), SAMPLE_RATE, keep=2)
    path = archive.raw_capture_path_if_exists(dir_path, stem)
    assert path is not None and path.is_file()


def test_raw_capture_path_if_exists_is_none_for_an_unknown_stem(tmp_path) -> None:
    dir_path = tmp_path / "raw_captures"
    dir_path.mkdir()
    assert archive.raw_capture_path_if_exists(dir_path, "ptt_20260101_000001_1") is None


def test_raw_capture_path_if_exists_never_raises_on_a_missing_directory(tmp_path) -> None:
    """Unlike read_raw_capture, which raises like any deliberate lookup, this one only
    ever answers a yes/no question -- even the directory not existing yet is a legitimate
    "no" (a fresh machine with raw_capture_keep=0 never creates it)."""
    assert archive.raw_capture_path_if_exists(
        tmp_path / "does_not_exist", "ptt_20260101_000001_1") is None


# ------------------------------------------------------------------ mp3_roundtrip
def test_mp3_roundtrip_returns_lossy_audio_of_roughly_the_same_length(tmp_path) -> None:
    samples = _tone(1.0)
    roundtripped = archive.mp3_roundtrip(samples, SAMPLE_RATE)
    assert roundtripped.dtype == np.float32
    assert abs(len(roundtripped) - len(samples)) < SAMPLE_RATE * 0.2
    # Exercises the real codec rather than a no-op: a genuine mp3 round trip does not
    # come back bit-identical.
    assert not np.array_equal(roundtripped[: len(samples)], samples)


def test_mp3_roundtrip_cleans_up_its_temp_file(monkeypatch) -> None:
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def spy_mkstemp(*args, **kwargs):
        handle, name = real_mkstemp(*args, **kwargs)
        created.append(name)
        return handle, name

    monkeypatch.setattr(archive.tempfile, "mkstemp", spy_mkstemp)
    archive.mp3_roundtrip(_tone(0.2), SAMPLE_RATE)
    assert created
    assert not Path(created[0]).exists()


def test_mp3_roundtrip_cleans_up_its_temp_file_even_on_failure(monkeypatch) -> None:
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def spy_mkstemp(*args, **kwargs):
        handle, name = real_mkstemp(*args, **kwargs)
        created.append(name)
        return handle, name

    def _boom(*args, **kwargs):
        raise OSError("encode failed")

    monkeypatch.setattr(archive.tempfile, "mkstemp", spy_mkstemp)
    monkeypatch.setattr(archive, "encode_mp3", _boom)
    with pytest.raises(OSError):
        archive.mp3_roundtrip(_tone(0.2), SAMPLE_RATE)
    assert created
    assert not Path(created[0]).exists()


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


# ------------------------------------------------------------------ the cheap scan
# `scan_stems` is what the review window asks instead of `list_entries` when the question
# is only "has anything changed" -- one os.scandir and no file reads, against 223 ms of
# JSON parsing for 557 recordings. It has to agree with `list_entries` about which stems
# are recordings, or the window would show a different archive depending on which of the
# two last answered.
def test_scan_stems_on_an_empty_directory(tmp_path) -> None:
    assert archive.scan_stems(tmp_path) == {}


def test_scan_stems_on_a_directory_that_is_not_there(tmp_path) -> None:
    assert archive.scan_stems(tmp_path / "nope") == {}


def test_scan_stems_agrees_with_list_entries_about_what_is_a_recording(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hi", raw="subtitles by amara")
    _make_pair(tmp_path, "ptt_20260819_130000_2")
    # An mp3 with nothing holding a transcript is not an entry -- but it *is* a stem
    # `scan_stems` reports, because it cannot tell without opening the record. The review
    # window drops it when the read comes back None, which is the same thing
    # `list_entries` does.
    (tmp_path / "ptt_20260819_140000_3.mp3").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not ours", encoding="utf-8")

    scanned = archive.scan_stems(tmp_path)

    assert set(scanned) == {"ptt_20260819_120000_1", "ptt_20260819_130000_2",
                            "ptt_20260819_140000_3"}
    assert {e.stem for e in archive.list_entries(tmp_path)} <= set(scanned)


def test_scan_stems_ignores_a_stem_with_no_mp3(tmp_path) -> None:
    """A `.raw.wav` left in the wrong directory, or a record whose audio was deleted:
    neither is a recording, and `entry_for` says so too."""
    (tmp_path / "ptt_20260819_120000_1.json").write_text("{}", encoding="utf-8")
    assert archive.scan_stems(tmp_path) == {}


def test_scan_stems_groups_a_multi_dot_sidecar_under_its_own_stem(tmp_path) -> None:
    """`Path.stem` of `ptt_x.raw.txt` is `ptt_x.raw`, which would make the sidecar look
    like a recording of its own -- and make a `ptt fix` invisible to an open window."""
    _make_pair(tmp_path, "ptt_20260819_120000_1", raw="dropped", fixed="corrected")
    scanned = archive.scan_stems(tmp_path)
    assert set(scanned) == {"ptt_20260819_120000_1"}
    assert {part[0] for part in scanned["ptt_20260819_120000_1"]} == {
        "mp3", "txt", "raw.txt", "fixed.txt"}


def test_scan_stems_notices_a_record_being_rewritten(tmp_path) -> None:
    stem = "ptt_20260819_120000_1"
    _make_pair(tmp_path, stem, text="hi")
    before = archive.scan_stems(tmp_path)
    (tmp_path / f"{stem}.json").write_text('{"schema": 3}', encoding="utf-8")
    after = archive.scan_stems(tmp_path)
    assert before[stem] != after[stem]


def test_scan_stems_notices_a_sidecar_appearing(tmp_path) -> None:
    stem = "ptt_20260819_120000_1"
    _make_pair(tmp_path, stem, text="hi")
    before = archive.scan_stems(tmp_path)
    archive.write_rating(archive.entry_for(tmp_path, stem), "ideal")
    assert archive.scan_stems(tmp_path)[stem] != before[stem]


def test_scan_stems_is_unchanged_when_nothing_is_touched(tmp_path) -> None:
    """The whole point: the cheap path has to be able to say "no" as well as "yes"."""
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    _make_pair(tmp_path, "ptt_20260819_130000_2")
    assert archive.scan_stems(tmp_path) == archive.scan_stems(tmp_path)


def test_stems_newest_first_matches_list_entries_order(tmp_path) -> None:
    for stem in ("ptt_20260819_120000_1", "ptt_20260819_180000_1",
                 "ptt_20260819_090000_1", "ptt_not_the_expected_shape"):
        _make_pair(tmp_path, stem)
    ordered = archive.stems_newest_first(archive.scan_stems(tmp_path))
    assert ordered == [e.stem for e in archive.list_entries(tmp_path)]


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
def test_confirm_correct_records_the_transcript_verbatim(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hello world")
    entry = archive.list_entries(tmp_path)[0]
    written = archive.confirm_correct(entry)
    assert written == tmp_path / "ptt_20260819_120000_1.json"
    assert archive.read_record(tmp_path, "ptt_20260819_120000_1")["correction"] == (
        "hello world")
    entry2 = archive.list_entries(tmp_path)[0]
    assert archive.verdict(entry2) == "confirmed"


def test_confirm_correct_overwrites_an_earlier_correction(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="hello world")
    entry = archive.list_entries(tmp_path)[0]
    archive.write_correction(entry, "old correction")
    archive.confirm_correct(archive.entry_for(tmp_path, "ptt_20260819_120000_1"))
    assert archive.read_record(tmp_path, "ptt_20260819_120000_1")["correction"] == (
        "hello world")


def test_write_correction_writes_the_given_text(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="wrong")
    entry = archive.list_entries(tmp_path)[0]
    archive.write_correction(entry, "the actual correct text")
    entry2 = archive.list_entries(tmp_path)[0]
    assert archive.entry_correction(entry2) == "the actual correct text"
    assert archive.verdict(entry2) == "corrected"


def test_write_correction_strips_the_trailing_newline(tmp_path) -> None:
    """The legacy `.fixed.txt` always carried one and the archived text did not, which is
    what `verdict()` had to normalise around; the record just does not store it."""
    _make_pair(tmp_path, "ptt_20260819_120000_1")
    entry = archive.list_entries(tmp_path)[0]
    archive.write_correction(entry, "already has one\n")
    assert archive.read_record(tmp_path, "ptt_20260819_120000_1")["correction"] == (
        "already has one")


# ------------------------------------------- the reference, as the review window uses it
# The one-click "make this decode the reference" flow in review.py stands on three facts
# about this module. They are pinned here rather than only through the window's fake dpg,
# because they are the archive's contract and not the window's.
def test_writing_a_decodes_text_as_the_correction_reads_as_corrected(tmp_path) -> None:
    """The common case: the reference is a decode that came out right under other
    settings, not something anybody typed."""
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="what was pasted")
    stem = "ptt_20260819_120000_1"
    archive.append_decode(tmp_path, stem,
                          archive.make_decode("the good one", source="review"))
    entry = archive.entry_for(tmp_path, stem)
    archive.write_correction(entry, "the good one")
    assert archive.verdict(archive.entry_for(tmp_path, stem)) == "corrected"


def test_confirm_correct_is_what_keeps_a_decode_equal_to_the_transcript_confirmed(
    tmp_path,
) -> None:
    """review.py branches to `confirm_correct` when the chosen decode *is* the
    transcript, so `verdict`'s three states keep meaning what they mean -- "confirmed"
    for "it was already right", "corrected" for "another decode was better"."""
    stem = "ptt_20260819_120000_1"
    _make_pair(tmp_path, stem, text="what was pasted")
    entry = archive.entry_for(tmp_path, stem)
    assert archive.verdict(entry) == "unreviewed"
    archive.confirm_correct(entry)
    assert archive.verdict(archive.entry_for(tmp_path, stem)) == "confirmed"


def test_an_entry_read_before_a_correction_keeps_answering_with_the_old_one(
    tmp_path,
) -> None:
    """`Entry` carries the record it was built from -- a snapshot, not a live view. This
    is why review.py re-reads the selected entry after every reference write
    (`_refresh_selected_entry`) instead of trusting the object it already has; without
    that, the pane showing "Reference (saved)" and the recordings table's Verdict column
    would both keep painting the pre-write value.
    """
    stem = "ptt_20260819_120000_1"
    _make_pair(tmp_path, stem, text="what was pasted")
    # A real record on disk, so `entry_for` caches one -- an entry with none falls
    # through to a fresh read every time and never goes stale in the first place.
    archive.append_decode(tmp_path, stem,
                          archive.make_decode("what was pasted", source="live"))
    stale = archive.entry_for(tmp_path, stem)
    archive.write_correction(stale, "the good one")
    assert stale.record is not None  # it has one, and it is now out of date
    assert archive.entry_correction(stale) is None
    assert archive.verdict(stale) == "unreviewed"
    fresh = archive.entry_for(tmp_path, stem)
    assert archive.entry_correction(fresh) == "the good one"
    assert archive.verdict(fresh) == "corrected"


def test_the_correction_is_stored_stripped_so_an_exact_match_is_meaningful(
    tmp_path,
) -> None:
    """review.py's `is_reference` compares a decode's text with the saved reference
    exactly (after a strip on both sides). That is only a usable test because
    `set_correction` normalises what it stores."""
    stem = "ptt_20260819_120000_1"
    _make_pair(tmp_path, stem, text="what was pasted")
    entry = archive.entry_for(tmp_path, stem)
    archive.write_correction(entry, "  the good one \n")
    assert archive.read_record(tmp_path, stem)["correction"] == "the good one"


# ------------------------------------------------------------------ store() metadata
def test_store_with_no_timing_records_none(tmp_path) -> None:
    archive.store(tmp_path, "ptt_20260819_120000_1", _tone(0.2), SAMPLE_RATE, "x", "x")
    entry = archive.list_entries(tmp_path)[0]
    assert archive.read_meta(entry) is None
    assert not (tmp_path / "ptt_20260819_120000_1.meta.json").exists()


def test_store_with_timing_records_it(tmp_path) -> None:
    archive.store(tmp_path, "ptt_20260819_120000_1", _tone(0.2), SAMPLE_RATE, "x", "x",
                 duration_s=1.5, asr_ms=250.0)
    entry = archive.list_entries(tmp_path)[0]
    assert archive.read_meta(entry) == {"duration_s": 1.5, "asr_ms": 250.0}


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
    assert archive.read_rating(entry2) == "ideal"
    assert not (tmp_path / "ptt_20260819_120000_1.rating.txt").exists()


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


# ------------------------------------------------------------------ the record: append and read
def test_append_decode_creates_the_record_with_every_field(tmp_path) -> None:
    """The full shape the sweep is written against -- if any of these key names move, the
    sweep's output stops being readable by everything else."""
    settings = {"compute_type": "float16", "batch_mode": "sequential",
                "speech_pad_ms": 400, "hotwords": "git numpy", "temperature": None}
    archive.append_decode(
        tmp_path, "ptt_20260824_120803_6",
        archive.make_decode("расшифровка", raw_text="расшифровка. Продолжение следует.",
                            source="sweep", preset="pad600", repeat=3,
                            asr_ms=1234.5, settings=settings),
        duration_s=589.0,
    )
    record = archive.read_record(tmp_path, "ptt_20260824_120803_6")
    assert record["schema"] == archive.SCHEMA == 4
    # The settings live on the run, once, no matter how many attempts share them.
    assert [r["settings"] for r in record["runs"]] == [settings]
    assert "settings" not in record["runs"][0]["attempts"][0]
    assert record["stem"] == "ptt_20260824_120803_6"
    assert record["recorded_at"] == "2026-08-24T12:08:03"
    assert record["duration_s"] == 589.0
    assert record["rating"] is None
    assert record["correction"] is None
    decode = archive.iter_decodes(record)[0]
    assert decode["source"] == "sweep"
    assert decode["preset"] == "pad600"
    assert decode["repeat"] == 3
    assert decode["text"] == "расшифровка"
    assert decode["raw_text"] == "расшифровка. Продолжение следует."
    assert decode["asr_ms"] == 1234.5
    assert decode["settings"] == settings
    assert decode["at"].startswith("20")


def test_append_decode_preserves_every_earlier_decode_in_order(tmp_path) -> None:
    """The owner's durability requirement in one test: six finished passes must all be on
    disk, in the order they finished, no matter what the seventh does."""
    for index in range(6):
        archive.append_decode(
            tmp_path, "ptt_20260824_120000_1",
            archive.make_decode(f"pass {index}", source="sweep",
                                preset=f"preset{index}", repeat=index + 1),
        )
    decodes = archive.iter_decodes(archive.read_record(tmp_path, "ptt_20260824_120000_1"))
    assert [d["text"] for d in decodes] == [f"pass {i}" for i in range(6)]
    assert [d["repeat"] for d in decodes] == [1, 2, 3, 4, 5, 6]


def test_append_decode_keeps_the_first_duration_s(tmp_path) -> None:
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("x"), duration_s=12.0)
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("y"), duration_s=99.0)
    assert archive.read_record(tmp_path, "ptt_a")["duration_s"] == 12.0


def test_make_decode_drops_a_raw_text_that_matches_the_text(tmp_path) -> None:
    decode = archive.make_decode("same text", raw_text="same text\n")
    assert decode["raw_text"] is None


def test_make_decode_rejects_an_unknown_source() -> None:
    with pytest.raises(ValueError):
        archive.make_decode("x", source="overnight")


def test_make_decode_capture_source_defaults_to_none() -> None:
    """Not applicable to a live decode (never read back from either file) and unknown for
    anything else that predates this field -- None either way."""
    assert archive.make_decode("x")["capture_source"] is None


@pytest.mark.parametrize("value", archive.VALID_CAPTURE_SOURCES)
def test_make_decode_accepts_a_valid_capture_source(value) -> None:
    assert archive.make_decode("x", capture_source=value)["capture_source"] == value


def test_make_decode_rejects_an_unknown_capture_source() -> None:
    with pytest.raises(ValueError):
        archive.make_decode("x", capture_source="from_the_ether")


def test_append_decode_round_trips_capture_source(tmp_path) -> None:
    archive.append_decode(
        tmp_path, "ptt_a",
        archive.make_decode("x", source="review", capture_source="raw_capture"),
    )
    decodes = archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))
    assert decodes[0]["capture_source"] == "raw_capture"


def test_read_record_is_none_when_there_is_none(tmp_path) -> None:
    assert archive.read_record(tmp_path, "ptt_nothing_here") is None


def test_read_record_is_none_on_corrupt_json(tmp_path) -> None:
    (tmp_path / "ptt_a.json").write_text("{not json at all", encoding="utf-8")
    assert archive.read_record(tmp_path, "ptt_a") is None


def test_read_record_is_none_on_a_json_scalar(tmp_path) -> None:
    """Valid JSON, wrong shape -- still "nothing usable", not an exception."""
    (tmp_path / "ptt_a.json").write_text('"just a string"', encoding="utf-8")
    assert archive.read_record(tmp_path, "ptt_a") is None


def test_appending_to_a_corrupt_record_moves_it_aside_instead_of_overwriting(
    tmp_path, caplog,
) -> None:
    """A parse error is not proof the contents are worthless -- it may be the only copy
    of hours of sweep output, so it is quarantined, not clobbered."""
    (tmp_path / "ptt_a.json").write_text("{truncated mid-write", encoding="utf-8")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("fresh"))
    assert (tmp_path / "ptt_a.json.corrupt").read_text(
        encoding="utf-8") == "{truncated mid-write"
    assert archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))[0]["text"] == "fresh"


def test_an_interrupted_write_leaves_the_previous_record_intact(tmp_path, monkeypatch) -> None:
    """The reason every write goes through a temp file: a crash partway must cost the
    newest append, never the six passes already recorded."""
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("first"))
    before = (tmp_path / "ptt_a.json").read_text(encoding="utf-8")

    def boom(temp_name, path):
        raise OSError("disk went away")

    monkeypatch.setattr(archive, "_replace_with_retry", boom)
    with pytest.raises(OSError):
        archive.append_decode(tmp_path, "ptt_a", archive.make_decode("second"))

    assert (tmp_path / "ptt_a.json").read_text(encoding="utf-8") == before
    assert archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))[0]["text"] == "first"
    # And no half-written temp file left lying next to it.
    assert [p.name for p in tmp_path.iterdir()] == ["ptt_a.json"]


def test_concurrent_appends_from_several_threads_all_land(tmp_path) -> None:
    """The in-process half of the locking. The cross-process half is the same lock file,
    exercised by `test_concurrent_appends_from_several_processes_all_land` below."""
    import threading

    def worker(index: int) -> None:
        for repeat in range(10):
            archive.append_decode(
                tmp_path, "ptt_a",
                archive.make_decode(f"{index}-{repeat}", source="sweep",
                                    preset=str(index), repeat=repeat),
            )

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    decodes = archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))
    assert len(decodes) == 40
    assert len({d["text"] for d in decodes}) == 40


def test_concurrent_appends_from_several_processes_all_land(tmp_path) -> None:
    """Two separate interpreters appending to the same record, which is exactly what a
    sweep running while the app is live and dictating does. An in-process lock cannot
    cover this; the `O_CREAT|O_EXCL` lock file is what does."""
    import subprocess
    import sys

    script = tmp_path / "appender.py"
    script.write_text(
        "import sys\n"
        "sys.path.insert(0, sys.argv[3])\n"
        "from pushtotalk import archive\n"
        "for repeat in range(15):\n"
        "    archive.append_decode(\n"
        "        sys.argv[1], 'ptt_a',\n"
        "        archive.make_decode(sys.argv[2] + '-' + str(repeat), source='sweep',\n"
        "                            preset=sys.argv[2], repeat=repeat))\n",
        encoding="utf-8",
    )
    root = str(Path(archive.__file__).resolve().parent.parent)
    procs = [
        subprocess.Popen([sys.executable, str(script), str(tmp_path), tag, root])
        for tag in ("a", "b", "c")
    ]
    for proc in procs:
        assert proc.wait(timeout=120) == 0
    decodes = archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))
    assert len(decodes) == 45, [d["text"] for d in decodes]
    assert len({d["text"] for d in decodes}) == 45


# ------------------------------------------------------------------ rating / correction on the record
def test_set_rating_and_set_correction_round_trip(tmp_path) -> None:
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("text"))
    archive.set_rating(tmp_path, "ptt_a", "normal")
    archive.set_correction(tmp_path, "ptt_a", "  the right text\n")
    record = archive.read_record(tmp_path, "ptt_a")
    assert record["rating"] == "normal"
    assert record["correction"] == "the right text"
    assert len(archive.iter_decodes(record)) == 1  # neither touched the decodes


def test_set_rating_rejects_an_unknown_token(tmp_path) -> None:
    with pytest.raises(ValueError):
        archive.set_rating(tmp_path, "ptt_a", "excellent")


def test_set_rating_on_a_legacy_entry_migrates_it_first(tmp_path) -> None:
    """Every write path rebuilds a missing record from the sidecars, so an entry migrates
    itself the first time anything rates or corrects it -- and its transcript comes along
    rather than being lost."""
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="archived text")
    archive.set_rating(tmp_path, "ptt_20260819_120000_1", "bad")
    record = archive.read_record(tmp_path, "ptt_20260819_120000_1")
    assert record["rating"] == "bad"
    assert archive.iter_decodes(record)[0]["text"] == "archived text"
    assert archive.iter_decodes(record)[0]["settings"] is None


# ------------------------------------------------------------------ record vs. legacy sidecars
def test_entry_text_prefers_the_record_over_a_legacy_txt(tmp_path) -> None:
    """A `.txt` and a record that disagree: the record wins. (Nothing produces this
    state on its own -- appending to a legacy entry migrates the `.txt` in as the first
    decode, which the next test covers -- so it is written by hand here.)"""
    _make_pair(tmp_path, "ptt_a", text="the old sidecar")
    (tmp_path / "ptt_a.json").write_text(
        json.dumps(archive.new_record("ptt_a") | {
            "decodes": [archive.make_decode("the record")]}),
        encoding="utf-8")
    assert archive.entry_text(archive.entry_for(tmp_path, "ptt_a")) == "the record"


def test_appending_to_a_legacy_entry_keeps_its_transcript_first(tmp_path) -> None:
    """The auto-migration in every write path: the archived `.txt` becomes decode 0, so
    the review table keeps showing what was actually pasted, and the new decode is
    appended after it."""
    _make_pair(tmp_path, "ptt_a", text="the old sidecar")
    archive.append_decode(tmp_path, "ptt_a",
                          archive.make_decode("a re-run", source="review"))
    record = archive.read_record(tmp_path, "ptt_a")
    assert [d["text"] for d in archive.iter_decodes(record)] == ["the old sidecar", "a re-run"]
    assert archive.entry_text(archive.entry_for(tmp_path, "ptt_a")) == "the old sidecar"


def test_entry_text_falls_back_to_a_legacy_txt(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a", text="the old sidecar")
    assert archive.entry_text(archive.entry_for(tmp_path, "ptt_a")) == "the old sidecar"


def test_entry_text_ignores_sweep_decodes_appended_later(tmp_path) -> None:
    """A sweep appends dozens of decodes; the review table must still show the live one."""
    (tmp_path / "ptt_a.mp3").write_bytes(b"x")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("what was pasted"))
    archive.append_decode(tmp_path, "ptt_a",
                          archive.make_decode("a sweep experiment", source="sweep",
                                              preset="pad600", repeat=1))
    assert archive.entry_text(archive.entry_for(tmp_path, "ptt_a")) == "what was pasted"


def test_entry_raw_text_comes_from_the_record(tmp_path) -> None:
    (tmp_path / "ptt_a.mp3").write_bytes(b"x")
    archive.append_decode(tmp_path, "ptt_a",
                          archive.make_decode("clean", raw_text="clean. Amara.org"))
    assert archive.entry_raw_text(archive.entry_for(tmp_path, "ptt_a")) == "clean. Amara.org"


def test_entry_raw_text_falls_back_to_a_legacy_raw_txt(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a", text="clean", raw="clean. Amara.org")
    assert archive.entry_raw_text(archive.entry_for(tmp_path, "ptt_a")) == "clean. Amara.org"


def test_read_rating_falls_back_to_a_legacy_rating_txt(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a")
    (tmp_path / "ptt_a.rating.txt").write_text("ideal\n", encoding="utf-8")
    assert archive.read_rating(archive.entry_for(tmp_path, "ptt_a")) == "ideal"


def test_read_meta_falls_back_to_a_legacy_meta_json(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a")
    (tmp_path / "ptt_a.meta.json").write_text('{"duration_s": 2.5, "asr_ms": 300.0}',
                                              encoding="utf-8")
    assert archive.read_meta(archive.entry_for(tmp_path, "ptt_a")) == {
        "duration_s": 2.5, "asr_ms": 300.0}


def test_verdict_reads_a_legacy_fixed_txt_when_the_record_has_no_correction(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a", text="wrong text", fixed="right text")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("wrong text"))
    entry = archive.entry_for(tmp_path, "ptt_a")
    assert archive.entry_correction(entry) == "right text"
    assert archive.verdict(entry) == "corrected"


def test_a_hand_edited_fixed_txt_wins_over_an_older_record(tmp_path) -> None:
    """`ptt fix` hands a plain file to the editor and seeds the record with the same text;
    the only thing that can make them differ afterwards is a save, so the newer one is
    the later intent."""
    import os as _os
    import time as _time

    _make_pair(tmp_path, "ptt_a", text="archived")
    archive.set_correction(tmp_path, "ptt_a", "archived")
    fixed = tmp_path / "ptt_a.fixed.txt"
    fixed.write_text("hand edited\n", encoding="utf-8")
    record = tmp_path / "ptt_a.json"
    _os.utime(fixed, (_time.time() + 10, _time.time() + 10))
    assert archive.entry_correction(archive.entry_for(tmp_path, "ptt_a")) == "hand edited"
    # ... and the reverse: a record written afterwards wins again.
    _os.utime(record, (_time.time() + 20, _time.time() + 20))
    assert archive.entry_correction(archive.entry_for(tmp_path, "ptt_a")) == "archived"


def test_entry_for_accepts_a_recording_with_a_record_and_no_txt(tmp_path) -> None:
    (tmp_path / "ptt_a.mp3").write_bytes(b"x")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("only in the record"))
    entry = archive.entry_for(tmp_path, "ptt_a")
    assert entry is not None and entry.record is not None
    assert len(archive.list_entries(tmp_path)) == 1


def test_entry_for_is_still_none_with_neither_a_record_nor_a_txt(tmp_path) -> None:
    (tmp_path / "ptt_a.mp3").write_bytes(b"x")
    assert archive.entry_for(tmp_path, "ptt_a") is None


# ------------------------------------------------------------------ migration
def _legacy_entry(data_dir, stem, **kwargs) -> None:
    _make_pair(data_dir, stem, **kwargs)


def test_migrate_builds_a_record_from_every_sidecar(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_20260819_120000_1", text="archived text",
               raw="archived text. Amara.org", fixed="corrected text")
    (tmp_path / "ptt_20260819_120000_1.rating.txt").write_text("normal\n", encoding="utf-8")
    (tmp_path / "ptt_20260819_120000_1.meta.json").write_text(
        '{"duration_s": 8.5, "asr_ms": 640.0}', encoding="utf-8")

    report = archive.migrate(tmp_path)

    assert (report.scanned, report.created, report.already) == (1, 1, 0)
    assert (report.corrections, report.ratings, report.with_meta) == (1, 1, 1)
    record = archive.read_record(tmp_path, "ptt_20260819_120000_1")
    assert record["duration_s"] == 8.5
    assert record["correction"] == "corrected text"
    assert record["rating"] == "normal"
    decode = archive.iter_decodes(record)[0]
    assert decode["text"] == "archived text"
    assert decode["raw_text"] == "archived text. Amara.org"
    assert decode["asr_ms"] == 640.0
    assert decode["source"] == "live"
    assert decode["repeat"] == 0
    # Genuinely unknown, and it must stay visibly unknown rather than be back-filled
    # from whatever settings.json happens to say today -- that guesswork is the whole
    # reason BACKLOG item 18 asked for this.
    assert decode["settings"] is None
    assert decode["at"] == "2026-08-19T12:00:00"


def test_migrate_leaves_every_legacy_file_exactly_where_it_was(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a", text="archived text", raw="raw", fixed="fixed")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    archive.migrate(tmp_path)
    after = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert set(before) < set(after)
    assert all(after[name] == data for name, data in before.items())


def test_migrate_is_idempotent(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a", text="archived text")
    first = archive.migrate(tmp_path)
    written = (tmp_path / "ptt_a.json").read_text(encoding="utf-8")
    second = archive.migrate(tmp_path)
    assert (first.created, first.already) == (1, 0)
    assert (second.created, second.already) == (0, 1)
    assert (tmp_path / "ptt_a.json").read_text(encoding="utf-8") == written
    assert len(archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))) == 1


def test_migrate_does_not_touch_a_record_written_by_the_app(tmp_path) -> None:
    """A live entry already has its record, with real settings in it; migration must not
    replace that with a settings-less reconstruction from a sidecar that is not there."""
    archive.store(tmp_path, "ptt_a", _tone(0.2), SAMPLE_RATE, "live text", "live text",
                  duration_s=1.0, asr_ms=100.0, asr_settings={"compute_type": "float16"})
    report = archive.migrate(tmp_path)
    assert (report.created, report.already) == (0, 1)
    decode = archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))[0]
    assert decode["settings"] == {"compute_type": "float16"}


def test_migrate_dry_run_writes_nothing(tmp_path) -> None:
    _make_pair(tmp_path, "ptt_a", text="archived text")
    report = archive.migrate(tmp_path, dry_run=True)
    assert report.created == 1
    assert not (tmp_path / "ptt_a.json").exists()


def test_migrate_reports_an_mp3_with_no_transcript(tmp_path) -> None:
    (tmp_path / "ptt_orphan.mp3").write_bytes(b"x")
    _make_pair(tmp_path, "ptt_a", text="archived text")
    report = archive.migrate(tmp_path)
    assert report.mp3_without_text == ["ptt_orphan"]
    assert report.created == 1
    assert not (tmp_path / "ptt_orphan.json").exists()


def test_migrate_reports_a_transcript_with_no_mp3(tmp_path) -> None:
    (tmp_path / "ptt_orphan.txt").write_text("text with no audio\n", encoding="utf-8")
    _make_pair(tmp_path, "ptt_a", text="archived text")
    report = archive.migrate(tmp_path)
    assert report.text_without_mp3 == ["ptt_orphan"]


def test_migrate_does_not_mistake_a_sidecar_for_a_transcript(tmp_path) -> None:
    """`.raw.txt`/`.fixed.txt`/`.rating.txt` all end in `.txt` and none of them is an
    entry of its own."""
    _make_pair(tmp_path, "ptt_a", text="archived text", raw="raw", fixed="fixed")
    (tmp_path / "ptt_a.rating.txt").write_text("bad\n", encoding="utf-8")
    assert archive.legacy_text_stems(tmp_path) == ["ptt_a"]
    assert archive.migrate(tmp_path).text_without_mp3 == []


def test_migrate_round_trips_every_transcript_exactly_once(tmp_path) -> None:
    """The bulk check the real 160-entry run was verified with, in miniature: one record
    per recording, each holding exactly one decode, each with the right text."""
    for index in range(20):
        _make_pair(tmp_path, f"ptt_202608{index:02d}_120000_1", text=f"text {index}")
    report = archive.migrate(tmp_path)
    assert report.created == 20
    assert len(list(tmp_path.glob("ptt_*.json"))) == 20
    for index in range(20):
        record = archive.read_record(tmp_path, f"ptt_202608{index:02d}_120000_1")
        assert [d["text"] for d in archive.iter_decodes(record)] == [f"text {index}"]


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


# ------------------------------------------------------------------ schema 2: runs
# The grouping itself, and the schema 1 -> 2 upgrade that has to be lossless for the 171
# records already on disk. Everything above works in flat decodes and does not care which
# schema produced them, which is the point -- these are the tests that do care.

def test_repeating_a_decode_with_the_same_settings_stores_the_settings_once(tmp_path) -> None:
    """The whole reason schema 2 exists: eight repeats of one preset used to write the
    same ~14-key settings block eight times."""
    settings = {"speech_pad_ms": 600, "batch_mode": "sequential", "temperature": [0.0]}
    for repeat in range(1, 5):
        archive.append_decode(
            tmp_path, "ptt_a",
            archive.make_decode(f"pass {repeat}", source="sweep", preset="pad600",
                                repeat=repeat, settings=settings))
    record = archive.read_record(tmp_path, "ptt_a")
    assert len(record["runs"]) == 1
    assert record["runs"][0]["settings"] == settings
    assert record["runs"][0]["preset"] == "pad600"
    assert [a["text"] for a in record["runs"][0]["attempts"]] == [
        "pass 1", "pass 2", "pass 3", "pass 4"]
    # ... and unfolding gives back exactly what a flat reader had before.
    assert [(d["preset"], d["settings"], d["repeat"])
            for d in archive.iter_decodes(record)] == [
        ("pad600", settings, r) for r in range(1, 5)]


def test_a_different_setting_starts_a_new_run(tmp_path) -> None:
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode(
        "a", source="sweep", preset="baseline", settings={"speech_pad_ms": 400}))
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode(
        "b", source="sweep", preset="pad600", settings={"speech_pad_ms": 600}))
    runs = archive.read_record(tmp_path, "ptt_a")["runs"]
    assert [r["settings"]["speech_pad_ms"] for r in runs] == [400, 600]


def test_settings_fold_regardless_of_key_order_or_tuple_versus_list(tmp_path) -> None:
    """`effective_options()` reports `temperature` as a tuple and the file holds a list;
    a re-run must join the run already on disk rather than start an identical second one."""
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode(
        "first", source="review",
        settings={"temperature": (0.0, 0.2), "batch_mode": "sequential"}))
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode(
        "second", source="review",
        settings={"batch_mode": "sequential", "temperature": [0.0, 0.2]}))
    record = archive.read_record(tmp_path, "ptt_a")
    assert len(record["runs"]) == 1
    assert len(record["runs"][0]["attempts"]) == 2


def test_upgrade_folds_a_schema_1_record_without_losing_a_decode() -> None:
    settings = {"speech_pad_ms": 400}
    old = {
        "schema": 1, "stem": "ptt_a", "recorded_at": None, "duration_s": 3.0,
        "rating": "normal", "correction": "fixed",
        "decodes": [
            {"at": "1", "source": "live", "preset": None, "repeat": 0,
             "text": "live", "raw_text": None, "asr_ms": 10.0, "settings": None},
            {"at": "2", "source": "sweep", "preset": "baseline", "repeat": 1,
             "text": "s1", "raw_text": None, "asr_ms": 20.0, "settings": settings},
            {"at": "3", "source": "sweep", "preset": "baseline", "repeat": 2,
             "text": "s2", "raw_text": None, "asr_ms": 21.0, "settings": settings},
        ],
    }
    new = archive.upgrade(dict(old))
    assert new["schema"] == 4
    assert "decodes" not in new
    assert [r["preset"] for r in new["runs"]] == [None, "baseline"]
    assert [len(r["attempts"]) for r in new["runs"]] == [1, 2]
    assert new["rating"] == "normal" and new["correction"] == "fixed"
    # Lossless: unfolding reproduces the original list, field for field and in order.
    assert archive.iter_decodes(new) == old["decodes"]


def test_read_record_upgrades_a_schema_1_file_on_disk(tmp_path) -> None:
    """160 records were written in schema 1; no reader may have to know that."""
    (tmp_path / "ptt_a.json").write_text(json.dumps({
        "schema": 1, "stem": "ptt_a", "decodes": [
            {"at": "1", "source": "live", "preset": None, "repeat": 0,
             "text": "archived", "raw_text": None, "asr_ms": None, "settings": None}]},
    ), encoding="utf-8")
    record = archive.read_record(tmp_path, "ptt_a")
    assert record["schema"] == 4
    assert archive.iter_decodes(record)[0]["text"] == "archived"
    # Reading is not writing: the file itself is untouched until something appends.
    assert json.loads((tmp_path / "ptt_a.json").read_text(encoding="utf-8"))["schema"] == 1


def test_appending_to_a_schema_1_record_rewrites_it_in_the_current_schema(tmp_path) -> None:
    (tmp_path / "ptt_a.json").write_text(json.dumps({
        "schema": 1, "stem": "ptt_a", "decodes": [
            {"at": "1", "source": "live", "preset": None, "repeat": 0,
             "text": "archived", "raw_text": None, "asr_ms": None, "settings": None}]},
    ), encoding="utf-8")
    archive.append_decode(tmp_path, "ptt_a",
                          archive.make_decode("a re-run", source="review"))
    on_disk = json.loads((tmp_path / "ptt_a.json").read_text(encoding="utf-8"))
    assert on_disk["schema"] == 4 and "decodes" not in on_disk
    assert [d["text"] for d in archive.iter_decodes(on_disk)] == ["archived", "a re-run"]


def test_migrate_upgrades_records_already_on_disk(tmp_path) -> None:
    (tmp_path / "ptt_20260819_120000_1.mp3").write_bytes(b"x")
    (tmp_path / "ptt_20260819_120000_1.json").write_text(json.dumps({
        "schema": 1, "stem": "ptt_20260819_120000_1", "decodes": [
            {"at": "1", "source": "live", "preset": None, "repeat": 0,
             "text": "archived", "raw_text": None, "asr_ms": None, "settings": None}]},
    ), encoding="utf-8")
    dry = archive.migrate(tmp_path, dry_run=True)
    assert (dry.upgraded, dry.created, dry.already) == (1, 0, 0)
    assert json.loads(
        (tmp_path / "ptt_20260819_120000_1.json").read_text(encoding="utf-8")
    )["schema"] == 1
    report = archive.migrate(tmp_path)
    assert (report.upgraded, report.created, report.already) == (1, 0, 0)
    again = archive.migrate(tmp_path)
    assert (again.upgraded, again.created, again.already) == (0, 0, 1)


def test_upgrade_keeps_runs_when_an_old_writer_added_a_flat_decode_beside_them(tmp_path) -> None:
    """A background instance still running pre-schema-2 code appends a flat `decodes`
    list to a record that already has `runs`. Folding must add to them, not replace them
    -- getting this wrong silently deletes every earlier decode."""
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("grouped"))
    on_disk = json.loads((tmp_path / "ptt_a.json").read_text(encoding="utf-8"))
    on_disk["decodes"] = [archive.make_decode("from the old writer", source="sweep")]
    (tmp_path / "ptt_a.json").write_text(json.dumps(on_disk), encoding="utf-8")
    texts = [d["text"] for d in archive.iter_decodes(archive.read_record(tmp_path, "ptt_a"))]
    assert texts == ["grouped", "from the old writer"]


# ------------------------------------------------------------------ schema 3: companions
# What a *second* recogniser made of the same recording (see archive.SCHEMA for why this
# is a flat list beside `runs` rather than a kind of run).

def test_a_companion_carries_the_engine_that_produced_it() -> None:
    companion = archive.make_companion("gigaam-v3", "hello", asr_ms=12.0,
                                       settings={"engine": "gigaam-v3"})
    assert companion["engine"] == "gigaam-v3"
    assert companion["text"] == "hello"
    assert companion["error"] is None
    assert companion["at"]


def test_a_companion_without_an_engine_name_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="name of the engine"):
        archive.make_companion("  ", "hello")


def test_a_companion_drops_raw_text_that_matches_the_filtered_one() -> None:
    """Its presence is the signal, exactly as in `make_decode`: `raw_text` only means
    anything when the hallucination filter actually changed something."""
    assert archive.make_companion("e", "same", raw_text="same")["raw_text"] is None
    assert archive.make_companion("e", "a", raw_text="a b")["raw_text"] == "a b"


def test_a_failed_companion_is_recorded_rather_than_omitted() -> None:
    """A record with no companion is indistinguishable from one where the engine was
    never enabled; a record with an empty one and a reason is not."""
    companion = archive.make_companion("gigaam-v3", "", error="OSError: no model")
    assert companion["error"] == "OSError: no model" and companion["text"] == ""


def test_appending_a_companion_creates_the_record_and_keeps_the_decodes(tmp_path) -> None:
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("whisper said this"))
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "gigaam said this"))
    record = archive.read_record(tmp_path, "ptt_a")
    assert [d["text"] for d in archive.iter_decodes(record)] == ["whisper said this"]
    assert [c["text"] for c in archive.iter_companions(record)] == ["gigaam said this"]


def test_a_companion_that_lands_before_the_decode_is_not_lost(tmp_path) -> None:
    """The normal order, in fact: the companion finishes about 1.5 s before Whisper, so
    it can reach the record before `store()` has created it."""
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "first"))
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("second"))
    record = archive.read_record(tmp_path, "ptt_a")
    assert archive.iter_companions(record)[0]["text"] == "first"
    assert archive.iter_decodes(record)[0]["text"] == "second"


def test_latest_companions_keeps_one_entry_per_engine(tmp_path) -> None:
    for text in ("old", "new"):
        archive.append_companion(tmp_path, "ptt_a",
                                 archive.make_companion("gigaam-v3", text))
    record = archive.read_record(tmp_path, "ptt_a")
    assert archive.latest_companions(record)["gigaam-v3"]["text"] == "new"


def test_a_record_from_an_older_build_reads_as_having_no_companions(tmp_path) -> None:
    (tmp_path / "ptt_a.json").write_text(json.dumps(
        {"schema": 2, "stem": "ptt_a", "runs": []}), encoding="utf-8")
    record = archive.read_record(tmp_path, "ptt_a")
    assert record["schema"] == archive.SCHEMA and record["companions"] == []


def test_a_malformed_companion_element_costs_that_one_entry_only(tmp_path) -> None:
    (tmp_path / "ptt_a.json").write_text(json.dumps(
        {"schema": 3, "stem": "ptt_a", "runs": [],
         "companions": ["not a dict", {"engine": "e", "text": "kept"}]}),
        encoding="utf-8")
    record = archive.read_record(tmp_path, "ptt_a")
    assert [c["text"] for c in archive.iter_companions(record)] == ["kept"]


def test_entry_text_prefers_the_engine_that_actually_pasted(tmp_path) -> None:
    """The inconsistency this closes: with `asr_engines: [whisper, gigaam-v3]` and
    `paste_engine: gigaam-v3`, the decode in `runs` is Whisper's and the text that
    reached the caret is a companion's. Without `paste_engine` on the record, every
    reader -- the review table, the verdict, `ptt fix` -- would name the wrong one."""
    (tmp_path / "ptt_a.mp3").write_bytes(b"")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("whisper text"),
                          paste_engine="gigaam-v3")
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "gigaam text"))
    entry = archive.entry_for(tmp_path, "ptt_a")
    assert archive.entry_text(entry) == "gigaam text"


def test_entry_text_still_reads_the_primary_decode_when_whisper_pasted(tmp_path) -> None:
    (tmp_path / "ptt_a.mp3").write_bytes(b"")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("whisper text"),
                          paste_engine="whisper")
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "gigaam text"))
    entry = archive.entry_for(tmp_path, "ptt_a")
    assert archive.entry_text(entry) == "whisper text"


def test_entry_text_falls_back_to_a_companion_when_there_is_no_decode(tmp_path) -> None:
    """A machine whose engine set has no Whisper in it archives every recording with an
    empty `runs` -- `runs` is Whisper's by construction. Without this the review table,
    the verdict and the run-on flag would all read those recordings as transcribing to
    nothing."""
    (tmp_path / "ptt_a.mp3").write_bytes(b"")
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "only answer"))
    entry = archive.entry_for(tmp_path, "ptt_a")
    assert archive.entry_text(entry) == "only answer"


def test_store_audio_writes_the_mp3_and_a_record_with_no_decode(tmp_path) -> None:
    samples = np.zeros(16000, dtype=np.float32)
    archive.store_audio(tmp_path, "ptt_a", samples, 16000, duration_s=1.0,
                        paste_engine="gigaam-v3")
    assert (tmp_path / "ptt_a.mp3").is_file()
    record = archive.read_record(tmp_path, "ptt_a")
    assert record["duration_s"] == 1.0
    assert record["paste_engine"] == "gigaam-v3"
    assert archive.iter_decodes(record) == []


def test_a_later_sweep_does_not_erase_what_the_live_dictation_recorded(tmp_path) -> None:
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("live"),
                          paste_engine="gigaam-v3")
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("swept", source="sweep"))
    assert archive.read_record(tmp_path, "ptt_a")["paste_engine"] == "gigaam-v3"


# --------------------------------------------------------- schema 4: the winner's origin
# *Which* answer the kept text was taken from. The text itself is not new and did not move
# -- it is still `correction`, still written only through `confirm_correct`/
# `write_correction`, still what `verdict` reads. See archive.SCHEMA for the shape and for
# why the identity is the answer's own `at`.

_WINNER_STEM = "ptt_20260819_120000_1"


def test_a_fresh_record_records_no_winner() -> None:
    record = archive.new_record("ptt_a")
    assert record["schema"] == archive.SCHEMA == 4
    assert record["winner_from"] is None
    assert archive.read_winner_from(record) is None


def test_upgrade_adds_the_winner_key_to_a_schema_2_record(tmp_path) -> None:
    old = {"schema": 2, "stem": "ptt_a",
           "runs": [{"preset": "pad600", "settings": {"batch_size": 8},
                     "attempts": [{"at": "t1", "text": "kept"}]}]}
    new = archive.upgrade(json.loads(json.dumps(old)))
    assert new["schema"] == 4
    assert new["winner_from"] is None
    assert new["runs"] == old["runs"]  # purely additive: the decodes are untouched
    assert new["companions"] == []


def test_upgrade_adds_the_winner_key_to_a_schema_3_record() -> None:
    old = {"schema": 3, "stem": "ptt_a", "runs": [],
           "companions": [{"at": "t1", "engine": "gigaam-v3", "text": "said this"}]}
    new = archive.upgrade(json.loads(json.dumps(old)))
    assert new["schema"] == 4 and new["winner_from"] is None
    assert new["companions"] == old["companions"]


def test_upgrade_keeps_a_winner_that_is_already_recorded() -> None:
    """`setdefault`, not an assignment -- a record an older build appended to must not
    lose what it already holds, the same rule the flat `decodes` fold follows."""
    origin = {"kind": "decode", "at": "t1"}
    new = archive.upgrade({"schema": 3, "stem": "ptt_a", "runs": [],
                           "winner_from": dict(origin)})
    assert new["winner_from"] == origin


def test_a_record_from_an_older_build_reads_as_having_no_winner(tmp_path) -> None:
    """And an append by this build does not corrupt it: the key arrives as None and the
    decodes that were there are all still there."""
    (tmp_path / "ptt_a.json").write_text(json.dumps(
        {"schema": 3, "stem": "ptt_a", "correction": "kept text",
         "runs": [{"preset": None, "settings": None,
                   "attempts": [{"at": "t1", "text": "first"}]}],
         "companions": []}), encoding="utf-8")

    record = archive.read_record(tmp_path, "ptt_a")
    assert record["schema"] == archive.SCHEMA and record["winner_from"] is None
    assert archive.read_winner_from(record) is None

    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("later", source="sweep"))
    record = archive.read_record(tmp_path, "ptt_a")
    assert record["winner_from"] is None
    assert record["correction"] == "kept text"
    assert [d["text"] for d in archive.iter_decodes(record)] == ["first", "later"]


# --------------------------------------------------------------- building an origin
def test_winner_origin_of_a_decode_is_its_own_at() -> None:
    decode = archive.make_decode("text", at="2026-09-14T10:00:00.123456")
    assert archive.winner_origin(decode) == {
        "kind": "decode", "at": "2026-09-14T10:00:00.123456"}


def test_winner_origin_of_a_companion_carries_the_engine_as_well() -> None:
    companion = archive.make_companion("gigaam-v3", "text", at="t1")
    assert archive.winner_origin(companion) == {
        "kind": "companion", "engine": "gigaam-v3", "at": "t1"}


def test_winner_origin_takes_an_engine_for_an_answer_that_does_not_carry_one() -> None:
    """A decode in `runs` is Whisper's by construction and names no engine; the argument
    is how a caller names one for an answer that does not."""
    origin = archive.winner_origin(archive.make_decode("text", at="t1"),
                                   engine="gigaam-v3")
    assert origin == {"kind": "companion", "engine": "gigaam-v3", "at": "t1"}


def test_winner_origin_needs_something_to_identify_the_answer_by() -> None:
    with pytest.raises(ValueError):
        archive.winner_origin({"text": "no at here"})
    with pytest.raises(ValueError):
        archive.winner_origin("not a dict at all")


# --------------------------------------------------------------- reading one back
@pytest.mark.parametrize("value", [
    None, "decode", 7, [], {}, {"kind": "decode"}, {"kind": "decode", "at": "  "},
    {"kind": "decode", "at": 3},
])
def test_an_unusable_winner_from_reads_as_nothing_recorded(value) -> None:
    """Tolerant like every other read here: a hand-mangled key costs the provenance, not
    the record."""
    assert archive.read_winner_from({"winner_from": value}) is None


def test_read_winner_from_tolerates_a_record_that_is_not_one() -> None:
    assert archive.read_winner_from(None) is None
    assert archive.read_winner_from({}) is None


def test_read_winner_from_infers_the_kind_when_the_file_omits_it() -> None:
    """The two shapes are distinguishable without `kind`, so a hand-edited file that
    leaves it out still means something perfectly clear."""
    assert archive.read_winner_from({"winner_from": {"at": "t1"}}) == {
        "kind": "decode", "at": "t1"}
    assert archive.read_winner_from(
        {"winner_from": {"at": "t1", "engine": "gigaam-v3"}}) == {
        "kind": "companion", "engine": "gigaam-v3", "at": "t1"}


# --------------------------------------------------------------- resolving one back
def test_resolve_winner_origin_finds_the_decode_it_names(tmp_path) -> None:
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("first", at="t1"))
    archive.append_decode(tmp_path, "ptt_a",
                          archive.make_decode("second", source="review", at="t2"))
    record = archive.read_record(tmp_path, "ptt_a")
    record["winner_from"] = {"kind": "decode", "at": "t2"}
    assert archive.resolve_winner_origin(record)["text"] == "second"


def test_resolve_winner_origin_finds_the_companion_it_names(tmp_path) -> None:
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "said this", at="t1"))
    record = archive.read_record(tmp_path, "ptt_a")
    record["winner_from"] = {"kind": "companion", "engine": "gigaam-v3", "at": "t1"}
    assert archive.resolve_winner_origin(record)["text"] == "said this"


def test_resolve_winner_origin_answers_none_for_an_at_that_is_not_there(tmp_path) -> None:
    """A legitimate state, not an error: the record may name an answer a corrupt or
    hand-edited file no longer holds, and the window says "unknown" rather than pointing
    confidently at a different one."""
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("first", at="t1"))
    record = archive.read_record(tmp_path, "ptt_a")
    record["winner_from"] = {"kind": "decode", "at": "long gone"}
    assert archive.resolve_winner_origin(record) is None
    assert archive.resolve_winner_origin(
        {"runs": [], "companions": [], "winner_from": None}) is None


def test_a_decode_and_a_companion_stamped_alike_do_not_resolve_to_each_other(
    tmp_path,
) -> None:
    """The two lists are searched by `kind`, so one `at` in both is still two answers."""
    archive.append_decode(tmp_path, "ptt_a", archive.make_decode("whisper said", at="t1"))
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "gigaam said", at="t1"))
    record = archive.read_record(tmp_path, "ptt_a")
    record["winner_from"] = {"kind": "companion", "engine": "gigaam-v3", "at": "t1"}
    assert archive.resolve_winner_origin(record)["text"] == "gigaam said"
    record["winner_from"] = {"kind": "decode", "at": "t1"}
    assert archive.resolve_winner_origin(record)["text"] == "whisper said"


def test_an_origin_naming_another_engine_does_not_resolve(tmp_path) -> None:
    archive.append_companion(tmp_path, "ptt_a",
                             archive.make_companion("gigaam-v3", "said this", at="t1"))
    record = archive.read_record(tmp_path, "ptt_a")
    record["winner_from"] = {"kind": "companion", "engine": "whisper", "at": "t1"}
    assert archive.resolve_winner_origin(record) is None


# --------------------------------------------------------------- writing the winner
def test_set_winner_from_a_decode_records_the_text_and_where_it_came_from(
    tmp_path,
) -> None:
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    decode = archive.make_decode("the good one", source="review", at="t2")
    archive.append_decode(tmp_path, _WINNER_STEM, decode)
    entry = archive.entry_for(tmp_path, _WINNER_STEM)

    written = archive.set_winner(entry, "the good one", archive.winner_origin(decode))

    assert written == tmp_path / f"{_WINNER_STEM}.json"
    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["correction"] == "the good one"
    assert record["winner_from"] == {"kind": "decode", "at": "t2"}
    assert archive.resolve_winner_origin(record)["text"] == "the good one"
    assert archive.verdict(archive.entry_for(tmp_path, _WINNER_STEM)) == "corrected"


def test_set_winner_from_a_companion_records_the_engine_too(tmp_path) -> None:
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    companion = archive.make_companion("gigaam-v3", "the good one", at="t2")
    archive.append_companion(tmp_path, _WINNER_STEM, companion)
    entry = archive.entry_for(tmp_path, _WINNER_STEM)

    archive.set_winner(entry, "the good one", archive.winner_origin(companion))

    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["correction"] == "the good one"
    assert record["winner_from"] == {"kind": "companion", "engine": "gigaam-v3",
                                     "at": "t2"}
    assert archive.resolve_winner_origin(record)["text"] == "the good one"


def test_set_winner_keeps_the_origin_of_an_answer_that_was_then_edited(tmp_path) -> None:
    """The owner's actual workflow -- take one of the answers and fix a word in it. The
    text is theirs; the answer they started from is still on file, and how much they
    changed is a pure function of the two strings, never stored."""
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    decode = archive.make_decode("the good one", source="review", at="t2")
    archive.append_decode(tmp_path, _WINNER_STEM, decode)
    entry = archive.entry_for(tmp_path, _WINNER_STEM)

    archive.set_winner(entry, "the good one, fixed", archive.winner_origin(decode))

    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["correction"] == "the good one, fixed"
    assert record["winner_from"] == {"kind": "decode", "at": "t2"}
    assert archive.resolve_winner_origin(record)["text"] == "the good one"


def test_set_winner_with_the_transcript_itself_reads_as_confirmed(tmp_path) -> None:
    """`verdict`'s three states must keep meaning what they mean: keeping the transcript
    is "confirmed" (through `confirm_correct`), keeping another answer is "corrected"."""
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    archive.append_decode(tmp_path, _WINNER_STEM,
                          archive.make_decode("what was pasted", at="t1"))
    entry = archive.entry_for(tmp_path, _WINNER_STEM)
    live = archive.primary_decode(archive.entry_record(entry))

    archive.set_winner(entry, "what was pasted", archive.winner_origin(live))

    fresh = archive.entry_for(tmp_path, _WINNER_STEM)
    assert archive.verdict(fresh) == "confirmed"
    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["winner_from"] == {"kind": "decode", "at": live["at"]}
    assert archive.resolve_winner_origin(record)["text"] == "what was pasted"


def test_set_winner_strips_what_it_stores_like_every_other_correction(tmp_path) -> None:
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    entry = archive.entry_for(tmp_path, _WINNER_STEM)
    archive.set_winner(entry, "  the good one \n", None)
    assert archive.read_record(tmp_path, _WINNER_STEM)["correction"] == "the good one"


def test_set_winner_refuses_an_origin_that_identifies_nothing(tmp_path) -> None:
    """`set_*` raises on an invalid value being *written*, the same distinction reading
    already makes -- a caller handing this over has a bug, not a preference."""
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    entry = archive.entry_for(tmp_path, _WINNER_STEM)
    with pytest.raises(ValueError):
        archive.set_winner(entry, "the good one", {"kind": "decode"})
    # And it refused before writing anything -- no record, no correction.
    assert archive.entry_correction(archive.entry_for(tmp_path, _WINNER_STEM)) is None


# ----------------------------------------------------- stale provenance is always cleared
def test_a_hand_typed_winner_clears_the_previous_origin(tmp_path) -> None:
    """None means "came from no answer on file", and that must erase the old origin --
    provenance pointing at an answer this text was not taken from reads as a fact."""
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    decode = archive.make_decode("the good one", source="review", at="t2")
    archive.append_decode(tmp_path, _WINNER_STEM, decode)
    archive.set_winner(archive.entry_for(tmp_path, _WINNER_STEM), "the good one",
                       archive.winner_origin(decode))

    archive.set_winner(archive.entry_for(tmp_path, _WINNER_STEM), "typed by hand", None)

    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["correction"] == "typed by hand"
    assert record["winner_from"] is None
    assert archive.resolve_winner_origin(record) is None


def test_a_direct_write_correction_clears_the_previous_origin(tmp_path) -> None:
    """`ptt fix` calls this one straight (see cli.py) and says nothing about an origin.
    The clearing lives in `set_correction` so no caller has to remember."""
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    decode = archive.make_decode("the good one", source="review", at="t2")
    archive.append_decode(tmp_path, _WINNER_STEM, decode)
    archive.set_winner(archive.entry_for(tmp_path, _WINNER_STEM), "the good one",
                       archive.winner_origin(decode))

    archive.write_correction(archive.entry_for(tmp_path, _WINNER_STEM),
                             "edited in an editor")

    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["correction"] == "edited in an editor"
    assert record["winner_from"] is None


def test_a_direct_confirm_correct_clears_the_previous_origin(tmp_path) -> None:
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    decode = archive.make_decode("the good one", source="review", at="t2")
    archive.append_decode(tmp_path, _WINNER_STEM, decode)
    archive.set_winner(archive.entry_for(tmp_path, _WINNER_STEM), "the good one",
                       archive.winner_origin(decode))

    archive.confirm_correct(archive.entry_for(tmp_path, _WINNER_STEM))

    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert record["correction"] == "what was pasted"
    assert record["winner_from"] is None


def test_set_correction_clears_it_too_and_so_does_clearing_the_text(tmp_path) -> None:
    archive.set_correction(tmp_path, "ptt_a", "kept",
                           winner_from={"kind": "decode", "at": "t1"})
    assert archive.read_record(tmp_path, "ptt_a")["winner_from"] == {
        "kind": "decode", "at": "t1"}
    archive.set_correction(tmp_path, "ptt_a", None)
    record = archive.read_record(tmp_path, "ptt_a")
    assert record["correction"] is None and record["winner_from"] is None


def test_the_text_and_the_origin_are_written_in_one_update(tmp_path, monkeypatch) -> None:
    """One locked read-modify-write, not two: a record must never be readable with the
    new text beside the old provenance, not even for the width of a second write."""
    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    decode = archive.make_decode("the good one", source="review", at="t2")
    archive.append_decode(tmp_path, _WINNER_STEM, decode)
    entry = archive.entry_for(tmp_path, _WINNER_STEM)

    seen: list[tuple] = []
    real_write = archive._write_record

    def spy(path, record):
        seen.append((record.get("correction"),
                     (record.get("winner_from") or {}).get("at")))
        real_write(path, record)

    monkeypatch.setattr(archive, "_write_record", spy)
    archive.set_winner(entry, "the good one", archive.winner_origin(decode))
    assert seen == [("the good one", "t2")]


def test_a_winner_written_while_a_sweep_appends_keeps_both(tmp_path) -> None:
    """The in-process half of the same lock `append_decode` is tested under: a sweep
    running beside the review window must not cost the winner, nor the winner a decode."""
    import threading

    _make_pair(tmp_path, _WINNER_STEM, text="what was pasted")
    entry = archive.entry_for(tmp_path, _WINNER_STEM)

    def sweep() -> None:
        for repeat in range(10):
            archive.append_decode(
                tmp_path, _WINNER_STEM,
                archive.make_decode(f"swept {repeat}", source="sweep", repeat=repeat))

    def winners() -> None:
        for index in range(10):
            archive.set_winner(entry, f"kept {index}",
                               {"kind": "decode", "at": f"t{index}"})

    threads = [threading.Thread(target=sweep), threading.Thread(target=winners)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    record = archive.read_record(tmp_path, _WINNER_STEM)
    assert len(archive.iter_decodes(record)) == 11  # the legacy live one plus ten swept
    assert record["correction"] == "kept 9"
    assert record["winner_from"] == {"kind": "decode", "at": "t9"}
