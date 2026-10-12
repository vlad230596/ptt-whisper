"""The command line and the autostart entry.

The autostart tests write to the real `HKCU\\...\\Run` key, because that is the thing
being tested. Whatever was there before is saved and put back, including "nothing".
"""

from __future__ import annotations

import winreg
from dataclasses import replace
from pathlib import Path

import pytest

from pushtotalk import cli, config as cfg, service, settings, updater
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
        (["recover"], "_recover"),
        (["recover", "--list"], "_recover"),
        (["recover", "ptt_20260909_091926_1"], "_recover"),
        (["setup"], "_setup"),
        (["setup", "--add-to-path", "--autostart"], "_setup"),
        (["doctor"], "_doctor"),
        (["update"], "_update"),
        (["update", "--check"], "_update"),
    ],
)
def test_commands_reach_their_handler(argv: list[str], handler: str) -> None:
    assert _handler_name(argv) == handler


# ------------------------------------------------------------------ ptt recover
# The other end of App._keep_failed_capture: a dictation that could not be transcribed
# leaves its exact float32 capture in cfg.FAILED_CAPTURE_DIR, and this is how the text is
# got back out of it. A console command rather than something in the review window
# because that window browses `dataset/`, and a dictation with no transcript has no
# dataset entry to browse -- which is the whole reason its audio needed rescuing.
@pytest.fixture
def failed_captures(tmp_path, monkeypatch):
    from pushtotalk import archive

    import numpy as np

    directory = tmp_path / "failed_captures"
    monkeypatch.setattr(cfg, "FAILED_CAPTURE_DIR", str(directory))
    for stem in ("ptt_20260909_091000_1", "ptt_20260909_091926_2"):
        archive.write_raw_capture(directory, stem, np.ones(cfg.SAMPLE_RATE, np.float32),
                                  cfg.SAMPLE_RATE, keep=5)
    return directory


def _recover(argv: list[str]) -> int:
    return cli._recover(build_parser().parse_args(argv))


def test_recover_says_so_when_nothing_was_kept(tmp_path, monkeypatch, capsys) -> None:
    """The normal state of that directory on a machine where every dictation has worked.
    Non-zero, because somebody typed this expecting to get something back."""
    monkeypatch.setattr(cfg, "FAILED_CAPTURE_DIR", str(tmp_path / "never"))
    assert _recover(["recover"]) == 1
    assert "no kept audio" in capsys.readouterr().out


def test_recover_list_names_what_is_there_and_decodes_nothing(
        failed_captures, monkeypatch, capsys) -> None:
    """Newest first, and with a length, because the audio is keyed by a stem and
    remembering one from a banner that has gone is not something to require."""
    from pushtotalk import asr

    monkeypatch.setattr(asr, "Engine", lambda: pytest.fail("--list must not decode"))
    assert _recover(["recover", "--list"]) == 0
    out = capsys.readouterr().out
    assert out.index("ptt_20260909_091926_2") < out.index("ptt_20260909_091000_1")
    assert "~1s" in out


def test_recover_decodes_the_newest_by_default_and_copies_it(
        failed_captures, monkeypatch, capsys) -> None:
    """A fresh engine of its own, deliberately: the failure this exists for is a CUDA
    context destroyed in *another* process, so borrowing a running instance's model the
    way the review window does would be asking the one process that cannot decode
    anything."""
    from pushtotalk import asr, paste

    decoded: list = []
    copied: list = []

    class _Engine:
        def load(self) -> float:
            return 0.0

        def transcribe(self, audio):
            decoded.append(len(audio))
            return ["the words that were nearly lost"]

    monkeypatch.setattr(asr, "Engine", _Engine)
    monkeypatch.setattr(paste, "set_text", lambda text: copied.append(text))

    assert _recover(["recover"]) == 0
    assert decoded == [cfg.SAMPLE_RATE]
    assert copied == ["the words that were nearly lost"]
    out = capsys.readouterr().out
    assert "ptt_20260909_091926_2" in out
    assert "the words that were nearly lost" in out


def test_recover_can_be_pointed_at_a_named_stem(
        failed_captures, monkeypatch, capsys) -> None:
    from pushtotalk import asr, paste

    class _Engine:
        def load(self) -> float:
            return 0.0

        def transcribe(self, audio):
            return ["older one"]

    monkeypatch.setattr(asr, "Engine", _Engine)
    monkeypatch.setattr(paste, "set_text", lambda text: None)

    assert _recover(["recover", "ptt_20260909_091000_1"]) == 0
    assert "ptt_20260909_091000_1" in capsys.readouterr().out
    assert _recover(["recover", "ptt_20260101_000000_9"]) == 1


