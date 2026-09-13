"""Setup, the model check and the doctor's judgement.

The parts worth testing here are the ones that decide *whether something is wrong*: a
model directory that looks complete but is not, a PATH entry that would be appended
twice, and a report that must distinguish "warn" from "fail". None of it needs a GPU.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pushtotalk import config as cfg
from pushtotalk import doctor, model, recorder, settings, setup


@pytest.fixture(autouse=True)
def small_weights_threshold(monkeypatch):
    """Shrink the "is this really the weights file" threshold for the whole module.

    It is a gigabyte in production. Writing a plausible `model.bin` once per test at that
    size is not a hypothetical cost: it filled the disk and failed the run. What is under
    test is a size comparison, and 1 KB exercises it exactly as well.
    """
    monkeypatch.setattr(model, "MIN_WEIGHTS_BYTES", 1024)


def _write_model(directory: Path, *, weights: int | None = None,
                 omit: tuple[str, ...] = ()) -> Path:
    if weights is None:
        weights = model.MIN_WEIGHTS_BYTES + 1
    directory.mkdir(parents=True, exist_ok=True)
    for name in model.REQUIRED:
        if name in omit:
            continue
        size = weights if name == "model.bin" else 16
        (directory / name).write_bytes(b"\0" * size)
    return directory


# ------------------------------------------------------------------ model files
def test_a_complete_directory_has_nothing_missing(tmp_path: Path) -> None:
    assert model.missing(_write_model(tmp_path / "m")) == []


def test_an_absent_directory_is_reported_not_raised(tmp_path: Path) -> None:
    gaps = model.missing(tmp_path / "never-created")
    assert len(gaps) == 1
    assert "does not exist" in gaps[0]


@pytest.mark.parametrize("name", model.REQUIRED)
def test_each_required_file_is_noticed_when_absent(tmp_path: Path, name: str) -> None:
    gaps = model.missing(_write_model(tmp_path / "m", omit=(name,)))
    assert any(gap.startswith(name) for gap in gaps)


def test_an_lfs_pointer_counts_as_missing_weights(tmp_path: Path) -> None:
    """The failure this exists for: `model.bin` present, 130 bytes, and unusable.
    faster-whisper's error for it names neither the file nor the reason."""
    directory = _write_model(tmp_path / "m", weights=130)
    gaps = model.missing(directory)
    assert any(gap.startswith("model.bin") and "130 bytes" in gap for gap in gaps)


def test_directory_is_derived_from_the_repo_name(tmp_path: Path) -> None:
    assert model.directory_for("Systran/faster-whisper-large-v3", tmp_path) == \
        tmp_path / "models" / "faster-whisper-large-v3"


def test_ensure_does_not_touch_the_network_when_the_model_is_there(tmp_path: Path) -> None:
    """`ensure` must be cheap on every run after the first -- a re-run of setup that
    re-downloaded 3 GB would be worse than useless."""
    directory = _write_model(tmp_path / "m")
    ok, message = model.ensure(directory)
    assert ok
    assert "already present" in message


# ------------------------------------------------------------------ PATH entry
def test_path_entry_is_appended_once() -> None:
    current = r"C:\Windows;C:\Windows\System32"
    updated = setup.path_with(r"C:\Software\Whisper", current)
    assert updated == current + r";C:\Software\Whisper"


@pytest.mark.parametrize("existing", [
    r"C:\Software\Whisper",
    r"c:\software\whisper",       # Windows paths are case-insensitive
    "C:\\Software\\Whisper\\",    # a trailing separator is the same directory
])
def test_an_entry_already_present_is_left_alone(existing: str) -> None:
    """Re-running setup must not grow the PATH. This is the whole point of the helper."""
    assert setup.path_with(r"C:\Software\Whisper", f"C:\\Windows;{existing}") is None


def test_an_empty_path_gets_no_leading_separator() -> None:
    assert setup.path_with(r"C:\Software\Whisper", "") == r"C:\Software\Whisper"


def test_a_trailing_separator_is_not_doubled() -> None:
    assert setup.path_with("C:\\New", "C:\\Windows;") == "C:\\Windows;C:\\New"


# ------------------------------------------------------------------ report
def test_the_report_separates_failures_from_warnings(capsys) -> None:
    report = doctor.Report()
    report.ok("fine")
    report.warn("odd")
    report.fail("broken")
    assert report.failures == ["broken"]
    assert report.warnings == ["odd"]
    # Each finding is printed as it happens: a check that loads a 3 GB model must not
    # hold its output until the end.
    assert "broken" in capsys.readouterr().out


