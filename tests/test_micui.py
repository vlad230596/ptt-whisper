"""The chooser's guards -- the parts that must hold without opening a window.

No test here creates a Dear PyGui context. That is deliberate as well as convenient:
one context per process is all Dear PyGui allows at a time, and a test that left one
behind would take the rest of the suite with it.
"""

from __future__ import annotations

import pytest

from pushtotalk import config as cfg
from pushtotalk import engines, micui, recorder, settings


@pytest.fixture(autouse=True)
def clean_state():
    """Leave the module exactly as found, whatever a test does to it."""
    yield
    if micui._open.locked():
        micui._open.release()
    micui._close_requested.clear()


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    """A scratch settings.json -- the ASR-section tests read and write through
    `settings`, and must never touch the real file this machine dictates from."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(path))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    return path


@pytest.fixture
def chooser(settings_file):
    """A `_Chooser` built without ever touching Dear PyGui -- `__init__` makes no
    `dpg.*` call, so this is safe alongside the "no context" rule this file is built
    around."""
    return micui._Chooser("Some microphone", settings.SETTINGS_SOURCE, None,
                          16000, ("Windows WASAPI", "Windows DirectSound", "MME"))


def test_nothing_is_open_to_begin_with() -> None:
    assert micui.is_open() is False


def test_a_second_window_is_refused_rather_than_opened() -> None:
    """Two Dear PyGui contexts in one process is not a thing that recovers -- so the
    second Ctrl+Alt+M has to be a no-op, not a crash."""
    micui._open.acquire()
    assert micui.is_open() is True
    assert micui.open_window("Some microphone") is False
    assert micui.open_in_thread("Some microphone") is None


def test_close_can_be_requested_from_another_thread() -> None:
    """The Close button, Escape and app shutdown all reach the render loop this way."""
    assert not micui._close_requested.is_set()
    micui.request_close()
    assert micui._close_requested.is_set()


def test_the_import_alone_does_not_touch_dearpygui() -> None:
    """Any dpg.* call before create_context() is an access violation that kills the
    process, so nothing may run at import time."""
    import sys

    assert "dearpygui.dearpygui" not in sys.modules


# ------------------------------------------------------------------ mic footer
def test_footer_text_with_no_microphone_configured() -> None:
    assert micui._mic_footer_text(None, settings.UNCONFIGURED_SOURCE) == \
        "In use: no microphone chosen yet"


def test_footer_text_shows_the_source() -> None:
    text = micui._mic_footer_text("Yeti Stereo Microphone", settings.SETTINGS_SOURCE)
    assert "Yeti Stereo Microphone" in text
    assert "settings.json" in text


def test_footer_text_folds_a_multiline_device_name() -> None:
    """The same CR/LF-in-a-name trap display_name() exists for elsewhere in this file."""
    raw = "Headset (@System32\\drivers\\bthhfenum.sys,#2;%1 Hands-Free%0\r\n;(JBL))"
    text = micui._mic_footer_text(raw, settings.CONFIG_SOURCE)
    assert "\n" not in text and "\r" not in text


# ------------------------------------------------------------------ chooser construction
def test_a_chooser_can_be_built_with_no_microphone_configured() -> None:
    """__init__ makes no dpg call, so this is safe without a context -- and it must not
    raise just because there is nothing configured yet on a fresh machine."""
    chooser = micui._Chooser(None, settings.UNCONFIGURED_SOURCE, None, 16000,
                             ("Windows WASAPI",))
    assert chooser._configured is None
    assert chooser._selected == ""


def test_index_of_treats_no_microphone_as_no_match(chooser) -> None:
    chooser._devices = [{"name": "Some microphone", "api": "MME", "channels": 1,
                        "default_samplerate": 44100.0, "index": 0, "apis": ["MME"]}]
    assert chooser._index_of(None) is None


# ------------------------------------------------------------------ ASR settings section
def test_asr_snapshot_reflects_the_effective_settings(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    assert chooser._asr_snapshot["compute_type"] == (cfg.COMPUTE_TYPE,
                                                      settings.CONFIG_SOURCE)
    assert chooser._asr_snapshot["model_dir"] == (cfg.MODEL_DIR, settings.CONFIG_SOURCE)
    assert chooser._asr_snapshot["batch_mode"] == (cfg.BATCH_MODE, settings.CONFIG_SOURCE)
    assert chooser._asr_snapshot["batch_above_sec"] == (cfg.BATCH_ABOVE_SEC,
                                                        settings.CONFIG_SOURCE)
    assert chooser._asr_snapshot["batch_size"] == (cfg.BATCH_SIZE, settings.CONFIG_SOURCE)
    assert chooser._asr_snapshot["speech_pad_ms"] == (cfg.SPEECH_PAD_MS,
                                                       settings.CONFIG_SOURCE)
    assert chooser._asr_snapshot["audio_source"] == (cfg.AUDIO_SOURCE, settings.CONFIG_SOURCE)


def test_asr_snapshot_picks_up_an_existing_override(chooser, settings_file) -> None:
    settings.set_asr_override(compute_type="int8")
    chooser._refresh_asr_snapshot()
    assert chooser._asr_snapshot["compute_type"] == ("int8", settings.SETTINGS_SOURCE)


def test_asr_snapshot_picks_up_a_batch_mode_override(chooser, settings_file) -> None:
    settings.set_asr_override(batch_mode="sequential")
    chooser._refresh_asr_snapshot()
    assert chooser._asr_snapshot["batch_mode"] == ("sequential", settings.SETTINGS_SOURCE)


def test_asr_snapshot_picks_up_an_audio_source_override(chooser, settings_file) -> None:
    settings.set_asr_override(audio_source="raw")
    chooser._refresh_asr_snapshot()
    assert chooser._asr_snapshot["audio_source"] == ("raw", settings.SETTINGS_SOURCE)


def test_capture_snapshot_reflects_the_effective_settings(chooser, settings_file) -> None:
    chooser._refresh_capture_snapshot()
    assert chooser._capture_snapshot["raw_capture_keep"] == (cfg.RAW_CAPTURE_KEEP,
                                                              settings.CONFIG_SOURCE)


def test_capture_snapshot_picks_up_an_existing_override(chooser, settings_file) -> None:
    settings.set_capture_override(raw_capture_keep=10)
    chooser._refresh_capture_snapshot()
    assert chooser._capture_snapshot["raw_capture_keep"] == (10, settings.SETTINGS_SOURCE)


def test_saving_unchanged_asr_values_reports_nothing_changed(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    hint = chooser._apply_asr_values(
        snapshot["compute_type"][0], snapshot["model_dir"][0], snapshot["batch_mode"][0],
        snapshot["batch_above_sec"][0], snapshot["batch_size"][0],
        snapshot["speech_pad_ms"][0], snapshot["audio_source"][0],
    )
    assert hint == "Nothing changed."


def test_saving_a_restart_field_says_restart(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    hint = chooser._apply_asr_values(
        "int8", snapshot["model_dir"][0], snapshot["batch_mode"][0],
        snapshot["batch_above_sec"][0], snapshot["batch_size"][0],
        snapshot["speech_pad_ms"][0], snapshot["audio_source"][0],
    )
    assert "restart PushToTalk to apply" in hint
    assert "next dictation" not in hint
    assert settings.effective_compute_type() == ("int8", settings.SETTINGS_SOURCE)


def test_saving_a_live_field_says_next_dictation(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    hint = chooser._apply_asr_values(
        snapshot["compute_type"][0], snapshot["model_dir"][0], snapshot["batch_mode"][0],
        snapshot["batch_above_sec"][0], 4, snapshot["speech_pad_ms"][0],
        snapshot["audio_source"][0],
    )
    assert "applies to the next dictation" in hint
    assert "restart" not in hint
    assert settings.effective_batch_size() == (4, settings.SETTINGS_SOURCE)


def test_saving_batch_mode_says_next_dictation(chooser, settings_file) -> None:
    """`BATCH_MODE`'s config.py default is `"sequential"` (see BACKLOG item 10), so this
    picks `"batched"` to actually change something -- `"sequential"` would be a no-op
    against the default and never exercise the hint."""
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    hint = chooser._apply_asr_values(
        snapshot["compute_type"][0], snapshot["model_dir"][0], "batched",
        snapshot["batch_above_sec"][0], snapshot["batch_size"][0],
        snapshot["speech_pad_ms"][0], snapshot["audio_source"][0],
    )
    assert "applies to the next dictation" in hint
    assert "restart" not in hint
    assert settings.effective_batch_mode() == ("batched", settings.SETTINGS_SOURCE)


def test_saving_an_audio_source_change_says_next_dictation(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    hint = chooser._apply_asr_values(
        snapshot["compute_type"][0], snapshot["model_dir"][0], snapshot["batch_mode"][0],
        snapshot["batch_above_sec"][0], snapshot["batch_size"][0],
        snapshot["speech_pad_ms"][0], "raw",
    )
    assert "applies to the next dictation" in hint
    assert "restart" not in hint
    assert settings.effective_audio_source() == ("raw", settings.SETTINGS_SOURCE)


def test_saving_a_mix_mentions_both(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    hint = chooser._apply_asr_values(
        "int8", snapshot["model_dir"][0], snapshot["batch_mode"][0],
        snapshot["batch_above_sec"][0], 4, snapshot["speech_pad_ms"][0],
        snapshot["audio_source"][0],
    )
    assert "restart PushToTalk to apply" in hint
    assert "applies to the next dictation" in hint


def test_saving_updates_the_snapshot_so_a_second_save_is_a_no_op(
    chooser, settings_file,
) -> None:
    chooser._refresh_asr_snapshot()
    snapshot = chooser._asr_snapshot
    chooser._apply_asr_values("int8", snapshot["model_dir"][0], snapshot["batch_mode"][0],
                              snapshot["batch_above_sec"][0], snapshot["batch_size"][0],
                              snapshot["speech_pad_ms"][0], snapshot["audio_source"][0])
    hint = chooser._apply_asr_values("int8", snapshot["model_dir"][0],
                                     snapshot["batch_mode"][0],
                                     snapshot["batch_above_sec"][0],
                                     snapshot["batch_size"][0],
                                     snapshot["speech_pad_ms"][0],
                                     snapshot["audio_source"][0])
    assert hint == "Nothing changed."


# ------------------------------------------------------------------ raw_capture_keep
def test_saving_unchanged_raw_capture_keep_reports_nothing_changed(
    chooser, settings_file,
) -> None:
    chooser._refresh_capture_snapshot()
    hint = chooser._apply_capture_values(chooser._capture_snapshot["raw_capture_keep"][0])
    assert hint == "Nothing changed."


def test_saving_a_changed_raw_capture_keep_says_next_dictation(
    chooser, settings_file,
) -> None:
    chooser._refresh_capture_snapshot()
    hint = chooser._apply_capture_values(10)
    assert "applies to the next dictation" in hint
    assert "restart" not in hint
    assert settings.effective_raw_capture_keep() == (10, settings.SETTINGS_SOURCE)


def test_saving_updates_the_capture_snapshot_so_a_second_save_is_a_no_op(
    chooser, settings_file,
) -> None:
    chooser._refresh_capture_snapshot()
    chooser._apply_capture_values(10)
    hint = chooser._apply_capture_values(10)
    assert hint == "Nothing changed."


@pytest.mark.parametrize("asr_hint,capture_hint,expected", [
    ("Nothing changed.", "Nothing changed.", "Nothing changed."),
    ("compute_type: restart PushToTalk to apply", "Nothing changed.",
     "compute_type: restart PushToTalk to apply"),
    ("Nothing changed.", "raw_capture_keep: applies to the next dictation",
     "raw_capture_keep: applies to the next dictation"),
    ("compute_type: restart PushToTalk to apply",
     "raw_capture_keep: applies to the next dictation",
     "compute_type: restart PushToTalk to apply; "
     "raw_capture_keep: applies to the next dictation"),
])
def test_combine_save_hints(asr_hint, capture_hint, expected) -> None:
    assert micui._combine_save_hints(asr_hint, capture_hint) == expected


def test_combine_save_hints_joins_all_three_groups() -> None:
    """Variadic since the model-lifetime pair became the third group under this one
    button -- see _MODEL_FIELDS."""
    assert micui._combine_save_hints(
        "compute_type: restart PushToTalk to apply",
        "Nothing changed.",
        "model_policy: applies to the next dictation",
    ) == ("compute_type: restart PushToTalk to apply; "
          "model_policy: applies to the next dictation")


# ------------------------------------------------------------------ batch_mode combo
class _FakeDpg:
    """Just enough of the dearpygui surface for `_footer` / the ASR save button / the
    batch_mode callback to work, so callbacks can be exercised without a real Dear PyGui
    context."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values: dict[str, str] = dict(values or {})
        self.configured: dict[str, dict] = {}

    def set_value(self, tag: str, value: str) -> None:
        self.values[tag] = value

    def get_value(self, tag: str) -> str:
        return self.values[tag]

    def configure_item(self, tag: str, **kwargs) -> None:
        self.configured.setdefault(tag, {}).update(kwargs)


