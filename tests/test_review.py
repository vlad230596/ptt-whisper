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
def external_dir(tmp_path, monkeypatch):
    """A scratch folder for another engine's transcripts of these recordings.

    Isolated for the same reason `dataset_dir` is, and it matters more here: whatever
    this machine happens to have in `logs/external` would otherwise be read by every
    test that reloads or selects, and a source that turned up there would change what
    `default_panes` puts on the right.
    """
    path = tmp_path / "external"
    monkeypatch.setattr(cfg, "EXTERNAL_DIR", str(path))
    return path


@pytest.fixture
def review(dataset_dir, external_dir):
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


class _PopupCtx:
    """`with dpg.popup(row):` -- unlike `_Ctx` this one has to know when it ends, because
    what is built inside it is a menu item and what is built after it is the next cell of
    the row."""

    def __init__(self, dpg, parent) -> None:
        self._dpg, self._parent = dpg, parent

    def __enter__(self):
        self._dpg._popup_parent = self._parent
        return f"popup_of_{self._parent}"

    def __exit__(self, *exc) -> bool:
        self._dpg._popup_parent = None
        return False


class _FakeDpg:
    """Just enough of the dearpygui surface for the review window's callbacks to run
    without a real context -- same pattern as test_micui.py's _FakeDpg."""

    # Referenced as `dpg.mvTable_SizingStretchProp` by `_populate_table` -- a real
    # dearpygui module attribute, not a tag, so it needs no `_record`/`values` bookkeeping.
    mvTable_SizingStretchProp = "mvTable_SizingStretchProp"
    # `_build_run_menu` passes this to dpg.popup; 1 is what dearpygui 2.3.1 defines it as.
    mvMouseButton_Right = 1

    def __init__(self, values: dict[str, object] | None = None) -> None:
        self.values: dict[str, object] = dict(values or {})
        self.selectables: list[dict] = []
        # Keyed by the item the popup hangs off rather than appended to a list: the real
        # `delete_item` takes a whole row's menu with it, and this fake's `delete_item`
        # is deliberately indiscriminate (it clears every list), so a per-parent dict is
        # what makes a rebuild replace a menu instead of doubling it.
        self.deleted: list = []
        self.menus: dict[str, list[dict]] = {}
        self.popup_kwargs: dict[str, dict] = {}
        self._popup_parent: str | None = None
        self.texts: list[str] = []
        self.groups: list[str] = []
        self.themed: list[str] = []
        self.configured: dict[str, dict] = {}
        # `_scroll_to_top` puts every scrolling container back to its first row on each
        # show; the offsets are recorded so a test can assert that happened.
        self.y_scroll: dict[str, float] = {}
        # Tagged tables, and the host each was built in. The recordings table is
        # tagged so the backfill can append rows to it (see `_add_table_row`), and
        # deleting *that* host's children is what takes it away again -- which is what
        # decides append-vs-rebuild. Keyed by parent because `_populate_runs` deletes a
        # different host's children on every selection and must not be read as having
        # taken the recordings table with it.
        self.table_tags: dict[str, str | None] = {}
        self.shown: dict[str, bool] = {}
        self.clipboard: str | None = None

    def set_value(self, tag, value) -> None:
        self.values[tag] = value

    def get_value(self, tag):
        return self.values.get(tag)

    def delete_item(self, tag, children_only=False) -> None:
        self.deleted.append(tag)
        if not children_only:
            # Deleting the item itself, not its contents: it stops existing. The
            # children_only calls deliberately leave `values` alone, which is what lets
            # the cell tags a repopulate rebuilds keep answering does_item_exist.
            self.values.pop(tag, None)
            return
        self.selectables = []
        self.texts = []
        self.groups = []
        for table, parent in list(self.table_tags.items()):
            if parent == tag:
                self.values.pop(table, None)
                del self.table_tags[table]

    def add_selectable(self, *, label, tag=None, callback=None, user_data=None,
                       parent=None, **kwargs):
        if self._popup_parent is not None:
            # Inside a `with dpg.popup(...)` block: this is a menu item, not a row.
            items = self.menus[self._popup_parent]
            items.append({"label": label, "callback": callback,
                          "user_data": user_data})
            return f"item_{len(items)}"
        self.selectables.append({"tag": tag, "label": label, "user_data": user_data,
                                 "callback": callback})
        if tag is not None:
            self.values[tag] = kwargs.get("default_value", False)
        return tag or f"sel_{len(self.selectables)}"

    def menu(self, popup_parent: str) -> list[dict]:
        """Every item on the popup hanging off `popup_parent`, in the order it was
        built -- what a right-click on that row would show."""
        return self.menus.get(popup_parent, [])

    def click_menu_item(self, popup_parent: str, label: str) -> None:
        """Fire one menu item the way Dear PyGui would: its own callback, its own
        `user_data`. The point is that the test does not get to choose either."""
        for item in self.menu(popup_parent):
            if item["label"] == label:
                item["callback"](None, None, item["user_data"])
                return
        raise AssertionError(f"no {label!r} on the menu for {popup_parent}")

    def table(self, *a, **kw):
        tag = kw.get("tag")
        if tag is not None:
            self.values[tag] = "table"
            self.table_tags[tag] = kw.get("parent")
        return _Ctx()

    def table_row(self, *a, **kw):
        return _Ctx()

    # The decode rows' right-click menu. Its items are recorded separately from the
    # rows' own selectables, keyed by the row the popup hangs off, so a test can ask
    # "what is on row 2's menu" and fire an item the way Dear PyGui would.
    def popup(self, parent, **kw):
        self.popup_kwargs[parent] = kw
        self.menus[parent] = []
        # The real dpg.popup creates two items that are not children of `parent` -- a
        # top-level window and an item-handler registry bound to the row -- and
        # `_populate_runs` has to delete both itself. Both are given a presence here so
        # `does_item_exist` answers True and `_delete_run_menus` is actually exercised.
        self.values[f"popup_of_{parent}"] = None
        self.values[f"handlers_of_{parent}"] = None
        return _PopupCtx(self, parent)

    def get_item_info(self, tag) -> dict:
        return {"handlers": f"handlers_of_{tag}"
                if f"handlers_of_{tag}" in self.values else None}

    def add_separator(self, **kwargs):
        return "separator"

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


# ---------------------------------------------- the reference, and the row's right-click
def test_is_reference_matches_exactly_after_a_strip() -> None:
    assert review_module.is_reference({"text": "the good one"}, "the good one") is True
    assert review_module.is_reference({"text": " the good one\n"}, "the good one") is True
    assert review_module.is_reference({"text": "the good one"}, "the good ones") is False


def test_is_reference_says_no_when_either_side_is_missing() -> None:
    """A decode with no text and a recording with no reference are both "nothing to
    match", not a match -- and `correction` is absent on every unreviewed recording."""
    assert review_module.is_reference({"text": "x"}, None) is False
    assert review_module.is_reference({}, "x") is False
    assert review_module.is_reference({"text": None}, None) is False


def test_reference_text_marks_only_the_matching_decode() -> None:
    assert review_module.reference_text({"text": "kept"}, "kept") == "ref"
    assert review_module.reference_text({"text": "not kept"}, "kept") == "—"


def test_reference_text_marks_every_decode_that_matches() -> None:
    """Two Runs that produced the same string are both marked: the record stores the
    reference as text, not as a pointer to the decode it came from, so which one was
    kept is genuinely not on file. See `is_reference`'s docstring."""
    decodes = [{"text": "same"}, {"text": "same"}, {"text": "other"}]
    assert [review_module.reference_text(d, "same") for d in decodes] == [
        "ref", "ref", "—"]


