"""The command line and the autostart entry.

The autostart tests write to the real `HKCU\\...\\Run` key, because that is the thing
being tested. Whatever was there before is saved and put back, including "nothing".
"""

from __future__ import annotations

import winreg

import pytest

from pushtotalk import cli, config as cfg, service
from pushtotalk.cli import build_parser


# ------------------------------------------------------------------ parser
def _handler_name(argv: list[str]) -> str:
    args = build_parser().parse_args(argv)
    return getattr(args, "handler").__name__


@pytest.mark.parametrize(
    ("argv", "handler"),
    [
        (["run"], "_run"),
        (["start"], "_start"),
        (["stop"], "_stop"),
        (["restart"], "_restart"),
        (["status"], "_status"),
        (["autostart"], "_autostart"),
        (["autostart", "on"], "_autostart"),
        (["devices"], "_devices"),
        (["mic"], "_mic"),
        (["mic", "--reset"], "_mic"),
        (["review"], "_review"),
        (["fix"], "_fix"),
        (["fix", "ptt_20260819_120000_1"], "_fix"),
        (["fix", "--ok"], "_fix"),
        (["setup"], "_setup"),
        (["setup", "--add-to-path", "--autostart"], "_setup"),
        (["doctor"], "_doctor"),
    ],
)
def test_commands_reach_their_handler(argv: list[str], handler: str) -> None:
    assert _handler_name(argv) == handler


def test_setup_defaults_are_all_off() -> None:
    """Setup must not touch the PATH, the registry or the running state unless asked:
    it is also the repair command, run on a machine that is already configured."""
    args = build_parser().parse_args(["setup"])
    assert (args.add_to_path, args.autostart, args.elevated, args.start,
            args.skip_model) == (False, False, False, False, False)
    assert args.repo


def test_mic_defaults_to_opening_the_chooser_not_resetting() -> None:
    assert build_parser().parse_args(["mic"]).reset is False
    assert build_parser().parse_args(["mic", "--reset"]).reset is True


def test_fix_defaults_are_newest_and_not_ok() -> None:
    args = build_parser().parse_args(["fix"])
    assert args.stamp is None
    assert args.ok is False


# ------------------------------------------------------------------ `ptt fix`
@pytest.fixture
def dataset_dir(tmp_path, monkeypatch):
    """A scratch dataset/ directory -- `_fix` must never touch the real one."""
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    return tmp_path


def _make_pair(data_dir, stem: str, text: str = "hello world") -> None:
    (data_dir / f"{stem}.mp3").write_bytes(b"not really mp3")
    (data_dir / f"{stem}.txt").write_text(text + "\n", encoding="utf-8")


def test_fix_with_no_archive_at_all_is_reported_not_raised(dataset_dir) -> None:
    args = build_parser().parse_args(["fix"])
    assert cli._fix(args) == 1


def test_fix_ok_marks_the_newest_entry_correct(dataset_dir) -> None:
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_090000_1", text="first")
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="second, newest")
    args = build_parser().parse_args(["fix", "--ok"])
    assert cli._fix(args) == 0
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1")["correction"] == (
        "second, newest")
    assert archive.read_record(dataset_dir, "ptt_20260819_090000_1") is None


def test_fix_ok_with_an_explicit_stamp(dataset_dir) -> None:
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_090000_1", text="first")
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="second, newest")
    args = build_parser().parse_args(["fix", "ptt_20260819_090000_1", "--ok"])
    assert cli._fix(args) == 0
    assert archive.read_record(dataset_dir, "ptt_20260819_090000_1")["correction"] == (
        "first")


def test_fix_an_unknown_stamp_is_reported_not_raised(dataset_dir) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1")
    args = build_parser().parse_args(["fix", "does-not-exist", "--ok"])
    assert cli._fix(args) == 1


def test_fix_without_ok_seeds_fixed_txt_and_opens_it(dataset_dir, monkeypatch) -> None:
    """The editor path is the one place a `.fixed.txt` is still written: an editor needs
    a plain-text file, and the record gets the same text at the same moment so the two
    only ever differ because somebody saved an edit."""
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="needs a look")
    opened = []
    monkeypatch.setattr(cli.os, "startfile", lambda path: opened.append(path))
    args = build_parser().parse_args(["fix"])
    assert cli._fix(args) == 0
    fixed = dataset_dir / "ptt_20260819_120000_1.fixed.txt"
    assert fixed.read_text(encoding="utf-8") == "needs a look\n"
    assert opened == [str(fixed)]
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1")["correction"] == (
        "needs a look")