@pytest.mark.parametrize("mode,visible", [
    ("adaptive", True), ("sequential", False), ("batched", True),
])
def test_batch_above_visible_hides_only_for_sequential(mode, visible) -> None:
    assert micui._batch_above_visible(mode) is visible


def test_on_batch_mode_changed_hides_and_shows_the_batch_above_row(chooser) -> None:
    chooser._dpg = _FakeDpg()
    chooser._on_batch_mode_changed(app_data="sequential")
    assert chooser._dpg.configured[micui._ASR_BATCH_ABOVE_ROW] == {"show": False}
    chooser._on_batch_mode_changed(app_data="adaptive")
    assert chooser._dpg.configured[micui._ASR_BATCH_ABOVE_ROW] == {"show": True}


def test_on_asr_save_clicked_reads_the_widgets_and_saves(chooser, settings_file) -> None:
    chooser._refresh_asr_snapshot()
    chooser._refresh_capture_snapshot()
    chooser._refresh_model_snapshot()
    snapshot = chooser._asr_snapshot
    chooser._dpg = _FakeDpg({
        micui._ASR_COMPUTE: "int8",
        micui._ASR_MODEL_DIR: snapshot["model_dir"][0],
        micui._ASR_BATCH_MODE: snapshot["batch_mode"][0],
        micui._ASR_BATCH_ABOVE: snapshot["batch_above_sec"][0],
        micui._ASR_BATCH_SIZE: snapshot["batch_size"][0],
        micui._ASR_SPEECH_PAD: snapshot["speech_pad_ms"][0],
        micui._ASR_AUDIO_SOURCE: snapshot["audio_source"][0],
        micui._ASR_RAW_KEEP: chooser._capture_snapshot["raw_capture_keep"][0],
        micui._ASR_MODEL_POLICY: chooser._model_snapshot["model_policy"][0],
        micui._ASR_MODEL_IDLE: chooser._model_snapshot["model_idle_min"][0],
        micui._ASR_GIGAAM_POLICY: chooser._model_snapshot["gigaam_policy"][0],
        micui._ASR_GIGAAM_IDLE: chooser._model_snapshot["gigaam_idle_min"][0],
    })
    chooser._on_asr_save_clicked()
    assert "restart PushToTalk to apply" in chooser._dpg.values[micui._ASR_HINT]
    assert settings.effective_compute_type() == ("int8", settings.SETTINGS_SOURCE)