@pytest.mark.parametrize(
    ("buffer", "reference", "expected"),
    [
        ("anything", None, "no reference saved for this recording yet"),
        ("kept", "kept", "my text is the saved reference"),
        ("kept\n", "kept", "my text is the saved reference"),
        ("edited", "kept", "my text differs from the saved reference (unsaved)"),
    ],
)
def test_reference_status(buffer, reference, expected) -> None:
    assert review_module.reference_status(buffer, reference) == expected


def _three_decodes(dataset_dir, stem="ptt_20260819_120000_1"):
    from pushtotalk import archive

    _record_with(
        dataset_dir, stem,
        archive.make_decode("what was pasted", source="live"),
        archive.make_decode("a middling try", source="review",
                            settings={"speech_pad_ms": 500}),
        archive.make_decode("the good one", source="review",
                            settings={"speech_pad_ms": 600}),
    )


@pytest.fixture
def with_decodes(review, dataset_dir):
    """A selected recording with a live decode and two review attempts."""
    _three_decodes(dataset_dir)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    return review


def test_every_decode_row_gets_a_right_click_menu(with_decodes) -> None:
    review = with_decodes
    assert sorted(review._dpg.menus) == [review._run_row_tag(i) for i in range(3)]
    # Right button, explicitly -- a popup that opened on a left click would swallow the
    # row click instead of offering a menu.
    assert all(kw["mousebutton"] == _FakeDpg.mvMouseButton_Right
               for kw in review._dpg.popup_kwargs.values())


def test_rebuilding_the_runs_table_deletes_the_previous_menus(with_decodes) -> None:
    """`dpg.popup` creates a top-level window plus an item-handler registry bound to the
    row, and neither is a child of the row -- so `delete_item(_RUNS_HOST,
    children_only=True)` leaves both standing. Measured on a real dearpygui 2.3.1
    context: three repopulates of a three-row table went 3 -> 9 popup windows and 3 -> 9
    handler registries. This table is rebuilt on every selection.
    """
    review = with_decodes
    stale = list(review._run_menus)
    assert len(stale) == 3 and all(all(part for part in pair) for pair in stale)
    review._populate_runs()
    for popup, handlers in stale:
        assert popup in review._dpg.deleted
        assert handlers in review._dpg.deleted
    assert len(review._run_menus) == 3  # the new ones, not the old ones plus three


def test_the_menu_offers_the_two_reference_actions_first(with_decodes) -> None:
    labels = [item["label"]
              for item in with_decodes._dpg.menu(with_decodes._run_row_tag(2))]
    assert labels[:2] == ["Make this the reference",
                          "Convert to reference and edit"]
    assert "Copy text" in labels
    assert "Show in the left pane" in labels
    assert "Show in the right pane" in labels


def test_making_a_decode_the_reference_writes_the_correction(with_decodes,
                                                             dataset_dir) -> None:
    from pushtotalk import archive

    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    record = archive.read_record(dataset_dir, "ptt_20260819_120000_1")
    assert record["correction"] == "the good one"
    entry = archive.entry_for(dataset_dir, "ptt_20260819_120000_1")
    assert archive.verdict(entry) == "corrected"


def test_making_the_live_transcript_the_reference_reads_as_confirmed(with_decodes,
                                                                    dataset_dir) -> None:
    """`archive.verdict`'s three states have to keep meaning what they mean: the decode
    that *is* the transcript goes through confirm_correct, so the recording reads
    "confirmed" rather than "corrected"."""
    from pushtotalk import archive

    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(0), "Make this the reference")
    entry = archive.entry_for(dataset_dir, "ptt_20260819_120000_1")
    assert archive.verdict(entry) == "confirmed"


def test_making_a_decode_the_reference_goes_through_the_two_archive_functions(
    with_decodes, monkeypatch,
) -> None:
    """Nothing may reach `correction` except `write_correction`/`confirm_correct` -- they
    are the one write path both front ends share."""
    calls = []
    monkeypatch.setattr(review_module.archive, "write_correction",
                        lambda entry, text: calls.append(("write", text)) or Path("x.json"))
    monkeypatch.setattr(review_module.archive, "confirm_correct",
                        lambda entry: calls.append(("confirm",)) or Path("x.json"))
    monkeypatch.setattr(review_module.archive, "set_correction",
                        lambda *a, **k: pytest.fail("set_correction called directly"))
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    review._dpg.click_menu_item(review._run_row_tag(0), "Make this the reference")
    assert calls == [("write", "the good one"), ("confirm",)]


def test_making_a_decode_the_reference_marks_that_row_and_clears_the_previous_one(
    with_decodes,
) -> None:
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    assert review._dpg.values[review._run_ref_cell_tag(2)] == "ref"
    assert review._dpg.values[review._run_ref_cell_tag(1)] == "—"
    review._dpg.click_menu_item(review._run_row_tag(1), "Make this the reference")
    assert review._dpg.values[review._run_ref_cell_tag(1)] == "ref"
    assert review._dpg.values[review._run_ref_cell_tag(2)] == "—"


def test_making_a_decode_the_reference_repaints_the_verdict_not_the_whole_table(
    with_decodes,
) -> None:
    """The precedent is `_rating_cell_tag`: repopulating the recordings table would reset
    the selection and whatever is in "My text"."""
    review = with_decodes
    review._populate_table()
    # Neither table may be rebuilt, and _reload_keeping_selection must not be reached --
    # it goes back through _select, which resets "My text".
    for name in ("_populate_table", "_populate_runs", "_reload_keeping_selection"):
        setattr(review, name,
                lambda *a, _n=name, **k: pytest.fail(f"{_n} was called"))
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    assert review._dpg.values[review._verdict_cell_tag(0)] == "corrected"
    assert "corrected" in review._dpg.values[review_module._SELECTED_LABEL]


def test_making_a_decode_the_reference_refreshes_the_cached_entry(with_decodes) -> None:
    """`archive.Entry` carries the record it was built from, so without a re-read
    `entry_correction` would keep answering with the pre-write value -- and the pane
    pointed at `Reference (saved)` would show the old text."""
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    assert review._reference == "the good one"
    assert review_module.archive.entry_correction(review._selected) == "the good one"
    assert review._pane_text(review_module.REFERENCE) == "the good one"
    # And the row in _visible was repointed too, or the next repopulate paints a stale
    # verdict.
    assert review_module.archive.verdict(review._visible[0][0]) == "corrected"


def test_making_a_decode_the_reference_leaves_my_text_on_it(with_decodes) -> None:
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    assert review._my_text == "the good one"
    assert review._dpg.values[review_module._REF_LABEL] == (
        "my text is the saved reference")


def test_making_an_empty_decode_the_reference_is_refused(review, dataset_dir) -> None:
    from pushtotalk import archive

    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("what was pasted", source="live"),
                 archive.make_decode("", source="review"))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    review._dpg.click_menu_item(review._run_row_tag(1), "Make this the reference")
    assert "empty" in review._dpg.values[review_module._STATUS]
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1").get(
        "correction") is None


def test_a_failed_reference_write_is_reported_not_raised(with_decodes,
                                                         monkeypatch) -> None:
    def boom(entry, text):
        raise OSError("the disk is full")

    monkeypatch.setattr(review_module.archive, "write_correction", boom)
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    assert "could not save the reference" in review._dpg.values[review_module._STATUS]


def test_convert_to_reference_and_edit_does_not_save(with_decodes, dataset_dir) -> None:
    """The owner's own wording -- "там я уже редактирую" -- so this fills the buffer and
    stops. Writing first would record a verdict nobody has reached yet."""
    from pushtotalk import archive

    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2),
                                "Convert to reference and edit")
    assert review._my_text == "the good one"
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1").get(
        "correction") is None
    assert review._dpg.values[review._run_ref_cell_tag(2)] == "—"


def test_convert_to_reference_and_edit_says_it_has_not_saved(with_decodes) -> None:
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2),
                                "Convert to reference and edit")
    status = review._dpg.values[review_module._STATUS]
    assert "not saved yet" in status
    assert review._dpg.values[review_module._REF_LABEL] == (
        "no reference saved for this recording yet")


