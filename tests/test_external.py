"""The external-transcript sidecar: another engine's answers, read tolerantly.

Everything here is about the contract in `external.py`'s docstring -- nothing raises, a
source that cannot answer for a recording contributes no pane, and none of it ever
touches `dataset/`.
"""

from __future__ import annotations

import json

from pushtotalk import external


def _write(dir_path, name: str, rows: list[dict]) -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / f"{name}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8")


def test_a_missing_directory_is_no_sources_not_an_error(tmp_path) -> None:
    assert external.load(tmp_path / "nope") == {}


def test_each_file_is_one_source_named_by_its_stem(tmp_path) -> None:
    _write(tmp_path, "gigaam-v3", [{"stem": "ptt_1", "text": "one"}])
    _write(tmp_path, "other", [{"stem": "ptt_1", "text": "two"}])
    sources = external.load(tmp_path)
    assert sorted(sources) == ["gigaam-v3", "other"]
    assert sources["gigaam-v3"]["ptt_1"].text == "one"


def test_the_decode_time_is_read_under_any_of_its_three_spellings(tmp_path) -> None:
    """A benchmark file writes `infer_ms`, this project's own records write `asr_ms`, and
    `ms` is the plain name -- all three have to work, or dropping a file in would need a
    conversion step whose only job is renaming a key."""
    _write(tmp_path, "src", [
        {"stem": "a", "text": "x", "ms": 1.0},
        {"stem": "b", "text": "x", "infer_ms": 2.0},
        {"stem": "c", "text": "x", "asr_ms": 3.0},
        {"stem": "d", "text": "x"},
    ])
    entries = external.load(tmp_path)["src"]
    assert [entries[k].ms for k in ("a", "b", "c", "d")] == [1.0, 2.0, 3.0, None]


def test_a_bool_is_not_a_decode_time(tmp_path) -> None:
    """`True` is an int in Python and would otherwise read as one millisecond."""
    _write(tmp_path, "src", [{"stem": "a", "text": "x", "ms": True}])
    assert external.load(tmp_path)["src"]["a"].ms is None


def test_unreadable_lines_are_skipped_and_the_rest_of_the_file_still_loads(tmp_path) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "src.jsonl").write_text(
        '{"stem": "a", "text": "good"}\n'
        "not json at all\n"
        "[1, 2, 3]\n"                       # valid json, wrong shape
        '{"stem": "b"}\n'                   # no text
        '{"text": "no stem"}\n'
        "\n"
        '{"stem": "c", "text": "also good"}\n',
        encoding="utf-8")
    entries = external.load(tmp_path)["src"]
    assert sorted(entries) == ["a", "c"]


def test_a_file_with_nothing_usable_contributes_no_source(tmp_path) -> None:
    """Otherwise an empty or half-written file puts a label in the combo that resolves to
    nothing, and a pane that is blank for no stateable reason is worse than no pane."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "empty.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "junk.jsonl").write_text("nonsense\n", encoding="utf-8")
    assert external.load(tmp_path) == {}


def test_only_jsonl_files_are_read(tmp_path) -> None:
    _write(tmp_path, "src", [{"stem": "a", "text": "x"}])
    (tmp_path / "notes.txt").write_text('{"stem": "a", "text": "x"}\n', encoding="utf-8")
    assert list(external.load(tmp_path)) == ["src"]


def test_a_label_cannot_collide_with_a_decode_label() -> None:
    """A decode's label always starts with `#` and the fixed entries are fixed strings,
    so bracketing is what keeps the three kinds of combo entry apart."""
    assert external.label("gigaam-v3") == "[gigaam-v3]"
    assert not external.label("x").startswith("#")


def test_only_sources_that_have_this_recording_offer_a_pane(tmp_path) -> None:
    _write(tmp_path, "has-it", [{"stem": "ptt_1", "text": "x"}])
    _write(tmp_path, "has-not", [{"stem": "ptt_2", "text": "y"}])
    sources = external.load(tmp_path)
    assert external.labels_for(sources, "ptt_1") == ["[has-it]"]
    assert external.labels_for(sources, "ptt_2") == ["[has-not]"]
    assert external.labels_for(sources, "ptt_3") == []
    assert external.labels_for(sources, None) == []


def test_lookup_resolves_a_label_and_ignores_one_that_names_no_source(tmp_path) -> None:
    _write(tmp_path, "src", [{"stem": "ptt_1", "text": "hello", "ms": 12.0}])
    sources = external.load(tmp_path)
    found = external.lookup(sources, "[src]", "ptt_1")
    assert (found.text, found.ms) == ("hello", 12.0)
    assert external.lookup(sources, "[src]", "ptt_2") is None
    assert external.lookup(sources, "[missing]", "ptt_1") is None
    assert external.lookup(sources, "#1  a decode", "ptt_1") is None
    assert external.lookup(sources, "My text (editable)", "ptt_1") is None


# ------------------------------------------------------------------ live companions
# A recording's own companion transcripts reach the panes through the same dict shape a
# benchmark file does -- see external.overlay.

def test_a_companion_becomes_a_source_for_that_recording() -> None:
    merged = external.overlay({}, "ptt_1",
                              {"gigaam-v3": {"text": "live", "asr_ms": 12.0}})
    assert external.labels_for(merged, "ptt_1") == ["[gigaam-v3]"]
    found = external.lookup(merged, "[gigaam-v3]", "ptt_1")
    assert (found.text, found.ms) == ("live", 12.0)


def test_a_benchmark_file_and_a_live_companion_are_both_reachable() -> None:
    """The collision is real: logs/external/gigaam-v3.jsonl is the benchmark of the very
    engine that now also runs beside every dictation, and on a recording covered by both
    there are two different answers from one name. Showing one and dropping the other
    would be the worst of the three options."""
    sources = {"gigaam-v3": {"ptt_1": external.Entry("from the benchmark")}}
    merged = external.overlay(sources, "ptt_1", {"gigaam-v3": {"text": "from just now"}})
    assert external.labels_for(merged, "ptt_1") == ["[gigaam-v3]", "[gigaam-v3 (live)]"]
    assert external.lookup(merged, "[gigaam-v3]", "ptt_1").text == "from the benchmark"
    assert external.lookup(merged, "[gigaam-v3 (live)]", "ptt_1").text == "from just now"


def test_overlay_does_not_touch_the_dict_it_was_given() -> None:
    """The file sources are loaded once for the whole archive; this is a per-selection
    view of them."""
    sources = {"gigaam-v3": {"ptt_1": external.Entry("bench")}}
    external.overlay(sources, "ptt_1", {"gigaam-v3": {"text": "live"}})
    assert sources == {"gigaam-v3": {"ptt_1": external.Entry("bench")}}


def test_a_failed_companion_contributes_no_source() -> None:
    """Same rule `load()` applies to a file with no usable line: an entry that resolves
    to a blank pane is worse than no entry, because the pane cannot say why it is
    blank."""
    merged = external.overlay({}, "ptt_1",
                              {"gigaam-v3": {"text": "", "error": "no model"}})
    assert external.labels_for(merged, "ptt_1") == []


def test_overlay_with_nothing_to_add_is_the_original() -> None:
    sources = {"src": {"ptt_1": external.Entry("x")}}
    assert external.overlay(sources, "ptt_1", {}) is sources
    assert external.overlay(sources, None, {"e": {"text": "y"}}) is sources