def test_recover_still_prints_the_text_when_the_clipboard_refuses(
        failed_captures, monkeypatch, capsys) -> None:
    """The text is the deliverable and it is already on stdout by then. A clipboard
    another application is holding open must not turn a successful recovery into a
    failure."""
    from pushtotalk import asr, paste

    class _Engine:
        def load(self) -> float:
            return 0.0

        def transcribe(self, audio):
            return ["recovered anyway"]

    monkeypatch.setattr(asr, "Engine", _Engine)
    monkeypatch.setattr(paste, "set_text",
                        lambda text: (_ for _ in ()).throw(paste.ClipboardBusy("busy")))

    assert _recover(["recover"]) == 0
    out = capsys.readouterr().out
    assert "recovered anyway" in out
    assert "could not reach the clipboard" in out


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
    assert command.endswith("-m pushtotalk run --hide-console")


def test_autostart_command_asks_the_app_to_hide_its_own_console() -> None:
    """Neither the Run key nor the logon task can pass CREATE_NO_WINDOW, and the venv's
    pythonw.exe is a console-subsystem trampoline under uv, so the shell hands it a real
    console window. `--hide-console` is the only thing standing between that and a
    console sitting on screen from login until quit."""
    assert "--hide-console" in service.autostart_command()


# The document `schtasks /sc onlogon` produced on 2026-09-23 -- the task that was
# terminated after 72 h -- trimmed to the parts the check reads.
_DEFAULTS_TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Settings>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>"D:\\Git\\ptt-whisper\\.venv\\Scripts\\pythonw.exe"</Command>
      <Arguments>-m pushtotalk run --hide-console</Arguments>
    </Exec>
  </Actions>