def test_convert_then_save_writes_what_was_edited(with_decodes, dataset_dir) -> None:
    from pushtotalk import archive

    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2),
                                "Convert to reference and edit")
    review._set_my_text("the good one, fixed")
    review._on_save_reference_clicked()
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1")["correction"] == (
        "the good one, fixed")


def test_copy_text_from_the_menu_copies_that_decode(with_decodes) -> None:
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(1), "Copy text")
    assert review._dpg.clipboard == "a middling try"


def test_show_in_a_pane_from_the_menu_points_that_pane_and_the_combo(
    with_decodes,
) -> None:
    """One piece of state, two ways of typing it: the menu sets the same pane label the
    combo holds, and syncs the combo to it."""
    review = with_decodes
    label = review_module.decode_label(1, review._decodes[1])
    review._dpg.click_menu_item(review._run_row_tag(1), "Show in the left pane")
    assert review._left == label
    assert review._dpg.values[review_module._L_SOURCE] == label
    review._dpg.click_menu_item(review._run_row_tag(2), "Show in the right pane")
    assert review._right == review_module.decode_label(2, review._decodes[2])


def test_a_left_click_on_a_decode_row_selects_nothing(with_decodes) -> None:
    """The row is a selectable only because a dpg.popup needs a clickable item. The pane
    combos stay the one selector (CLAUDE.md's repair-bench decision), so the click clears
    its own highlight and says where the actions are."""
    review = with_decodes
    before = (review._left, review._right)
    review._on_run_row_clicked(user_data=1)
    assert (review._left, review._right) == before
    assert review._dpg.values[review._run_row_tag(1)] is False
    assert "right-click" in review._dpg.values[review_module._STATUS]


def test_a_menu_item_whose_row_is_gone_is_reported_not_indexed(with_decodes) -> None:
    review = with_decodes
    review._decodes = review._decodes[:1]
    review._on_make_reference_clicked(user_data=2)
    assert "no longer on screen" in review._dpg.values[review_module._STATUS]


def test_the_ref_column_marks_the_saved_reference_on_a_fresh_selection(
    review, dataset_dir,
) -> None:
    from pushtotalk import archive

    _three_decodes(dataset_dir)
    archive.set_correction(dataset_dir, "ptt_20260819_120000_1", "the good one")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    assert review._dpg.values[review._run_ref_cell_tag(2)] == "ref"
    assert review._dpg.values[review._run_ref_cell_tag(0)] == "—"


# ------------------------------------------------------- the indicator and the way back
def test_typing_in_my_text_flips_the_indicator_to_unsaved(with_decodes) -> None:
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    review._on_my_text_changed(app_data="the good one plus a word", user_data="left")
    assert review._dpg.values[review_module._REF_LABEL] == (
        "my text differs from the saved reference (unsaved)")


def test_revert_puts_the_saved_reference_back(with_decodes) -> None:
    review = with_decodes
    review._dpg.click_menu_item(review._run_row_tag(2), "Make this the reference")
    review._set_my_text("something else entirely")
    review._on_revert_reference_clicked()
    assert review._my_text == "the good one"
    assert review._dpg.values[review_module._REF_LABEL] == (
        "my text is the saved reference")


def test_revert_with_nothing_saved_says_so_and_keeps_the_buffer(with_decodes) -> None:
    review = with_decodes
    review._set_my_text("half typed")
    review._on_revert_reference_clicked()
    assert review._my_text == "half typed"
    assert "nothing to revert to" in review._dpg.values[review_module._STATUS]


def test_revert_with_nothing_selected_says_so(review) -> None:
    review._dpg = _FakeDpg()
    review._on_revert_reference_clicked()
    assert "nothing selected" in review._dpg.values[review_module._STATUS]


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
    review._commands.put(("hide", {}))
    review._commands.put(("show", {}))

    review._drain_commands()

    assert acted == ["hide", "show"]


def test_toggle_hides_a_window_that_is_in_front(review) -> None:
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._is_in_front = lambda: True
    review._commands.put(("toggle", {}))

    review._drain_commands()

    assert acted == ["hide"]


def test_toggle_shows_a_window_that_is_behind_something_else(review) -> None:
    """A review window sitting behind the editor being corrected is one to raise, not one
    to hide -- which is why "visible" alone is not the test."""
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._is_in_front = lambda: False
    review._commands.put(("toggle", {}))

    review._drain_commands()

    assert acted == ["show"]


def test_an_unknown_command_is_ignored_rather_than_raised(review) -> None:
    acted = []
    review._show = lambda: acted.append("show")
    review._hide = lambda: acted.append("hide")
    review._commands.put(("self-destruct", {}))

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
    assert review._commands.get_nowait() == ("hide", {})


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
    assert stub._commands.get_nowait() == ("hide", {})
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
    monkeypatch.setattr(review_module.W, "mutex_exists", lambda name: True)
    monkeypatch.setattr(review_module.reviewipc, "send_command",
                        lambda command, **kw: sent.append(command) or {"ok": True})
    built = []
    monkeypatch.setattr(review_module, "_Review", lambda: built.append(True))

    assert review_module.open_window() is False
    assert sent == ["show"]
    assert built == []


def test_nothing_listening_means_this_process_builds_the_window(monkeypatch) -> None:
    # "Nothing there" is decided by the mutex now, not by a refused connection -- see
    # winapi.mutex_exists for the two seconds that change bought back.
    monkeypatch.setattr(review_module.W, "mutex_exists", lambda name: False)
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


# ------------------------------------------------------------------ Apply -> window
# The closing half of F2's repair loop: the app arms a target (it re-selected and verified
# what it pasted), tells this window about it on the show command, and each pane's Apply
# pastes *that pane's* text back over it. Nothing here needs a window: the decisions are
# pure functions and the wire is stubbed.
def _armed(hwnd: int = 4242, title: str = "Untitled - Notepad", chars: int = 12,
           stem: str | None = "ptt_1") -> dict:
    return {"armed": True, "target_hwnd": hwnd, "target_title": title, "chars": chars,
            "stem": stem}


def _alive(monkeypatch, alive: bool = True) -> None:
    monkeypatch.setattr(review_module.W, "IsWindow", lambda hwnd: alive)


# ---- reading the payload
def test_a_payload_with_no_armed_key_says_nothing_about_a_target() -> None:
    """The tray's own Show, and any app build from before this existed. Whatever this
    window knew is still true, so it must not be cleared."""
    assert review_module.apply_target_from_payload({"command": "show"}) is None


def test_an_explicitly_unarmed_payload_carries_its_reason() -> None:
    target, reason = review_module.apply_target_from_payload(
        {"armed": False, "reason": "focus has moved since the paste"})
    assert target is None
    assert reason == "focus has moved since the paste"


def test_an_armed_payload_becomes_a_target() -> None:
    target, reason = review_module.apply_target_from_payload(_armed())
    assert reason == ""
    assert target == review_module.ApplyTarget(hwnd=4242, title="Untitled - Notepad",
                                               chars=12, stem="ptt_1")


def test_an_armed_payload_with_no_window_is_not_a_target() -> None:
    target, reason = review_module.apply_target_from_payload(_armed(hwnd=0))
    assert target is None and reason


def test_a_malformed_payload_is_read_as_unarmed_rather_than_raising() -> None:
    """It arrives on the render thread; an exception there takes the window down."""
    target, reason = review_module.apply_target_from_payload(
        {"armed": True, "target_hwnd": "not a handle"})
    assert target is None and reason


# ---- the enabled/disabled decision
def test_apply_is_blocked_with_nothing_armed() -> None:
    reason = review_module.apply_blocked_reason(None, "text", target_alive=False)
    assert reason is not None and "F2" in reason


