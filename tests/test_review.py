"""The review window's guards -- the parts that must hold without opening a window.

Same split as tests/test_micui.py: no test here creates a Dear PyGui context (one
context per process is all Dear PyGui allows), and dpg-touching methods are exercised
through a small fake that records what was drawn, not through a real window.
"""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from types import SimpleNamespace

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
def raw_capture_dir(tmp_path, monkeypatch):
    """A scratch raw-capture ring, isolated from wherever this machine's real one lives --
    same reasoning as `dataset_dir`/`settings_file`."""
    path = tmp_path / "raw_captures"
    monkeypatch.setattr(cfg, "RAW_CAPTURE_DIR", str(path))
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
        self.texts: list[str] = []
        self.groups: list[str] = []
        self.themed: list[str] = []
        self.configured: dict[str, dict] = {}
        # `_scroll_to_top` puts every scrolling container back to its first row on each
        # show; the offsets are recorded so a test can assert that happened.
        self.y_scroll: dict[str, float] = {}
        self.shown: dict[str, bool] = {}
        self.clipboard: str | None = None

    def set_value(self, tag, value) -> None:
        self.values[tag] = value

    def get_value(self, tag):
        return self.values.get(tag)

    def delete_item(self, tag, children_only=False) -> None:
        self.selectables = []
        self.texts = []
        self.groups = []

    def add_selectable(self, *, label, tag=None, callback=None, user_data=None,
                       parent=None, **kwargs):
        self.selectables.append({"tag": tag, "label": label, "user_data": user_data})
        if tag is not None:
            self.values[tag] = kwargs.get("default_value", False)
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
        self.texts.append(text)
        return tag or "text"

    # The diff pane draws one group per wrapped line and one add_text per coloured run;
    # `_render_diff` binds a theme to each group. None of that needs a real context to be
    # worth asserting on -- what is recorded here is the (kind, text) sequence.
    def add_group(self, horizontal=False, parent=None, **kwargs):
        self.groups.append(parent)
        return kwargs.get("tag") or f"group_{len(self.groups)}"

    def bind_item_theme(self, item, theme) -> None:
        self.themed.append(item)

    # The pane combos are reconfigured (not rebuilt) when the decode list changes, the
    # editable input is shown/hidden rather than recreated, and the progress bar is both.
    def configure_item(self, tag, **kwargs) -> None:
        self.configured.setdefault(tag, {}).update(kwargs)

    def show_item(self, tag) -> None:
        self.shown[tag] = True

    def hide_item(self, tag) -> None:
        self.shown[tag] = False

    def set_clipboard_text(self, text: str) -> None:
        self.clipboard = text

    def set_y_scroll(self, tag, value) -> None:
        self.y_scroll[tag] = value

    def does_item_exist(self, tag) -> bool:
        return tag in self.values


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
    assert review._my_text == "hello there"
    assert "ptt_20260819_120000_1" in review._dpg.values[review_module._SELECTED_LABEL]
    # Selecting a recording also loads its decodes and paints both panes.
    assert review._decodes and review._decodes[0]["text"] == "hello there"


def test_select_hides_the_raw_capture_option_when_there_is_none(
    review, dataset_dir, raw_capture_dir,
) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="hello there")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    assert review._raw_capture_available is False
    assert review._dpg.configured[review_module._RUN_USE_RAW]["show"] is False
    assert review._dpg.values[review_module._RUN_USE_RAW] is False


def test_select_shows_the_raw_capture_option_when_one_exists(
    review, dataset_dir, raw_capture_dir,
) -> None:
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="hello there")
    archive.write_raw_capture(raw_capture_dir, "ptt_20260819_120000_1",
                              np.zeros(1600, dtype=np.float32), cfg.SAMPLE_RATE, keep=2)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    assert review._raw_capture_available is True
    assert review._dpg.configured[review_module._RUN_USE_RAW]["show"] is True


