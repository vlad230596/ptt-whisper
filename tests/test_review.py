"""The review window's guards -- the parts that must hold without opening a window.

Same split as tests/test_micui.py: no test here creates a Dear PyGui context (one
context per process is all Dear PyGui allows), and dpg-touching methods are exercised
through a small fake that records what was drawn, not through a real window.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pushtotalk import config as cfg
from pushtotalk import review as review_module
from pushtotalk import settings


@pytest.fixture(autouse=True)
def clean_state():
    yield
    if review_module._open.locked():
        review_module._open.release()
    review_module._close_requested.clear()


@pytest.fixture
def dataset_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(path))
    return path


@pytest.fixture
def review(dataset_dir):
    """A `_Review` built without ever touching Dear PyGui -- `__init__` makes no `dpg.*`
    call, so this is safe alongside the "no context" rule this file is built around."""
    return review_module._Review()


def _make_pair(data_dir, stem: str, text: str = "hello world",
              raw: str | None = None, fixed: str | None = None) -> None:
    (data_dir / f"{stem}.mp3").write_bytes(b"not really mp3")
    (data_dir / f"{stem}.txt").write_text(text + "\n", encoding="utf-8")
    if raw is not None:
        (data_dir / f"{stem}.raw.txt").write_text(raw + "\n", encoding="utf-8")
    if fixed is not None:
        (data_dir / f"{stem}.fixed.txt").write_text(fixed + "\n", encoding="utf-8")


# ------------------------------------------------------------------ lifecycle
def test_nothing_is_open_to_begin_with() -> None:
    assert review_module.is_open() is False


def test_a_second_window_is_refused_rather_than_opened() -> None:
    review_module._open.acquire()
    assert review_module.is_open() is True
    assert review_module.open_window() is False


def test_close_can_be_requested_from_another_thread() -> None:
    assert not review_module._close_requested.is_set()
    review_module.request_close()
    assert review_module._close_requested.is_set()


def test_the_import_alone_does_not_touch_dearpygui() -> None:
    import sys

    assert "dearpygui.dearpygui" not in sys.modules


# ------------------------------------------------------------------ pure helpers
@pytest.mark.parametrize(
    ("haystack", "query", "expected"),
    [
        ("Привет, мир", "", True),
        ("Привет, мир", "   ", True),
        ("Привет, мир", "мир", True),
        ("Привет, мир", "МИР", True),
        ("Привет, мир", "goodbye", False),
    ],
)
def test_matches_query(haystack, query, expected) -> None:
    assert review_module._matches_query(haystack, query) is expected


def test_filter_rows_keeps_only_matches() -> None:
    entries = [("a", "hello world"), ("b", "goodbye world"), ("c", "hello there")]
    assert review_module.filter_rows(entries, "hello") == [
        ("a", "hello world"), ("c", "hello there"),
    ]


def test_filter_rows_with_empty_query_keeps_everything() -> None:
    entries = [("a", "one"), ("b", "two")]
    assert review_module.filter_rows(entries, "") == entries


def test_stamp_text_formats_a_parsed_timestamp(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="hello there")
    from pushtotalk import archive

    entry = archive.list_entries(dataset_dir)[0]
    assert review_module.stamp_text(entry) == "2026-08-19 12:00:00"


def test_stamp_text_falls_back_to_the_stem() -> None:
    from pushtotalk import archive

    entry = archive.Entry(stem="ptt_not_the_expected_shape", mp3=None, txt=None,
                          raw_txt=None, fixed_txt=None, timestamp=None)
    assert review_module.stamp_text(entry) == "ptt_not_the_expected_shape"


def test_preview_text_collapses_whitespace() -> None:
    assert review_module.preview_text("hello   \n  there") == "hello there"


def test_preview_text_truncates_a_long_preview() -> None:
    preview = review_module.preview_text("x" * 200)
    assert preview.endswith("...")
    assert len(preview) < 200


def test_flag_text_is_empty_for_a_clean_entry() -> None:
    from pushtotalk import archive

    entry = archive.Entry(stem="s", mp3=Path("s.mp3"), txt=Path("s.txt"), raw_txt=None,
                          fixed_txt=None, timestamp=None)
    assert review_module.flag_text(entry, "Привет, мир.") == ""


def test_flag_text_marks_a_raw_txt(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", raw="subtitles by amara")
    from pushtotalk import archive

    entry = archive.list_entries(dataset_dir)[0]
    assert "[raw]" in review_module.flag_text(entry, "hello")


def test_flag_text_marks_the_unpunctuated_shape() -> None:
    from pushtotalk import archive

    entry = archive.Entry(stem="s", mp3=Path("s.mp3"), txt=Path("s.txt"), raw_txt=None,
                          fixed_txt=None, timestamp=None)
    assert review_module.flag_text(entry, "привет как дела все хорошо") == "!"


def test_duration_and_asr_text_are_an_em_dash_with_no_meta_json(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    from pushtotalk import archive

    entry = archive.list_entries(dataset_dir)[0]
    assert review_module.duration_text(entry) == "—"
    assert review_module.asr_text(entry) == "—"


def test_duration_and_asr_text_read_meta_json(dataset_dir) -> None:
    from pushtotalk import archive

    archive.store(dataset_dir, "ptt_20260819_120000_2",
                 np.zeros(1, dtype=np.float32), 16000, "x", "x",
                 duration_s=3.25, asr_ms=450.0)
    entry = archive.entry_for(dataset_dir, "ptt_20260819_120000_2")
    assert review_module.duration_text(entry) == "3.2s"
    assert review_module.asr_text(entry) == "0.45s"


def test_rating_text_is_an_em_dash_with_no_rating(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    from pushtotalk import archive

    entry = archive.list_entries(dataset_dir)[0]
    assert review_module.rating_text(entry) == "—"


def test_rating_text_reads_a_saved_rating(dataset_dir) -> None:
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    entry = archive.list_entries(dataset_dir)[0]
    archive.write_rating(entry, "ideal")
    entry2 = archive.list_entries(dataset_dir)[0]
    assert review_module.rating_text(entry2) == "ideal"


# ------------------------------------------------------------------ construction / selection
def test_a_review_can_be_built_with_an_empty_dataset_dir(review) -> None:
    assert review._selected is None
    assert review._rows == []


def test_reload_picks_up_entries_from_disk(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    review._reload()
    assert len(review._rows) == 1
    assert review._rows[0][0].stem == "ptt_20260819_120000_1"


class _Ctx:
    """A no-op context manager, for the `with dpg.table(...):` / `with
    dpg.table_row():` shape `_populate_table` now uses -- same idea as
    test_micui.py's `_RecordingDpg._Ctx`."""

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _FakeDpg:
    """Just enough of the dearpygui surface for the review window's callbacks to run
    without a real context -- same pattern as test_micui.py's _FakeDpg."""

    # Referenced as `dpg.mvTable_SizingStretchProp` by `_populate_table` -- a real
    # dearpygui module attribute, not a tag, so it needs no `_record`/`values` bookkeeping.
    mvTable_SizingStretchProp = "mvTable_SizingStretchProp"

    def __init__(self, values: dict[str, object] | None = None) -> None:
        self.values: dict[str, object] = dict(values or {})
        self.selectables: list[dict] = []

    def set_value(self, tag, value) -> None:
        self.values[tag] = value

    def get_value(self, tag):
        return self.values.get(tag)

    def delete_item(self, tag, children_only=False) -> None:
        self.selectables = []

    def add_selectable(self, *, label, tag=None, callback=None, user_data=None,
                       parent=None, **kwargs):
        self.selectables.append({"tag": tag, "label": label, "user_data": user_data})
        return tag or f"sel_{len(self.selectables)}"

    def table(self, *a, **kw):
        return _Ctx()

    def table_row(self, *a, **kw):
        return _Ctx()

    def add_table_column(self, *a, **kw):
        return "col"

    def add_text(self, text: str = "", **kwargs):
        tag = kwargs.get("tag")
        if tag:
            self.values.setdefault(tag, text)
        return tag or "text"


