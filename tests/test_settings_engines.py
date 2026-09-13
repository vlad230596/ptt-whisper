"""The engine-set half of settings.json: `asr_engines`, `paste_engine`, and the two
`gigaam_*` keys.

The same write-strictly / read-tolerantly split every other group in that file follows,
plus one rule of its own: the two keys must be *consistent with each other* -- the engine
whose text is pasted has to be one of the engines that run -- and that is checked on both
sides, because the file can be hand-edited one key at a time.
"""

from __future__ import annotations

import json

import pytest

from pushtotalk import config as cfg
from pushtotalk import engines, settings


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(path))
    return path


def _write(path, **values) -> None:
    path.write_text(json.dumps(values), encoding="utf-8")


# ------------------------------------------------------------------ reading
def test_the_default_engine_set_is_whisper_alone(settings_file) -> None:
    """A fresh clone has no GigaAM weights, so a default that named them would turn a
    missing file into a failed dictation."""
    assert settings.effective_engines() == ([engines.WHISPER], settings.CONFIG_SOURCE)
    assert settings.effective_paste_engine() == (engines.WHISPER,
                                                 settings.CONFIG_SOURCE)


def test_a_configured_set_is_read_in_order(settings_file) -> None:
    _write(settings_file, asr_engines=[engines.GIGAAM, engines.WHISPER],
           paste_engine=engines.WHISPER)
    assert settings.effective_engines() == ([engines.GIGAAM, engines.WHISPER],
                                            settings.SETTINGS_SOURCE)


def test_an_unknown_engine_is_dropped_and_the_rest_still_run(settings_file) -> None:
    """The likeliest way to meet one is a settings.json written by a newer build. Losing
    one engine is a much better outcome than losing the whole key and falling back to a
    config.py default that may not be what this machine wants at all."""
    _write(settings_file, asr_engines=[engines.WHISPER, "quantum-asr-9000"],
           paste_engine=engines.WHISPER)
    assert settings.effective_engines() == ([engines.WHISPER], settings.SETTINGS_SOURCE)


def test_a_set_with_nothing_usable_left_falls_back_to_config(settings_file) -> None:
    """An empty engine set would be a dictation decoded by nothing at all."""
    _write(settings_file, asr_engines=["quantum-asr-9000"])
    assert settings.effective_engines() == (list(cfg.ASR_ENGINES),
                                            settings.CONFIG_SOURCE)


def test_duplicates_collapse_and_order_is_kept(settings_file) -> None:
    """Order is meaningful -- the first engine is the one the worker thread runs -- so
    this deduplicates rather than sorting."""
    _write(settings_file, asr_engines=[engines.GIGAAM, engines.WHISPER, engines.GIGAAM],
           paste_engine=engines.GIGAAM)
    assert settings.effective_engines()[0] == [engines.GIGAAM, engines.WHISPER]


def test_a_string_instead_of_a_list_is_rejected(settings_file) -> None:
    """"whisper" is iterable, so without the explicit type check this would read as a set
    of seven one-letter engines and then fall back for the wrong reason."""
    _write(settings_file, asr_engines=engines.WHISPER)
    assert settings.effective_engines() == (list(cfg.ASR_ENGINES),
                                            settings.CONFIG_SOURCE)


def test_a_paste_engine_outside_the_set_degrades_to_the_first_one(settings_file) -> None:
    """The file is allowed to be briefly inconsistent -- both keys can be hand-edited one
    at a time -- but the app must never resolve that silently. It pastes the set's first
    member and says so in the log."""
    _write(settings_file, asr_engines=[engines.GIGAAM], paste_engine=engines.WHISPER)
    assert settings.effective_paste_engine()[0] == engines.GIGAAM


def test_gigaam_threads_accepts_zero_as_a_real_answer(settings_file) -> None:
    """0 means "decide from the machine" (min(8, cpu_count)), not "unset" -- the same
    distinction speech_pad_ms draws and batch_size does not."""
    _write(settings_file, gigaam_threads=0)
    assert settings.effective_gigaam_threads() == (0, settings.SETTINGS_SOURCE)
    _write(settings_file, gigaam_threads=-1)
    assert settings.effective_gigaam_threads() == (cfg.GIGAAM_THREADS,
                                                   settings.CONFIG_SOURCE)