def test_selecting_a_different_recording_resets_the_checkbox_to_unticked(
    review, dataset_dir, raw_capture_dir,
) -> None:
    """A new selection must not silently inherit "use the raw capture" from whatever the
    previous recording had -- most recordings do not have one at all."""
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="first")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="second")
    archive.write_raw_capture(raw_capture_dir, "ptt_20260819_130000_1",
                              np.zeros(1600, dtype=np.float32), cfg.SAMPLE_RATE, keep=2)
    review._reload()
    review._dpg = _FakeDpg()
    # list_entries() sorts newest first, so index 0 is "second" (the one with a raw
    # capture) and index 1 is "first" (the one without).
    review._select(0)
    review._dpg.set_value(review_module._RUN_USE_RAW, True)
    review._select(1)
    assert review._raw_capture_available is False
    assert review._dpg.values[review_module._RUN_USE_RAW] is False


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
def test_save_as_reference_writes_the_correction_into_the_record(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._set_my_text("corrected text")
    review._on_save_reference_clicked()
    from pushtotalk import archive

    record = archive.read_record(dataset_dir, "ptt_20260819_120000_1")
    assert record["correction"] == "corrected text"
    # The legacy sidecar is a read-only fallback now; saving must not resurrect it.
    assert not (dataset_dir / "ptt_20260819_120000_1.fixed.txt").exists()


def test_save_as_reference_status_survives_the_reload(review, dataset_dir) -> None:
    """_reload_keeping_selection() re-selects the row, and _select() clears the status
    text -- the "saved" message has to still be visible afterwards, not overwritten by
    the reselect before anyone reads it."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._set_my_text("corrected text")
    review._on_save_reference_clicked()
    assert "saved" in review._dpg.values[review_module._STATUS]
    assert "ptt_20260819_120000_1.json" in review._dpg.values[review_module._STATUS]


def test_mark_correct_status_survives_the_reload(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_mark_correct_clicked()
    assert "saved" in review._dpg.values[review_module._STATUS]


def test_save_as_reference_with_nothing_selected_reports_status(review) -> None:
    review._dpg = _FakeDpg()
    review._on_save_reference_clicked()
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




# ------------------------------------------------------------------ the settings panel
def test_default_field_values_cover_every_field_tag(settings_file) -> None:
    """The panel and the override dict are one table (`FIELD_TAGS`); a key added to one
    and forgotten in the other is a KeyError at `_set_fields` time, on a real window."""
    assert set(review_module.default_field_values()) == set(review_module.FIELD_TAGS)


def test_default_field_values_reproduce_the_live_pipeline(settings_file) -> None:
    """Run with nothing touched must decode the way a real dictation would, or the
    baseline every comparison starts from is not the baseline."""
    values = review_module.default_field_values()
    assert values["language"] == cfg.LANGUAGE
    assert values["speech_pad_ms"] == settings.effective_speech_pad_ms()[0]
    assert values["batch_mode"] == settings.effective_batch_mode()[0]
    assert values["hotwords"] == settings.effective_hotwords()[0]
    assert values["initial_prompt"] == ""


@pytest.mark.parametrize("name", review_module.presets.NAMES)
def test_every_preset_fills_every_field(name, settings_file) -> None:
    assert set(review_module.preset_field_values(name)) == set(review_module.FIELD_TAGS)


def test_selecting_baseline_after_prompt_clears_the_prompt(settings_file) -> None:
    """Reset-then-apply, not apply-on-top: `baseline` states no initial_prompt, so it has
    to clear one a previous preset set, or the arm being run is neither of the two."""
    assert review_module.preset_field_values("prompt")["initial_prompt"]
    assert review_module.preset_field_values("baseline")["initial_prompt"] == ""


def test_pad600_only_moves_speech_pad_ms(settings_file) -> None:
    base = review_module.preset_field_values("baseline")
    pad = review_module.preset_field_values("pad600")
    assert pad["speech_pad_ms"] == 600
    assert {k for k in base if base[k] != pad[k]} == {"speech_pad_ms"}


@pytest.mark.parametrize("raw, expected", [
    ("0", [0.0]),
    ("0, 0.2, 0.4", [0.0, 0.2, 0.4]),
    ("0 0.2  0.4", [0.0, 0.2, 0.4]),
    ("  0.6 ", [0.6]),
])
def test_parse_temperature(raw, expected) -> None:
    assert review_module.parse_temperature(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "warm", "0, x"])
def test_parse_temperature_refuses_nonsense(raw) -> None:
    with pytest.raises(ValueError):
        review_module.parse_temperature(raw)


def test_format_temperature_round_trips_through_parse() -> None:
    ladder = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    assert review_module.parse_temperature(
        review_module.format_temperature(ladder)) == ladder


def test_overrides_from_fields_are_all_overridable(settings_file) -> None:
    """Every key the panel produces has to be in `asr.OVERRIDABLE`, or `effective_options`
    raises on a key it does not know -- after the model has already been loaded."""
    from pushtotalk import asr

    overrides = review_module.overrides_from_fields(review_module.default_field_values())
    assert set(overrides) <= set(asr.OVERRIDABLE)


def test_an_empty_initial_prompt_is_not_an_override(settings_file) -> None:
    """Left empty, the prompt must stay derived from hotwords -- overriding it with ""
    would silently switch off the casing mechanism CLAUDE.md calls the most valuable
    setting."""
    values = review_module.default_field_values()
    values["initial_prompt"] = "   "
    assert "initial_prompt" not in review_module.overrides_from_fields(values)
    values["initial_prompt"] = "a prompt"
    assert review_module.overrides_from_fields(values)["initial_prompt"] == "a prompt"


@pytest.mark.parametrize("key, bad", [
    ("speech_pad_ms", "soon"),
    ("batch_above_sec", ""),
    ("batch_size", 0),
    ("batch_mode", "turbo"),
    ("language", "  "),
    ("temperature", "hot"),
])
def test_overrides_from_fields_refuses_a_bad_value(key, bad, settings_file) -> None:
    values = review_module.default_field_values()
    values[key] = bad
    with pytest.raises(ValueError):
        review_module.overrides_from_fields(values)


# ------------------------------------------------------------------ decodes, A/B, diff
def _record_with(dataset_dir, stem: str, *decodes) -> None:
    """A recording plus a record holding `decodes` (each a flat `make_decode` dict)."""
    from pushtotalk import archive

    (dataset_dir / f"{stem}.mp3").write_bytes(b"not really mp3")
    for decode in decodes:
        archive.append_decode(dataset_dir, stem, decode)


def test_selecting_points_the_panes_at_live_and_newest(review, dataset_dir) -> None:
    """Left on the live decode and right on the newest attempt: "what came out when I
    dictated it" against "what I last tried" must need no click."""
    from pushtotalk import archive

    _record_with(
        dataset_dir, "ptt_20260819_120000_1",
        archive.make_decode("what was pasted", source="live"),
        archive.make_decode("a sweep pass", source="sweep", preset="pad600", repeat=1,
                            settings={"speech_pad_ms": 600}),
        archive.make_decode("the newest try", source="review",
                            settings={"speech_pad_ms": 500}),
    )
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    assert [d["text"] for d in review._decodes] == [
        "what was pasted", "a sweep pass", "the newest try"]
    assert review._left.startswith("#1")
    assert review._right.startswith("#3")
    assert review._pane_text(review._left) == "what was pasted"
    assert review._pane_text(review._right) == "the newest try"
    # Both combos offer the same list, and it starts with the two fixed entries.
    items = review._dpg.configured[review_module._L_SOURCE]["items"]
    assert items[:2] == [review_module.MY_TEXT, review_module.REFERENCE]
    assert len(items) == 5


def test_pane_options_never_collide_with_the_fixed_entries() -> None:
    """A decode label and `MY_TEXT`/`REFERENCE` share one combo, where the label *is* the
    value -- so a decode whose text happened to read like one of them must still be a
    distinct entry. The leading "#" is what guarantees it."""
    from pushtotalk import archive

    decodes = [archive.make_decode(review_module.MY_TEXT, source="live")]
    options = review_module.pane_options(decodes)
    assert len(set(options)) == len(options) == 3
    assert options[2].startswith("#1")


# ------------------------------------------------------------------ capture source (raw vs archived)
def test_decode_label_marks_a_raw_capture_decode() -> None:
    from pushtotalk import archive

    decode = archive.make_decode("x", source="review", capture_source="raw_capture")
    assert review_module.decode_label(0, decode).endswith("[raw]")


def test_decode_label_says_nothing_for_an_archived_decode() -> None:
    from pushtotalk import archive

    decode = archive.make_decode("x", source="review", capture_source="archived_mp3")
    assert "[raw]" not in review_module.decode_label(0, decode)


def test_decode_label_says_nothing_when_capture_source_is_unrecorded() -> None:
    from pushtotalk import archive

    decode = archive.make_decode("x", source="live")
    assert "[raw]" not in review_module.decode_label(0, decode)


@pytest.mark.parametrize("capture_source,expected", [
    ("raw_capture", "raw"), ("archived_mp3", "mp3"), (None, "—"),
])
def test_capture_source_text(capture_source, expected) -> None:
    from pushtotalk import archive

    decode = archive.make_decode("x", capture_source=capture_source)
    assert review_module.capture_source_text(decode) == expected


def test_changing_a_pane_source_repaints_the_comparison(review, dataset_dir) -> None:
    from pushtotalk import archive

    _record_with(
        dataset_dir, "ptt_20260819_120000_1",
        archive.make_decode("одна строка", source="live"),
        archive.make_decode("вторая строка", source="review"),
    )
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_pane_source_changed(app_data=review._right, user_data="left")
    review._on_pane_source_changed(app_data=review_module.MY_TEXT, user_data="right")
    assert review._left.startswith("#2")
    assert review._right == review_module.MY_TEXT
    assert review_module.MY_TEXT in review._dpg.values[review_module._DIFF_SUMMARY]


def test_the_editable_pane_shows_the_input_and_hides_the_diff(review, dataset_dir) -> None:
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("archived text", source="live"))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_pane_source_changed(app_data=review_module.MY_TEXT, user_data="right")
    assert review._dpg.shown[review_module._R_MINE] is True
    assert review._dpg.shown[review_module._L_MINE] is False
    assert review._dpg.values[review_module._R_MINE] == "archived text"