def test_fix_without_ok_opens_an_existing_fixed_txt_without_reseeding_it(
    dataset_dir, monkeypatch,
) -> None:
    """A previous correction must never be clobbered by running `ptt fix` again."""
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    fixed = dataset_dir / "ptt_20260819_120000_1.fixed.txt"
    fixed.write_text("already corrected\n", encoding="utf-8")
    opened = []
    monkeypatch.setattr(cli.os, "startfile", lambda path: opened.append(path))
    args = build_parser().parse_args(["fix"])
    assert cli._fix(args) == 0
    assert fixed.read_text(encoding="utf-8") == "already corrected\n"
    assert opened == [str(fixed)]


# ------------------------------------------------------------------ `ptt migrate-archive`
def test_migrate_archive_defaults_to_writing_the_real_dataset_dir() -> None:
    args = build_parser().parse_args(["migrate-archive"])
    assert args.dry_run is False
    assert args.data_dir is None


def test_migrate_archive_writes_the_records(dataset_dir, capsys) -> None:
    from pushtotalk import archive

    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    args = build_parser().parse_args(["migrate-archive"])
    assert cli._migrate_archive(args) == 0
    assert archive.read_record(dataset_dir, "ptt_20260819_120000_1") is not None
    assert "created 1 records" in capsys.readouterr().out


def test_migrate_archive_dry_run_writes_nothing(dataset_dir, capsys) -> None:
    _make_pair(dataset_dir, "ptt_20260819_120000_1", text="archived text")
    args = build_parser().parse_args(["migrate-archive", "--dry-run"])
    assert cli._migrate_archive(args) == 0
    assert not (dataset_dir / "ptt_20260819_120000_1.json").exists()
    assert "would create 1 records" in capsys.readouterr().out


def test_migrate_archive_on_a_missing_directory_is_reported_not_raised(tmp_path) -> None:
    args = build_parser().parse_args(
        ["migrate-archive", "--data-dir", str(tmp_path / "nope")])
    assert cli._migrate_archive(args) == 1


def test_bare_invocation_means_run() -> None:
    """`pythonw -m pushtotalk` is what the autostart entry runs; it must start the app."""
    args = build_parser().parse_args([])
    assert getattr(args, "handler", None) is None  # falls through to run() in main()


def test_stop_takes_force() -> None:
    assert build_parser().parse_args(["stop", "--force"]).force is True
    assert build_parser().parse_args(["stop"]).force is False


def test_autostart_rejects_nonsense() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["autostart", "maybe"])


def test_unknown_command_is_rejected() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["frobnicate"])


# ------------------------------------------------------------------ autostart
@pytest.fixture
def clean_run_key():
    """Save the Run value, hand the test a blank slate, put it back afterwards."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, service.RUN_KEY) as key:
            previous = winreg.QueryValueEx(key, service.RUN_VALUE)[0]
    except FileNotFoundError:
        previous = None
    service.autostart_disable()
    yield
    service.autostart_disable()
    if previous is not None:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, service.RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, service.RUN_VALUE, 0, winreg.REG_SZ, previous)


def test_autostart_round_trip(clean_run_key) -> None:
    assert service.autostart_status()[0] == "disabled"
    ok, _ = service.autostart_enable()
    assert ok
    assert service.autostart_status()[0] == "enabled"
    ok, _ = service.autostart_disable()
    assert ok
    assert service.autostart_status()[0] == "disabled"


def test_disabling_twice_is_reported_not_raised(clean_run_key) -> None:
    service.autostart_enable()
    assert service.autostart_disable()[0] is True
    assert service.autostart_disable()[0] is False


def test_a_value_pointing_elsewhere_is_stale_not_enabled(clean_run_key) -> None:
    """A moved venv must not read as a working autostart entry."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, service.RUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, service.RUN_VALUE, 0, winreg.REG_SZ,
                          r'"C:\Old\venv\Scripts\pythonw.exe" -m pushtotalk run')
    state, detail = service.autostart_status()
    assert state == "stale"
    assert "expected" in detail


def test_autostart_command_uses_the_windowed_interpreter() -> None:
    """A console interpreter here would flash a window at every login."""
    command = service.autostart_command()
    assert command.lower().startswith('"')
    assert "pythonw.exe" in command.lower()
    assert command.endswith("-m pushtotalk run")


def test_integrity_level_of_this_process_is_readable() -> None:
    """The elevation check degrades to "assume reachable"; make sure it is not doing
    that here, or the check would be silently useless."""
    from pushtotalk import winapi as W

    assert W.current_integrity_level() is not None