def test_on_asr_save_clicked_also_saves_raw_capture_keep(chooser, settings_file) -> None:
    """One Save button, two settings.py calls -- both the ASR field and the capture-only
    field must land when both are touched in the same click."""
    chooser._refresh_asr_snapshot()
    chooser._refresh_capture_snapshot()
    chooser._refresh_model_snapshot()
    snapshot = chooser._asr_snapshot
    chooser._dpg = _FakeDpg({
        micui._ASR_COMPUTE: snapshot["compute_type"][0],
        micui._ASR_MODEL_DIR: snapshot["model_dir"][0],
        micui._ASR_BATCH_MODE: snapshot["batch_mode"][0],
        micui._ASR_BATCH_ABOVE: snapshot["batch_above_sec"][0],
        micui._ASR_BATCH_SIZE: snapshot["batch_size"][0],
        micui._ASR_SPEECH_PAD: snapshot["speech_pad_ms"][0],
        micui._ASR_AUDIO_SOURCE: snapshot["audio_source"][0],
        micui._ASR_RAW_KEEP: 10,
        micui._ASR_MODEL_POLICY: chooser._model_snapshot["model_policy"][0],
        micui._ASR_MODEL_IDLE: chooser._model_snapshot["model_idle_min"][0],
        micui._ASR_GIGAAM_POLICY: chooser._model_snapshot["gigaam_policy"][0],
        micui._ASR_GIGAAM_IDLE: chooser._model_snapshot["gigaam_idle_min"][0],
    })
    chooser._on_asr_save_clicked()
    hint = chooser._dpg.values[micui._ASR_HINT]
    assert "applies to the next dictation" in hint
    assert "restart" not in hint
    assert settings.effective_raw_capture_keep() == (10, settings.SETTINGS_SOURCE)


# ------------------------------------------------------------------ model lifetime
def test_model_snapshot_reflects_the_effective_settings(chooser, settings_file) -> None:
    chooser._refresh_model_snapshot()
    assert chooser._model_snapshot["model_policy"] == (cfg.MODEL_POLICY,
                                                       settings.CONFIG_SOURCE)
    assert chooser._model_snapshot["model_idle_min"] == (cfg.MODEL_IDLE_MIN,
                                                        settings.CONFIG_SOURCE)


def test_model_snapshot_picks_up_an_existing_override(chooser, settings_file) -> None:
    settings.set_model_override(model_policy="always")
    chooser._refresh_model_snapshot()
    assert chooser._model_snapshot["model_policy"] == ("always",
                                                       settings.SETTINGS_SOURCE)


@pytest.mark.parametrize("policy,visible", [
    ("always", False), ("cached", True), ("per_dictation", False),
])
def test_model_idle_visible_only_for_cached(policy, visible) -> None:
    assert micui._model_idle_visible(policy) is visible


def test_on_model_policy_changed_hides_and_shows_the_idle_row(chooser) -> None:
    chooser._dpg = _FakeDpg()
    chooser._on_model_policy_changed(app_data="always")
    assert chooser._dpg.configured[micui._ASR_MODEL_IDLE_ROW] == {"show": False}
    chooser._on_model_policy_changed(app_data="cached")
    assert chooser._dpg.configured[micui._ASR_MODEL_IDLE_ROW] == {"show": True}


def test_applying_model_values_saves_and_says_it_is_live(chooser, settings_file) -> None:
    chooser._refresh_model_snapshot()
    hint = chooser._apply_model_values("per_dictation", cfg.MODEL_IDLE_MIN,
                                       cfg.GIGAAM_POLICY, cfg.GIGAAM_IDLE_MIN)
    assert hint == "model_policy: applies to the next dictation"
    assert settings.effective_model_policy() == ("per_dictation",
                                                 settings.SETTINGS_SOURCE)


def test_applying_unchanged_model_values_saves_nothing(chooser, settings_file) -> None:
    chooser._refresh_model_snapshot()
    hint = chooser._apply_model_values(cfg.MODEL_POLICY, cfg.MODEL_IDLE_MIN,
                                       cfg.GIGAAM_POLICY, cfg.GIGAAM_IDLE_MIN)
    assert hint == "Nothing changed."
    assert not settings_file.exists()


def test_saving_updates_the_model_snapshot_so_a_second_save_is_a_no_op(
    chooser, settings_file,
) -> None:
    chooser._refresh_model_snapshot()
    chooser._apply_model_values("always", 30, cfg.GIGAAM_POLICY, cfg.GIGAAM_IDLE_MIN)
    assert chooser._apply_model_values(
        "always", 30, cfg.GIGAAM_POLICY, cfg.GIGAAM_IDLE_MIN) == "Nothing changed."


def test_an_invalid_idle_min_is_reported_in_the_hint_rather_than_raised(
    chooser, settings_file,
) -> None:
    """Same as the ASR tab: a bad value typed into a field is a line under the button,
    not a traceback out of a Dear PyGui callback."""
    chooser._refresh_model_snapshot()
    hint = chooser._apply_model_values(cfg.MODEL_POLICY, 0,
                                       cfg.GIGAAM_POLICY, cfg.GIGAAM_IDLE_MIN)
    assert hint.startswith("Could not save:")
    assert not settings_file.exists()


def test_a_fractional_idle_min_still_opens_on_a_saveable_number(
    chooser, settings_file, monkeypatch,
) -> None:
    """0.5 minutes is hand-written (it is what makes the watchdog testable), the field is
    whole minutes, and int(0.5) is 0 -- the one value set_model_override() rejects. So the
    widget must open on 1, not on a number that cannot be saved."""
    settings.set_model_override(model_idle_min=0.5)
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.values[micui._ASR_MODEL_IDLE] == 1


def test_on_gigaam_policy_changed_hides_and_shows_its_own_idle_row(chooser) -> None:
    """The second engine's row behaves exactly like the first's, and moves independently
    of it -- two pairs that read the same way is the whole point of the layout."""
    chooser._dpg = _FakeDpg()
    chooser._on_gigaam_policy_changed(app_data="always")
    assert chooser._dpg.configured[micui._ASR_GIGAAM_IDLE_ROW] == {"show": False}
    chooser._on_gigaam_policy_changed(app_data="cached")
    assert chooser._dpg.configured[micui._ASR_GIGAAM_IDLE_ROW] == {"show": True}
    assert micui._ASR_MODEL_IDLE_ROW not in chooser._dpg.configured


def test_applying_gigaam_values_saves_only_what_changed(chooser, settings_file) -> None:
    """Saving one engine's policy must not also stamp the other's current value into
    settings.json as though somebody had chosen it."""
    chooser._refresh_model_snapshot()
    hint = chooser._apply_model_values(cfg.MODEL_POLICY, cfg.MODEL_IDLE_MIN,
                                       "cached", 45)
    assert hint == "gigaam_idle_min, gigaam_policy: applies to the next dictation"
    assert settings.effective_gigaam_policy() == ("cached", settings.SETTINGS_SOURCE)
    assert settings.effective_gigaam_idle_min() == (45, settings.SETTINGS_SOURCE)
    assert settings.effective_model_policy() == (cfg.MODEL_POLICY,
                                                 settings.CONFIG_SOURCE)


