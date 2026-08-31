"""settings.json: the one file the app writes, and its precedence over config.py.

Every test points `SETTINGS_FILE` at a tmp_path. None of them may touch the real
settings file -- running the suite must not change which microphone the machine
dictates from.
"""

from __future__ import annotations

import json

import pytest

from pushtotalk import config as cfg
from pushtotalk import settings


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(path))
    # MIC no longer lives in config.py (a baked-in device name belongs to whichever
    # machine wrote it); tests that want "the config.py default is in force" set it
    # explicitly, and tests must not depend on whatever happens to be on this machine.
    monkeypatch.delattr(cfg, "MIC", raising=False)
    return path


@pytest.fixture
def with_config_mic(monkeypatch):
    """A machine that still hand-edited MIC back into config.py -- the escape hatch
    the comment in config.py describes."""
    monkeypatch.setattr(cfg, "MIC", "Configured Default Microphone", raising=False)
    return cfg.MIC


# ------------------------------------------------------------------ precedence
def test_without_a_file_or_a_config_default_nothing_is_configured(settings_file) -> None:
    assert not settings_file.exists()
    assert settings.effective_mic() == (None, settings.UNCONFIGURED_SOURCE)


def test_without_a_file_a_config_default_is_in_force(settings_file, with_config_mic) -> None:
    assert settings.effective_mic() == (with_config_mic, settings.CONFIG_SOURCE)


def test_a_saved_choice_wins_over_config(settings_file, with_config_mic) -> None:
    assert settings.set_mic("Yeti Stereo Microphone")
    assert settings.effective_mic() == ("Yeti Stereo Microphone",
                                        settings.SETTINGS_SOURCE)


def test_a_saved_choice_wins_with_no_config_default_either(settings_file) -> None:
    assert settings.set_mic("Yeti Stereo Microphone")
    assert settings.effective_mic() == ("Yeti Stereo Microphone",
                                        settings.SETTINGS_SOURCE)


def test_clearing_the_choice_goes_back_to_config(settings_file, with_config_mic) -> None:
    settings.set_mic("Yeti Stereo Microphone")
    assert settings.clear_mic()
    assert settings.effective_mic() == (with_config_mic, settings.CONFIG_SOURCE)


def test_clearing_the_choice_with_no_config_default_is_unconfigured(settings_file) -> None:
    settings.set_mic("Yeti Stereo Microphone")
    assert settings.clear_mic()
    assert settings.effective_mic() == (None, settings.UNCONFIGURED_SOURCE)


def test_clearing_when_nothing_was_chosen_is_not_an_error(settings_file) -> None:
    assert settings.clear_mic()


def test_the_name_is_stored_exactly_as_windows_reports_it(settings_file) -> None:
    """Device names are matched as substrings of what PortAudio returns, so a name
    mangled on the way in stops matching. One real device on this machine has a CR/LF
    in the middle of its name."""
    name = "Headset (@System32\\drivers\\bthhfenum.sys,#2;%1 Hands-Free%0\r\n;(JBL))"
    settings.set_mic(name)
    assert json.loads(settings_file.read_text(encoding="utf-8"))["mic"] == name
    assert settings.effective_mic()[0] == name


# ------------------------------------------------------------------ robustness
@pytest.mark.parametrize(
    "content",
    ["", "   \n", "{not json", "[1, 2, 3]", '"a string"', "null"],
    ids=["empty", "blank", "truncated", "list", "string", "null"],
)
def test_an_unusable_file_degrades_to_the_config_default(
    settings_file, with_config_mic, content
) -> None:
    """A settings file that cannot be parsed must not stop dictation from starting --
    it only ever held a preference."""
    settings_file.write_text(content, encoding="utf-8")
    assert settings.effective_mic() == (with_config_mic, settings.CONFIG_SOURCE)


@pytest.mark.parametrize("value", ["", "   ", 42, None, ["a"]],
                         ids=["empty", "blank", "number", "null", "list"])
def test_a_meaningless_mic_value_is_ignored(
    settings_file, with_config_mic, value
) -> None:
    """An empty name is the dangerous one: as a substring it matches *every* device,
    so it would silently resolve to whichever input happens to be first."""
    settings_file.write_text(json.dumps({"mic": value}), encoding="utf-8")
    assert settings.effective_mic() == (with_config_mic, settings.CONFIG_SOURCE)