</Task>
"""
_EXE = r"D:\Git\ptt-whisper\.venv\Scripts\pythonw.exe"


def test_the_task_we_register_has_no_time_limit_and_ignores_batteries() -> None:
    """The default ExecutionTimeLimit is 72 h and Task Scheduler kills the app then."""
    xml = service.task_xml(_EXE, service.AUTOSTART_ARGS, elevated=True, user="D\\u")
    assert "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in xml
    assert "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>" in xml
    assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in xml
    assert "<RunLevel>HighestAvailable</RunLevel>" in xml
    assert service.task_problems(xml, _EXE, service.AUTOSTART_ARGS) == []


def test_the_unelevated_task_differs_only_in_run_level() -> None:
    xml = service.task_xml(_EXE, service.AUTOSTART_ARGS, elevated=False, user="u")
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml
    assert service.task_problems(xml, _EXE, service.AUTOSTART_ARGS) == []


def test_a_task_with_the_schtasks_defaults_is_stale() -> None:
    """Absent ExecutionTimeLimit means 72 h, and it has to be reported as such."""
    problems = service.task_problems(_DEFAULTS_TASK, _EXE, service.AUTOSTART_ARGS)
    assert any("72 hours" in p for p in problems)
    assert any("StopIfGoingOnBatteries" in p for p in problems)
    assert any("DisallowStartIfOnBatteries" in p for p in problems)
    assert not any("it runs" in p for p in problems)  # the command itself is right


def test_a_task_pointing_elsewhere_is_stale() -> None:
    xml = service.task_xml(r"C:\Old\pythonw.exe", service.AUTOSTART_ARGS,
                           elevated=True, user="u")
    assert service.task_problems(xml, _EXE, service.AUTOSTART_ARGS) == [
        f"it runs {'C:\\Old\\pythonw.exe'!r} {service.AUTOSTART_ARGS!r}"]


def test_an_unreadable_task_definition_is_reported_not_raised() -> None:
    assert service.task_problems("<Task", _EXE, service.AUTOSTART_ARGS)


def test_task_xml_escapes_what_it_embeds() -> None:
    xml = service.task_xml(r"C:\A&B\pythonw.exe", service.AUTOSTART_ARGS,
                           elevated=True, user="u")
    assert "A&amp;B" in xml
    assert service.task_problems(xml, r"C:\A&B\pythonw.exe", service.AUTOSTART_ARGS) == []


def test_task_status_reads_the_registered_definition(monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(service, "pythonw", lambda: service.Path(_EXE))
    monkeypatch.setattr(service, "_schtasks", lambda *a: subprocess.CompletedProcess(
        a, 0, stdout=_DEFAULTS_TASK, stderr=""))
    state, detail = service.autostart_task_status()
    assert state == "stale"
    assert "72 hours" in detail and "autostart on --elevated" in detail


def test_task_enable_registers_the_xml_document(monkeypatch) -> None:
    import subprocess

    seen = {}

    def fake(*args):
        path = args[args.index("/xml") + 1]
        with open(path, encoding="utf-16") as f:
            seen["xml"] = f.read()
        seen["args"] = args
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(service, "_schtasks", fake)
    ok, _ = service.autostart_task_enable()
    assert ok
    assert "/sc" not in seen["args"] and "/f" in seen["args"]
    assert "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in seen["xml"]


def test_integrity_level_of_this_process_is_readable() -> None:
    """The elevation check degrades to "assume reachable"; make sure it is not doing
    that here, or the check would be silently useless."""
    from pushtotalk import winapi as W

    assert W.current_integrity_level() is not None


# ------------------------------------------------------------------ the stray console
# Root cause, measured on this machine rather than reasoned about: under uv the venv's
# `pythonw.exe` is a *console-subsystem* trampoline (PE subsystem byte 3, not 2) that
# re-execs the base `python.exe` -- also the console one. Creation flags are not
# inherited, so with `DETACHED_PROCESS` the trampoline has no console to hand down and
# Windows allocates the grandchild a fresh one, complete with a window that sits there
# for the life of the app. Spawning it four ways and counting new `ConsoleWindowClass`
# windows: `DETACHED_PROCESS | CREATE_NO_WINDOW` -> one visible console;
# `CREATE_NO_WINDOW` alone -> none.
def test_the_restart_process_is_separate_and_gets_no_console(monkeypatch) -> None:
    """The tray menu's Restart, added 2026-09-09 for a process whose CUDA context the
    machine's sleep destroyed. A separate process for the same mechanical reason
    `updater.spawn_apply` is one -- the first thing `restart()` does is `stop()`, and the
    instance cannot wait for its own death and then start a replacement.

    Unlike the updater it gets **no** console: it is one `stop()` and one `start()`, both
    of which already log, so there is nothing for a window to show. And unlike the updater
    it does not touch `.venv`, so it uses the venv's own `pythonw()` rather than the base
    interpreter. `DETACHED_PROCESS` asserted absent by value, for the reason the comment
    above this block gives."""
    seen: dict = {}

    def spawn(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return object()

    ok, message = service.spawn_restart(spawn=spawn)
    assert ok and message
    assert seen["argv"] == [str(service.pythonw()), "-m", "pushtotalk", "restart"]
    assert seen["kwargs"]["creationflags"] == service.CREATE_NO_WINDOW
    assert not seen["kwargs"]["creationflags"] & service.DETACHED_PROCESS
    assert Path(seen["kwargs"]["cwd"]) == service.PROJECT_ROOT


def test_a_restart_spawn_that_fails_is_reported_not_raised() -> None:
    """It is called from the worker thread's action loop, where an exception would become
    a generic "action failed" banner instead of a sentence about restarting."""
    def spawn(argv, **kwargs):
        raise OSError("the interpreter is gone")

    ok, message = service.spawn_restart(spawn=spawn)
    assert not ok and "the interpreter is gone" in message


def test_hide_own_console_is_a_no_op_with_no_console(monkeypatch) -> None:
    """`ptt run --hide-console` typed into a real console must not misfire, and a
    process with no console at all must not crash on a null HWND."""
    monkeypatch.setattr(cli, "_hide_own_console", cli._hide_own_console)
    from pushtotalk import winapi as W

    monkeypatch.setattr(W, "GetConsoleWindow", lambda: 0)
    assert cli._hide_own_console() is False


def test_hide_own_console_hides_the_window_it_finds(monkeypatch) -> None:
    from pushtotalk import winapi as W

    calls = []
    monkeypatch.setattr(W, "GetConsoleWindow", lambda: 4242)
    monkeypatch.setattr(W, "ShowWindow", lambda hwnd, cmd: calls.append((hwnd, cmd)) or 1)
    assert cli._hide_own_console() is True
    assert calls == [(4242, W.SW_HIDE)]


def test_run_hides_the_console_only_when_asked(monkeypatch) -> None:
    """The flag is the whole discriminator, on purpose. The heuristics do not work:
    stdout `isatty()` is true in the bad case (the trampoline re-execs with the new
    console's handles, losing the parent's DEVNULL), and the attached-process count is 2
    both there and for an honest `ptt run` in cmd."""
    hidden = []
    monkeypatch.setattr(cli, "_hide_own_console", lambda: hidden.append(True))
    monkeypatch.setitem(__import__("sys").modules, "pushtotalk.app",
                        type("m", (), {"main": staticmethod(lambda: 0)}))

    parser = build_parser()
    cli._run(parser.parse_args(["run"]))
    assert hidden == []
    cli._run(parser.parse_args(["run", "--hide-console"]))
    assert hidden == [True]


def test_run_takes_the_flag_and_bare_run_still_parses() -> None:
    assert build_parser().parse_args(["run"]).hide_console is False
    assert build_parser().parse_args(["run", "--hide-console"]).hide_console is True


# ------------------------------------------------------------------ which build is up
def test_version_flag_prints_the_resolved_build(capsys) -> None:
    """Lazy on purpose: argparse's stock version action wants the string when the parser
    is built, which would make every `ptt stop` pay for a `git describe`."""
    from pushtotalk import version

    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == version.describe().line()


def test_instance_build_reads_what_the_running_instance_published() -> None:
    """The tray window's text is the channel -- no PID file, no IPC. See tray.Tray."""
    assert service.instance_build(0) == ""