def test_the_pane_opposite_an_editable_one_draws_the_whole_diff(review, dataset_dir) -> None:
    """An input widget cannot be coloured, so if the left pane held the deletions and the
    left pane is the editable box, the deletions would be shown nowhere at all."""
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("одна две три", source="live"))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_pane_source_changed(app_data=review_module.MY_TEXT, user_data="left")
    review._on_pane_source_changed(app_data=review_module.pane_options(review._decodes)[2],
                                   user_data="right")
    review._set_my_text("одна ЧЕТЫРЕ три")
    # The right pane holds both the removed word and the added one, in one place.
    assert "ЧЕТЫРЕ" in "".join(review._dpg.texts)
    assert "две" in "".join(review._dpg.texts)


def test_typing_never_repaints_the_pane_being_typed_into(review, dataset_dir) -> None:
    """Redrawing the widget somebody is typing into deletes it mid-keystroke."""
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("archived text", source="live"))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_pane_source_changed(app_data=review_module.MY_TEXT, user_data="left")
    deleted: list[str] = []
    review._dpg.delete_item = lambda tag, children_only=False: deleted.append(tag)
    review._on_my_text_changed(app_data="typed", user_data="left")
    assert review_module._L_DIFF not in deleted
    assert review_module._R_DIFF in deleted
    assert review._my_text == "typed"


def test_copy_puts_a_pane_on_the_clipboard(review, dataset_dir) -> None:
    """The coloured panes are `add_text` items, which Dear PyGui will not let you select
    with the mouse -- without this button they would not be copyable at all."""
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("archived text", source="live"))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_copy_clicked(user_data="left")
    assert review._dpg.clipboard == "archived text"


def test_use_as_mine_loads_a_pane_into_the_editable_buffer(review, dataset_dir) -> None:
    from pushtotalk import archive

    _record_with(
        dataset_dir, "ptt_20260819_120000_1",
        archive.make_decode("what was pasted", source="live"),
        archive.make_decode("the better attempt", source="review"),
    )
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._on_use_as_mine_clicked(user_data="right")
    assert review._my_text == "the better attempt"
    # Both copies of the widget, or the other pane would show a stale buffer when shown.
    assert review._dpg.values[review_module._L_MINE] == "the better attempt"
    assert review._dpg.values[review_module._R_MINE] == "the better attempt"
    # Loading is not saving.
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1")["correction"] is None


def test_the_reference_pane_reads_the_saved_correction(review, dataset_dir) -> None:
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("archived text", source="live"))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    assert review._pane_text(review_module.REFERENCE) == ""
    review._set_my_text("the reference")
    review._on_save_reference_clicked()
    assert review._pane_text(review_module.REFERENCE) == "the reference"


def test_varying_keys_names_only_what_actually_differs() -> None:
    settings_list = [
        {"speech_pad_ms": 400, "batch_mode": "sequential", "batch_size": 8},
        {"speech_pad_ms": 600, "batch_mode": "sequential", "batch_size": 8},
    ]
    assert review_module.varying_keys(settings_list) == ["speech_pad_ms"]


def test_varying_keys_ignores_decodes_with_no_settings() -> None:
    """A migrated historical decode's settings are genuinely unknown. Counting None as a
    value would mark every key as varying the moment one of them is on file."""
    assert review_module.varying_keys([None, {"a": 1}]) == []
    assert review_module.varying_keys([None, {"a": 1}, {"a": 1, "b": 2}]) == ["b"]


def test_settings_summary_says_unknown_rather_than_nothing() -> None:
    assert review_module.settings_summary(None, ["a"]) == "unknown"
    assert review_module.settings_summary({"a": 1}, []) == "—"
    assert review_module.settings_summary({"speech_pad_ms": 600}, ["speech_pad_ms"]) == (
        "speech_pad_ms=600")