def test_apply_is_blocked_once_the_target_window_has_gone() -> None:
    target = review_module.ApplyTarget(4242, "Code", 12, "ptt_1")
    reason = review_module.apply_blocked_reason(target, "text", target_alive=False)
    assert reason is not None and "gone" in reason


def test_apply_is_blocked_for_an_empty_pane() -> None:
    target = review_module.ApplyTarget(4242, "Code", 12, "ptt_1")
    assert review_module.apply_blocked_reason(target, "   ", target_alive=True)


def test_apply_is_allowed_with_a_live_target_and_some_text() -> None:
    target = review_module.ApplyTarget(4242, "Code", 12, "ptt_1")
    assert review_module.apply_blocked_reason(target, "текст",
                                              target_alive=True) is None


def test_the_hint_names_the_window_the_size_and_the_recording() -> None:
    """Apply overwrites text in somebody else's document; which document is not a
    detail."""
    target = review_module.ApplyTarget(4242, "notes.md - Code", 147, "ptt_7")
    hint = review_module.apply_hint(target, target_alive=True)
    assert "notes.md - Code" in hint and "147" in hint and "ptt_7" in hint


def test_the_hint_says_why_when_nothing_is_armed() -> None:
    hint = review_module.apply_hint(None, target_alive=False,
                                    reason="focus has moved since the paste")
    assert "F2" in hint and "focus has moved" in hint


def test_the_hint_reports_a_target_that_has_gone_away() -> None:
    target = review_module.ApplyTarget(4242, "Code", 12, None)
    assert "gone" in review_module.apply_hint(target, target_alive=False)


# ---- absorbing it, and the refresh
def _built_dpg(**values):
    """A fake dpg that already "has" the widgets `_refresh_apply` needs to exist."""
    base = {review_module._APPLY_HINT: "", review_module._L_APPLY: "",
            review_module._R_APPLY: ""}
    base.update(values)
    return _FakeDpg(base)


def test_absorbing_an_armed_payload_enables_both_buttons(review, monkeypatch) -> None:
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._my_text = "какой-то текст"
    review._left = review._right = review_module.MY_TEXT

    review._absorb_payload(_armed())

    assert review._apply_target.hwnd == 4242
    assert review._dpg.configured[review_module._L_APPLY]["enabled"] is True
    assert review._dpg.configured[review_module._R_APPLY]["enabled"] is True
    assert "Untitled - Notepad" in review._dpg.values[review_module._APPLY_HINT]


def test_absorbing_an_unarmed_payload_disables_them_and_says_why(
        review, monkeypatch) -> None:
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._apply_target = review_module.ApplyTarget(4242, "Code", 5, None)

    review._absorb_payload({"armed": False, "reason": "focus has moved"})

    assert review._apply_target is None
    assert review._dpg.configured[review_module._L_APPLY]["enabled"] is False
    assert "focus has moved" in review._dpg.values[review_module._APPLY_HINT]


def test_a_payload_that_says_nothing_leaves_the_target_alone(review, monkeypatch) -> None:
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._apply_target = review_module.ApplyTarget(4242, "Code", 5, None)

    review._absorb_payload({"command": "show"})

    assert review._apply_target is not None


def test_an_empty_pane_disables_only_that_side(review, monkeypatch) -> None:
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._apply_target = review_module.ApplyTarget(4242, "Code", 5, None)
    review._left = review_module.MY_TEXT
    review._my_text = ""                       # the editable pane is empty
    review._right = review_module.REFERENCE
    review._selected = None                    # so REFERENCE is empty too

    review._refresh_apply()
    assert review._dpg.configured[review_module._L_APPLY]["enabled"] is False

    review._my_text = "теперь есть текст"
    review._refresh_apply()
    assert review._dpg.configured[review_module._L_APPLY]["enabled"] is True
    assert review._dpg.configured[review_module._R_APPLY]["enabled"] is False


def test_refreshing_before_the_window_is_built_does_nothing(review) -> None:
    review._dpg = _FakeDpg()  # no widgets exist yet
    review._refresh_apply()   # must not raise
    assert review._dpg.values == {}


def test_a_show_command_carries_the_armed_target_through_the_queue(
        review, monkeypatch) -> None:
    """`_on_command` runs on the socket thread and may only queue -- the payload has to
    travel with the command rather than be read there."""
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._show = lambda: None

    assert review._on_command("show", {"command": "show", **_armed()}) == {"ok": True}
    assert review._apply_target is None, "nothing may happen on the socket thread"

    review._drain_commands()

    assert review._apply_target is not None and review._apply_target.hwnd == 4242


def test_a_toggle_that_hides_ignores_the_payload(review, monkeypatch) -> None:
    """This window being in front is *why* the app could not arm anything (its
    keystrokes would have landed in "My text"), so the "not armed" that comes with a
    hide says nothing about the target."""
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._hide = lambda: None
    review._show = lambda: None
    review._is_in_front = lambda: True
    review._apply_target = review_module.ApplyTarget(4242, "Code", 5, None)

    review._commands.put(("toggle", {"armed": False, "reason": "focus has moved"}))
    review._drain_commands()

    assert review._apply_target is not None


def test_a_toggle_that_shows_absorbs_the_payload(review, monkeypatch) -> None:
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._hide = lambda: None
    review._show = lambda: None
    review._is_in_front = lambda: False

    review._commands.put(("toggle", _armed(hwnd=99)))
    review._drain_commands()

    assert review._apply_target.hwnd == 99


# ---- the click
def _apply_ready(review, monkeypatch, *, text: str = "исправленный текст"):
    _alive(monkeypatch)
    review._dpg = _built_dpg()
    review._apply_target = review_module.ApplyTarget(4242, "Code", 12, "ptt_1")
    review._left = review_module.MY_TEXT
    review._my_text = text
    sent = []
    monkeypatch.setattr(review_module.reviewipc, "send_apply",
                        lambda t, **kw: sent.append((t, kw)) or {"ok": True, "chars": len(t),
                                                                 "target_title": "Code"})
    return sent


def test_apply_sends_that_panes_text_to_the_running_instance(review, monkeypatch) -> None:
    sent = _apply_ready(review, monkeypatch)

    review._on_apply_clicked(user_data="left")

    assert len(sent) == 1
    text, kwargs = sent[0]
    assert text == "исправленный текст"
    assert kwargs["port"] == cfg.REVIEW_IPC_PORT
    assert "applied" in review._dpg.values[review_module._STATUS]


def test_apply_sends_the_right_panes_text_when_the_right_button_is_pressed(
        review, monkeypatch) -> None:
    """One button per pane, deliberately: the two panes are usually a reference and an
    attempt, so which one is being applied is the whole question."""
    sent = _apply_ready(review, monkeypatch)
    review._right = review_module.REFERENCE
    review._selected = None
    review._pane_text = lambda label: ("правая панель"
                                       if label == review_module.REFERENCE
                                       else review._my_text)

    review._on_apply_clicked(user_data="right")

    assert sent[0][0] == "правая панель"


def test_apply_does_nothing_when_it_is_blocked(review, monkeypatch) -> None:
    sent = _apply_ready(review, monkeypatch)
    review._apply_target = None

    review._on_apply_clicked(user_data="left")

    assert sent == []
    assert "cannot apply" in review._dpg.values[review_module._STATUS]


def test_apply_is_refused_while_a_decode_is_running(review, monkeypatch) -> None:
    """Both want the app's worker thread, and the render thread is the one that waits."""
    sent = _apply_ready(review, monkeypatch)
    review._run = SimpleNamespace(done=False)

    review._on_apply_clicked(user_data="left")

    assert sent == []
    assert "decode is running" in review._dpg.values[review_module._STATUS]


