"""Archiving and reading the archive back.

`dataset/` itself is gitignored (the owner's voice) and cannot be relied on in CI, so the
round trip is tested against a synthetic tone, and `list_entries`/`verdict` against
hand-built fixtures in a tmp_path -- never against the real archive.
"""

from __future__ import annotations

import json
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
    assert record["schema"] == archive.SCHEMA == 1
    assert record["stem"] == "ptt_20260824_120803_6"
    assert record["recorded_at"] == "2026-08-24T12:08:03"
    assert record["duration_s"] == 589.0
    assert record["rating"] is None
    assert record["correction"] is None
    decode = record["decodes"][0]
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
    decodes = archive.read_record(tmp_path, "ptt_20260824_120000_1")["decodes"]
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
    assert archive.read_record(tmp_path, "ptt_a")["decodes"][0]["text"] == "fresh"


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
    assert archive.read_record(tmp_path, "ptt_a")["decodes"][0]["text"] == "first"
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
    decodes = archive.read_record(tmp_path, "ptt_a")["decodes"]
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
    decodes = archive.read_record(tmp_path, "ptt_a")["decodes"]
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
    assert len(record["decodes"]) == 1  # neither touched the decodes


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
    assert record["decodes"][0]["text"] == "archived text"
    assert record["decodes"][0]["settings"] is None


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
    assert [d["text"] for d in record["decodes"]] == ["the old sidecar", "a re-run"]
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
    decode = record["decodes"][0]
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
    assert len(archive.read_record(tmp_path, "ptt_a")["decodes"]) == 1


def test_migrate_does_not_touch_a_record_written_by_the_app(tmp_path) -> None:
    """A live entry already has its record, with real settings in it; migration must not
    replace that with a settings-less reconstruction from a sidecar that is not there."""
    archive.store(tmp_path, "ptt_a", _tone(0.2), SAMPLE_RATE, "live text", "live text",
                  duration_s=1.0, asr_ms=100.0, asr_settings={"compute_type": "float16"})
    report = archive.migrate(tmp_path)
    assert (report.created, report.already) == (0, 1)
    decode = archive.read_record(tmp_path, "ptt_a")["decodes"][0]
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
        assert [d["text"] for d in record["decodes"]] == [f"text {index}"]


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