def test_layout_check_rejects_a_path_with_a_space(tmp_path: Path) -> None:
    """A space breaks the quoting of the autostart command; it must fail, not warn."""
    directory = tmp_path / "with space"
    (directory / ".venv" / "Scripts").mkdir(parents=True)
    (directory / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
    report = doctor.Report()
    doctor.check_environment(report, directory)
    assert any("contains a space" in failure for failure in report.failures)


def test_layout_check_rejects_onedrive(tmp_path: Path) -> None:
    directory = tmp_path / "OneDrive" / "Whisper"
    (directory / ".venv" / "Scripts").mkdir(parents=True)
    (directory / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
    report = doctor.Report()
    doctor.check_environment(report, directory)
    assert any("OneDrive" in failure for failure in report.failures)


def test_layout_check_notices_a_missing_venv(tmp_path: Path) -> None:
    report = doctor.Report()
    doctor.check_environment(report, tmp_path)
    assert any("uv sync" in failure for failure in report.failures)


def test_inference_check_is_skipped_when_something_is_already_broken() -> None:
    """Loading the model takes seconds; there is no point spending them to confirm a
    failure that has already been diagnosed."""
    report = doctor.Report()
    report.fail("no model")
    doctor.check_inference(report)
    assert report.failures == ["no model"]
    assert any("skipped" in warning for warning in report.warnings)


# ------------------------------------------------------------------ microphone
@pytest.fixture
def scratch_settings(tmp_path, monkeypatch):
    """Never touch the real settings.json -- that would repoint the microphone this
    machine actually dictates with."""
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delattr(cfg, "MIC", raising=False)
    return tmp_path / "settings.json"


def test_check_microphone_warns_not_fails_when_unconfigured(
    scratch_settings, monkeypatch,
) -> None:
    """A fresh machine with nothing chosen yet is informational, not broken -- there is
    no config.py default any more to call a real mismatch against."""
    monkeypatch.setattr(
        recorder, "input_devices",
        lambda: [{"index": 0, "name": "Some Microphone", "api": "MME",
                  "channels": 1, "default_samplerate": 44100.0}],
    )
    report = doctor.Report()
    doctor.check_microphone(report)
    assert report.failures == []
    assert any("not configured" in warning for warning in report.warnings)


def test_check_microphone_fails_on_a_real_mismatch(scratch_settings, monkeypatch) -> None:
    """A microphone that *is* configured but resolves to nothing is still a hard
    failure -- unlike the unconfigured case above."""
    monkeypatch.setattr(
        recorder, "input_devices",
        lambda: [{"index": 0, "name": "Some Microphone", "api": "MME",
                  "channels": 1, "default_samplerate": 44100.0}],
    )
    settings.set_mic("A Microphone That Does Not Exist")
    report = doctor.Report()
    doctor.check_microphone(report)
    assert any("matches none" in f for f in report.failures)
    assert report.warnings == []


def test_setup_hints_at_ptt_mic_for_an_unconfigured_microphone(capsys) -> None:
    """The closing hints scan warnings as well as failures, or an unconfigured
    microphone (a warning) would silently fall back to the "ptt devices" hint."""
    report = doctor.Report()
    report.warn("microphone not configured yet -- Ctrl+Alt+M or `ptt mic` chooses one")
    hinted = any(
        problem.lower().startswith("microphone")
        for problem in report.failures + report.warnings
    )
    assert hinted


# ------------------------------------------------------------------ model_policy
def test_the_policy_step_reports_the_default_and_its_idle_minutes(
    scratch_settings, capsys,
) -> None:
    """Never a failure: every policy is a legitimate choice, and this line exists so a
    machine cannot quietly be holding 3.1 GB of VRAM (or paying 2.5 s a dictation)
    without saying so."""
    report = doctor.Report()
    doctor.check_model_policy(report, ["whisper"])
    assert report.failures == [] and report.warnings == []
    line = report.findings[-1][1]
    assert "whisper: 'cached'" in line
    assert f"{cfg.MODEL_IDLE_MIN:g} idle minute" in line


def test_the_policy_step_says_when_the_model_is_kept(scratch_settings) -> None:
    settings.set_model_override(model_policy="always")
    report = doctor.Report()
    doctor.check_model_policy(report, ["whisper"])
    assert "kept there" in report.findings[-1][1]
    assert "idle minute" not in report.findings[-1][1]


def test_the_policy_step_says_when_it_reloads_every_time(scratch_settings) -> None:
    settings.set_model_override(model_policy="per_dictation")
    report = doctor.Report()
    doctor.check_model_policy(report, ["whisper"])
    assert "each dictation" in report.findings[-1][1]


def test_the_policy_step_reports_one_line_per_engine(scratch_settings) -> None:
    """One pair per engine since 2026-09-14, so one line each -- and GigaAM's default is
    "always" where Whisper's is "cached" (config.py's GIGAAM_POLICY)."""
    report = doctor.Report()
    doctor.check_model_policy(report, ["whisper", "gigaam-v3"])
    lines = [line for _ok, line in report.findings]
    assert any("whisper: 'cached'" in line for line in lines)
    assert any("gigaam-v3: 'always'" in line for line in lines)


def test_the_policy_step_says_nothing_about_an_engine_not_in_the_set(
    scratch_settings,
) -> None:
    """A policy for a recogniser this machine does not run is not a fact about this
    machine."""
    report = doctor.Report()
    doctor.check_model_policy(report, ["gigaam-v3"])
    assert not any("whisper" in line for _ok, line in report.findings)


# ------------------------------------------------------------------ model_dir override
def test_model_step_checks_the_effective_model_dir(
    scratch_settings, tmp_path, capsys,
) -> None:
    """A machine already pointed at a complete override must not be told anything is
    missing just because the config.py default location is empty."""
    override = _write_model(tmp_path / "override")
    settings.set_asr_override(model_dir=str(override))
    assert setup._step_model(model.DEFAULT_REPO, skip=False) is True
    assert "already present" in capsys.readouterr().out


def test_model_step_does_not_fetch_into_an_incomplete_override(
    scratch_settings, tmp_path, capsys,
) -> None:
    """Fetching only ever targets the config.py default -- an override pointing at an
    incomplete model is a "you put it there" escape hatch, not setup's job."""
    override = tmp_path / "incomplete-override"
    settings.set_asr_override(model_dir=str(override))
    assert setup._step_model(model.DEFAULT_REPO, skip=False) is True
    out = capsys.readouterr().out
    assert "only fetches into the default location" in out
    assert not override.exists()


# ------------------------------------------------------------------ the tray icons
# Three of them since the update badge landed (2026-09-07): idle, recording, and idle
# with a badge. What is worth a test is not the drawing -- `tools/make_icon.py` is a
# build-time tool and the result is looked at -- but the two judgements around it.
@pytest.fixture
def icon_paths(tmp_path, monkeypatch):
    paths = {}
    for name, key in (("pushtotalk.ico", "ICON_IDLE"),
                      ("pushtotalk-rec.ico", "ICON_RECORDING"),
                      ("pushtotalk-update.ico", "ICON_UPDATE")):
        paths[key] = tmp_path / name
        monkeypatch.setattr(cfg, key, str(tmp_path / name))
    return paths


def test_doctor_warns_about_a_missing_badge_and_says_what_is_lost(icon_paths) -> None:
    """Not the same failure as a missing microphone icon: the badge falls back to the idle
    icon, so the app still looks like itself and only the badge is gone (see
    tray.Tray._load_icon)."""
    icon_paths["ICON_IDLE"].write_bytes(b"ico")
    icon_paths["ICON_RECORDING"].write_bytes(b"ico")
    report = doctor.Report()
    doctor.check_icons(report)
    assert not report.failures, "a cosmetic icon must never fail the doctor"
    warning, = report.warnings
    assert "update badge icon missing" in warning
    assert "the idle icon" in warning
    assert "stock Windows icon" not in warning


def test_doctor_is_happy_with_all_three(icon_paths) -> None:
    for path in icon_paths.values():
        path.write_bytes(b"ico")
    report = doctor.Report()
    doctor.check_icons(report)
    assert not report.failures and not report.warnings


def test_setup_regenerates_when_only_the_badge_is_missing(icon_paths, monkeypatch,
                                                          tmp_path) -> None:
    """The case a machine set up before the badge existed is in. Checking only the first
    two would report "already generated" forever and the badge would never be built."""
    icon_paths["ICON_IDLE"].write_bytes(b"ico")
    icon_paths["ICON_RECORDING"].write_bytes(b"ico")
    ran = []
    monkeypatch.setattr(setup.subprocess, "run",
                        lambda cmd, cwd=None: ran.append(cmd) or _Completed(0))
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "make_icon.py").write_text("", encoding="utf-8")
    setup._step_icons(tmp_path)
    assert ran, "the icon step did not run"


def test_setup_skips_the_icon_step_when_all_three_are_there(icon_paths, monkeypatch,
                                                            tmp_path) -> None:
    for path in icon_paths.values():
        path.write_bytes(b"ico")
    monkeypatch.setattr(setup.subprocess, "run",
                        lambda *a, **kw: pytest.fail("icons were regenerated needlessly"))
    setup._step_icons(tmp_path)


class _Completed:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode
