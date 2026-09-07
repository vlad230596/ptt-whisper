"""The command line and the autostart entry.

The autostart tests write to the real `HKCU\\...\\Run` key, because that is the thing
being tested. Whatever was there before is saved and put back, including "nothing".
"""

from __future__ import annotations

import winreg
from dataclasses import replace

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
        (["setup"], "_setup"),
        (["setup", "--add-to-path", "--autostart"], "_setup"),
        (["doctor"], "_doctor"),
        (["update"], "_update"),
        (["update", "--check"], "_update"),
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
    assert command.endswith("-m pushtotalk run --hide-console")


def test_autostart_command_asks_the_app_to_hide_its_own_console() -> None:
    """Neither the Run key nor the logon task can pass CREATE_NO_WINDOW, and the venv's
    pythonw.exe is a console-subsystem trampoline under uv, so the shell hands it a real
    console window. `--hide-console` is the only thing standing between that and a
    console sitting on screen from login until quit."""
    assert "--hide-console" in service.autostart_command()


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