def test_instance_build_treats_an_older_instance_as_unknown(monkeypatch) -> None:
    """An instance started before this existed has the class name in its window text.
    Reporting that as a version would be worse than admitting it is not known."""
    from pushtotalk import winapi as W
    from pushtotalk.tray import CLASS_NAME

    def fake_text(hwnd, buffer, size):
        buffer.value = CLASS_NAME
        return len(CLASS_NAME)

    monkeypatch.setattr(W, "GetWindowTextW", fake_text)
    assert service.instance_build(1234) == ""


def test_instance_build_returns_a_published_build(monkeypatch) -> None:
    from pushtotalk import winapi as W

    def fake_text(hwnd, buffer, size):
        buffer.value = "PushToTalk v1.2.3 (2026-08-29 12:07)"
        return 36

    monkeypatch.setattr(W, "GetWindowTextW", fake_text)
    assert service.instance_build(1234) == "PushToTalk v1.2.3 (2026-08-29 12:07)"


def test_status_separates_the_running_build_from_this_checkout(monkeypatch) -> None:
    """The two differ exactly when it matters -- an instance left running from before
    the last edit -- so one line cannot stand for both."""
    monkeypatch.setattr(service, "find_instance", lambda: 0)
    report = service.status()
    assert "this checkout:" in report
    assert "running: no" in report
    # Nothing running, nothing to be old: no start line rather than an invented one.
    assert "started:" not in report


def test_status_reports_how_long_the_instance_has_been_up(monkeypatch) -> None:
    """The question the build line cannot answer: five minutes ago, or three hours? The
    commit date is identical across every restart of the same commit."""
    import time

    monkeypatch.setattr(service, "find_instance", lambda: 4242)
    monkeypatch.setattr(service, "pid_of", lambda hwnd: 1234)
    monkeypatch.setattr(service, "reachable", lambda pid: (True, ""))
    monkeypatch.setattr(service, "instance_build", lambda hwnd: "PushToTalk v1.2.3")
    monkeypatch.setattr(service.W, "process_start_time",
                        lambda pid: time.time() - 11520)
    report = service.status()
    assert "running 3h 12m" in report
    assert "started: " in report


def test_instance_started_asks_windows_not_the_instance(monkeypatch) -> None:
    """Off the process creation time, so it is right for an instance started by a build
    that predates all of this -- exactly the instance whose age you want to know."""
    monkeypatch.setattr(service, "pid_of", lambda hwnd: 1234)
    monkeypatch.setattr(service.W, "process_start_time", lambda pid: 1.5)
    assert service.instance_started(4242) == 1.5
    assert service.instance_started(0) is None


def test_status_survives_a_process_that_will_not_be_opened(monkeypatch) -> None:
    """An elevated instance seen from an ordinary prompt: the rest of the report is
    still worth printing."""
    monkeypatch.setattr(service, "find_instance", lambda: 4242)
    monkeypatch.setattr(service, "pid_of", lambda hwnd: 1234)
    monkeypatch.setattr(service, "reachable", lambda pid: (True, ""))
    monkeypatch.setattr(service, "instance_build", lambda hwnd: "")
    monkeypatch.setattr(service.W, "process_start_time", lambda pid: None)
    report = service.status()
    assert "started:" not in report
    assert "running: yes" in report