def test_surrounding_whitespace_is_trimmed(settings_file) -> None:
    settings_file.write_text(json.dumps({"mic": "  Yeti  "}), encoding="utf-8")
    assert settings.effective_mic()[0] == "Yeti"


def test_an_empty_name_is_refused_at_the_door(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_mic("   ")


# ------------------------------------------------------------------ writing
def test_saving_keeps_keys_this_version_does_not_know(settings_file) -> None:
    """A key written by a newer build, or by hand, must survive a save from here."""
    settings_file.write_text(json.dumps({"mic": "Old", "future_option": 7}),
                             encoding="utf-8")
    settings.set_mic("New")
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored == {"mic": "New", "future_option": 7}


def test_the_file_is_utf8_without_a_bom_and_readable(settings_file) -> None:
    settings.set_mic("Микрофон (Realtek)")
    raw = settings_file.read_bytes()
    assert raw[:3] != b"\xef\xbb\xbf"
    assert "Микрофон" in raw.decode("utf-8")


def test_no_temporary_files_are_left_behind(settings_file) -> None:
    """The write goes through a temp file and os.replace; a leftover would mean the
    rename did not happen and the settings were not actually saved."""
    settings.set_mic("Yeti")
    assert [p.name for p in settings_file.parent.iterdir()] == ["settings.json"]


def test_an_unwritable_destination_is_reported_not_raised(settings_file) -> None:
    """The chooser shows this in the window; raising would take the app down instead."""
    settings_file.parent.joinpath("blocked").write_text("not a directory")
    assert settings.save({"mic": "Yeti"},
                         settings_file.parent / "blocked" / "settings.json") is False


# ------------------------------------------------------------------ ASR settings
def test_compute_type_defaults_to_config(settings_file) -> None:
    assert settings.effective_compute_type() == (cfg.COMPUTE_TYPE, settings.CONFIG_SOURCE)


def test_compute_type_override_wins(settings_file) -> None:
    assert settings.set_asr_override(compute_type="int8")
    assert settings.effective_compute_type() == ("int8", settings.SETTINGS_SOURCE)


def test_an_invalid_compute_type_in_the_file_is_ignored(settings_file) -> None:
    settings_file.write_text(json.dumps({"compute_type": "nonsense"}), encoding="utf-8")
    assert settings.effective_compute_type() == (cfg.COMPUTE_TYPE, settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_an_invalid_compute_type(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(compute_type="nonsense")


def test_batch_mode_defaults_to_config(settings_file) -> None:
    assert settings.effective_batch_mode() == (cfg.BATCH_MODE, settings.CONFIG_SOURCE)


def test_batch_mode_override_wins(settings_file) -> None:
    assert settings.set_asr_override(batch_mode="sequential")
    assert settings.effective_batch_mode() == ("sequential", settings.SETTINGS_SOURCE)


def test_an_invalid_batch_mode_in_the_file_is_ignored(settings_file) -> None:
    settings_file.write_text(json.dumps({"batch_mode": "nonsense"}), encoding="utf-8")
    assert settings.effective_batch_mode() == (cfg.BATCH_MODE, settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_an_invalid_batch_mode(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(batch_mode="nonsense")


def test_model_dir_defaults_to_config(settings_file) -> None:
    assert settings.effective_model_dir() == (cfg.MODEL_DIR, settings.CONFIG_SOURCE)


def test_model_dir_override_wins(settings_file, tmp_path) -> None:
    other = str(tmp_path / "some-other-model")
    assert settings.set_asr_override(model_dir=other)
    assert settings.effective_model_dir() == (other, settings.SETTINGS_SOURCE)


def test_set_asr_override_rejects_an_empty_model_dir(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(model_dir="   ")


def test_batch_above_sec_defaults_to_config(settings_file) -> None:
    assert settings.effective_batch_above_sec() == (cfg.BATCH_ABOVE_SEC,
                                                     settings.CONFIG_SOURCE)


def test_batch_above_sec_override_wins(settings_file) -> None:
    assert settings.set_asr_override(batch_above_sec=20)
    assert settings.effective_batch_above_sec() == (20, settings.SETTINGS_SOURCE)


@pytest.mark.parametrize("value", [0, -5, "20", None, True])
def test_a_bad_batch_above_sec_in_the_file_is_ignored(settings_file, value) -> None:
    settings_file.write_text(json.dumps({"batch_above_sec": value}), encoding="utf-8")
    assert settings.effective_batch_above_sec() == (cfg.BATCH_ABOVE_SEC,
                                                     settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_a_non_positive_batch_above_sec(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(batch_above_sec=0)


def test_batch_size_defaults_to_config(settings_file) -> None:
    assert settings.effective_batch_size() == (cfg.BATCH_SIZE, settings.CONFIG_SOURCE)


def test_batch_size_override_wins(settings_file) -> None:
    assert settings.set_asr_override(batch_size=4)
    assert settings.effective_batch_size() == (4, settings.SETTINGS_SOURCE)


@pytest.mark.parametrize("value", [0, -1, 1.5, "8", None, True])
def test_a_bad_batch_size_in_the_file_is_ignored(settings_file, value) -> None:
    settings_file.write_text(json.dumps({"batch_size": value}), encoding="utf-8")
    assert settings.effective_batch_size() == (cfg.BATCH_SIZE, settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_a_non_positive_batch_size(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(batch_size=0)


def test_set_asr_override_rejects_a_non_integer_batch_size(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(batch_size=4.5)


def test_set_asr_override_saves_several_keys_in_one_write(settings_file) -> None:
    assert settings.set_asr_override(compute_type="int8", batch_size=4)
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored == {"compute_type": "int8", "batch_size": 4}


def test_set_asr_override_rejects_an_unknown_key(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(language="en")


def test_clear_asr_override_goes_back_to_config(settings_file) -> None:
    settings.set_asr_override(compute_type="int8", batch_size=4)
    assert settings.clear_asr_override("compute_type")
    assert settings.effective_compute_type() == (cfg.COMPUTE_TYPE, settings.CONFIG_SOURCE)
    # batch_size was not asked to be cleared, so it must survive.
    assert settings.effective_batch_size() == (4, settings.SETTINGS_SOURCE)


def test_clear_asr_override_with_no_keys_clears_all_six(settings_file) -> None:
    settings.set_asr_override(compute_type="int8", batch_size=4, batch_above_sec=20,
                              batch_mode="sequential", model_dir=str(settings_file.parent),
                              speech_pad_ms=500)
    assert settings.clear_asr_override()
    assert settings.effective_compute_type() == (cfg.COMPUTE_TYPE, settings.CONFIG_SOURCE)
    assert settings.effective_batch_size() == (cfg.BATCH_SIZE, settings.CONFIG_SOURCE)
    assert settings.effective_batch_above_sec() == (cfg.BATCH_ABOVE_SEC,
                                                     settings.CONFIG_SOURCE)
    assert settings.effective_batch_mode() == (cfg.BATCH_MODE, settings.CONFIG_SOURCE)
    assert settings.effective_model_dir() == (cfg.MODEL_DIR, settings.CONFIG_SOURCE)
    assert settings.effective_speech_pad_ms() == (cfg.SPEECH_PAD_MS, settings.CONFIG_SOURCE)


def test_clear_asr_override_rejects_an_unknown_key(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.clear_asr_override("language")


# ------------------------------------------------------------------ hotwords / initial_prompt
def test_hotwords_defaults_to_config(settings_file) -> None:
    assert settings.effective_hotwords() == (cfg.HOTWORDS, settings.CONFIG_SOURCE)


def test_hotwords_override_wins(settings_file) -> None:
    assert settings.set_asr_override(hotwords="foo bar Baz")
    assert settings.effective_hotwords() == ("foo bar Baz", settings.SETTINGS_SOURCE)


def test_a_blank_hotwords_value_in_the_file_is_ignored(settings_file) -> None:
    import json

    settings_file.write_text(json.dumps({"hotwords": "   "}), encoding="utf-8")
    assert settings.effective_hotwords() == (cfg.HOTWORDS, settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_empty_hotwords(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(hotwords="   ")


def test_clear_asr_override_with_no_keys_clears_hotwords_too(settings_file) -> None:
    settings.set_asr_override(hotwords="foo bar")
    assert settings.clear_asr_override()
    assert settings.effective_hotwords() == (cfg.HOTWORDS, settings.CONFIG_SOURCE)


def test_initial_prompt_for_matches_the_config_default_formula(settings_file) -> None:
    """The formula settings.py owns must not have drifted from config.py's own copy --
    see the comment on both about why it is duplicated rather than shared."""
    assert settings.initial_prompt_for(cfg.HOTWORDS) == cfg.INITIAL_PROMPT


def test_initial_prompt_for_reflects_an_overriding_hotwords_string() -> None:
    assert settings.initial_prompt_for("Foo Bar") == "Термины проекта: Foo, Bar."


def test_initial_prompt_for_is_pure_and_ignores_settings_json(settings_file) -> None:
    """Not reading settings.json itself -- callers pass in whichever hotwords string
    effective_hotwords() already resolved, so this cannot go stale independently."""
    settings.set_asr_override(hotwords="Ignored")
    assert settings.initial_prompt_for("Explicit") == "Термины проекта: Explicit."


# ------------------------------------------------------------------ speech_pad_ms
def test_speech_pad_ms_defaults_to_config(settings_file) -> None:
    assert settings.effective_speech_pad_ms() == (cfg.SPEECH_PAD_MS, settings.CONFIG_SOURCE)


def test_speech_pad_ms_override_wins(settings_file) -> None:
    assert settings.set_asr_override(speech_pad_ms=500)
    assert settings.effective_speech_pad_ms() == (500, settings.SETTINGS_SOURCE)


def test_speech_pad_ms_zero_is_a_legitimate_value(settings_file) -> None:
    """Unlike batch_above_sec/batch_size, 0 is meaningful here ("no padding"), not
    "unset" -- so it must not be rejected the way a non-positive batch_above_sec is."""
    assert settings.set_asr_override(speech_pad_ms=0)
    assert settings.effective_speech_pad_ms() == (0, settings.SETTINGS_SOURCE)


@pytest.mark.parametrize("value", [-5, 1.5, "500", None, True])
def test_a_bad_speech_pad_ms_in_the_file_is_ignored(settings_file, value) -> None:
    settings_file.write_text(json.dumps({"speech_pad_ms": value}), encoding="utf-8")
    assert settings.effective_speech_pad_ms() == (cfg.SPEECH_PAD_MS, settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_a_negative_speech_pad_ms(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(speech_pad_ms=-1)


def test_set_asr_override_rejects_a_non_integer_speech_pad_ms(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(speech_pad_ms=400.5)


def test_clear_asr_override_with_no_keys_clears_speech_pad_ms_too(settings_file) -> None:
    settings.set_asr_override(speech_pad_ms=500)
    assert settings.clear_asr_override()
    assert settings.effective_speech_pad_ms() == (cfg.SPEECH_PAD_MS, settings.CONFIG_SOURCE)


# ------------------------------------------------------------------ audio_source
def test_audio_source_defaults_to_config(settings_file) -> None:
    assert settings.effective_audio_source() == (cfg.AUDIO_SOURCE, settings.CONFIG_SOURCE)
    assert cfg.AUDIO_SOURCE == "mp3"  # the owner's deliberate default -- BACKLOG item 21


def test_audio_source_override_wins(settings_file) -> None:
    assert settings.set_asr_override(audio_source="raw")
    assert settings.effective_audio_source() == ("raw", settings.SETTINGS_SOURCE)


def test_an_invalid_audio_source_in_the_file_is_ignored(settings_file) -> None:
    settings_file.write_text(json.dumps({"audio_source": "wav"}), encoding="utf-8")
    assert settings.effective_audio_source() == (cfg.AUDIO_SOURCE, settings.CONFIG_SOURCE)


def test_set_asr_override_rejects_an_invalid_audio_source(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_asr_override(audio_source="wav")


def test_clear_asr_override_with_no_keys_clears_audio_source_too(settings_file) -> None:
    settings.set_asr_override(audio_source="raw")
    assert settings.clear_asr_override()
    assert settings.effective_audio_source() == (cfg.AUDIO_SOURCE, settings.CONFIG_SOURCE)


# ------------------------------------------------------------------ raw_capture_keep
def test_raw_capture_keep_defaults_to_config(settings_file) -> None:
    assert settings.effective_raw_capture_keep() == (cfg.RAW_CAPTURE_KEEP,
                                                      settings.CONFIG_SOURCE)


def test_raw_capture_keep_override_wins(settings_file) -> None:
    assert settings.set_capture_override(raw_capture_keep=500)
    assert settings.effective_raw_capture_keep() == (500, settings.SETTINGS_SOURCE)


def test_raw_capture_keep_zero_is_a_legitimate_value(settings_file) -> None:
    """0 means "write nothing at all" -- a real, meaningful value, not "unset"."""
    assert settings.set_capture_override(raw_capture_keep=0)
    assert settings.effective_raw_capture_keep() == (0, settings.SETTINGS_SOURCE)


@pytest.mark.parametrize("value", [-1, 1.5, "2", None, True])
def test_a_bad_raw_capture_keep_in_the_file_is_ignored(settings_file, value) -> None:
    settings_file.write_text(json.dumps({"raw_capture_keep": value}), encoding="utf-8")
    assert settings.effective_raw_capture_keep() == (cfg.RAW_CAPTURE_KEEP,
                                                      settings.CONFIG_SOURCE)


def test_set_capture_override_rejects_a_negative_raw_capture_keep(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_capture_override(raw_capture_keep=-1)


def test_set_capture_override_rejects_a_non_integer_raw_capture_keep(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_capture_override(raw_capture_keep=2.5)


def test_set_capture_override_rejects_an_unknown_key(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_capture_override(hotwords="x")


def test_clear_capture_override_goes_back_to_config(settings_file) -> None:
    settings.set_capture_override(raw_capture_keep=500)
    assert settings.clear_capture_override()
    assert settings.effective_raw_capture_keep() == (cfg.RAW_CAPTURE_KEEP,
                                                      settings.CONFIG_SOURCE)


def test_clear_capture_override_rejects_an_unknown_key(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.clear_capture_override("hotwords")


def test_raw_capture_keep_accepts_an_arbitrarily_large_value(settings_file) -> None:
    """The owner's own machine overrides this to hundreds/thousands to accumulate real
    investigation data -- there must be no hardcoded small cap."""
    assert settings.set_capture_override(raw_capture_keep=10_000)
    assert settings.effective_raw_capture_keep() == (10_000, settings.SETTINGS_SOURCE)


# ------------------------------------------------------------------ hotkeys
def test_hotkey_rec_defaults_to_config(settings_file) -> None:
    assert settings.effective_hotkey_rec() == (cfg.HOTKEY_REC, settings.CONFIG_SOURCE)


def test_hotkey_review_defaults_to_config(settings_file) -> None:
    assert settings.effective_hotkey_review() == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_the_retired_hotkey_mark_key_is_still_honoured(settings_file) -> None:
    """`hotkey_review` was `hotkey_mark` between 2026-08-20 and 2026-08-28. A file
    written in that window must not go silently unread -- see _LEGACY_HOTKEY_KEYS."""
    settings_file.write_text(json.dumps({"hotkey_mark": "Ctrl+Alt+K"}), encoding="utf-8")
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+K", settings.SETTINGS_SOURCE)


def test_the_new_hotkey_key_wins_over_the_retired_one(settings_file) -> None:
    settings_file.write_text(
        json.dumps({"hotkey_mark": "Ctrl+Alt+K", "hotkey_review": "Ctrl+Alt+L"}),
        encoding="utf-8")
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+L", settings.SETTINGS_SOURCE)


def test_the_retired_key_is_never_written_back(settings_file) -> None:
    """Read-only compatibility: the first save in the chooser retires it rather than
    keeping two keys for one setting in step."""
    settings_file.write_text(json.dumps({"hotkey_mark": "Ctrl+Alt+K"}), encoding="utf-8")
    assert settings.set_hotkeys(hotkey_review="Ctrl+Alt+L")
    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved["hotkey_review"] == "Ctrl+Alt+L"
    assert saved["hotkey_mark"] == "Ctrl+Alt+K"  # left alone, but no longer consulted
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+L", settings.SETTINGS_SOURCE)


def test_hotkey_override_wins(settings_file) -> None:
    assert settings.set_hotkeys(hotkey_review="Ctrl+Alt+K")
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+K", settings.SETTINGS_SOURCE)


def test_an_unparseable_hotkey_in_the_file_is_ignored(settings_file) -> None:
    """Falls back to the config.py default, the same way an invalid compute_type does --
    not raised, since the file only ever held a preference."""
    import json

    settings_file.write_text(json.dumps({"hotkey_review": "NotAKey"}), encoding="utf-8")
    assert settings.effective_hotkey_review() == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_a_blank_hotkey_in_the_file_is_ignored(settings_file) -> None:
    import json

    settings_file.write_text(json.dumps({"hotkey_review": "   "}), encoding="utf-8")
    assert settings.effective_hotkey_review() == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_set_hotkeys_rejects_an_unparseable_chord(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_hotkeys(hotkey_rec="NotAKey")


def test_set_hotkeys_rejects_an_unknown_key(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.set_hotkeys(hotkey_bogus="F9")


def test_set_hotkeys_saves_several_keys_in_one_write(settings_file) -> None:
    assert settings.set_hotkeys(hotkey_rec="F3", hotkey_review="Ctrl+Alt+K")
    assert settings.effective_hotkey_rec() == ("F3", settings.SETTINGS_SOURCE)
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+K", settings.SETTINGS_SOURCE)


def test_same_key_different_modifiers_is_accepted(settings_file) -> None:
    """F1 and Ctrl+Alt+F1 legitimately coexist -- a chord on the same key as HOTKEY_REC
    intentionally wins over dictation when its modifiers are held (see config.py's
    comment on HOTKEY_REC)."""
    assert settings.set_hotkeys(hotkey_rec="F1", hotkey_review="Ctrl+Alt+F1")
    assert settings.effective_hotkey_rec() == ("F1", settings.SETTINGS_SOURCE)
    assert settings.effective_hotkey_review() == ("Ctrl+Alt+F1", settings.SETTINGS_SOURCE)


def test_a_real_duplicate_chord_across_two_keys_is_rejected(settings_file) -> None:
    """Compared as parsed Chord objects, not raw strings -- "Ctrl+Alt+M" and
    "Alt+Ctrl+M" collide even though the spec text differs."""
    with pytest.raises(ValueError):
        settings.set_hotkeys(hotkey_rec="Ctrl+Alt+M", hotkey_review="Alt+Ctrl+M")


def test_a_duplicate_against_an_unchanged_default_is_also_rejected(settings_file) -> None:
    """The check covers both *resulting* effective hotkeys, not just the one being
    written in this call -- setting hotkey_review to HOTKEY_REC's own (unchanged) default
    must be caught too."""
    with pytest.raises(ValueError):
        settings.set_hotkeys(hotkey_review=cfg.HOTKEY_REC)


def test_set_hotkeys_with_nothing_changed_is_a_no_op(settings_file) -> None:
    assert settings.set_hotkeys()


def test_clear_hotkeys_goes_back_to_config(settings_file) -> None:
    settings.set_hotkeys(hotkey_review="Ctrl+Alt+K")
    assert settings.clear_hotkeys("hotkey_review")
    assert settings.effective_hotkey_review() == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_clear_hotkeys_with_no_keys_clears_both(settings_file) -> None:
    settings.set_hotkeys(hotkey_rec="F3", hotkey_review="Ctrl+Alt+K")
    assert settings.clear_hotkeys()
    assert settings.effective_hotkey_rec() == (cfg.HOTKEY_REC, settings.CONFIG_SOURCE)
    assert settings.effective_hotkey_review() == (cfg.HOTKEY_REVIEW, settings.CONFIG_SOURCE)


def test_clear_hotkeys_rejects_an_unknown_key(settings_file) -> None:
    with pytest.raises(ValueError):
        settings.clear_hotkeys("hotkey_bogus")