def test_the_model_fields_are_not_asr_fields() -> None:
    """They go through settings.set_model_override(), not set_asr_override() -- see the
    _MODEL_FIELDS comment in micui.py."""
    assert set(micui._MODEL_FIELDS).isdisjoint(micui._ASR_FIELDS)
    assert set(micui._MODEL_FIELDS).isdisjoint(micui._CAPTURE_FIELDS)


def test_on_asr_save_clicked_also_saves_the_model_policy(chooser, settings_file) -> None:
    """One Save button, three settings.py calls."""
    chooser._refresh_asr_snapshot()
    chooser._refresh_capture_snapshot()
    chooser._refresh_model_snapshot()
    snapshot = chooser._asr_snapshot
    chooser._dpg = _FakeDpg({
        micui._ASR_COMPUTE: snapshot["compute_type"][0],
        micui._ASR_MODEL_DIR: snapshot["model_dir"][0],
        micui._ASR_BATCH_MODE: snapshot["batch_mode"][0],
        micui._ASR_BATCH_ABOVE: snapshot["batch_above_sec"][0],
        micui._ASR_BATCH_SIZE: snapshot["batch_size"][0],
        micui._ASR_SPEECH_PAD: snapshot["speech_pad_ms"][0],
        micui._ASR_AUDIO_SOURCE: snapshot["audio_source"][0],
        micui._ASR_RAW_KEEP: chooser._capture_snapshot["raw_capture_keep"][0],
        micui._ASR_MODEL_POLICY: "per_dictation",
        micui._ASR_MODEL_IDLE: 5,
        micui._ASR_GIGAAM_POLICY: chooser._model_snapshot["gigaam_policy"][0],
        micui._ASR_GIGAAM_IDLE: chooser._model_snapshot["gigaam_idle_min"][0],
    })
    chooser._on_asr_save_clicked()
    assert settings.effective_model_policy() == ("per_dictation",
                                                 settings.SETTINGS_SOURCE)
    assert settings.effective_model_idle_min() == (5, settings.SETTINGS_SOURCE)
    assert "model_policy" in chooser._dpg.values[micui._ASR_HINT]
    assert micui._ASR_MODEL_POLICY in chooser._dpg.values


# ------------------------------------------------------------------ mic reset
def test_reset_clicked_goes_back_to_config_and_updates_the_footer(
    chooser, settings_file, with_config_mic,
) -> None:
    settings.set_mic("Some Other Microphone")
    chooser._dpg = _FakeDpg()
    chooser._on_reset_clicked()
    assert chooser._configured == with_config_mic
    assert chooser._configured_source == settings.CONFIG_SOURCE
    assert with_config_mic in chooser._dpg.values[micui._FOOTER]
    assert settings.CONFIG_SOURCE in chooser._dpg.values[micui._FOOTER]


def test_reset_clicked_with_no_config_default_is_unconfigured(
    chooser, settings_file,
) -> None:
    settings.set_mic("Some Other Microphone")
    chooser._dpg = _FakeDpg()
    chooser._on_reset_clicked()
    assert chooser._configured is None
    assert chooser._configured_source == settings.UNCONFIGURED_SOURCE
    assert "no microphone chosen yet" in chooser._dpg.values[micui._FOOTER]


@pytest.fixture
def with_config_mic(monkeypatch):
    monkeypatch.setattr(cfg, "MIC", "Configured Default Microphone", raising=False)
    return cfg.MIC


# ------------------------------------------------------------------ tab structure
class _RecordingDpg:
    """Just enough of the dearpygui surface to run the real `_Chooser._build()` end to
    end, so the tab refactor is checked by running the actual layout code rather than by
    re-reading it. This never calls a real `dpg.create_context()`, so it does not run
    into the "one context per process" limit the rest of this file avoids -- `_build()`
    only ever touches `self._dpg`, which `run()` would normally have pointed at the real
    module, and here points at this fake instead.

    Records which `dpg.tab(label=...)` a tagged widget was created under, so the test
    can assert that (say) the device table stayed under "Microphone" and the ASR combos
    moved to "Model" without needing to open a window and look.
    """

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

    def __init__(self) -> None:
        self.tabs: list[str] = []
        self.tag_tab: dict[str, str] = {}
        self.values: dict[str, object] = {}
        self.item_config: dict[str, dict] = {}
        self.viewport_title: str | None = None
        self._tab_stack: list[str] = []
        self._uid = 0

    def _record(self, tag) -> None:
        if tag is not None and self._tab_stack:
            self.tag_tab[tag] = self._tab_stack[-1]

    # -- one-shot calls the real _build()/_load_font()/_make_themes() make -----------
    def create_viewport(self, *, title=None, **kw) -> None:
        self.viewport_title = title

    def setup_dearpygui(self) -> None:
        pass

    def show_viewport(self) -> None:
        pass

    def set_primary_window(self, *a, **kw) -> None:
        pass

    def set_global_font_scale(self, *a, **kw) -> None:
        pass

    def add_font(self, *a, **kw):
        return "font"

    def bind_font(self, *a, **kw) -> None:
        pass

    def add_theme_color(self, *a, **kw) -> None:
        pass

    def bind_item_theme(self, *a, **kw) -> None:
        pass

    def delete_item(self, *a, **kw) -> None:
        pass

    def does_item_exist(self, tag) -> bool:
        return tag in self.values

    def get_value(self, tag):
        return self.values.get(tag)

    def set_value(self, tag, value) -> None:
        self.values[tag] = value

    def configure_item(self, tag, **kw) -> None:
        self.item_config.setdefault(tag, {}).update(kw)

    # -- context managers ---------------------------------------------------------
    def font_registry(self):
        return self._Ctx()

    def theme(self):
        return self._Ctx()

    def theme_component(self, *a, **kw):
        return self._Ctx()

    def window(self, *a, **kw):
        return self._Ctx()

    def handler_registry(self):
        return self._Ctx()

    def tab_bar(self, *a, **kw):
        return self._Ctx()

    def child_window(self, *a, tag=None, **kw):
        self._record(tag)
        return self._Ctx()

    def group(self, *a, tag=None, **kw):
        self._record(tag)
        return self._Ctx()

    def table(self, *a, tag=None, **kw):
        self._record(tag)
        return self._Ctx()

    def table_row(self, *a, **kw):
        return self._Ctx()

    def tab(self, *, label, **kw):
        outer = self

        class _TabCtx:
            def __enter__(self_inner):
                outer._tab_stack.append(label)
                outer.tabs.append(label)
                return self_inner

            def __exit__(self_inner, *exc) -> bool:
                outer._tab_stack.pop()
                return False

        return _TabCtx()

    # -- everything else: add_text, add_combo, add_input_int, mvKey_Escape, ... -------
    def __getattr__(self, name: str):
        if name.startswith("mv"):
            return name

        def generic(*args, tag=None, default_value=None, **kwargs):
            self._record(tag)
            if tag is not None:
                self.values.setdefault(tag, default_value)
            self._uid += 1
            return f"item_{self._uid}"

        return generic


def _run_build(chooser, monkeypatch) -> _RecordingDpg:
    """Run `_build()` for real, through the fake above, without touching any real audio
    device: an empty device list takes `_populate()`'s "no input devices at all" branch,
    which returns before `_start_monitor()`/`LevelMonitor` are ever reached."""
    monkeypatch.setattr(recorder, "physical_devices", lambda order: [])
    fake = _RecordingDpg()
    chooser._dpg = fake
    chooser._build()
    return fake