# ------------------------------------------------------------------ ptt update
@pytest.fixture
def update_env(tmp_path, monkeypatch):
    """A scratch state file, settings file and update log, and no way out to the network
    or to real git: `ptt update` writes the state file for real, and the suite must not
    disturb what the running instance last learnt, fetch into the owner's `.git`, or burn
    a rate limit shared with the whole IP."""
    monkeypatch.setattr(cfg, "UPDATE_STATE_FILE", str(tmp_path / "update_state.json"))
    monkeypatch.setattr(cfg, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(cfg, "UPDATE_LOG_FILE", str(tmp_path / "update.log"))
    monkeypatch.setattr(updater, "run_git",
                        lambda *a, **kw: pytest.fail("ptt update ran real git"))
    monkeypatch.setattr(updater, "latest_release",
                        lambda *a, **kw: pytest.fail("ptt update opened a socket"))
    return tmp_path


@pytest.fixture
def checkout(update_env, monkeypatch):
    """The normal case: a git checkout, with `git_state` and `fetch` standing in for git.

    Those two are `updater`'s only impure entry points on this path, so replacing exactly
    them lets the real `check()` run -- dispatch, state file, comparison and all.
    """
    root = update_env / "checkout"
    (root / ".git").mkdir(parents=True)
    monkeypatch.setattr(updater, "PROJECT_ROOT", root)
    state = updater.GitState(repo=True, branch="main", upstream="origin/main")
    holder = {"state": state, "fetches": 0}

    def fetch(root=None):
        holder["fetches"] += 1
        return True, ""

    monkeypatch.setattr(updater, "fetch", fetch)
    monkeypatch.setattr(updater, "git_state", lambda root=None: holder["state"])
    return holder


@pytest.fixture
def release_install(update_env, monkeypatch):
    """The other case: an unpacked release zip, no `.git`, so the API is the only source."""
    root = update_env / "install"
    root.mkdir()
    monkeypatch.setattr(updater, "PROJECT_ROOT", root)
    return root


def _serve(monkeypatch, release):
    monkeypatch.setattr(updater, "latest_release", lambda *a, **kw: release)


def _behind(holder, count: int = 3):
    holder["state"] = replace(holder["state"], behind=count, upstream_oid="1a2b3c4")


def test_update_reaches_its_handler() -> None:
    assert _handler_name(["update"]) == "_update"
    assert _handler_name(["update", "--check"]) == "_update"
    assert _handler_name(["update", "--apply"]) == "_update"


def test_check_is_a_flag_and_apply_joined_it() -> None:
    """`--check` was spelled out rather than left implicit precisely so that `--apply`
    could be added beside it without `ptt update` ever having silently meant "install
    it". It has been, and a bare `ptt update` still checks."""
    assert build_parser().parse_args(["update"]).check is False
    assert build_parser().parse_args(["update"]).apply is False
    assert build_parser().parse_args(["update", "--check"]).check is True
    assert build_parser().parse_args(["update", "--apply"]).apply is True
    assert build_parser().parse_args(["update", "--apply", "--pause"]).pause is True


# ------------------------------------------------------ the check, on a git checkout
def test_a_check_on_a_checkout_counts_commits_and_asks_no_api(checkout, capsys) -> None:
    _behind(checkout, 3)
    assert cli.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "PushToTalk" in out                                  # this build
    assert "main tracking origin/main" in out
    assert "3 behind, 0 ahead" in out
    assert "verdict: available: 3 commits behind origin/main" in out
    assert cfg.UPDATE_REPO in out
    assert checkout["fetches"] == 1, "a check fetches; that is the network half"


def test_a_check_prints_the_release_wording_only_with_no_dot_git(release_install,
                                                                  monkeypatch,
                                                                  capsys) -> None:
    _serve(monkeypatch, updater.Release("v99.0.0", "https://example/v99",
                                        "2026-09-01T10:00:00Z"))
    assert cli.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "latest release = v99.0.0" in out
    assert "published 2026-09-01T10:00:00Z" in out
    assert "commits =" not in out


@pytest.mark.parametrize(("ahead", "behind", "expected"), [
    (0, 0, "current"),
    (0, 3, "available"),
    (2, 0, "ahead"),
    (2, 3, "diverged"),
])
def test_a_check_exits_zero_for_every_answer(checkout, ahead, behind,
                                             expected) -> None:
    """Nothing failed in any of them. A non-zero exit would make this unusable in the one
    place a script would want it, and would report a development machine's own normal
    state as an error."""
    checkout["state"] = replace(checkout["state"], ahead=ahead, behind=behind)
    assert cli.main(["update", "--check"]) == 0


def test_a_check_exits_zero_when_the_remote_cannot_be_reached(checkout, monkeypatch,
                                                               capsys) -> None:
    """An offline machine, a VPN that is not up, a proxy eating the connection: reported
    as a sentence, and the counts still come off the local repository."""
    monkeypatch.setattr(updater, "fetch",
                        lambda root=None: (False, "could not resolve host"))
    assert cli.main(["update", "--check"]) == 0
    assert "verdict: current" in capsys.readouterr().out


def test_a_check_exits_zero_with_no_dot_git_and_no_releases(release_install, monkeypatch,
                                                             capsys) -> None:
    """The state this repository is in today for such an install: no releases at all, so
    "unknown" is correct and is not a failure."""
    _serve(monkeypatch, None)
    assert cli.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "none published" in out and "unknown" in out


def test_a_check_reports_where_the_setting_came_from(checkout, capsys) -> None:
    """Same rule as every other setting this project prints: the value *and* which file
    it came from, so "why is it not checking" is one line rather than a guess between two
    files."""
    settings.set_update_override(update_check=False, update_check_hours=12)
    cli.main(["update", "--check"])
    out = capsys.readouterr().out
    assert "update check = False (from settings.json)" in out
    assert "every 12h (from settings.json)" in out


def test_a_check_still_runs_when_the_setting_is_off(checkout, capsys) -> None:
    """The setting governs the *background* watchdog. Typing the command is an explicit
    request, and refusing it would be answering a question nobody asked."""
    _behind(checkout, 2)
    settings.set_update_override(update_check=False)
    assert cli.main(["update", "--check"]) == 0
    assert "2 commits behind" in capsys.readouterr().out


def test_a_check_records_that_it_fetched(checkout) -> None:
    """Only the timestamp: the counts are read out of `.git` every time instead, so there
    is no second copy of them that could disagree with the repository."""
    cli.main(["update", "--check"])
    saved = updater.read_state()
    assert saved.checked_at > 0
    assert saved.tag == ""


def test_a_bare_update_says_how_to_apply_it(checkout, capsys) -> None:
    _behind(checkout, 3)
    assert cli.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "3 commits behind" in out
    assert "ptt update --apply" in out


def test_a_bare_update_with_nothing_to_pull_still_says_what_the_command_does(
        checkout, capsys) -> None:
    assert cli.main(["update"]) == 0
    assert "ptt update --apply" in capsys.readouterr().out


def test_a_bare_update_on_an_install_that_cannot_update_itself_says_so(
        release_install, monkeypatch, capsys) -> None:
    # The build has to be pinned to a *tagged* one here: this checkout has no tag
    # reachable, so the comparison would answer "unknown" and there would be no news to
    # be unable to act on.
    class _Tagged:
        def short(self):
            return "v1.0.0"

    monkeypatch.setattr(updater, "describe", lambda: _Tagged())
    _serve(monkeypatch, updater.Release("v99.0.0"))
    assert cli.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "cannot update itself" in out
    assert updater.releases_page() in out


# ------------------------------------------------------------------ --apply
@pytest.fixture
def applying(update_env, monkeypatch):
    """`updater.apply` replaced by a recorder. The real one stops the running instance and
    changes the working tree, which no test may do -- its own behaviour is covered against
    fakes in tests/test_updater.py, and what is tested here is the exit code, the printing
    and the log."""
    calls: list[dict] = []

    def fake_apply(**kwargs):
        calls.append(kwargs)
        report = kwargs.get("report")
        outcome = fake_apply.outcome
        if report is not None:
            for line in outcome.lines:
                report(line)
        return outcome

    fake_apply.outcome = updater.Outcome(True, "updated and restarted",
                                         lines=("pulling", "updated and restarted"))
    monkeypatch.setattr(updater, "apply", fake_apply)
    return fake_apply, calls


def _no_sleep(monkeypatch) -> list[float]:
    """`_linger` imports `time` inside itself, so the real module is the seam. Recording
    the sleep rather than letting it happen keeps the suite six seconds shorter."""
    import time as time_module

    slept: list[float] = []
    monkeypatch.setattr(time_module, "sleep", slept.append)
    return slept


def test_apply_exits_zero_and_prints_the_transcript(applying, capsys) -> None:
    _fake, calls = applying
    assert cli.main(["update", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "updated and restarted" in out
    assert len(calls) == 1


def test_apply_exits_non_zero_when_it_refuses(applying, capsys) -> None:
    """The opposite rule to `--check`, and the right one: a refusal is the answer to an
    action somebody asked for, so a caller has to be able to tell."""
    fake, _calls = applying
    reason = "the working tree has uncommitted changes -- commit or stash them first"
    fake.outcome = updater.Outcome(False, reason, (reason,),
                                   lines=(f"cannot update: {reason}",))
    assert cli.main(["update", "--apply"]) == 1
    out = capsys.readouterr().out
    assert "uncommitted changes" in out
    assert "update failed" in out


def test_apply_writes_everything_it_printed_to_the_update_log(applying,
                                                               update_env) -> None:
    """Per line rather than at the end, so a transcript survives a process that dies
    inside `uv sync` -- and in its own file, because the app that owns pushtotalk.log's
    rotating handler is still running when this starts."""
    cli.main(["update", "--apply"])
    written = (update_env / "update.log").read_text(encoding="utf-8")
    assert "updated and restarted" in written
    assert "PushToTalk" in written, "the build it ran as is the first line"


def test_apply_does_not_pause_without_being_asked(applying, monkeypatch) -> None:
    """The same command typed into an existing console must not stop to wait for Enter --
    a flag, not a guess, the same reasoning as `run --hide-console`."""
    monkeypatch.setattr("builtins.input",
                        lambda *a: pytest.fail("it waited for Enter"))
    slept = _no_sleep(monkeypatch)
    fake, _calls = applying
    fake.outcome = updater.Outcome(False, "no", ("no",), lines=("cannot update: no",))
    assert cli.main(["update", "--apply"]) == 1
    assert slept == []


def test_a_failed_apply_with_pause_waits_to_be_read(applying, monkeypatch) -> None:
    """A failure nobody saw is exactly what the console this spawns exists to prevent."""
    waited = []
    monkeypatch.setattr("builtins.input", lambda *a: waited.append(a))
    fake, _calls = applying
    fake.outcome = updater.Outcome(False, "no", ("no",), lines=("cannot update: no",))
    assert cli.main(["update", "--apply", "--pause"]) == 1
    assert waited


def test_a_successful_apply_with_pause_lingers_and_closes(applying,
                                                           monkeypatch) -> None:
    slept = _no_sleep(monkeypatch)
    monkeypatch.setattr("builtins.input",
                        lambda *a: pytest.fail("success must not wait for Enter"))
    assert cli.main(["update", "--apply", "--pause"]) == 0
    assert slept == [cfg.UPDATE_CONSOLE_LINGER_SEC]


def test_no_usable_stdin_sleeps_instead_of_raising(applying, monkeypatch) -> None:
    """Spawned with stdin redirected somehow: a long sleep is still better than a window
    that vanishes with the failure in it."""
    slept = _no_sleep(monkeypatch)

    def no_stdin(*args):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_stdin)
    fake, _calls = applying
    fake.outcome = updater.Outcome(False, "no", ("no",), lines=())
    assert cli.main(["update", "--apply", "--pause"]) == 1
    assert slept and slept[0] >= 60


# ------------------------------------------------- the interpreter a restart launches
# The bug, 2026-09-07, and it shipped: a successful `ptt update --apply` pulled, synced,
# and then failed to start PushToTalk again -- "the process was launched but never
# registered its window", pointing at a `pushtotalk.log` with not one line about the
# attempt. `updater.apply` runs on the *base* interpreter on purpose (see
# `service.base_python`), and `pythonw()` asked `sys.prefix`, which there is the base
# install: no `Scripts\pythonw.exe`, so it fell through to the base `pythonw.exe`, which
# has none of this project's packages. The app died on `import av` inside `archive`,
# ahead of `setup_logging()`, so it left nothing anywhere -- not even an Event Log entry,
# a failed import being a clean exit. Reproduced by running `updater._restart` from the
# base interpreter: 20.1 s and a failure before, 0.6 s and a running instance after.
def test_pythonw_prefers_the_projects_own_venv_over_a_non_venv_prefix(monkeypatch) -> None:
    """The regression itself: from an interpreter that is *not* in a venv -- which is
    exactly what `ptt update --apply` runs on -- the answer must still be the venv that
    has the application's dependencies, never the bare interpreter next door."""
    base = str(service.PROJECT_ROOT / "does-not-exist-base")
    monkeypatch.setattr(service.sys, "prefix", base)
    monkeypatch.setattr(service.sys, "base_prefix", base)
    resolved = service.pythonw()
    assert resolved == service.VENV_DIR / "Scripts" / "pythonw.exe"
    assert resolved.is_file()


def test_pythonw_never_answers_outside_the_venv_while_the_venv_exists(monkeypatch) -> None:
    """Stated as the invariant rather than as one case: whatever `sys.executable` and
    `sys.prefix` happen to be, an interpreter outside `.venv` cannot run this app, so it
    must not be offered while `.venv` is there. `sys.executable` is pointed at the base
    interpreter's real `pythonw.exe` -- the file the bug actually returned."""
    venv_python = service.VENV_DIR / "Scripts" / "pythonw.exe"
    if not venv_python.is_file():
        pytest.skip("no .venv in this checkout")
    base = str(service.PROJECT_ROOT / "elsewhere")
    monkeypatch.setattr(service.sys, "prefix", base)
    monkeypatch.setattr(service.sys, "base_prefix", base)
    monkeypatch.setattr(service.sys, "executable", str(service.PROJECT_ROOT / "py" / "python.exe"))
    assert service.VENV_DIR in service.pythonw().parents


def test_pythonw_still_prefers_the_venv_this_process_runs_in(monkeypatch) -> None:
    """The fix must not repoint a developer running out of some other environment: when
    `sys.prefix` really is a venv, it stays the first answer."""
    monkeypatch.setattr(service.sys, "prefix", str(service.VENV_DIR))
    monkeypatch.setattr(service.sys, "base_prefix", str(service.PROJECT_ROOT / "base"))
    assert service.pythonw() == service.VENV_DIR / "Scripts" / "pythonw.exe"


class _DeadChild:
    """A spawned process that exited at once, the way an app with a failed import does."""

    def __init__(self, code: int = 1) -> None:
        self.pid = 4242
        self._code = code

    def poll(self) -> int:
        return self._code


def test_start_reports_a_child_that_died_instead_of_waiting_out_the_timeout(
        monkeypatch) -> None:
    """The other half of why the bug was invisible. `start()` watched only the clock, so
    an app that died in half a second was reported 20 s later as "never registered its
    window -- see pushtotalk.log", and that log was empty. It must notice the exit, name
    the interpreter it used, and come back at once."""
    monkeypatch.setattr(service, "find_instance", lambda: 0)
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **k: _DeadChild(1))
    ok, message = service.start(timeout=30.0)
    assert ok is False
    assert "exited with code 1" in message
    assert str(service.pythonw()) in message


def test_start_does_not_call_a_dead_child_a_failure_if_the_window_appeared(
        monkeypatch) -> None:
    """Belt to that brace: the poll is only trusted when there is still no window, so a
    uv layout whose trampoline exits early cannot turn a working start into a failure."""
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **k: _DeadChild(0))
    monkeypatch.setattr(service, "pid_of", lambda hwnd: 99)
    seen = []

    def find_instance() -> int:
        # 0 on the first look (so the poll below is reached), then a real window.
        seen.append(1)
        return 0 if len(seen) == 1 else 777

    monkeypatch.setattr(service, "find_instance", find_instance)
    ok, message = service.start(timeout=30.0)
    assert ok is True
    assert "started (pid 99)" in message


