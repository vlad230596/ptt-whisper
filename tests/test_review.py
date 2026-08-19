"""The review window's guards -- the parts that must hold without opening a window.

Same split as tests/test_micui.py: no test here creates a Dear PyGui context (one
context per process is all Dear PyGui allows), and dpg-touching methods are exercised
through a small fake that records what was drawn, not through a real window.
"""

from __future__ import annotations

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


def test_row_label_includes_timestamp_verdict_and_preview(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="hello there")
    from pushtotalk import archive

    entry = archive.list_entries(dataset_dir)[0]
    label = review_module.row_label(entry, "hello there", "unreviewed")
    assert "2026-08-19 12:00:00" in label
    assert "[unreviewed]" in label
    assert "hello there" in label
    assert "[raw]" not in label


def test_row_label_flags_a_raw_txt(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", raw="subtitles by amara")
    from pushtotalk import archive

    entry = archive.list_entries(dataset_dir)[0]
    label = review_module.row_label(entry, "hello", "unreviewed")
    assert "[raw]" in label


def test_row_label_truncates_a_long_preview() -> None:
    from pushtotalk import archive

    entry = archive.Entry(stem="ptt_20260819_120000_1", mp3=None, txt=None,
                          raw_txt=None, fixed_txt=None, timestamp=None)
    label = review_module.row_label(entry, "x" * 200, "unreviewed")
    assert label.endswith("...")
    assert len(label) < 200


# ------------------------------------------------------------------ construction / selection
def test_a_review_can_be_built_with_an_empty_dataset_dir(review) -> None:
    assert review._selected is None
    assert review._rows == []


def test_reload_picks_up_entries_from_disk(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    review._reload()
    assert len(review._rows) == 1
    assert review._rows[0][0].stem == "ptt_20260819_120000_1"


class _FakeDpg:
    """Just enough of the dearpygui surface for the review window's callbacks to run
    without a real context -- same pattern as test_micui.py's _FakeDpg."""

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
    assert "apples" in review._dpg.selectables[0]["label"]


# ------------------------------------------------------------------ save / confirm
def test_save_correction_writes_fixed_txt(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg({review_module._TEXT_FIELD: "corrected text"})
    review._select(0)
    review._dpg.values[review_module._TEXT_FIELD] = "corrected text"
    review._on_save_correction_clicked()
    fixed = dataset_dir / "ptt_20260819_120000_1.fixed.txt"
    assert fixed.read_text(encoding="utf-8") == "corrected text\n"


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
    assert "ptt_20260819_120000_1.fixed.txt" in review._dpg.values[review_module._STATUS]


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
    fixed = dataset_dir / "ptt_20260819_120000_1.fixed.txt"
    assert fixed.read_text(encoding="utf-8").strip() == "archived text"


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


def test_rerun_never_writes_fixed_txt_by_itself(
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

    assert not (dataset_dir / "ptt_20260819_120000_1.fixed.txt").exists()