def test_nothing_listening_disarms_and_says_pushtotalk_is_not_running(
        review, monkeypatch) -> None:
    """Standalone `ptt review` keeps working exactly as it did -- this is an addition,
    never a dependency."""
    _apply_ready(review, monkeypatch)
    monkeypatch.setattr(review_module.reviewipc, "send_apply", lambda t, **kw: None)

    review._on_apply_clicked(user_data="left")

    assert review._apply_target is None
    assert "not running" in review._dpg.values[review_module._STATUS]


def test_a_refusal_is_reported_and_leaves_the_target_armed(review, monkeypatch) -> None:
    """Most refusals are momentary ("a dictation is in progress"), and the app is the
    authority on the ones that are not -- it will refuse again rather than paste
    anywhere wrong."""
    _apply_ready(review, monkeypatch)
    monkeypatch.setattr(review_module.reviewipc, "send_apply",
                        lambda t, **kw: {"ok": False,
                                         "error": "a dictation is in progress"})

    review._on_apply_clicked(user_data="left")

    assert review._apply_target is not None
    assert "a dictation is in progress" in review._dpg.values[review_module._STATUS]


def test_a_successful_apply_re_arms_from_the_response(review, monkeypatch) -> None:
    """So a second round of Apply works without another F2: the app re-armed itself on
    what it just pasted and says so in the answer."""
    _apply_ready(review, monkeypatch)
    monkeypatch.setattr(
        review_module.reviewipc, "send_apply",
        lambda t, **kw: {"ok": True, "chars": len(t), "target_title": "Code",
                         "target": _armed(chars=len(t), stem="ptt_1")})

    review._on_apply_clicked(user_data="left")

    assert review._apply_target is not None
    assert review._apply_target.chars == len("исправленный текст")


def test_apply_never_writes_a_correction(review, monkeypatch) -> None:
    """"Save as Reference" and "Mark correct as-is" stay the only two ways a verdict is
    recorded."""
    _apply_ready(review, monkeypatch)

    def fail(*a, **kw):
        raise AssertionError("Apply must not record a verdict")

    monkeypatch.setattr(review_module.archive, "write_correction", fail)
    monkeypatch.setattr(review_module.archive, "confirm_correct", fail)

    review._on_apply_clicked(user_data="left")


# ------------------------------------------------------------------ findings_text

def _finding(**kwargs):
    from pushtotalk import llmclean
    base = dict(quote="помолчания", guess="по умолчанию", reason="нет такого слова",
                start=0, end=10)
    base.update(kwargs)
    return llmclean.Finding(**base)


def test_findings_text_leads_with_the_quote() -> None:
    """It is what you search the transcript for, and this text is what leaves the window
    on the clipboard."""
    line = review_module.findings_text([_finding()])
    assert line.startswith("«помолчания»")
    assert "по умолчанию" in line and "нет такого слова" in line


def test_findings_text_omits_an_absent_guess() -> None:
    assert "probably" not in review_module.findings_text([_finding(guess="")])


def test_findings_text_says_when_a_finding_could_not_be_located() -> None:
    """It is in the list but not in the highlighted view, and without the note the two
    disagree for no visible reason."""
    line = review_module.findings_text([_finding(start=None, end=None)])
    assert "not found in the text" in line


def test_findings_text_is_one_line_per_finding() -> None:
    text = review_module.findings_text([_finding(), _finding(quote="отеле")])
    assert len(text.splitlines()) == 2


def test_findings_text_of_nothing_is_empty() -> None:
    assert review_module.findings_text([]) == ""


# ------------------------------------------------------------------ the decode order on screen
# The bug reported 2026-09-10, in one sentence: a record groups its decodes by
# (preset, settings) and folds a repeat into the run it belongs to, so the flat list's
# *last* element is not the newest attempt -- and this window read it as though it were.
def test_in_time_order_puts_the_newest_attempt_last() -> None:
    """Storage order is run order, then attempt order within a run, so a repeat of
    settings already on file lands in the middle. On screen the newest has to be last."""
    decodes = [
        {"at": "2026-09-10T17:28:31", "text": "first of run A"},
        {"at": "2026-09-10T17:29:13", "text": "the repeat, written last"},
        {"at": "2026-09-10T17:28:49", "text": "run B, filed after run A"},
    ]
    assert [d["text"] for d in review_module.in_time_order(decodes)] == [
        "first of run A", "run B, filed after run A", "the repeat, written last"]


def test_in_time_order_keeps_a_decode_with_no_timestamp() -> None:
    """A migrated historical record has no `at` at all. It must still show a row -- at
    the front, where the one decode such a record has belongs."""
    decodes = [{"text": "a review decode", "at": "2026-09-10T17:28:31"},
               {"text": "migrated, no at"}]
    assert [d["text"] for d in review_module.in_time_order(decodes)] == [
        "migrated, no at", "a review decode"]


def test_decode_index_at_finds_the_attempt_that_was_written() -> None:
    decodes = [{"at": "2026-09-10T17:28:31.100000"},
               {"at": "2026-09-10T17:28:31.900000"}]
    assert review_module.decode_index_at(decodes, "2026-09-10T17:28:31.900000") == 1


@pytest.mark.parametrize("at", [None, "", "2026-09-10T00:00:00"])
def test_decode_index_at_of_something_not_there_is_none(at) -> None:
    assert review_module.decode_index_at([{"at": "2026-09-10T17:28:31"}], at) is None


def test_the_runs_table_is_in_time_order_not_storage_order(
    ready_to_run, dataset_dir,
) -> None:
    """Three Runs: one arm, a second arm, then back to the first. The third folds into
    the first arm's run, so the record's own last decode is the *second* arm's -- and the
    table must not read that way."""
    from pushtotalk import archive

    run = ready_to_run
    run._on_run_clicked()
    run._join_run()
    run._dpg.set_value(review_module._F_VAD, False)
    run._on_run_clicked()
    run._join_run()
    run._dpg.set_value(review_module._F_VAD, True)
    run._on_run_clicked()
    run._join_run()

    stored = archive.iter_decodes(
        archive.read_record(dataset_dir, "ptt_20260819_120000_1"))
    # The trap this test exists for: in storage order the newest attempt is not last.
    assert stored[-1]["settings"]["vad_filter"] is False
    assert max(stored, key=lambda d: d["at"])["settings"]["vad_filter"] is True
    # On screen it is.
    ats = [d["at"] for d in run._decodes]
    assert ats == sorted(ats)


def test_run_points_the_right_pane_at_its_own_decode_not_the_last_stored_one(
    ready_to_run,
) -> None:
    """Reported from ordinary use: seven Runs on one recording, and after the fourth the
    right pane showed an empty `vad_filter=False` decode every time instead of the text
    just produced -- `_poll_run` took `_decodes[-1]` as "the one just asked about"."""
    run = ready_to_run
    run._on_run_clicked()
    run._join_run()
    run._dpg.set_value(review_module._F_VAD, False)
    run._on_run_clicked()
    run._join_run()
    run._dpg.set_value(review_module._F_VAD, True)
    run._on_run_clicked()
    run._join_run()

    newest = max(run._decodes, key=lambda d: d["at"])
    index = run._decodes.index(newest)
    assert run._right == review_module.decode_label(index, newest)
    assert newest["settings"]["vad_filter"] is True
    # And the status line names that decode's own number, not the row count of a list it
    # was never at the end of.
    assert f"#{index + 1} " in run._dpg.values[review_module._STATUS]


def test_a_run_whose_decode_cannot_be_found_still_points_at_a_row(ready_to_run) -> None:
    """`decode_at` is the record's own timestamp, so it is there in practice -- but a
    pane left naming nothing would be worse than one naming the last row. The worker is
    joined before the field is mangled, or it would write the real value back over it."""
    run = ready_to_run
    run._on_run_clicked()
    run._run_thread.join(5)
    run._run.decode_at = "not a timestamp any decode has"
    run._poll_run()
    assert run._right == review_module.decode_label(
        len(run._decodes) - 1, run._decodes[-1])
    assert "decoded in" in run._dpg.values[review_module._STATUS]