# ------------------------------------------------------------ logging before the import
def test_logging_is_configured_before_the_app_is_imported() -> None:
    """`setup_logging` has to live outside `app.py` for `cli._run` to be able to call it
    first -- the whole point being that a failure in one of `app.py`'s module-level
    imports (av, numpy, sounddevice, ctranslate2, the MSVC pin) is *recorded* rather than
    silent. If it moved back, `_run` would be configuring logging by importing the very
    module whose import it is trying to report on."""
    import inspect

    from pushtotalk import logsetup

    assert inspect.getmodule(logsetup.setup_logging) is logsetup
    source = inspect.getsource(cli._run)
    assert source.index("setup_logging()") < source.index("from .app import main")


def test_logsetup_imports_nothing_that_could_fail() -> None:
    """It exists to be importable when the rest of the app is not, so its own imports
    must stay stdlib plus `config` -- anything heavier is an import ahead of the log file
    it is there to open."""
    import ast

    from pushtotalk import logsetup

    tree = ast.parse(Path(logsetup.__file__).read_text(encoding="utf-8"))
    relative: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            # `from . import config as cfg` puts the name in `names`, not in `module`.
            relative.update({node.module} if node.module
                            else {alias.name for alias in node.names})
    assert relative == {"config"}
    absolute = {node.names[0].name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import)}
    assert absolute <= {"logging", "sys", "pathlib"}