# ------------------------------------------------------------------ writing
def test_saving_a_consistent_pair_round_trips(settings_file) -> None:
    settings.set_engine_override(asr_engines=[engines.WHISPER, engines.GIGAAM],
                                 paste_engine=engines.GIGAAM)
    assert settings.effective_engines()[0] == [engines.WHISPER, engines.GIGAAM]
    assert settings.effective_paste_engine()[0] == engines.GIGAAM


def test_saving_a_paste_engine_that_is_not_running_is_refused(settings_file) -> None:
    with pytest.raises(ValueError, match="not in asr_engines"):
        settings.set_engine_override(asr_engines=[engines.WHISPER],
                                     paste_engine=engines.GIGAAM)


def test_saving_one_key_is_checked_against_what_is_already_on_file(settings_file) -> None:
    """The chooser always sends both, but a caller need not -- and neither half may be
    saved into a state where the app would have to guess."""
    settings.set_engine_override(asr_engines=[engines.WHISPER, engines.GIGAAM],
                                 paste_engine=engines.GIGAAM)
    with pytest.raises(ValueError, match="not in asr_engines"):
        settings.set_engine_override(asr_engines=[engines.WHISPER])


def test_saving_an_unknown_engine_raises_rather_than_being_dropped(settings_file) -> None:
    """Write-strictly: a value being silently ignored is fine when reading a file
    somebody else wrote, and never fine when saving what somebody just asked for."""
    with pytest.raises(ValueError, match="not a known engine"):
        settings.set_engine_override(asr_engines=["quantum-asr-9000"],
                                     paste_engine="quantum-asr-9000")


def test_saving_an_empty_set_is_refused(settings_file) -> None:
    with pytest.raises(ValueError, match="at least one engine"):
        settings.set_engine_override(asr_engines=[])


def test_two_engines_on_one_device_is_saved_with_a_warning(
        settings_file, caplog, monkeypatch) -> None:
    """Legitimate -- comparing two GPU models is a real thing to want -- it just stops
    being free, because they serialise on the device instead of overlapping. So it is a
    warning and not a refusal.

    Unreachable with the two engines this build ships (one cuda, one cpu), which is why
    the registry is repointed here rather than a third engine invented: the wiring is
    what is being tested, and a future engine landing on cuda beside Whisper is exactly
    when it has to work."""
    monkeypatch.setitem(engines.SPECS, engines.GIGAAM,
                        engines.Spec(engines.GIGAAM, "on the GPU now", "cuda", ""))
    with caplog.at_level("WARNING"):
        settings.set_engine_override(asr_engines=[engines.WHISPER, engines.GIGAAM],
                                     paste_engine=engines.WHISPER)
    assert "add up" in caplog.text
    assert settings.effective_engines()[0] == [engines.WHISPER, engines.GIGAAM]


def test_gigaam_threads_must_be_a_non_negative_integer(settings_file) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        settings.set_engine_override(gigaam_threads=-1)
    with pytest.raises(ValueError, match="non-negative"):
        settings.set_engine_override(gigaam_threads=True)


def test_an_unknown_engine_key_raises(settings_file) -> None:
    with pytest.raises(ValueError, match="not a settings.json engine key"):
        settings.set_engine_override(engine_colour="blue")


def test_clearing_goes_back_to_config(settings_file) -> None:
    settings.set_engine_override(asr_engines=[engines.WHISPER, engines.GIGAAM],
                                 paste_engine=engines.GIGAAM)
    settings.clear_engine_override()
    assert settings.effective_engines() == (list(cfg.ASR_ENGINES),
                                            settings.CONFIG_SOURCE)


def test_saving_engines_does_not_clobber_the_microphone(settings_file) -> None:
    """One file, several independent groups -- every `set_*_override` merges rather than
    replacing, which is what keeps them from overwriting each other."""
    settings.set_mic("Headset")
    settings.set_engine_override(asr_engines=[engines.WHISPER],
                                 paste_engine=engines.WHISPER)
    assert settings.effective_mic()[0] == "Headset"