# ------------------------------------------- another engine's transcripts, as a pane
def _external(external_dir, name: str, rows: dict[str, str],
              ms: dict[str, float] | None = None) -> None:
    import json

    external_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for stem, text in rows.items():
        row = {"stem": stem, "text": text}
        if ms and stem in ms:
            row["ms"] = ms[stem]
        lines.append(json.dumps(row, ensure_ascii=False))
    (external_dir / f"{name}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_an_external_source_is_offered_as_a_pane_and_resolves_to_its_text(
        review, dataset_dir, external_dir) -> None:
    _external(external_dir, "gigaam-v3", {"ptt_20260819_120000_1": "their answer"})
    _three_decodes(dataset_dir)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    options = review._dpg.configured[review_module._L_SOURCE]["items"]
    assert "[gigaam-v3]" in options
    # With the fixed entries, not appended after the decodes: its label does not move
    # when a Run appends one.
    assert options[:3] == [review_module.MY_TEXT, review_module.REFERENCE, "[gigaam-v3]"]
    assert review._pane_text("[gigaam-v3]") == "their answer"


def test_a_source_with_nothing_for_this_recording_offers_no_pane(
        review, dataset_dir, external_dir) -> None:
    _external(external_dir, "gigaam-v3", {"ptt_some_other_stem": "not this one"})
    _three_decodes(dataset_dir)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    assert "[gigaam-v3]" not in review._dpg.configured[review_module._L_SOURCE]["items"]
    assert review._right != "[gigaam-v3]"


def test_with_an_external_source_the_panes_default_to_ours_against_theirs(
        review, dataset_dir, external_dir) -> None:
    """The whole point of paging through the archive with one of these on disk: our best
    answer on the left, theirs on the right, no click per recording."""
    _external(external_dir, "gigaam-v3", {"ptt_20260819_120000_1": "their answer"})
    _three_decodes(dataset_dir)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    live = next(i for i, d in enumerate(review._decodes) if d.get("source") == "live")
    assert review._left == review_module.decode_label(live, review._decodes[live])
    assert review._right == "[gigaam-v3]"


def test_a_saved_reference_is_what_the_left_pane_defaults_to(
        review, dataset_dir, external_dir) -> None:
    """"Our best transcription, or the only one there is" -- the reference when there is
    one, the live decode when there is not."""
    from pushtotalk import archive

    _external(external_dir, "gigaam-v3", {"ptt_20260819_120000_1": "their answer"})
    _three_decodes(dataset_dir)
    archive.set_correction(dataset_dir, "ptt_20260819_120000_1", "what I actually said")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    assert review._left == review_module.REFERENCE
    assert review._pane_text(review._left) == "what I actually said"
    assert review._right == "[gigaam-v3]"


def test_without_an_external_source_the_defaults_are_unchanged(
        review, dataset_dir) -> None:
    """No sidecar on disk is the normal state, and it must behave exactly as before:
    live decode on the left, newest attempt on the right."""
    _three_decodes(dataset_dir)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    live = next(i for i, d in enumerate(review._decodes) if d.get("source") == "live")
    assert review._left == review_module.decode_label(live, review._decodes[live])
    assert review._right == review_module.decode_label(
        len(review._decodes) - 1, review._decodes[-1])


def test_the_summary_line_carries_the_two_decode_times(
        review, dataset_dir, external_dir) -> None:
    """Speed is half of what a comparison against another engine is for, and the
    recordings table's ASR column only ever shows this recording's *live* decode."""
    from pushtotalk import archive

    _external(external_dir, "gigaam-v3", {"ptt_20260819_120000_1": "their answer"},
              ms={"ptt_20260819_120000_1": 1561.0})
    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("what was pasted", source="live", asr_ms=5680.0))
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    summary = review._dpg.values[review_module._DIFF_SUMMARY]
    assert "5.68s -> 1.56s" in summary


def test_a_reference_has_no_decode_time_to_show(review, dataset_dir, external_dir) -> None:
    """An em dash rather than a number: a reference is something a person decided on, not
    a decode with a duration."""
    from pushtotalk import archive

    _external(external_dir, "gigaam-v3", {"ptt_20260819_120000_1": "their answer"},
              ms={"ptt_20260819_120000_1": 1561.0})
    _record_with(dataset_dir, "ptt_20260819_120000_1",
                 archive.make_decode("what was pasted", source="live", asr_ms=5680.0))
    archive.set_correction(dataset_dir, "ptt_20260819_120000_1", "what I said")
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)

    assert "— -> 1.56s" in review._dpg.values[review_module._DIFF_SUMMARY]


def test_an_external_pane_is_never_written_into_the_archive(
        review, dataset_dir, external_dir) -> None:
    """The archive's `settings` block is a Whisper decode's options and a foreign engine
    has none of them, so none of this may reach `dataset/`."""
    from pushtotalk import archive

    _external(external_dir, "gigaam-v3", {"ptt_20260819_120000_1": "their answer"})
    _three_decodes(dataset_dir)
    review._reload()
    review._dpg = _FakeDpg()
    review._select(0)
    before = archive.read_record(dataset_dir, "ptt_20260819_120000_1")
    review._render_panes()
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1") == before
    assert all(d.get("text") != "their answer"
               for d in archive.iter_decodes(before))


# ------------------------------------------------- arrow keys page the recordings table
@pytest.fixture
def three_rows(review, dataset_dir):
    """Three recordings, newest first (archive.list_entries' own order), none selected."""
    for stamp in ("120000", "130000", "140000"):
        _make_pair(dataset_dir, f"ptt_20260819_{stamp}_1", text=f"take {stamp}")
    review._reload()
    review._dpg = _FakeDpg()
    review._populate_table()
    return review


def _stems(review):
    return [entry.stem for entry, _text in review._visible]


def test_down_and_up_step_through_the_recordings(three_rows) -> None:
    review = three_rows
    review._select(0)
    review._on_next_recording()
    assert review._selected.stem == _stems(review)[1]
    review._on_next_recording()
    assert review._selected.stem == _stems(review)[2]
    review._on_prev_recording()
    assert review._selected.stem == _stems(review)[1]


def test_stepping_stops_at_both_ends(three_rows) -> None:
    review = three_rows
    review._select(0)
    review._on_prev_recording()
    assert review._selected_index == 0
    review._select(2)
    review._on_next_recording()
    assert review._selected_index == 2


def test_the_first_arrow_selects_the_newest_recording(three_rows) -> None:
    """Nothing is selected until a show command does it, so an arrow arriving before one
    has to mean something rather than nothing."""
    review = three_rows
    assert review._selected_index is None
    review._on_next_recording()
    assert review._selected_index == 0


def test_an_arrow_key_moves_nothing_while_a_decode_is_running(three_rows) -> None:
    """Same refusal `_show_newest` makes, for the same reason: re-selecting pulls the
    settings, the panes and the editable text out from under a Run still writing to
    them."""
    review = three_rows
    review._select(0)
    review._run = review_module._Run(
        stem=_stems(review)[0], overrides={}, preset=None,
        audio=np.zeros(16000, dtype=np.float32), speech_seconds=1.0, rtf=None)
    assert review._run.done is False
    review._on_next_recording()
    assert review._selected_index == 0
    assert "decode is running" in review._dpg.values[review_module._STATUS]


def test_an_arrow_key_moves_nothing_on_the_cleanup_tab(three_rows) -> None:
    review = three_rows
    review._select(0)
    review._llm_tab_active = True
    review._on_next_recording()
    assert review._selected_index == 0