def test_populate_table_lists_every_visible_row(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="first")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="second")
    review._reload()
    review._dpg = _FakeDpg()
    review._populate_table()
    assert len(review._dpg.selectables) == 2


def test_populate_table_with_nothing_archived_says_so(review) -> None:
    review._reload()
    review._dpg = _FakeDpg()
    review._populate_table()
    assert review._dpg.selectables == []


def test_select_fills_the_text_field_and_label(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="hello there")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    assert review._selected.stem == "ptt_20260819_120000_1"
    assert review._dpg.values[review_module._TEXT_FIELD] == "hello there"
    assert "ptt_20260819_120000_1" in review._dpg.values[review_module._SELECTED_LABEL]
    assert review._dpg.values[review_module._RERUN_OUTPUT] == ""


def test_on_search_changed_filters_the_table(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="apples")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="oranges")
    review._reload()
    review._dpg = _FakeDpg()
    review._populate_table()
    assert len(review._dpg.selectables) == 2
    review._on_search_changed(app_data="apple")
    assert len(review._dpg.selectables) == 1
    # The selectable's own label is just the Date column now (stamp_text) -- the text
    # itself is a separate add_text cell -- so what proves the filter kept the right row
    # is which entry survived, not what the selectable is labelled.
    assert review._visible[0][1] == "apples"