# ------------------------------------------------------------------ one lifetime each
# Added 2026-09-14. The lifetime keys live in `_MODEL_KEYS` rather than here -- the
# question they answer is "when is a model in memory", not "which recognisers run" -- but
# *which pair belongs to which engine* is an engine fact, so the mapping and its coverage
# are tested here.
def test_every_engine_has_a_lifetime_pair() -> None:
    """A third engine must fail this and ask for a decision, instead of silently
    inheriting Whisper's policy -- the same shape of guard `_MSVC_RUNTIME` has in
    test_cudalibs.py."""
    missing = [name for name in engines.NAMES
               if name not in settings._LIFETIME_ACCESSORS]
    assert not missing, (
        f"no model-lifetime keys for {', '.join(missing)}: add a pair to config.py, an "
        f"accessor to settings.py, and both to _MODEL_KEYS/_LIFETIME_ACCESSORS"
    )


def test_gigaam_defaults_to_always_resident(settings_file) -> None:
    """Not a taste: an onnxruntime session build holds the GIL for ~0.9 s, three times
    Windows' LowLevelHooksTimeout, so a load at key-down freezes the keyboard hook and
    the dictation key's auto-repeat reaches the focused window. "always" pays it once, at
    startup, where no key is down. See config.py's GIGAAM_POLICY."""
    assert settings.effective_gigaam_policy() == ("always", settings.CONFIG_SOURCE)


def test_the_two_engines_lifetimes_are_independent(settings_file) -> None:
    settings.set_model_override(model_policy="per_dictation", model_idle_min=5,
                                gigaam_policy="cached", gigaam_idle_min=90)
    assert settings.effective_engine_lifetime(engines.WHISPER)[0] == "per_dictation"
    assert settings.effective_engine_lifetime(engines.WHISPER)[2] == 5
    assert settings.effective_engine_lifetime(engines.GIGAAM)[0] == "cached"
    assert settings.effective_engine_lifetime(engines.GIGAAM)[2] == 90


def test_engine_lifetime_reports_where_each_half_came_from(settings_file) -> None:
    settings.set_model_override(gigaam_policy="cached")
    policy, policy_source, idle_min, idle_source = \
        settings.effective_engine_lifetime(engines.GIGAAM)
    assert (policy, policy_source) == ("cached", settings.SETTINGS_SOURCE)
    assert (idle_min, idle_source) == (cfg.GIGAAM_IDLE_MIN, settings.CONFIG_SOURCE)


def test_an_unknown_engine_has_no_lifetime(settings_file) -> None:
    """A name that is not in the registry means the registry and the table have drifted
    apart -- a bug to see, not a default to fall back on."""
    with pytest.raises(KeyError):
        settings.effective_engine_lifetime("whisper-ng")


@pytest.mark.parametrize("policy", ["always", "cached", "per_dictation"])
def test_every_valid_gigaam_policy_round_trips(settings_file, policy) -> None:
    assert settings.set_model_override(gigaam_policy=policy)
    assert settings.effective_gigaam_policy() == (policy, settings.SETTINGS_SOURCE)


def test_a_bad_gigaam_policy_is_refused_on_the_way_in(settings_file) -> None:
    with pytest.raises(ValueError, match="gigaam_policy must be one of"):
        settings.set_model_override(gigaam_policy="sometimes")


@pytest.mark.parametrize("value", [0, -1, "30", True])
def test_a_bad_gigaam_idle_min_is_refused_on_the_way_in(settings_file, value) -> None:
    with pytest.raises(ValueError, match="gigaam_idle_min must be a positive number"):
        settings.set_model_override(gigaam_idle_min=value)


@pytest.mark.parametrize("value", ["sometimes", "", 3, None])
def test_a_bad_gigaam_policy_in_the_file_degrades_to_config(settings_file, value) -> None:
    """Read tolerantly, like every other key here: one unusable value costs that value,
    never the file."""
    settings_file.write_text(json.dumps({"gigaam_policy": value}), encoding="utf-8")
    assert settings.effective_gigaam_policy() == (cfg.GIGAAM_POLICY,
                                                  settings.CONFIG_SOURCE)


def test_saving_one_engines_lifetime_leaves_the_others_alone(settings_file) -> None:
    settings.set_model_override(model_policy="always")
    settings.set_model_override(gigaam_policy="per_dictation")
    assert settings.effective_model_policy()[0] == "always"
    assert settings.effective_gigaam_policy()[0] == "per_dictation"