def test_populate_runs_hides_audio_source_from_the_settings_diff(review) -> None:
    """audio_source is forced to "raw" by review and is not an editable field here at
    all -- its only way of "differing" is against the live decode's "mp3", which is
    noise next to the separate Capture column that uses the same two words for the
    unrelated question of which file supplied the bytes. This is exactly the reported
    confusion: every review row showing audio_source="raw" next to a Capture column
    that says mp3 or raw for a different reason."""
    review._dpg = _FakeDpg()
    review._decodes = [
        {"source": "live", "preset": None, "asr_ms": None, "text": "a",
         "settings": {"audio_source": "mp3", "speech_pad_ms": 500}},
        {"source": "review", "preset": None, "asr_ms": 100.0, "text": "b",
         "settings": {"audio_source": "raw", "speech_pad_ms": 500}},
    ]
    review._populate_runs()
    assert "audio_source" not in " ".join(review._dpg.texts)


def test_populate_runs_still_shows_other_varying_settings(review) -> None:
    review._dpg = _FakeDpg()
    review._decodes = [
        {"source": "live", "preset": None, "asr_ms": None, "text": "a",
         "settings": {"audio_source": "mp3", "speech_pad_ms": 500}},
        {"source": "review", "preset": None, "asr_ms": 100.0, "text": "b",
         "settings": {"audio_source": "raw", "speech_pad_ms": 600}},
    ]
    review._populate_runs()
    joined = " ".join(review._dpg.texts)
    assert "audio_source" not in joined
    assert "speech_pad_ms=600" in joined


# ------------------------------------------------------------------ Run
class _FakeEngine:
    """Enough of asr.Engine for `_on_run_clicked`: it reports what it was given and
    hands back a transcript, without CUDA, a model or a settings.json."""

    def __init__(self, transcript: str = "the re-run transcript") -> None:
        self.calls: list[tuple[np.ndarray, dict]] = []
        self.transcript = transcript

    def effective_options(self, overrides=None, *, vad=True) -> dict:
        return {"compute_type": "float16", **(overrides or {})}

    def transcribe(self, audio, *, overrides=None, **kwargs):
        self.calls.append((audio, dict(overrides or {})))
        return [self.transcript]


@pytest.fixture
def ready_to_run(review, dataset_dir, settings_file, monkeypatch):
    """A selected recording with one live decode, a fake engine, and no real mp3 decode."""
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("archived text", source="live"))
    review._reload()
    review._dpg = _FakeDpg()
    review._dpg.values.update({tag: value for value, tag in zip(
        review_module.default_field_values().values(), review_module.FIELD_TAGS.values())})
    review._set_fields(review_module.default_field_values())
    review._dpg.values[review_module._F_PRESET] = review_module.CUSTOM
    review._select(0)
    monkeypatch.setattr(review_module.archive, "decode_mp3",
                        lambda path, rate: np.ones(1600, dtype=np.float32))
    review._engine = _FakeEngine()
    return review


def test_run_appends_a_decode_with_the_settings_that_produced_it(ready_to_run, dataset_dir) -> None:
    from pushtotalk import archive

    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert [d["text"] for d in decodes] == ["archived text", "the re-run transcript"]
    assert decodes[1]["source"] == "review"
    assert decodes[1]["settings"]["speech_pad_ms"] == (
        settings.effective_speech_pad_ms()[0])
    assert decodes[1]["asr_ms"] is not None


# ------------------------------------------------------------------ Run: archived mp3 vs raw capture
def test_run_defaults_to_the_archived_mp3(ready_to_run, dataset_dir) -> None:
    """No raw capture on file for this stem (the common case) -- Run must fall back to
    the archived mp3 exactly as it always has, and record that it did."""
    from pushtotalk import archive

    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert decodes[1]["capture_source"] == "archived_mp3"
    audio, _overrides = ready_to_run._engine.calls[0]
    assert np.array_equal(audio, np.ones(1600, dtype=np.float32))


def test_run_ticking_the_checkbox_without_a_raw_capture_still_uses_the_archive(
    ready_to_run,
) -> None:
    """The checkbox is only ever shown when `_raw_capture_available` is True, but a stray
    True in `_dpg.values` (set programmatically, as a test might) must not by itself
    switch the source -- `_run_audio_source` gates on availability, not only the tick."""
    ready_to_run._dpg.set_value(review_module._RUN_USE_RAW, True)
    assert ready_to_run._raw_capture_available is False
    audio, capture_source = ready_to_run._run_audio_source()
    assert capture_source == "archived_mp3"
    assert np.array_equal(audio, np.ones(1600, dtype=np.float32))


@pytest.fixture
def ready_to_run_with_raw(ready_to_run, raw_capture_dir):
    """`ready_to_run`, plus a raw capture on file for the same stem and the checkbox
    re-shown (writing the file after `_select` ran does not retroactively show it)."""
    from pushtotalk import archive

    archive.write_raw_capture(raw_capture_dir, "ptt_20260819_120000_1",
                              np.full(1600, 0.25, dtype=np.float32), cfg.SAMPLE_RATE, keep=2)
    ready_to_run._refresh_raw_capture_option()
    return ready_to_run


def test_run_uses_the_raw_capture_when_ticked_and_available(
    ready_to_run_with_raw, dataset_dir,
) -> None:
    from pushtotalk import archive

    ready_to_run_with_raw._dpg.set_value(review_module._RUN_USE_RAW, True)
    ready_to_run_with_raw._on_run_clicked()
    ready_to_run_with_raw._join_run()
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert decodes[1]["capture_source"] == "raw_capture"
    audio, _overrides = ready_to_run_with_raw._engine.calls[0]
    assert np.array_equal(audio, np.full(1600, 0.25, dtype=np.float32))


def test_run_leaves_the_checkbox_unticked_uses_the_archive_even_when_available(
    ready_to_run_with_raw, dataset_dir,
) -> None:
    """Available is not the same as chosen -- the default stays the archived mp3 until
    the checkbox is actually ticked."""
    from pushtotalk import archive

    ready_to_run_with_raw._on_run_clicked()
    ready_to_run_with_raw._join_run()
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert decodes[1]["capture_source"] == "archived_mp3"