def test_an_arrow_key_inside_a_text_box_is_a_caret_move(three_rows) -> None:
    """Up/Down in "My text" or the search box belongs to that box. The window can only
    tell the two apart by asking which widget has the keyboard."""
    review = three_rows
    review._select(0)
    # The guard asks whether the item exists before asking whether it has the keyboard,
    # so the widget has to be present here the way it is in a built window.
    review._dpg.values[review_module._L_MINE] = ""
    review._dpg.is_item_focused = lambda tag: tag == review_module._L_MINE
    review._on_next_recording()
    assert review._selected_index == 0
    # ...and with nothing focused it pages as usual.
    review._dpg.is_item_focused = lambda tag: False
    review._on_next_recording()
    assert review._selected_index == 1


def _scrollable(review, *, visible=100.0, limit=200.0, at=0.0):
    """Point the fake at a table host with room to scroll: 3 rows + a header in a
    300 px content area showing 100 px of it."""
    review._dpg.get_item_rect_size = lambda tag: (800.0, visible)
    review._dpg.get_y_scroll_max = lambda tag: limit
    review._dpg.get_y_scroll = lambda tag: at


def test_stepping_onto_an_offscreen_row_scrolls_it_into_view(three_rows) -> None:
    review = three_rows
    review._select(0)
    _scrollable(review)
    review._dpg.y_scroll.clear()
    review._on_next_recording()
    review._on_next_recording()
    # Row 2 of 3 (plus a header) in a 300 px content area: 75 px rows, so its bottom is
    # at 300 and the 100 px viewport has to sit at 200.
    assert review._dpg.y_scroll[review_module._TABLE_HOST] == pytest.approx(200.0)


def test_a_row_already_on_screen_does_not_move_the_scroll(three_rows) -> None:
    """The least movement that works: a table that jumped on every arrow key would make
    the row you are reading change position under you."""
    review = three_rows
    review._select(0)
    _scrollable(review, visible=300.0, limit=0.0)
    review._dpg.y_scroll.clear()
    review._on_next_recording()
    assert review_module._TABLE_HOST not in review._dpg.y_scroll


# ------------------------------------------------------------------ the row index
# What `ptt review` opens with, and what a show costs afterwards. The window used to
# re-read every record on both -- 223 ms of JSON parsing over this machine's 557
# recordings, on every single F2 -- and now reads a page up front, backfills the rest on
# a thread, and afterwards asks one os.scandir whether anything moved at all.
def _count_reads(monkeypatch) -> list[str]:
    """Every stem `archive.entry_for` is asked for from here on, in order."""
    read: list[str] = []
    real = review_module.archive.entry_for

    def counted(data_dir, stem):
        read.append(stem)
        return real(data_dir, stem)

    monkeypatch.setattr(review_module.archive, "entry_for", counted)
    return read


def _drain_backfill(review) -> None:
    """Wait for the backfill thread and hand its rows to the render thread, the way the
    frame loop would."""
    if review._backfill_thread is not None:
        review._backfill_thread.join(timeout=5)
    review._poll_backfill()


def test_first_load_reads_only_a_page_and_backfills_the_rest(
    review, dataset_dir, monkeypatch,
) -> None:
    for hour in range(10, 15):
        _make_pair(dataset_dir, f"ptt_20260819_{hour}0000_1", text=f"at {hour}")
    monkeypatch.setattr(cfg, "REVIEW_FIRST_PAGE", 2)
    review._dpg = _FakeDpg()
    read = _count_reads(monkeypatch)

    review._first_load()

    # The newest two, and only those, are what the window is built from. (`read` may
    # already be longer: the backfill thread is running by now, which is the point.)
    assert [entry.stem for entry, _text in review._rows] == [
        "ptt_20260819_140000_1", "ptt_20260819_130000_1"]
    assert read[:2] == ["ptt_20260819_140000_1", "ptt_20260819_130000_1"]

    _drain_backfill(review)

    assert [entry.stem for entry, _text in review._rows] == [
        "ptt_20260819_140000_1", "ptt_20260819_130000_1", "ptt_20260819_120000_1",
        "ptt_20260819_110000_1", "ptt_20260819_100000_1",
    ]
    assert review._backfill is None


def test_first_load_with_no_page_reads_everything_up_front(
    review, dataset_dir, monkeypatch,
) -> None:
    """REVIEW_FIRST_PAGE = 0 is the behaviour this window had before the split, kept as
    a way back to it on a machine where the thread is not wanted."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    _make_pair(dataset_dir, "ptt_20260819_130000_1")
    monkeypatch.setattr(cfg, "REVIEW_FIRST_PAGE", 0)
    review._dpg = _FakeDpg()

    review._first_load()

    assert len(review._rows) == 2
    assert review._backfill is None


def test_the_backfill_appends_rows_and_keeps_the_selection(
    review, dataset_dir, monkeypatch,
) -> None:
    """It appends rather than repopulating, which is what lets the archive fill in under
    a window somebody is already using: the rows on screen keep their numbers, their
    tags and the selection."""
    for hour in range(10, 14):
        _make_pair(dataset_dir, f"ptt_20260819_{hour}0000_1", text=f"at {hour}")
    monkeypatch.setattr(cfg, "REVIEW_FIRST_PAGE", 1)
    dpg = _FakeDpg()
    review._dpg = dpg
    review._first_load()
    review._populate_table()
    review._select(0)
    deleted_before = len(dpg.deleted)

    _drain_backfill(review)

    assert review._selected.stem == "ptt_20260819_130000_1"
    assert review._selected_index == 0
    # The recordings table was never emptied -- the three older rows were added to it.
    # (The hosts that *were* emptied belong to the selection: the decodes table and the
    # two diff panes, repainted by `_select` above.)
    assert review_module._TABLE_HOST not in dpg.deleted[deleted_before:]
    assert [row["user_data"] for row in dpg.selectables] == [1, 2, 3]
    assert [row["tag"] for row in dpg.selectables] == [
        review._row_tag(index) for index in (1, 2, 3)]


def test_the_backfill_honours_the_search_box(review, dataset_dir, monkeypatch) -> None:
    """A query typed while the archive is still loading has to keep applying to what
    arrives, or the older half of the table would ignore it."""
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="keep me")
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="keep me too")
    _make_pair(dataset_dir, "ptt_20260819_110000_1", text="something else")
    monkeypatch.setattr(cfg, "REVIEW_FIRST_PAGE", 1)
    review._dpg = _FakeDpg()
    review._first_load()
    review._query = "keep me"
    review._apply_filter()
    review._populate_table()

    _drain_backfill(review)

    assert len(review._rows) == 3
    assert [entry.stem for entry, _text in review._visible] == [
        "ptt_20260819_130000_1", "ptt_20260819_120000_1"]


def test_a_show_that_finds_nothing_new_reads_nothing_and_redraws_nothing(
    review, dataset_dir, monkeypatch,
) -> None:
    """The cost this whole change is about. A show used to re-read every record and
    rebuild every row to arrive at exactly the table already on screen."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="newer")
    review._hwnd = 4242
    dpg = _FakeDpg()
    review._dpg = dpg
    monkeypatch.setattr(review_module.W, "ShowWindow", lambda hwnd, cmd: None)
    monkeypatch.setattr(review_module.W, "IsIconic", lambda hwnd: False)
    monkeypatch.setattr(review_module.paste, "activate", lambda hwnd, timeout=0.0: True)
    review._reload()
    review._populate_table()
    deleted_before = len(dpg.deleted)
    read = _count_reads(monkeypatch)

    review._show()

    assert read == []          # no record was opened
    # and no row was redrawn: the only hosts emptied are the ones a *selection* repaints
    # (the decodes table and the two diff panes), never the recordings table.
    assert review_module._TABLE_HOST not in dpg.deleted[deleted_before:]
    assert review._selected.stem == "ptt_20260819_130000_1"  # still selects the newest