def test_build_sets_the_settings_viewport_title(chooser, monkeypatch) -> None:
    """Named, and carrying the build -- one of the places "which version is this?" is
    answerable without a console (see version.py)."""
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.viewport_title.startswith("PushToTalk ")
    assert dpg.viewport_title.endswith(" - settings")
    assert micui.describe().short() in dpg.viewport_title


def test_microphone_widgets_live_under_the_microphone_tab(chooser, monkeypatch) -> None:
    dpg = _run_build(chooser, monkeypatch)
    for tag in (micui._TABLE_HOST, micui._DEVICE_LINE, micui._BAR, micui._READOUT,
               micui._HINT, micui._FOOTER):
        assert dpg.tag_tab[tag] == "Microphone"


def test_model_widgets_live_under_the_model_tab(chooser, monkeypatch) -> None:
    dpg = _run_build(chooser, monkeypatch)
    for tag in (micui._ASR_COMPUTE, micui._ASR_MODEL_DIR, micui._ASR_BATCH_MODE,
               micui._ASR_BATCH_ABOVE_ROW, micui._ASR_BATCH_ABOVE, micui._ASR_BATCH_SIZE,
               micui._ASR_AUDIO_SOURCE, micui._ASR_RAW_KEEP,
               micui._ASR_MODEL_POLICY, micui._ASR_MODEL_IDLE_ROW,
               micui._ASR_MODEL_IDLE,
               micui._ASR_GIGAAM_POLICY, micui._ASR_GIGAAM_IDLE_ROW,
               micui._ASR_GIGAAM_IDLE,
               micui._ASR_SOURCES, micui._ASR_HINT):
        assert dpg.tag_tab[tag] == "Model"


def test_batch_above_row_starts_hidden_for_the_default_sequential_mode(
    chooser, settings_file, monkeypatch,
) -> None:
    """`BATCH_MODE`'s default is `"sequential"` (see config.py and BACKLOG item 10), where
    `batch_above_sec` plays no part -- so the row starts hidden out of the box, unlike
    before the default changed from `"adaptive"`."""
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ASR_BATCH_ABOVE_ROW] == {"show": False}


def test_batch_above_row_starts_hidden_when_override_is_sequential(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_asr_override(batch_mode="sequential")
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ASR_BATCH_ABOVE_ROW] == {"show": False}


def test_batch_above_row_starts_visible_when_override_is_adaptive(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_asr_override(batch_mode="adaptive")
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ASR_BATCH_ABOVE_ROW] == {"show": True}


def test_the_idle_row_starts_visible_for_the_default_cached_policy(
    chooser, settings_file, monkeypatch,
) -> None:
    """`MODEL_POLICY`'s default is `"cached"`, the one policy that actually waits -- so
    the idle-minutes row is on screen out of the box."""
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ASR_MODEL_IDLE_ROW] == {"show": True}


@pytest.mark.parametrize("policy", ["always", "per_dictation"])
def test_the_idle_row_starts_hidden_for_the_other_policies(
    chooser, settings_file, monkeypatch, policy,
) -> None:
    settings.set_model_override(model_policy=policy)
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ASR_MODEL_IDLE_ROW] == {"show": False}


def test_build_creates_exactly_five_tabs_in_order(chooser, monkeypatch) -> None:
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.tabs == ["Microphone", "Engines", "Model", "Hotkeys", "Pasting"]


def test_engine_widgets_live_under_the_engines_tab(chooser, monkeypatch) -> None:
    """Including the GigaAM-only fields, which are inside that engine's card now rather
    than in a row of their own below the list."""
    dpg = _run_build(chooser, monkeypatch)
    for tag in (micui._ENG_SUMMARY, micui._ENG_SUMMARY_DETAIL, micui._ENG_COLLISION,
                micui._ENG_GIGAAM_ROW, micui._ENG_GIGAAM_DIR, micui._ENG_GIGAAM_THREADS,
                micui._ENG_INSTALL, micui._ENG_INSTALL_STATUS, micui._ENG_SOURCES,
                micui._ENG_HINT):
        assert dpg.tag_tab[tag] == "Engines"
    for name in engines.NAMES:
        for tag_of in (micui._engine_run_tag, micui._engine_paste_tag,
                       micui._engine_stripe_tag, micui._engine_title_tag,
                       micui._engine_cost_tag, micui._engine_blurb_tag):
            assert dpg.tag_tab[tag_of(name)] == "Engines"


def test_the_summary_is_on_screen_before_any_switch_is_touched(
    chooser, settings_file, monkeypatch,
) -> None:
    """The whole point of the block: the tab answers "what happens on every dictation"
    at build time, not after the first click. The default set is whisper alone (see
    config.py's ASR_ENGINES), so that is the sentence."""
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.values[micui._ENG_SUMMARY] == "Every dictation is decoded by whisper."
    assert "reaches the caret" in dpg.values[micui._ENG_SUMMARY_DETAIL]


def test_the_summary_names_both_engines_when_both_are_configured(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_engine_override(
        asr_engines=[engines.WHISPER, engines.GIGAAM], paste_engine=engines.WHISPER)
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.values[micui._ENG_SUMMARY] == (
        "Every dictation is decoded by whisper and gigaam-v3 at the same time.")
    assert "press F2" in dpg.values[micui._ENG_SUMMARY_DETAIL]


def test_the_gigaam_fields_start_hidden_when_that_engine_is_not_in_the_set(
    chooser, settings_file, monkeypatch,
) -> None:
    """The shipped default is whisper alone, so a fresh machine does not open on a model
    directory and a download button for an engine it is not running."""
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ENG_GIGAAM_ROW] == {"show": False}


def test_the_gigaam_fields_start_visible_when_it_is_in_the_set(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_engine_override(
        asr_engines=[engines.WHISPER, engines.GIGAAM], paste_engine=engines.WHISPER)
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ENG_GIGAAM_ROW] == {"show": True}