def test_running_twice_unchanged_adds_a_second_attempt_to_the_same_run(
    ready_to_run, dataset_dir,
) -> None:
    """The point of schema 2 and of the workflow: repeating a decode under settings that
    are already on file must add a row, not a second copy of the settings."""
    import json

    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    record = json.loads(
        (dataset_dir / "ptt_20260819_120000_1.json").read_text(encoding="utf-8"))
    review_runs = [r for r in record["runs"] if r["settings"] is not None]
    assert len(review_runs) == 1
    assert [a["repeat"] for a in review_runs[0]["attempts"]] == [0, 1]


def test_run_points_the_right_pane_at_the_new_decode(ready_to_run) -> None:
    """Keep the reference on the left, keep trying on the right -- a Run must not reset
    the left pane to a default, or the comparison being made resets with it."""
    left_before = ready_to_run._left
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert ready_to_run._left == left_before
    assert ready_to_run._right.startswith(f"#{len(ready_to_run._decodes)}")
    assert "decoded in" in ready_to_run._dpg.values[review_module._STATUS]


def test_run_never_records_a_correction_by_itself(ready_to_run, dataset_dir) -> None:
    from pushtotalk import archive

    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert not (dataset_dir / "ptt_20260819_120000_1.fixed.txt").exists()
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1")["correction"] is None


def test_run_never_writes_settings_json(ready_to_run, settings_file) -> None:
    """An experiment must not repoint the live dictation a background instance is doing
    at the same moment -- overrides live for one call and nothing else."""
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert not settings_file.exists()


def test_run_passes_the_panel_through_as_overrides(ready_to_run) -> None:
    ready_to_run._dpg.values[review_module._F_PAD] = 600
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    _audio, overrides = ready_to_run._engine.calls[0]
    assert overrides["speech_pad_ms"] == 600


def test_run_refuses_a_bad_field_without_decoding(ready_to_run) -> None:
    ready_to_run._dpg.values[review_module._F_TEMPERATURE] = "hot"
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert ready_to_run._engine.calls == []
    assert "temperature" in ready_to_run._dpg.values[review_module._STATUS]


# ------------------------------------------------------------------ Run: shared engine
def test_run_uses_the_shared_engine_when_available(
    ready_to_run, dataset_dir, monkeypatch,
) -> None:
    """When the "use the running PushToTalk's model" checkbox is on and a shared engine
    answers, Run must use its result directly and never touch the local engine at all --
    the whole point being to skip a second model load."""
    from pushtotalk import archive

    ready_to_run._dpg.set_value(review_module._RUN_USE_SHARED, True)
    calls = []

    def fake_try_transcribe(audio, overrides, *, host, port, timeout):
        calls.append((audio, overrides))
        return {"ok": True, "text": "from the shared engine", "raw_text": None,
                "asr_ms": 42.0,
                "effective_options": {"compute_type": "float16", "speech_pad_ms": 500}}

    monkeypatch.setattr(review_module.reviewipc, "try_transcribe", fake_try_transcribe)
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert ready_to_run._engine.calls == []
    assert len(calls) == 1
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert decodes[-1]["text"] == "from the shared engine"
    assert decodes[-1]["asr_ms"] == 42.0
    assert decodes[-1]["settings"]["speech_pad_ms"] == 500


def test_run_falls_back_to_the_local_engine_when_no_shared_one_answers(
    ready_to_run, dataset_dir, monkeypatch,
) -> None:
    """Not running, refused, timed out -- any of it -- must fall back exactly to the
    local-engine path that existed before the shared engine did."""
    from pushtotalk import archive

    ready_to_run._dpg.set_value(review_module._RUN_USE_SHARED, True)
    monkeypatch.setattr(review_module.reviewipc, "try_transcribe", lambda *a, **kw: None)
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert len(ready_to_run._engine.calls) == 1
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert decodes[-1]["text"] == "the re-run transcript"


def test_run_skips_the_shared_engine_when_the_checkbox_is_off(
    ready_to_run, monkeypatch,
) -> None:
    """The real checkbox defaults to on, but unticking it must not even attempt the
    connection -- and this fake's checkbox is unset (falsy) unless a test opts in, same
    as `_RUN_USE_RAW` above."""
    monkeypatch.setattr(
        review_module.reviewipc, "try_transcribe",
        lambda *a, **kw: pytest.fail("must not be called when the checkbox is off"))
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert len(ready_to_run._engine.calls) == 1


def test_run_with_nothing_selected_is_refused(review, settings_file) -> None:
    review._dpg = _FakeDpg()
    review._on_run_clicked()
    assert review._run is None
    assert "nothing selected" in review._dpg.values[review_module._STATUS]