# ------------------------------------------------------------------ save / confirm
def test_save_correction_writes_the_correction_into_the_record(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg({review_module._TEXT_FIELD: "corrected text"})
    review._select(0)
    review._dpg.values[review_module._TEXT_FIELD] = "corrected text"
    review._on_save_correction_clicked()
    from pushtotalk import archive

    record = archive.read_record(dataset_dir, "ptt_20260819_120000_1")
    assert record["correction"] == "corrected text"
    # The legacy sidecar is a read-only fallback now; saving must not resurrect it.
    assert not (dataset_dir / "ptt_20260819_120000_1.fixed.txt").exists()


def test_save_correction_status_survives_the_reload(review, dataset_dir) -> None:
    """_reload_keeping_selection() re-selects the row, and _select() clears the status
    text -- the "saved" message has to still be visible afterwards, not overwritten by
    the reselect before anyone reads it."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg({review_module._TEXT_FIELD: "corrected text"})
    review._select(0)
    review._dpg.values[review_module._TEXT_FIELD] = "corrected text"
    review._on_save_correction_clicked()
    assert "saved" in review._dpg.values[review_module._STATUS]
    assert "ptt_20260819_120000_1.json" in review._dpg.values[review_module._STATUS]


def test_mark_correct_status_survives_the_reload(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_mark_correct_clicked()
    assert "saved" in review._dpg.values[review_module._STATUS]


def test_save_correction_with_nothing_selected_reports_status(review) -> None:
    review._dpg = _FakeDpg()
    review._on_save_correction_clicked()
    assert "nothing selected" in review._dpg.values[review_module._STATUS]


def test_mark_correct_copies_the_archived_text(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_mark_correct_clicked()
    from pushtotalk import archive

    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1")["correction"] == (
        "archived text")
    assert review_module.archive.verdict(
        archive.entry_for(dataset_dir, "ptt_20260819_120000_1")) == "confirmed"


# ------------------------------------------------------------------ re-run
def test_rerun_with_blank_hotwords_is_refused(review, dataset_dir, settings_file) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    review._reload()
    review._dpg = _FakeDpg({review_module._HOTWORDS_FIELD: "   "})
    review._select(0)
    review._dpg.values[review_module._HOTWORDS_FIELD] = "   "
    review._on_rerun_clicked()
    assert "hotwords must not be empty" in review._dpg.values[review_module._STATUS]


def test_rerun_with_nothing_selected_is_refused(review, settings_file) -> None:
    review._dpg = _FakeDpg()
    review._on_rerun_clicked()
    assert "nothing selected" in review._dpg.values[review_module._STATUS]


class _FakeEngine:
    def __init__(self) -> None:
        self.calls: list[np.ndarray] = []

    def transcribe(self, audio):
        self.calls.append(audio)
        return ["the re-run transcript"]


def test_rerun_saves_the_hotwords_and_shows_the_new_transcript(
    review, dataset_dir, settings_file, monkeypatch,
) -> None:
    """The whole point: editing hotwords and re-running must not need a restart, or an
    Engine constructed elsewhere -- this is what makes the "no restart" claim true."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg({review_module._HOTWORDS_FIELD: "NewTerm"})
    review._select(0)
    review._dpg.values[review_module._HOTWORDS_FIELD] = "NewTerm"

    fake_audio = np.ones(1600, dtype=np.float32)
    monkeypatch.setattr(review_module.archive, "decode_mp3",
                        lambda path, rate: fake_audio)
    fake_engine = _FakeEngine()
    review._engine = fake_engine  # skip the real load() -- no CUDA in this test

    review._on_rerun_clicked()

    assert settings.effective_hotwords() == ("NewTerm", settings.SETTINGS_SOURCE)
    assert len(fake_engine.calls) == 1
    assert np.array_equal(fake_engine.calls[0], fake_audio)
    assert "the re-run transcript" in review._dpg.values[review_module._RERUN_OUTPUT]


def test_rerun_never_records_a_correction_by_itself(
    review, dataset_dir, settings_file, monkeypatch,
) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg({review_module._HOTWORDS_FIELD: "NewTerm"})
    review._select(0)
    review._dpg.values[review_module._HOTWORDS_FIELD] = "NewTerm"
    monkeypatch.setattr(review_module.archive, "decode_mp3",
                        lambda path, rate: np.ones(1600, dtype=np.float32))
    review._engine = _FakeEngine()

    review._on_rerun_clicked()

    from pushtotalk import archive

    assert not (dataset_dir / "ptt_20260819_120000_1.fixed.txt").exists()
    record = archive.read_record(dataset_dir, "ptt_20260819_120000_1")
    assert record is None or record["correction"] is None