def test_the_collision_warning_starts_hidden_on_the_shipped_pair(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_engine_override(
        asr_engines=[engines.WHISPER, engines.GIGAAM], paste_engine=engines.WHISPER)
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.item_config[micui._ENG_COLLISION] == {"show": False}


def test_the_paste_mark_starts_on_the_configured_paste_engine(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_engine_override(
        asr_engines=[engines.WHISPER, engines.GIGAAM], paste_engine=engines.GIGAAM)
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.values[micui._engine_paste_tag(engines.GIGAAM)] is True
    assert dpg.values[micui._engine_paste_tag(engines.WHISPER)] is False
    # ... and an engine that is not running cannot be marked.
    assert dpg.item_config[micui._engine_paste_tag(engines.WHISPER)]["enabled"] is True


def test_hotkey_widgets_live_under_the_hotkeys_tab(chooser, monkeypatch) -> None:
    dpg = _run_build(chooser, monkeypatch)
    for tag in (micui._HK_REC, micui._HK_REVIEW, micui._HK_SOURCES, micui._HK_HINT):
        assert dpg.tag_tab[tag] == "Hotkeys"


# ------------------------------------------------------------------ hotkeys section
def test_hotkey_snapshot_reflects_the_effective_settings(chooser, settings_file) -> None:
    chooser._refresh_hotkey_snapshot()
    assert chooser._hotkey_snapshot["hotkey_rec"] == (cfg.HOTKEY_REC, settings.CONFIG_SOURCE)
    assert chooser._hotkey_snapshot["hotkey_review"] == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_hotkey_snapshot_picks_up_an_existing_override(chooser, settings_file) -> None:
    settings.set_hotkeys(hotkey_review="Ctrl+Alt+K")
    chooser._refresh_hotkey_snapshot()
    assert chooser._hotkey_snapshot["hotkey_review"] == ("Ctrl+Alt+K", settings.SETTINGS_SOURCE)


def test_prefilled_hotkey_fields_come_from_the_effective_accessors(
    chooser, settings_file, monkeypatch,
) -> None:
    settings.set_hotkeys(hotkey_review="Ctrl+Alt+L")
    dpg = _run_build(chooser, monkeypatch)
    assert dpg.values[micui._HK_REC] == cfg.HOTKEY_REC
    assert dpg.values[micui._HK_REVIEW] == "Ctrl+Alt+L"


def test_saving_unchanged_hotkeys_reports_nothing_changed(chooser, settings_file) -> None:
    chooser._refresh_hotkey_snapshot()
    snapshot = chooser._hotkey_snapshot
    hint = chooser._apply_hotkey_values(
        snapshot["hotkey_rec"][0], snapshot["hotkey_review"][0],
    )
    assert hint == "Nothing changed."


def test_saving_a_changed_hotkey_always_says_restart(chooser, settings_file) -> None:
    """Unlike the ASR tab, there is no live-apply case here -- every field needs a
    restart, so the hint is unconditional."""
    chooser._refresh_hotkey_snapshot()
    snapshot = chooser._hotkey_snapshot
    hint = chooser._apply_hotkey_values(snapshot["hotkey_rec"][0], "Ctrl+Alt+K")
    assert hint == "Saved -- restart PushToTalk to apply."
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+K", settings.SETTINGS_SOURCE)


def test_saving_an_unparseable_hotkey_shows_the_rejection_message(
    chooser, settings_file,
) -> None:
    chooser._refresh_hotkey_snapshot()
    snapshot = chooser._hotkey_snapshot
    hint = chooser._apply_hotkey_values(snapshot["hotkey_rec"][0], "NotAKey")
    assert hint.startswith("Could not save:")
    assert settings.effective_hotkey_review() == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_saving_a_duplicate_chord_shows_the_rejection_message(chooser, settings_file) -> None:
    chooser._refresh_hotkey_snapshot()
    snapshot = chooser._hotkey_snapshot
    hint = chooser._apply_hotkey_values(snapshot["hotkey_rec"][0], snapshot["hotkey_rec"][0])
    assert hint.startswith("Could not save:")


def test_saving_updates_the_hotkey_snapshot_so_a_second_save_is_a_no_op(
    chooser, settings_file,
) -> None:
    chooser._refresh_hotkey_snapshot()
    snapshot = chooser._hotkey_snapshot
    chooser._apply_hotkey_values(snapshot["hotkey_rec"][0], "Ctrl+Alt+K")
    hint = chooser._apply_hotkey_values(snapshot["hotkey_rec"][0], "Ctrl+Alt+K")
    assert hint == "Nothing changed."


def test_on_hotkeys_save_clicked_reads_the_widgets_and_saves(chooser, settings_file) -> None:
    chooser._refresh_hotkey_snapshot()
    snapshot = chooser._hotkey_snapshot
    chooser._dpg = _FakeDpg({
        micui._HK_REC: snapshot["hotkey_rec"][0],
        micui._HK_REVIEW: "Ctrl+Alt+K",
    })
    chooser._on_hotkeys_save_clicked()
    assert chooser._dpg.values[micui._HK_HINT] == "Saved -- restart PushToTalk to apply."
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+K", settings.SETTINGS_SOURCE)


# ------------------------------------------------------------------ the Engines tab
# Pure helpers only, like every other text/visibility helper here: this suite never
# creates a Dear PyGui context.

def test_the_engine_save_hint_separates_the_two_tiers() -> None:
    """Nothing on this tab needs a restart the way compute_type does, but the two halves
    reach a running instance at different moments: the set is read on every key-down,
    the gigaam pair at the next load of that model."""
    assert micui._engine_save_hint(set()) == "Nothing changed."
    assert micui._engine_save_hint({"asr_engines"}) == (
        "asr_engines: applies to the next dictation")
    assert micui._engine_save_hint({"gigaam_threads"}) == (
        "gigaam_threads: applies the next time that model is loaded")
    both = micui._engine_save_hint({"paste_engine", "gigaam_model_dir"})
    assert "paste_engine: applies to the next dictation" in both
    assert "gigaam_model_dir: applies the next time that model is loaded" in both


def test_the_install_status_names_the_directory_in_both_states() -> None:
    """"installed" without a path is not an answer when the path is itself a setting."""
    assert micui._install_status_text(r"C:\m", [], 310.4) == r"installed: C:\m (310 MB)"
    missing = micui._install_status_text(r"C:\m", ["a.onnx", "b.yaml"], 0.0)
    assert missing == r"not installed at C:\m: a.onnx, b.yaml"


def test_each_engine_gets_its_own_checkbox_tag() -> None:
    """Derived from the name rather than declared, so the tab cannot drift from
    engines.NAMES the way a second hand-written list would."""
    tags = {micui._engine_run_tag(name) for name in engines.NAMES}
    assert len(tags) == len(engines.NAMES)
    assert micui._engine_run_tag("whisper") == "engine_run_whisper"
def test_the_save_hint_says_what_the_next_gigaam_load_actually_is() -> None:
    """"applies the next time that model is loaded" is accurate and, under the shipped
    gigaam_policy = "always", reads as "already in effect": a companion once loaded is
    never dropped, so the next load is the next start of PushToTalk. See CLAUDE.md's
    "Two recognisers at once" (restart tiers) and "One model-lifetime policy per
    engine"."""
    always = micui._engine_save_hint({"gigaam_model_dir"}, "always")
    assert always.startswith("gigaam_model_dir: applies the next time that model is "
                             "loaded")
    assert "so that means a restart" in always
    cached = micui._engine_save_hint({"gigaam_threads"}, "cached")
    assert "so that is the next dictation" in cached
    per = micui._engine_save_hint({"gigaam_threads"}, "per_dictation")
    assert "so that is the next dictation" in per
    # A policy nobody could read costs the clause its detail and nothing else -- the
    # general answer is still true.
    assert micui._engine_save_hint({"gigaam_threads"}, "") == (
        "gigaam_threads: applies the next time that model is loaded")
    # The live half is untouched by any of it.
    assert micui._engine_save_hint({"asr_engines"}, "always") == (
        "asr_engines: applies to the next dictation")
    assert micui._engine_save_hint(set(), "always") == "Nothing changed."


def test_the_save_hint_covers_every_combination_of_the_four_keys() -> None:
    """Each key lands in its own tier, whatever it is saved alongside."""
    for key in ("asr_engines", "paste_engine"):
        assert micui._engine_save_hint({key}) == f"{key}: applies to the next dictation"
    for key in ("gigaam_model_dir", "gigaam_threads"):
        assert micui._engine_save_hint({key}) == (
            f"{key}: applies the next time that model is loaded")
    everything = micui._engine_save_hint(set(micui._ENGINE_FIELDS))
    assert everything.startswith("asr_engines, paste_engine: applies to the next "
                                 "dictation; ")
    assert "gigaam_model_dir, gigaam_threads: applies the next time" in everything


# ------------------------------------------------------------------ the summary block
def test_the_summary_of_one_engine_does_not_say_at_the_same_time() -> None:
    """With one recogniser there is no concurrency to describe, and no companion to say
    where it went."""
    first, second = micui._engine_summary(["whisper"], "whisper")
    assert first == "Every dictation is decoded by whisper."
    assert "at the same time" not in first
    assert "review window" not in second
    assert "reaches the caret" in second


def test_the_summary_of_two_engines_names_both_and_where_the_other_goes() -> None:
    first, second = micui._engine_summary(["whisper", "gigaam-v3"], "whisper")
    assert first == ("Every dictation is decoded by whisper and gigaam-v3 at the same "
                     "time.")
    assert second.startswith("whisper is the one whose text is pasted; gigaam-v3 runs "
                             "beside it on the CPU")
    assert "review window -- press F2" in second


def test_the_summary_follows_the_paste_engine_rather_than_the_order() -> None:
    """The paste engine is a field of its own, not "the first of the list" -- so a set
    whose pasted engine is the second one has to read that way."""
    _first, second = micui._engine_summary(["whisper", "gigaam-v3"], "gigaam-v3")
    assert second.startswith("gigaam-v3 is the one whose text is pasted; whisper runs "
                             "beside it on the GPU")


def test_the_summary_of_three_engines_lists_the_companions() -> None:
    _first, second = micui._engine_summary(["whisper", "gigaam-v3", "other"], "whisper")
    assert "gigaam-v3 and other run beside it" in second
    assert "see them all" in second


def test_the_summary_of_nothing_ticked_says_so_rather_than_being_blank() -> None:
    first, second = micui._engine_summary([], "")
    assert "decoded by nothing at all" in first
    assert "Tick at least one" in second


def test_the_summary_says_when_nothing_is_marked_as_pasted() -> None:
    """A state the window itself never produces (see `_sync_engine_cards`), but the
    sentence is what would be on screen if a settings.json ever did."""
    first, second = micui._engine_summary(["whisper", "gigaam-v3"], "")
    assert "at the same time" in first
    assert "Nothing is marked" in second


# ------------------------------------------------------------------ the cost pill
def test_the_cost_pill_names_the_device_and_what_it_occupies() -> None:
    """Derived from engines.SPECS rather than restated in this file -- so this is also
    what notices a blurb reworded into a shape `_engine_cost` no longer reads."""
    assert micui._engine_cost("whisper") == "GPU - ~3.1 GB VRAM"
    assert micui._engine_cost("gigaam-v3") == "CPU - ~500 MB RAM, no VRAM"


def test_every_shipped_engine_gets_a_pill_that_starts_with_its_device() -> None:
    for name in engines.NAMES:
        pill = micui._engine_cost(name)
        assert pill.startswith(micui._device_word(engines.SPECS[name].device))
        # "~3.1 GB VRAM" must survive the split: cutting on "." rather than ". " would
        # leave "GPU, ~3" behind.
        assert not pill.endswith("~3")
        assert len(pill) > len(micui._device_word(engines.SPECS[name].device))


def test_an_unknown_engine_is_its_own_pill_rather_than_a_crash() -> None:
    """settings.py drops unknown names, so this is defence in depth -- but a chooser
    that raises on a name from a newer build is worse than one that shows the name."""
    assert micui._engine_cost("nope") == "nope"


def test_the_device_word_passes_an_unknown_device_through() -> None:
    assert micui._device_word("cuda") == "GPU"
    assert micui._device_word("cpu") == "CPU"
    assert micui._device_word("npu") == "npu"


# ------------------------------------------------------------------ the device warning
def test_two_engines_on_different_devices_do_not_warn() -> None:
    """The shipped pair is cuda + cpu, which is the whole premise -- see
    tests/test_engines.py."""
    assert micui._engine_device_warning([engines.WHISPER, engines.GIGAAM]) == ""
    assert micui._engine_device_warning([engines.WHISPER]) == ""
    assert micui._engine_device_warning([]) == ""


def test_two_engines_on_one_device_warn_that_they_add_up(monkeypatch) -> None:
    """Unreachable with the two engines this build ships, so the registry is repointed
    rather than the shipped pair pretended about -- the same thing tests/test_engines.py
    does by asking `devices()` about two copies of one name."""
    monkeypatch.setitem(
        engines.SPECS, "whisper-xl",
        engines.Spec(name="whisper-xl", label="another GPU model", device="cuda",
                     blurb="GPU, ~6 GB VRAM. Slower."),
    )
    warning = micui._engine_device_warning([engines.WHISPER, "whisper-xl",
                                            engines.GIGAAM])
    assert warning == ("whisper and whisper-xl both run on the cuda: they will not "
                       "overlap, they will add up")
    # And the third one, on its own device, is not dragged into it.
    assert engines.GIGAAM not in warning


def test_three_engines_on_one_device_say_all_rather_than_both(monkeypatch) -> None:
    monkeypatch.setitem(
        engines.SPECS, "whisper-xl",
        engines.Spec(name="whisper-xl", label="another GPU model", device="cuda",
                     blurb="GPU, ~6 GB VRAM. Slower."),
    )
    monkeypatch.setitem(
        engines.SPECS, "whisper-xxl",
        engines.Spec(name="whisper-xxl", label="a third GPU model", device="cuda",
                     blurb="GPU, ~9 GB VRAM. Slower still."),
    )
    warning = micui._engine_device_warning(
        [engines.WHISPER, "whisper-xl", "whisper-xxl"])
    assert "whisper, whisper-xl and whisper-xxl all run on the cuda" in warning


# ------------------------------------------------------------------ the card marks
def test_each_engine_gets_its_own_tag_for_every_part_of_its_card() -> None:
    """All five derived from the name, like the checkbox tag, so a third engine needs no
    edit here at all."""
    for tag_of in (micui._engine_run_tag, micui._engine_paste_tag,
                   micui._engine_stripe_tag, micui._engine_title_tag,
                   micui._engine_cost_tag, micui._engine_blurb_tag):
        tags = {tag_of(name) for name in engines.NAMES}
        assert len(tags) == len(engines.NAMES)
    assert micui._engine_paste_tag("whisper") == "engine_paste_whisper"


def test_the_stripe_colour_is_the_engine_hue_and_dims_when_unticked() -> None:
    """Indigo for whisper, teal for gigaam-v3 -- the same two the review window uses, so
    a card and a pane about one engine look like they are about one engine."""
    assert micui._engine_stripe_color("whisper", True) == (0x8F, 0x9B, 0xF5)
    assert micui._engine_stripe_color("gigaam-v3", True) == (0x62, 0xC8, 0xB8)
    off = micui._engine_stripe_color("whisper", False)
    assert off != (0x8F, 0x9B, 0xF5)
    assert all(dim < lit for dim, lit in zip(off, (0x8F, 0x9B, 0xF5)))
    # The hue is what says which engine it is, so an unticked card keeps it rather than
    # collapsing to grey.
    assert off[2] > off[0]


def test_an_unknown_engine_still_gets_a_colour() -> None:
    assert micui._engine_stripe_color("nope", True) == (150, 150, 150)


def test_the_stripe_is_one_glyph_per_line_and_never_empty() -> None:
    assert micui._stripe_text(3) == "|\n|\n|"
    assert micui._stripe_text(0) == "|"
    assert micui._stripe_text(-4) == "|"


# ------------------------------------------------------------------ keeping them in step
def _engine_dpg(ticked: list[str], pasting: str) -> "_FakeDpg":
    """A fake context holding one card per engine, in the state `_build` would leave."""
    values: dict[str, object] = {micui._ENG_GIGAAM_DIR: "", micui._ENG_GIGAAM_THREADS: 0}
    for name in engines.NAMES:
        values[micui._engine_run_tag(name)] = name in ticked
        values[micui._engine_paste_tag(name)] = name == pasting
    return _FakeDpg(values)


@pytest.fixture
def cards(chooser, monkeypatch):
    """A chooser wired to `_engine_dpg`, with the install line stubbed out -- that line
    is `_refresh_install_status`'s own test, and reading it here would import the GigaAM
    engine module for a question about colours."""
    monkeypatch.setattr(micui._Chooser, "_refresh_install_status", lambda self: None)
    return chooser


def test_unticking_the_pasted_engine_moves_the_mark_to_one_that_runs(cards) -> None:
    """The combo's `items=` rule, on the same event, now that the mark is per card:
    nobody using this window should be able to build the combination
    settings.set_engine_override refuses."""
    cards._dpg = _engine_dpg([engines.WHISPER, engines.GIGAAM], engines.WHISPER)
    cards._dpg.values[micui._engine_run_tag(engines.WHISPER)] = False
    cards._on_engine_ticked()
    assert cards._pasting_engine() == engines.GIGAAM
    assert cards._dpg.values[micui._engine_paste_tag(engines.WHISPER)] is False


def test_the_mark_stays_put_when_a_companion_is_unticked(cards) -> None:
    cards._dpg = _engine_dpg([engines.WHISPER, engines.GIGAAM], engines.WHISPER)
    cards._dpg.values[micui._engine_run_tag(engines.GIGAAM)] = False
    cards._on_engine_ticked()
    assert cards._pasting_engine() == engines.WHISPER


def test_nothing_ticked_leaves_no_mark_at_all(cards) -> None:
    cards._dpg = _engine_dpg([], "")
    cards._on_engine_ticked()
    assert cards._pasting_engine() == ""
    assert micui._engine_summary([], "")[0] in cards._dpg.values.values()


def test_clicking_a_card_moves_the_mark_and_clears_the_previous_one(cards) -> None:
    """A selectable owns its own highlight and nothing clears the previous one -- the
    trap review.py's `_highlight_row` documents."""
    cards._dpg = _engine_dpg([engines.WHISPER, engines.GIGAAM], engines.WHISPER)
    cards._on_paste_picked(user_data=engines.GIGAAM)
    assert cards._dpg.values[micui._engine_paste_tag(engines.GIGAAM)] is True
    assert cards._dpg.values[micui._engine_paste_tag(engines.WHISPER)] is False


def test_clicking_an_unticked_card_does_not_move_the_mark(cards) -> None:
    """Its selectable is disabled, so this should be unreachable from the window -- and
    the state it would produce is the one settings.set_engine_override refuses."""
    cards._dpg = _engine_dpg([engines.WHISPER], engines.WHISPER)
    cards._on_paste_picked(user_data=engines.GIGAAM)
    assert cards._pasting_engine() == engines.WHISPER


def test_the_cards_repaint_the_summary_and_grey_what_is_not_running(cards) -> None:
    cards._dpg = _engine_dpg([engines.WHISPER, engines.GIGAAM], engines.WHISPER)
    cards._dpg.values[micui._engine_run_tag(engines.GIGAAM)] = False
    cards._on_engine_ticked()
    values, configured = cards._dpg.values, cards._dpg.configured
    assert values[micui._ENG_SUMMARY] == "Every dictation is decoded by whisper."
    assert configured[micui._engine_title_tag(engines.GIGAAM)]["color"] == micui._TITLE_OFF
    assert configured[micui._engine_title_tag(engines.WHISPER)]["color"] == micui._TITLE_ON
    assert (configured[micui._engine_stripe_tag(engines.GIGAAM)]["color"]
            == micui._engine_stripe_color(engines.GIGAAM, False))
    # An unticked card's paste mark is disabled rather than hidden.
    assert configured[micui._engine_paste_tag(engines.GIGAAM)]["enabled"] is False


def test_the_gigaam_fields_follow_that_engines_own_checkbox(cards) -> None:
    """They are settings of one engine and of nothing else, so they are inside its card
    and go with it -- they used to be a row below the list, shown unconditionally."""
    cards._dpg = _engine_dpg([engines.WHISPER], engines.WHISPER)
    cards._on_engine_ticked()
    assert cards._dpg.configured[micui._ENG_GIGAAM_ROW] == {"show": False}
    cards._dpg.values[micui._engine_run_tag(engines.GIGAAM)] = True
    cards._on_engine_ticked()
    assert cards._dpg.configured[micui._ENG_GIGAAM_ROW] == {"show": True}


def test_the_collision_warning_is_hidden_unless_two_engines_share_a_device(
    cards, monkeypatch,
) -> None:
    cards._dpg = _engine_dpg([engines.WHISPER, engines.GIGAAM], engines.WHISPER)
    cards._on_engine_ticked()
    assert cards._dpg.configured[micui._ENG_COLLISION] == {"show": False}
    assert cards._dpg.values[micui._ENG_COLLISION] == ""

    monkeypatch.setitem(
        engines.SPECS, "whisper-xl",
        engines.Spec(name="whisper-xl", label="another GPU model", device="cuda",
                     blurb="GPU, ~6 GB VRAM. Slower."),
    )
    monkeypatch.setattr(engines, "NAMES",
                        (engines.WHISPER, "whisper-xl", engines.GIGAAM))
    cards._dpg = _engine_dpg([engines.WHISPER, "whisper-xl"], engines.WHISPER)
    cards._on_engine_ticked()
    assert cards._dpg.configured[micui._ENG_COLLISION] == {"show": True}
    assert "they will add up" in cards._dpg.values[micui._ENG_COLLISION]


def test_saving_reads_the_mark_off_the_cards(chooser, settings_file) -> None:
    """The save path is the one that was there before the cards: same
    `_apply_engine_values`, same `settings.set_engine_override()`, reading the paste
    engine off the selectables instead of off a combo."""
    chooser._refresh_engine_snapshot()
    chooser._dpg = _engine_dpg([engines.WHISPER, engines.GIGAAM], engines.GIGAAM)
    chooser._dpg.values[micui._ENG_GIGAAM_DIR] = (
        chooser._engine_snapshot["gigaam_model_dir"][0])
    chooser._dpg.values[micui._ENG_GIGAAM_THREADS] = (
        chooser._engine_snapshot["gigaam_threads"][0])
    hint = chooser._apply_engine_values(
        chooser._ticked_engines(), chooser._pasting_engine(),
        chooser._dpg.values[micui._ENG_GIGAAM_DIR],
        chooser._dpg.values[micui._ENG_GIGAAM_THREADS],
    )
    assert "applies to the next dictation" in hint
    assert settings.effective_engines()[0] == [engines.WHISPER, engines.GIGAAM]
    assert settings.effective_paste_engine()[0] == engines.GIGAAM


# ------------------------------------------------------------------ pasting
def test_saving_the_remote_delay_applies_to_the_next_dictation(chooser) -> None:
    chooser._dpg = _FakeDpg({micui._PASTE_REMOTE: 600})
    chooser._on_paste_save_clicked()
    assert chooser._dpg.values[micui._PASTE_HINT] == "Saved -- applies to the next dictation."
    assert settings.SETTINGS_SOURCE in chooser._dpg.values[micui._PASTE_SOURCES]
    assert settings.effective_remote_clipboard_delay() == (600, settings.SETTINGS_SOURCE)
    assert chooser._apply_paste_values(600) == "Nothing changed."


def test_a_remote_delay_out_of_range_is_not_saved(chooser) -> None:
    assert chooser._apply_paste_values(-1).startswith("Could not save")
    assert settings.effective_remote_clipboard_delay()[1] == settings.CONFIG_SOURCE