def test_run_records_the_preset_name_only_while_the_fields_still_match(
    ready_to_run, dataset_dir,
) -> None:
    """`pad600` with `batch_size` nudged is not `pad600`, and labelling it so would
    poison every later comparison against the sweep arm of that name."""
    from pushtotalk import archive

    ready_to_run._dpg.values[review_module._F_PRESET] = "pad600"
    ready_to_run._set_fields(review_module.preset_field_values("pad600"))
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    ready_to_run._dpg.values[review_module._F_BATCH_SIZE] = 4
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    decodes = archive.iter_decodes(archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    assert [d["preset"] for d in decodes] == [None, "pad600", None]


class _GatedEngine(_FakeEngine):
    """A fake engine that blocks inside `transcribe` until it is released, so a test can
    look at the window *while* a run is genuinely in flight rather than racing a worker
    that may already have finished."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def transcribe(self, audio, *, overrides=None, **kwargs):
        self.entered.set()
        self.release.wait(10)
        return super().transcribe(audio, overrides=overrides, **kwargs)


def test_the_progress_bar_is_shown_while_a_run_is_in_flight(ready_to_run) -> None:
    engine = _GatedEngine()
    ready_to_run._engine = engine
    ready_to_run._on_run_clicked()
    assert engine.entered.wait(10)
    ready_to_run._poll_run()
    assert ready_to_run._dpg.shown[review_module._PROGRESS] is True
    assert "..." in ready_to_run._dpg.configured[review_module._PROGRESS]["overlay"]
    engine.release.set()
    ready_to_run._join_run()
    assert ready_to_run._dpg.shown[review_module._PROGRESS] is False


def test_a_second_run_while_one_is_in_flight_is_refused(ready_to_run) -> None:
    """Two decodes at once would race on the same Engine and append two attempts whose
    order nobody chose."""
    engine = _GatedEngine()
    ready_to_run._engine = engine
    ready_to_run._on_run_clicked()
    assert engine.entered.wait(10)
    ready_to_run._on_run_clicked()
    assert "already running" in ready_to_run._dpg.values[review_module._STATUS]
    engine.release.set()
    ready_to_run._join_run()
    assert len(engine.calls) == 1


def test_a_failed_decode_is_reported_and_clears_the_run(ready_to_run) -> None:
    class _Boom:
        def effective_options(self, overrides=None, *, vad=True):
            return {}

        def transcribe(self, audio, **kwargs):
            raise RuntimeError("CUDA said no")

    ready_to_run._engine = _Boom()
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert ready_to_run._run is None
    assert "CUDA said no" in ready_to_run._dpg.values[review_module._STATUS]


def test_choosing_a_preset_fills_the_fields_and_the_combo(review, settings_file) -> None:
    review._dpg = _FakeDpg()
    review._set_fields(review_module.default_field_values())
    review._on_preset_changed(app_data="pad600")
    assert review._dpg.values[review_module._F_PRESET] == "pad600"
    assert review._dpg.values[review_module._F_PAD] == 600
    assert review._preset_for_record() == "pad600"
    review._dpg.values[review_module._F_PAD] = 550
    assert review._preset_for_record() is None


# ------------------------------------------------------------------ the progress estimate
def _run_for(rtf, speech_seconds=10.0):
    return review_module._Run(stem="ptt_a", overrides={}, preset=None, audio=None,
                              speech_seconds=speech_seconds, rtf=rtf, decoding=True)


def test_the_bar_estimates_from_the_real_time_factor() -> None:
    run = _run_for(0.2)  # 10 s of speech at 0.2x -> a 2 s decode
    assert run.fraction(1.0) == pytest.approx(0.5)
    assert run.fraction(2.0) == pytest.approx(0.99)


def test_the_bar_never_claims_to_finish_early() -> None:
    """Capped short of 100%, same number and same reason as app.py's OSD ticker: the
    estimate is a guess and must not say "done" before the decode says so."""
    assert _run_for(0.2).fraction(60.0) == review_module._Run._CAP


def test_a_real_segment_fraction_beats_the_estimate() -> None:
    run = _run_for(0.2)
    run.on_progress(0.8)
    assert run.fraction(0.1) == pytest.approx(0.8)


def test_with_no_calibration_there_is_nothing_to_estimate_from() -> None:
    assert _run_for(None).fraction(1.0) is None


def test_on_start_narrows_the_estimate_to_actual_speech() -> None:
    """A pause-heavy recording costs decode time in proportion to what was said, not to
    how long the key was held."""
    run = _run_for(0.2, speech_seconds=100.0)
    assert run.fraction(1.0) == pytest.approx(0.05)
    run.on_start(100.0, 10.0)
    assert run.fraction(1.0) == pytest.approx(0.5)


def test_progress_overlay_shows_a_percentage_only_when_it_knows_one() -> None:
    assert review_module.progress_overlay("Transcribing", 3.2, 0.42) == "Transcribing ... 42%"
    assert review_module.progress_overlay("Loading the model", 3.2, None) == (
        "Loading the model ... 3.2s")


def test_the_indeterminate_bar_moves_and_stays_in_range() -> None:
    values = [review_module.indeterminate(t / 4) for t in range(12)]
    assert all(0.0 <= v < 1.0 for v in values)
    assert len(set(values)) > 1


def test_the_rtf_is_the_median_of_the_archive_own_decodes(review, dataset_dir) -> None:
    """The window starts with hundreds of samples rather than none, so unlike a fresh
    dictation session the very first Run already gets a real bar."""
    from pushtotalk import archive

    for index, asr_ms in enumerate((1000.0, 2000.0, 30000.0)):
        stem = f"ptt_2026081{index}_120000_1"
        (dataset_dir / f"{stem}.mp3").write_bytes(b"not really mp3")
        archive.append_decode(dataset_dir, stem,
                              archive.make_decode("t", source="live", asr_ms=asr_ms),
                              duration_s=10.0)
    review._reload()
    # 0.1, 0.2, 3.0 -> the median shrugs off the one slow decode, which is the whole
    # reason it is a median (BACKLOG item 15).
    assert review._rtf() == pytest.approx(0.2)


def test_a_finished_run_feeds_its_own_sample_back_in(ready_to_run) -> None:
    ready_to_run._on_run_clicked()
    ready_to_run._join_run()
    assert ready_to_run._rtf() is not None


def test_the_bar_does_not_estimate_while_the_model_is_loading() -> None:
    """Seen walking to 99% during a cold model load before this: the estimate is
    calibrated against decode time and says nothing about a 3 GB load, so the load gets
    the elapsed-time overlay and the moving sawtooth instead of a made-up percentage."""
    run = _run_for(0.2)
    run.phase, run.decoding = "Loading the model", False
    assert run.fraction(20.0) is None
    run.decoding = True
    assert run.fraction(1.0) == pytest.approx(0.5)


# ------------------------------------------------------------------ show / hide
# The window is built once and hidden rather than closed, and app.py raises it again over
# reviewipc's command channel. None of this needs a real window: the commands are queued
# by the socket thread and dispatched by the render loop, which is the part worth pinning.
def test_a_command_is_only_queued_not_acted_on(review) -> None:
    """`_on_command` runs on reviewipc's accept thread, where touching Dear PyGui would
    be a crash waiting to happen -- it may do nothing but queue."""
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")

    assert review._on_command("show", {}) == {"ok": True}
    assert acted == []

    review._drain_commands()
    assert acted == ["show"]


def test_hide_and_show_commands_dispatch(review) -> None:
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._commands.put("hide")
    review._commands.put("show")

    review._drain_commands()

    assert acted == ["hide", "show"]


def test_toggle_hides_a_window_that_is_in_front(review) -> None:
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._is_in_front = lambda: True
    review._commands.put("toggle")

    review._drain_commands()

    assert acted == ["hide"]


def test_toggle_shows_a_window_that_is_behind_something_else(review) -> None:
    """A review window sitting behind the editor being corrected is one to raise, not one
    to hide -- which is why "visible" alone is not the test."""
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._is_in_front = lambda: False
    review._commands.put("toggle")

    review._drain_commands()

    assert acted == ["show"]


def test_an_unknown_command_is_ignored_rather_than_raised(review) -> None:
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._commands.put("self-destruct")

    review._drain_commands()  # must not raise

    assert acted == []


def test_hiding_stops_playback_and_hides_the_window(review, monkeypatch) -> None:
    review._hwnd = 4242
    stopped = []
    shown = []
    monkeypatch.setattr(review_module.sd, "stop", lambda: stopped.append(True))
    monkeypatch.setattr(review_module.W, "ShowWindow",
                        lambda hwnd, cmd: shown.append((hwnd, cmd)))

    review._hide()

    assert stopped == [True]
    assert shown == [(4242, review_module.W.SW_HIDE)]
    assert review._hidden is True


def test_showing_takes_the_foreground_through_the_tested_activate_path(
    review, dataset_dir, monkeypatch,
) -> None:
    """A bare SetForegroundWindow is refused to a process that is not the foreground one
    -- which is exactly the F2 case, since whatever is being corrected has focus. This
    goes through paste.activate, the same attach-to-the-input-queue path the paste target
    already uses."""
    review._hwnd = 4242
    review._dpg = _FakeDpg()
    activated = []
    monkeypatch.setattr(review_module.W, "ShowWindow", lambda hwnd, cmd: None)
    monkeypatch.setattr(review_module.W, "IsIconic", lambda hwnd: False)
    monkeypatch.setattr(review_module.paste, "activate",
                        lambda hwnd, timeout=0.0: activated.append((hwnd, timeout)) or True)

    review._show()

    assert activated and activated[0][0] == 4242
    assert activated[0][1] == review_module._ACTIVATE_TIMEOUT_SEC


def test_showing_selects_the_newest_recording_and_clears_the_search(
    review, dataset_dir, monkeypatch,
) -> None:
    """Every show rescans and takes the newest: F2 exists for the dictation that just
    came out wrong, and a filter left from an earlier session must not decide what
    "newest" means."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="newer")
    review._hwnd = 4242
    review._query = "older"
    review._dpg = _FakeDpg()
    monkeypatch.setattr(review_module.W, "ShowWindow", lambda hwnd, cmd: None)
    monkeypatch.setattr(review_module.W, "IsIconic", lambda hwnd: False)
    monkeypatch.setattr(review_module.paste, "activate", lambda hwnd, timeout=0.0: True)

    review._show()

    assert review._hidden is False
    assert review._query == ""
    assert review._selected.stem == "ptt_20260819_130000_1"


def test_showing_scrolls_every_container_back_to_the_top(
    review, dataset_dir, monkeypatch,
) -> None:
    """The window is hidden and reused, so Dear PyGui still holds last time's scroll
    offsets -- and the newest recording is the table's *first* row, so a show that keeps
    a scrolled viewport selects a row nobody can see."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    review._hwnd = 4242
    review._dpg = _FakeDpg({tag: 0 for tag in (review_module._MAIN,
                                               review_module._TABLE_HOST,
                                               review_module._RUNS_HOST)})
    monkeypatch.setattr(review_module.W, "ShowWindow", lambda hwnd, cmd: None)
    monkeypatch.setattr(review_module.W, "IsIconic", lambda hwnd: False)
    monkeypatch.setattr(review_module.paste, "activate", lambda hwnd, timeout=0.0: True)

    review._show()

    assert review._dpg.y_scroll == {review_module._MAIN: 0.0,
                                    review_module._TABLE_HOST: 0.0,
                                    review_module._RUNS_HOST: 0.0}


def test_select_lights_up_its_row_and_clears_the_previous_one(review, dataset_dir) -> None:
    """A selectable owns its highlight: clicking one sets it and nothing unsets it, and
    a selection made in code (F2's "select the newest") set none at all."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="newer")
    review._reload()
    review._dpg = _FakeDpg()
    review._populate_table()

    review._select(1)
    assert review._dpg.values[review._row_tag(1)] is True

    review._select(0)
    assert review._dpg.values[review._row_tag(0)] is True
    assert review._dpg.values[review._row_tag(1)] is False


def test_showing_restores_a_minimized_window(review, dataset_dir, monkeypatch) -> None:
    review._hwnd = 4242
    review._dpg = _FakeDpg()
    shown = []
    monkeypatch.setattr(review_module.W, "ShowWindow",
                        lambda hwnd, cmd: shown.append(cmd))
    monkeypatch.setattr(review_module.W, "IsIconic", lambda hwnd: True)
    monkeypatch.setattr(review_module.paste, "activate", lambda hwnd, timeout=0.0: True)

    review._show()

    assert shown == [review_module.W.SW_RESTORE]


def test_showing_mid_decode_keeps_the_current_selection(
    review, dataset_dir, monkeypatch,
) -> None:
    """Re-selecting would pull the settings, the panes and the editable text out from
    under a Run that is still writing to them."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    review._dpg = _FakeDpg()
    review._run = review_module._Run(
        stem="ptt_20260819_120000_1", overrides={}, preset=None,
        audio=np.zeros(10, dtype=np.float32), speech_seconds=1.0, rtf=None)

    review._show_newest()

    assert review._selected is None  # nothing was re-selected


def test_the_hide_button_queues_a_hide(review) -> None:
    """The Hide button, Escape and WM_CLOSE all run inside Dear PyGui's own frame, so
    they queue rather than act."""
    review._on_hide_clicked()
    assert review._commands.get_nowait() == "hide"


# ------------------------------------------------- the close hook, and Cyrillic input
# `_install_close_hook` must subclass with the **A** forms. Dear PyGui's viewport window
# is an ANSI window, and `SetWindowLongPtrW` on one converts it to Unicode, after which
# Windows stops translating WM_CHAR the way Dear PyGui expects and every non-Latin
# character typed into "My text" is mangled -- "Привет" arrives as "Ïðèâåò". Measured
# across all four setter/chain combinations and comctl32's `SetWindowSubclass`; the
# setter is what decides. There is no test here that types into a real window (that
# needs a live Dear PyGui context, which this suite deliberately never creates -- see
# `test_the_import_alone_does_not_touch_dearpygui`), so these pin the seam instead.
def test_the_close_hook_subclasses_with_the_ansi_form(monkeypatch) -> None:
    """The W form would work perfectly for WM_CLOSE and silently break typing Russian."""
    installed = []
    monkeypatch.setattr(review_module, "_find_own_window", lambda: 4242)
    monkeypatch.setattr(review_module.W, "SetWindowLongPtrA",
                        lambda hwnd, index, proc: installed.append((hwnd, index)) or 999)
    stub = SimpleNamespace(_commands=queue.SimpleQueue(), _hwnd=0, _prev_wndproc=0,
                           _wndproc=None)

    review_module._Review._install_close_hook(stub)

    assert installed == [(4242, review_module.W.GWLP_WNDPROC)]
    assert stub._hwnd == 4242
    assert stub._prev_wndproc == 999
    assert stub._wndproc is not None, "the trampoline must be held, or Windows crashes"


def test_the_close_hook_queues_a_hide_and_chains_everything_else(monkeypatch) -> None:
    """WM_CLOSE is answered here; anything else goes to Dear PyGui's own procedure via
    `CallWindowProcA` -- never `DefWindowProc`, which would skip it entirely."""
    monkeypatch.setattr(review_module, "_find_own_window", lambda: 4242)
    monkeypatch.setattr(review_module.W, "SetWindowLongPtrA", lambda *a: 999)
    chained = []
    monkeypatch.setattr(review_module.W, "CallWindowProcA",
                        lambda prev, hwnd, msg, wp, lp: chained.append((prev, msg)) or 7)
    stub = SimpleNamespace(_commands=queue.SimpleQueue(), _hwnd=0, _prev_wndproc=0,
                           _wndproc=None)
    review_module._Review._install_close_hook(stub)
    proc = stub._wndproc

    assert proc(4242, review_module.W.WM_CLOSE, 0, 0) == 0
    assert stub._commands.get_nowait() == "hide"
    assert chained == [], "WM_CLOSE was passed on -- the window would have closed"

    assert proc(4242, review_module.W.WM_PAINT, 1, 2) == 7
    assert chained == [(999, review_module.W.WM_PAINT)]


def test_restoring_the_wndproc_also_uses_the_ansi_form(monkeypatch) -> None:
    """Both halves, or the window is left converted to Unicode on the way out."""
    restored = []
    monkeypatch.setattr(review_module.W, "SetWindowLongPtrA",
                        lambda hwnd, index, proc: restored.append((hwnd, proc)))
    stub = SimpleNamespace(_hwnd=4242, _prev_wndproc=999)

    review_module._Review._restore_wndproc(stub)

    assert restored == [(4242, 999)]
    assert stub._prev_wndproc == 0


def test_winapi_does_not_offer_the_unicode_subclass_forms() -> None:
    """The guard against this being "tidied up" back to the W form by someone who has not
    read why it is the A one. winapi.py declares what the application calls, and the
    application must never call these two."""
    for name in ("SetWindowLongPtrW", "CallWindowProcW"):
        assert not hasattr(review_module.W, name), (
            f"{name} is back -- see winapi.py's note: the W setter converts Dear PyGui's "
            "ANSI viewport window to Unicode and breaks Cyrillic input")


def test_a_second_review_process_hands_over_instead_of_opening(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(review_module.reviewipc, "send_command",
                        lambda command, **kw: sent.append(command) or {"ok": True})
    built = []
    monkeypatch.setattr(review_module, "_Review", lambda: built.append(True))

    assert review_module.open_window() is False
    assert sent == ["show"]
    assert built == []


def test_nothing_listening_means_this_process_builds_the_window(monkeypatch) -> None:
    monkeypatch.setattr(review_module.reviewipc, "send_command", lambda *a, **kw: None)
    assert review_module._hand_over_to_running_window() is False


# ------------------------------------------------------------------ rating
def test_a_rating_button_writes_the_rating_and_repaints_both_places(
    review, dataset_dir,
) -> None:
    """The label next to the buttons and that row's own cell in the table -- one cell,
    not a full repopulate, which would reset the selection and the editable text."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="hello there")
    review._reload()
    review._dpg = _FakeDpg()
    review._populate_table()
    review._select(0)

    review._on_rating_clicked(user_data="ideal")

    from pushtotalk import archive
    assert archive.read_rating(review._selected) == "ideal"
    assert review._dpg.values[review_module._RATING_LABEL] == "ideal"
    assert review._dpg.values[review._rating_cell_tag(0)] == "ideal"


def test_rating_with_nothing_selected_says_so_instead_of_raising(review) -> None:
    review._dpg = _FakeDpg()
    review._on_rating_clicked(user_data="bad")
    assert "Select a recording" in review._dpg.values[review_module._STATUS]


def test_the_rating_buttons_offer_exactly_the_valid_tokens() -> None:
    from pushtotalk import archive
    assert [token for token, _label in review_module.RATING_BUTTONS] == \
        list(archive.VALID_RATINGS)