def test_a_refresh_reads_only_the_record_that_changed(
    review, dataset_dir, monkeypatch,
) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="newer")
    review._dpg = _FakeDpg()
    review._reload()
    read = _count_reads(monkeypatch)
    (dataset_dir / "ptt_20260819_120000_1.txt").write_text("corrected\n", encoding="utf-8")

    assert review._refresh_rows() is True
    assert read == ["ptt_20260819_120000_1"]
    assert [text for _entry, text in review._rows] == ["newer", "corrected"]


def test_a_refresh_puts_a_new_recording_first(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    review._dpg = _FakeDpg()
    review._reload()
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="newer")

    assert review._refresh_rows() is True
    assert [entry.stem for entry, _text in review._rows] == [
        "ptt_20260819_130000_1", "ptt_20260819_120000_1"]


def test_a_refresh_drops_a_recording_that_has_gone(review, dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    _make_pair(dataset_dir, "ptt_20260819_130000_1")
    review._dpg = _FakeDpg()
    review._reload()
    (dataset_dir / "ptt_20260819_130000_1.mp3").unlink()

    assert review._refresh_rows() is True
    assert [entry.stem for entry, _text in review._rows] == ["ptt_20260819_120000_1"]


def test_rescan_also_drops_a_recording_that_has_gone(review, dataset_dir) -> None:
    """`force` widens what counts as changed, and nothing else: what has gone is asked of
    the real previous scan, or the forced path -- whose "previous" is empty by
    construction -- would be the one that could not notice a deletion."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    _make_pair(dataset_dir, "ptt_20260819_130000_1")
    review._dpg = _FakeDpg()
    review._reload()
    (dataset_dir / "ptt_20260819_130000_1.mp3").unlink()

    review._on_rescan_clicked()

    assert [entry.stem for entry, _text in review._rows] == ["ptt_20260819_120000_1"]


def test_rescan_re_reads_every_record(review, dataset_dir, monkeypatch) -> None:
    """The button's own meaning, and the escape hatch: a signature is a size and an
    mtime, so a rewrite that changed neither is the one thing it cannot see."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    _make_pair(dataset_dir, "ptt_20260819_130000_1")
    review._dpg = _FakeDpg()
    review._reload()
    read = _count_reads(monkeypatch)

    review._on_rescan_clicked()

    assert sorted(read) == ["ptt_20260819_120000_1", "ptt_20260819_130000_1"]


# ------------------------------------------------------------------ the archived push
def test_archived_folds_in_the_new_dictation_and_keeps_the_selection(
    review, dataset_dir,
) -> None:
    """app.py says a dictation was archived; a window that is open shows it without
    waiting to be shown again -- and without moving whatever is being worked on."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="the one being repaired")
    review._dpg = _FakeDpg()
    review._reload()
    review._populate_table()
    review._select(0)
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="just dictated")

    review._on_archived({"stem": "ptt_20260819_130000_1"})

    assert [entry.stem for entry, _text in review._rows] == [
        "ptt_20260819_130000_1", "ptt_20260819_120000_1"]
    assert review._selected.stem == "ptt_20260819_120000_1"
    assert review._selected_index == 1
    assert review._rows_stale is False


def test_archived_during_a_decode_is_folded_in_when_it_finishes(
    review, dataset_dir,
) -> None:
    """Renumbering the rows under a Run pulls the selection, the panes and the editable
    text out from under it -- the reason a show refuses there too."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="being decoded")
    review._dpg = _FakeDpg()
    review._reload()
    review._populate_table()
    review._select(0)
    review._run = SimpleNamespace(done=False)
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="just dictated")

    review._on_archived({"stem": "ptt_20260819_130000_1"})

    assert len(review._rows) == 1
    assert review._rows_stale is True

    review._run = SimpleNamespace(done=True)
    review._poll_rows()

    assert len(review._rows) == 2
    assert review._rows_stale is False
    assert review._selected.stem == "ptt_20260819_120000_1"


def test_archived_is_a_command_the_app_can_send() -> None:
    """The wire's own vocabulary: `send_command` refuses anything not in COMMANDS, so a
    name added on one side only would raise in app.py rather than be ignored here."""
    assert "archived" in review_module.reviewipc.COMMANDS


def test_archived_arriving_on_the_command_queue_does_not_show_the_window(
    review, dataset_dir,
) -> None:
    """It is news about the archive, not a request for a window. A hidden window folds it
    in and stays hidden."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    review._dpg = _FakeDpg()
    review._reload()
    review._hidden = True
    review._hwnd = 4242
    _make_pair(dataset_dir, "ptt_20260819_130000_1")

    review._commands.put(("archived", {"stem": "ptt_20260819_130000_1"}))
    review._drain_commands()

    assert review._hidden is True
    assert len(review._rows) == 2


# ------------------------------------------------------------------ the presence mutex
def test_handover_asks_the_mutex_before_it_opens_any_socket(monkeypatch) -> None:
    """The expensive question asked cheaply. With no review process there, this must not
    reach the port at all -- on this machine that connect is a ~2 s wait, and it happens
    inside the freshly spawned process, between the click and the window."""
    sent = []
    monkeypatch.setattr(review_module.W, "mutex_exists", lambda name: False)
    monkeypatch.setattr(review_module.reviewipc, "send_command",
                        lambda *a, **kw: sent.append(a) or {"ok": True})

    assert review_module._hand_over_to_running_window() is False
    assert sent == []


def test_handover_raises_the_running_window_when_the_mutex_says_there_is_one(
    monkeypatch,
) -> None:
    sent = []
    monkeypatch.setattr(review_module.W, "mutex_exists", lambda name: True)
    monkeypatch.setattr(review_module.reviewipc, "send_command",
                        lambda command, **kw: sent.append(command) or {"ok": True})

    assert review_module._hand_over_to_running_window() is True
    assert sent == ["show"]


def test_a_process_that_holds_the_mutex_but_does_not_answer_still_wins(
    monkeypatch,
) -> None:
    """It claims the mutex before it binds its port, so "no answer" means "still starting
    up" far more often than "gone". Building a second window is not the fix for either --
    that is the two-processes-one-window state this whole function exists to prevent."""
    monkeypatch.setattr(review_module.W, "mutex_exists", lambda name: True)
    monkeypatch.setattr(review_module.reviewipc, "send_command", lambda *a, **kw: None)

    assert review_module._hand_over_to_running_window() is True


def test_open_window_claims_the_mutex_before_building_anything(monkeypatch) -> None:
    """Claimed before the window exists, not after: the interesting couple of seconds are
    the ones somebody is waiting through, and a process that announced itself only once
    it was ready would be invisible for exactly that stretch."""
    order = []
    monkeypatch.setattr(review_module, "_hand_over_to_running_window", lambda: False)
    monkeypatch.setattr(review_module.W, "claim_mutex",
                        lambda name: order.append(("claim", name)) or True)

    class _Fake:
        def run(self):
            order.append(("run", None))

    monkeypatch.setattr(review_module, "_Review", _Fake)

    assert review_module.open_window() is True
    assert [step for step, _ in order] == ["claim", "run"]
    assert order[0][1] == cfg.REVIEW_MUTEX_NAME


def test_the_freshly_built_window_already_has_the_newest_recording_selected(
    review, dataset_dir, monkeypatch,
) -> None:
    """A spawned review process never receives a "show": app.py sends the command before
    it spawns, to something that is not listening yet. So the build has to select the
    newest itself, or the first window of every run comes up with nothing selected and
    both panes empty -- which is exactly what it did."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="older")
    _make_pair(dataset_dir, "ptt_20260819_130000_1", text="newer")
    dpg = _FakeDpg()
    review._dpg = dpg
    review._first_load()

    review._populate_table()
    review._select_newest()      # the one line `_build` calls, and so does every show

    assert review._selected.stem == "ptt_20260819_130000_1"
    assert review._selected_index == 0
    assert dpg.values[review._row_tag(0)] is True    # the row is actually lit