def test_setup_logging_is_idempotent() -> None:
    """Two callers now (`cli._run` and `app.main`), and a second RotatingFileHandler on
    the same file would double every line and give two handlers the same file to rotate."""
    import logging

    from pushtotalk import logsetup

    logsetup.setup_logging()
    before = len(logging.getLogger().handlers)
    logsetup.setup_logging()
    assert len(logging.getLogger().handlers) == before


# ------------------------------------------------------ logging in the review process
# Found while diagnosing a review-window bug reported from ordinary use (2026-09-10):
# `ptt review` configured logging *nowhere*, so a process that lives for the whole
# session, decodes on a GPU and appends to `dataset/` had thrown away every line
# `review.py` logs -- including the ones added specifically so that "which settings did
# that Run actually use" would never again need the archive JSON read by hand. The
# incident left not one line anywhere.
def test_review_configures_logging_before_importing_review(monkeypatch) -> None:
    from pushtotalk import logsetup, review

    seen: list = []
    monkeypatch.setattr(logsetup, "setup_logging", lambda path=None: seen.append(path))
    monkeypatch.setattr(review, "open_window", lambda: True)
    args = build_parser().parse_args(["review"])
    assert cli._review(args) == 0
    assert seen == [cfg.REVIEW_LOG_FILE]

    # Ordering, the same property `cli._run` is pinned on: an import that fails must fail
    # after the log file is open, or it is silent again.
    import inspect

    source = inspect.getsource(cli._review)
    assert source.index("setup_logging(") < source.index("from . import review")


def test_the_review_window_logs_to_a_file_of_its_own() -> None:
    """Not `pushtotalk.log`: the review window is a second long-lived process beside the
    app that owns that file's RotatingFileHandler, and two processes rotating one file
    means a rename that fails when the other holds the handle -- the same reason
    `update.log` is separate."""
    assert Path(cfg.REVIEW_LOG_FILE) != Path(cfg.LOG_DIR) / "pushtotalk.log"
    assert Path(cfg.REVIEW_LOG_FILE).parent == Path(cfg.LOG_DIR)


def test_setup_logging_opens_the_file_it_is_given(tmp_path, monkeypatch) -> None:
    """The `path` argument is what makes the separate file possible, so it is the file
    that actually gets written -- and the directory is created, since `logs/` may not
    exist on a fresh clone."""
    import logging

    from pushtotalk import logsetup

    root = logging.getLogger()
    before = list(root.handlers)
    monkeypatch.setattr(logsetup, "_configured", False)
    target = tmp_path / "logs" / "review.log"
    try:
        logsetup.setup_logging(target)
        logging.getLogger("pushtotalk.test").info("a line from the review process")
        assert "a line from the review process" in target.read_text(encoding="utf-8")
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
    assert list(root.handlers) == before
