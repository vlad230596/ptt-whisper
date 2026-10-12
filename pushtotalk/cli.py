"""Command line: `pushtotalk <command>`, or `ptt <command>` via the wrapper.

`run` is the app itself in the foreground. Everything else talks to an instance that is
already running, or to the autostart entry. Kept free of heavy imports -- `status` and
`stop` must not spend a second loading audio and CUDA machinery to send one message, so
`app` is imported inside the `run` handler and nowhere else.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

# The parser needs this at build time, and model.py imports nothing heavier than pathlib
# at module level -- huggingface_hub is pulled in inside the download call itself.
from .model import DEFAULT_REPO as _DEFAULT_MODEL_REPO


class _VersionAction(argparse.Action):
    """`--version`, resolved when asked for rather than when the parser is built.

    argparse's stock `action="version"` wants the string up front, and this one costs a
    `git describe` -- which every `ptt stop` and `ptt status` would then pay for nothing.
    Same reason `app` is imported inside `_run`.
    """

    def __init__(self, option_strings, dest, **kwargs):
        kwargs.pop("nargs", None)
        super().__init__(option_strings, dest, nargs=0, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        from .version import describe

        print(describe().line())
        parser.exit()


def _hide_own_console() -> bool:
    """Hide the console window Windows gave this process against its will.

    Wanted by exactly the two launches that cannot pass `CREATE_NO_WINDOW` themselves --
    the autostart Run key / logon task (`service.autostart_command`) and
    `StartPushToTalk.cmd` -- because what the shell starts for them is the console-
    subsystem trampoline described in `service.pythonw`, and a console window then stays
    on screen for the life of the app.

    Hiding, not `FreeConsole`. Measured: freeing it leaves the window standing, because
    the trampoline parent is still attached to the same console (`GetConsoleProcessList`
    reports two processes) and a console outlives any one of them detaching. Hiding the
    window works on the first try and cannot fail into a dead app.

    Opt-in via a flag rather than guessed at. The obvious heuristics do not survive
    contact: stdout `isatty()` is *true* in the bad case, because the trampoline re-execs
    the real interpreter with the new console's handles and the parent's `DEVNULL`
    redirection is lost with it, and the attached-process count is 2 both here and for an
    honest `ptt run` typed into cmd. A flag says which launch this is; nothing has to
    infer it.

    Returns whether a window was actually hidden, so `run --hide-console` in a real
    console (where there is nothing to hide) is a no-op rather than a surprise.
    """
    from . import winapi as W

    hwnd = W.GetConsoleWindow()
    if not hwnd:
        return False
    return bool(W.ShowWindow(hwnd, W.SW_HIDE))


def _run(args: argparse.Namespace) -> int:
    # Before `app` is imported: the flash lasts until this line, and importing the audio
    # and CUDA machinery first would stretch it by seconds.
    if getattr(args, "hide_console", False):
        _hide_own_console()

    # And logging before it too, so that an import failure is *recorded*. Every
    # module-level import in `app.py` -- av, numpy, sounddevice, ctranslate2 via `asr`,
    # and `cudalibs.pin_msvc_runtime()` with it -- used to run ahead of the first line
    # this program writes anywhere, so a failure in one of them produced silence: no log,
    # and no Event Log entry either, since a failed import exits cleanly. See
    # `logsetup`'s docstring for the bug that cost.
    from .logsetup import setup_logging

    setup_logging()
    try:
        from .app import main
    except Exception:
        logging.getLogger("pushtotalk").exception(
            "the application could not be imported -- it was started with %s", sys.executable)
        raise

    return main()


def _start(_args: argparse.Namespace) -> int:
    from . import service

    ok, message = service.start()
    print(message)
    return 0 if ok else 1


def _stop(args: argparse.Namespace) -> int:
    from . import service

    ok, message = service.stop(force=args.force)
    print(message)
    return 0 if ok else 1


def _restart(_args: argparse.Namespace) -> int:
    from . import service

    ok, message = service.restart()
    print(message)
    return 0 if ok else 1


def _status(_args: argparse.Namespace) -> int:
    from . import service

    print(service.status())
    return 0


def _autostart(args: argparse.Namespace) -> int:
    from . import service

    if args.state == "on":
        if args.elevated:
            ok, message = service.autostart_task_enable()
        else:
            ok, message = service.autostart_enable()
    elif args.state == "off":
        # Remove whichever is present; saying "off" must mean off, not "off for one of
        # the two mechanisms while the other still starts it".
        run_ok, run_message = service.autostart_disable()
        task_ok, task_message = service.autostart_task_disable()
        ok = run_ok or task_ok
        message = "\n".join(m for m, done in
                            ((run_message, run_ok), (task_message, task_ok)) if done) \
            or "autostart was not enabled"
    else:
        run_state, detail = service.autostart_status()
        task_state, task_detail = service.autostart_task_status()
        print(f"Run key (ordinary):    {run_state}" + (f"\n  {detail}" if detail else ""))
        print(f"logon task (elevated): {task_state}"
              + (f"\n  {task_detail}" if task_detail else ""))
        return 0
    print(message)
    return 0 if ok else 1


def _setup(args: argparse.Namespace) -> int:
    from . import service, setup

    return setup.main(
        service.PROJECT_ROOT,
        repo=args.repo,
        skip_model=args.skip_model,
        add_to_path=args.add_to_path,
        autostart=args.autostart,
        elevated=args.elevated,
        start=args.start,
    )


def _doctor(_args: argparse.Namespace) -> int:
    from . import doctor, service

    return doctor.main(service.PROJECT_ROOT)


def _print_engines() -> None:
    """The engine set and which member of it pastes -- printed by `ptt devices` and by
    `ptt engines`, so the two cannot describe the machine differently.

    Says where each model is only for the engines actually in the set: listing the
    GigaAM directory on a machine that does not run GigaAM would be four lines about
    something switched off.
    """
    from . import config as cfg
    from . import engines, settings

    running, source = settings.effective_engines()
    paste_engine, paste_source = settings.effective_paste_engine()
    print(f"\nasr_engines = {', '.join(running)} (from {source})")
    if source == settings.SETTINGS_SOURCE:
        print(f"  config.py default is {', '.join(cfg.ASR_ENGINES)}")
    for name in running:
        spec = engines.SPECS[name]
        marker = " <- pasted" if name == paste_engine else ""
        print(f"  {name:<12} {spec.device:<5} {spec.label}{marker}")
        # One lifetime per engine since 2026-09-14 -- printed under the engine it belongs
        # to rather than in a block of its own, because the whole point of the split is
        # that the two answers differ. See config.py's GIGAAM_POLICY.
        try:
            lifetime = settings.effective_engine_lifetime(name)
        except KeyError:
            print("    lifetime: no setting for this engine")
            continue
        policy, p_source, idle_min, i_source = lifetime
        detail = (f", {idle_min:g} idle minute(s) (from {i_source})"
                  if policy == "cached" else "")
        print(f"    lifetime: {policy!r} (from {p_source}){detail}")
    print(f"paste_engine = {paste_engine!r} (from {paste_source})")
    shared = {device: names for device, names in engines.devices(running).items()
              if len(names) > 1}
    for device, names in shared.items():
        print(f"  ! {' and '.join(names)} both run on the {device}: they will not "
              f"overlap, they will add up")
    if engines.GIGAAM in running:
        from . import gigaam

        directory, dir_source = settings.effective_gigaam_model_dir()
        gaps = gigaam.missing(Path(directory))
        state = ", ".join(gaps) if gaps else f"{gigaam.size_mb(Path(directory)):.0f} MB"
        print(f"  gigaam_model_dir = {directory} (from {dir_source}) -- {state}")
        threads, threads_source = settings.effective_gigaam_threads()
        print(f"  gigaam_threads = {threads} (from {threads_source})"
              f"{' -- 0 means min(8, cpu_count)' if threads == 0 else ''}")


def _engines(_args: argparse.Namespace) -> int:
    """Every engine this build knows, and the set this machine is configured for."""
    from . import engines

    print("available engines:")
    for name in engines.NAMES:
        spec = engines.SPECS[name]
        print(f"  {name:<12} {spec.device:<5} {spec.label}")
        print(f"  {'':<12} {'':<5} {spec.blurb}")
    _print_engines()
    print("\nChange them in the chooser's \"Engines\" tab (`ptt mic`), or by hand in "
          "settings.json.")
    return 0


def _devices(_args: argparse.Namespace) -> int:
    """Available without a running instance, unlike the microphone chooser."""
    from . import config as cfg
    from . import media, recorder, settings

    print(recorder.describe_devices())
    mic, source = settings.effective_mic()
    print(f"\nmicrophone = {mic!r} (from {source})")
    default = getattr(cfg, "MIC", None)
    if source == settings.SETTINGS_SOURCE and default:
        print(f"  config.py default is {default!r}; `ptt mic` changes the choice")
    _print_engines()
    compute_type, ct_source = settings.effective_compute_type()
    print(f"compute_type = {compute_type!r} (from {ct_source})")
    if ct_source == settings.SETTINGS_SOURCE:
        print(f"  config.py default is {cfg.COMPUTE_TYPE!r}")
    batch_mode, batch_mode_source = settings.effective_batch_mode()
    print(f"batch_mode = {batch_mode!r} (from {batch_mode_source})")
    if batch_mode_source == settings.SETTINGS_SOURCE:
        print(f"  config.py default is {cfg.BATCH_MODE!r}")
    # The model-lifetime policies are printed by `_print_engines` above, one under each
    # engine in the set -- there is a pair per engine since 2026-09-14, and a standalone
    # `model_policy` line here would have printed Whisper's on a machine that does not run
    # Whisper. `model_idle_min` still only appears under "cached", for the reason the
    # chooser hides that field outright for the other two (micui._model_idle_visible).
    exit_code = 0
    try:
        resolved = recorder.Recorder(mic, cfg.SAMPLE_RATE,
                                     cfg.HOST_API_ORDER).resolve_device()
        print(f"  -> resolves to [{resolved['index']}] {resolved['name']} "
              f"({resolved['api']})")
    except recorder.MicNotConfigured as exc:
        # Informational, not an error: exit 0, same distinction doctor makes.
        print(f"  -> {exc}")
    except recorder.DeviceNotFound as exc:
        print(f"  -> NO MATCH: {exc}")
        exit_code = 1

    print("\nMedia sessions (SMTC), for PAUSE_MEDIA_APPS in config.py:\n")
    sessions = media.MediaController().sessions()
    if sessions:
        for s in sessions:
            print(f"  {s.app_id}\n       status={s.status} can_pause={s.can_pause}")
    else:
        print("  (none -- start a player and run this again)")
    return exit_code


def _mic(args: argparse.Namespace) -> int:
    """The chooser, standalone: no model, no CUDA, just devices and a meter.

    A running instance picks the new choice up by itself, at the next dictation --
    settings.json is read on every key-down, so there is nothing to restart.
    """
    from . import micui, settings

    if args.reset:
        if not settings.clear_mic():
            return 1
        mic, source = settings.effective_mic()
        print(f"microphone = {mic!r} (from {source})")
        return 0

    mic, mic_source = settings.effective_mic()

    def apply(name: str) -> None:
        if not settings.set_mic(name):
            raise RuntimeError(f"could not write {settings.path()}")
        print(f"microphone = {name!r} (saved to {settings.path()})")

    if not micui.open_window(mic, apply, mic_source=mic_source):
        print("a microphone chooser is already open")
        return 1
    return 0


def _review(_args: argparse.Namespace) -> int:
    """The dataset review window, standalone: no model, no CUDA up front -- review.py
    only constructs an Engine when "Run" is actually clicked.

    Does not return when the window is closed: closing hides it and the process stays
    alive so the next F2 shows a window that is already built (see review.py). If another
    review process is already running, that one is raised and this returns instead.

    Logging first, and into `cfg.REVIEW_LOG_FILE` rather than the app's own log -- see
    that constant for both halves of why. Until 2026-09-10 this path configured logging
    nowhere, so a process that lives for the whole session, decodes on a GPU and writes to
    `dataset/` recorded nothing at all; the `try` around the import is `cli._run`'s, for
    the same reason it has one.
    """
    from . import config as cfg
    from .logsetup import setup_logging

    setup_logging(cfg.REVIEW_LOG_FILE)
    try:
        from . import review
    except Exception:
        logging.getLogger("pushtotalk").exception(
            "the review window could not be imported -- it was started with %s",
            sys.executable)
        raise

    if not review.open_window():
        # Not a failure: an already-running review process was raised instead of a second
        # window being built (review.open_window's own handover), which is what was
        # wanted anyway.
        print("a review window is already open")
        return 0
    return 0


def _fix(args: argparse.Namespace) -> int:
    """Record a verdict on an archived dictation -- the CLI half of BACKLOG.md item 6's
    correction scheme, meant to be used in the ten seconds after a bad (or a good) paste,
    not in a review session later. `--ok` writes the correction straight into
    `<stamp>.json` and is done.

    The editor path is the one place in this project that still writes a `.fixed.txt`,
    and it is deliberate. `os.startfile` launches the default editor and returns
    immediately: it cannot itself turn a save into a record update, and handing somebody
    a JSON file to hand-edit would be worse than the "Save As" step this seeding
    originally replaced. So the correction is written to the record *and* mirrored to
    `<stamp>.fixed.txt`, which is what gets opened -- the two are equal at that moment, so
    an ordinary Ctrl+S is the only thing that can make them differ, and
    `archive.entry_correction` then treats the newer of the two as the later intent. An
    existing `.fixed.txt` is opened as-is rather than reseeded, so a previous correction
    is never clobbered by running this again.
    """
    from . import archive, config as cfg

    entries = archive.list_entries(Path(cfg.DATA_DIR))
    if not entries:
        print(f"no archived dictations in {cfg.DATA_DIR}")
        return 1

    if args.stamp:
        entry = next((e for e in entries if e.stem == args.stamp), None)
        if entry is None:
            print(f"no archived dictation named {args.stamp!r} in {cfg.DATA_DIR}")
            return 1
    else:
        entry = entries[0]  # newest -- list_entries() is sorted newest-first

    if args.ok:
        record = archive.confirm_correct(entry)
        print(f"marked correct: {record}")
        return 0

    fixed = entry.fixed_txt
    if fixed is None:
        text = archive.entry_text(entry)
        archive.write_correction(entry, text)
        fixed = entry.mp3.parent / f"{entry.stem}.fixed.txt"
        fixed.write_text(text + "\n", encoding="utf-8")
    os.startfile(str(fixed))  # type: ignore[attr-defined]  # Windows-only, by design
    print(f"opened {fixed} for editing -- save it to record the correction")
    return 0


def _recover(args: argparse.Namespace) -> int:
    """Decode a dictation whose transcription failed, from the audio that was kept.

    The other end of `App._keep_failed_capture`. When a dictation cannot be transcribed
    -- the model would not load, the decode raised -- the app keeps the exact float32
    capture in `cfg.FAILED_CAPTURE_DIR` and names the stem in its banner. This decodes it
    and puts the text on the clipboard, which is where a dictation was going anyway.

    **A console command rather than something in the review window**, and that is a
    consequence of what these recordings are rather than a shortcut: the review window
    browses `dataset/`, and a dictation that produced no transcript has no dataset entry
    to browse -- that is the whole reason its audio needed rescuing. Building it a place
    in that table would mean inventing an entry with no text in it, which is exactly the
    sort of half-record `archive.verdict`'s three states are meant not to have to
    interpret. The failure that leads here is rare and its banner says what to type.

    **In this process, with its own fresh engine, and that matters here more than
    anywhere else.** The failure this exists for is a CUDA context destroyed by the
    machine's sleep, which is a property of *that* process; a new one loads the model
    perfectly well. So this deliberately does not try to borrow a running instance's
    model over `reviewipc` the way the review window does -- the instance whose dictation
    failed is quite possibly the one that cannot decode anything at all.

    `--list` prints what is available instead of decoding, because the audio is keyed by
    a stem and remembering it from a banner that has gone is not something to require.
    """
    from . import archive, asr, config as cfg, paste, text

    directory = Path(cfg.FAILED_CAPTURE_DIR)
    stems = archive.list_raw_captures(directory)
    if not stems:
        print(f"no kept audio from a failed dictation in {directory}")
        return 1

    if args.list:
        print(f"kept audio from failed dictations in {directory}:")
        for stem in stems:
            path = archive.raw_capture_path_if_exists(directory, stem)
            seconds = path.stat().st_size / (4 * cfg.SAMPLE_RATE) if path else 0.0
            print(f"  {stem}  ~{seconds:.0f}s")
        return 0

    stem = args.stamp or stems[0]  # newest first, like list_entries()
    if stem not in stems:
        print(f"no kept audio named {stem!r} in {directory}")
        return 1
    audio = archive.read_raw_capture(directory, stem)
    print(f"decoding {stem} ({len(audio) / cfg.SAMPLE_RATE:.0f}s) ...")
    engine = asr.Engine()
    engine.load()
    transcript = text.clean(engine.transcribe(audio))
    if not transcript:
        print("nothing was recognised in it")
        return 1
    # **The clipboard before the console, which is not the obvious order.** The console is
    # where somebody reads the text; the clipboard is where they actually need it, and it
    # is the half that carries the transcript *exactly*. Printing first cost a real
    # recovery the first time this was run for real: `print()` of a Russian transcript
    # raised `UnicodeEncodeError` on a cp1252 stdout and took the whole command down with
    # it -- after a successful 3 GB model load and decode, with the words back in memory
    # and nowhere to go. Whichever of the two fails now, the other has already happened.
    copied = True
    try:
        paste.set_text(transcript)
    except Exception as exc:  # noqa: BLE001 -- the text still reaches the console below
        copied = False
        print(f"(could not reach the clipboard: {exc})")
    _print_text(transcript)
    if copied:
        print("\n-- on the clipboard, Ctrl+V to paste it")
    return 0


def _print_text(value: str) -> None:
    """`print`, degrading to replacement characters instead of raising.

    A Russian transcript does not fit cp1252, which is what stdout is under a redirect or
    a non-UTF-8 console -- and this is the one command in this file whose whole output is
    such a transcript. Losing the recovery to the console's code page would be absurd, and
    an unreadable character is a far smaller loss than the exception: the clipboard above
    already holds the exact text either way.
    """
    try:
        print(value)
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding or "ascii"
        print(value.encode(encoding, errors="replace").decode(encoding, errors="replace"))
        print(f"(some characters do not fit this console's {encoding}; "
              "the clipboard copy is exact)")


def _update(args: argparse.Namespace) -> int:
    """`ptt update` (check), `ptt update --apply` (pull, sync, restart).

    **A bare `ptt update` checks and tells you how to apply**, rather than defaulting to
    an action: the command existed as check-only first, and having it silently acquire
    the meaning "install it" would be the kind of change a person discovers by losing
    something. `--check` is the explicit spelling of the default.

    **`--check` exits 0 whether or not an update exists**, and whether or not the fetch
    got through. Nothing failed in any of those cases: "you are up to date", "3 commits
    behind" and "the remote could not be reached" are three answers, not one answer and
    two errors, and a non-zero exit would make this unusable in the one place a script
    would want it (a scheduled task that mails the line to someone).

    **`--apply` exits non-zero when it refuses**, which is the opposite rule and the
    right one: a refusal is the answer to an action somebody asked for, and it has to be
    distinguishable by a caller. Every refusal reason is printed in full -- on the
    owner's own machine a dirty tree is the *common* case, and it must read as a sentence
    rather than as a failed merge.
    """
    from . import config as cfg
    from . import settings, updater
    from .version import describe

    if getattr(args, "apply", False):
        return _update_apply(args)

    build = describe()
    print(build.line())
    enabled, enabled_source = settings.effective_update_check()
    hours, hours_source = settings.effective_update_check_hours()
    print(f"update check = {enabled} (from {enabled_source}), "
          f"every {hours:g}h (from {hours_source})")
    print(f"repository = {cfg.UPDATE_REPO}")

    status = updater.check()
    if status.source == updater.FROM_GIT:
        # The normal case: a checkout, so the question is about commits and the answer
        # came from the local repository after a fetch. No API call was made at all.
        print(f"checkout = {status.branch or 'detached'} tracking "
              f"{status.upstream or '(no upstream)'}"
              + (" -- with local edits" if status.dirty else ""))
        print(f"commits = {status.behind} behind, {status.ahead} ahead")
    elif status.tag:
        published = f", published {status.published}" if status.published else ""
        print(f"latest release = {status.tag}{published}")
    else:
        # An install with no .git and a repository with no releases: said plainly rather
        # than reported as a failure -- see updater.latest_release.
        print("latest release = none published (or it could not be reached)")
    print(f"verdict: {status.line()}")

    if not args.check:
        print()
        if status.available and status.source == updater.FROM_GIT:
            print("run `ptt update --apply` to pull it, sync and restart "
                  "(or click Update in the tray menu)")
        elif status.available:
            print(f"this install has no .git, so it cannot update itself -- "
                  f"{updater.releases_page()}")
        else:
            print("`ptt update --check` is this same report; "
                  "`ptt update --apply` pulls when there is something to pull")
    return 0


def _update_apply(args: argparse.Namespace) -> int:
    """`ptt update --apply`: the whole thing, in this process.

    This process is deliberately *not* the app -- see `updater.spawn_apply` for why the
    tray hands the job to a new one rather than doing it in-process.

    Every line printed also goes to `logs/update.log`, per line rather than at the end,
    so a transcript survives a process that dies inside `uv sync` (see
    `updater.append_log` for why it is that file and not `pushtotalk.log`).

    `--pause` is what the tray spawn passes, and it is a flag rather than a guess for the
    same reason `run --hide-console` is one (see `_hide_own_console`): the same command
    typed into an existing console must not stop to wait for Enter. On a **failure** it
    waits for Enter -- a failure nobody saw is exactly what that console exists to
    prevent -- and on success it lingers for `UPDATE_CONSOLE_LINGER_SEC` so "restarted"
    can be read before the window goes.
    """
    from . import updater
    from .version import describe

    def say(line: str) -> None:
        print(line, flush=True)
        updater.append_log(line)

    say(f"update: {describe().line()}")
    outcome = updater.apply(report=say)
    if not outcome.ok:
        say("update failed")
        _linger(args, ok=False)
        return 1
    _linger(args, ok=True)
    return 0


def _linger(args: argparse.Namespace, *, ok: bool) -> None:
    """Keep the spawned console readable. A no-op without `--pause`."""
    import time

    from . import config as cfg

    if not getattr(args, "pause", False):
        return
    if ok:
        time.sleep(cfg.UPDATE_CONSOLE_LINGER_SEC)
        return
    print()
    try:
        input("press Enter to close this window ")
    except (EOFError, OSError):
        # No usable stdin (spawned with it redirected, somehow): a long sleep is still
        # better than a window that vanishes with the failure in it.
        time.sleep(120)


def _migrate_archive(args: argparse.Namespace) -> int:
    """Bring `dataset/` up to the current record format: give every legacy entry the
    `<stem>.json` the rest of the program reads, and regroup any record still written in
    an older schema. Idempotent, and it deletes no sidecar -- see `archive.migrate`."""
    from . import archive, config as cfg

    data_dir = Path(args.data_dir) if args.data_dir else Path(cfg.DATA_DIR)
    if not data_dir.is_dir():
        print(f"no archive directory at {data_dir}")
        return 1
    report = archive.migrate(data_dir, dry_run=args.dry_run)
    verb = "would create" if args.dry_run else "created"
    upgrade_verb = "would upgrade" if args.dry_run else "upgraded"
    print(f"{data_dir}: {report.scanned} recordings scanned, {verb} "
          f"{report.created} records, {upgrade_verb} {report.upgraded} to schema "
          f"{archive.SCHEMA}, {report.already} were already current")
    if report.created:
        # About the records built from sidecars only -- an upgrade moves fields around
        # and cannot change any of these counts, so reporting them for one would be noise.
        print(f"  of those, {report.corrections} carried a correction, {report.ratings} a "
              f"rating, {report.with_meta} timing metadata")
    for stem in report.mp3_without_text:
        print(f"  no transcript for {stem} -- left alone")
    for stem in report.text_without_mp3:
        print(f"  transcript with no .mp3: {stem} -- left alone")
    for stem in report.failed:
        print(f"  FAILED: {stem}")
    return 1 if report.failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pushtotalk",
        description="Push-to-talk dictation. Hold F1, speak, release.",
        epilog="With no command, `run` is assumed.",
    )
    parser.add_argument("--version", action=_VersionAction,
                        help="print the build and exit")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="run in the foreground (logs to the console)")
    run.add_argument("--hide-console", action="store_true",
                     help="hide the console window this process was given -- for the "
                          "autostart entry and StartPushToTalk.cmd, which cannot ask "
                          "for a windowless launch themselves")
    run.set_defaults(handler=_run)
    sub.add_parser("start", help="launch the background instance").set_defaults(
        handler=_start
    )
    stop = sub.add_parser("stop", help="ask the running instance to quit")
    stop.add_argument("--force", action="store_true",
                      help="terminate it if it does not shut down in time")
    stop.set_defaults(handler=_stop)
    sub.add_parser("restart", help="stop then start").set_defaults(handler=_restart)
    sub.add_parser("status", help="is it running, is autostart on").set_defaults(
        handler=_status
    )
    autostart = sub.add_parser("autostart", help="start with Windows (per user)")
    autostart.add_argument("state", nargs="?", default="status",
                           choices=["on", "off", "status"])
    autostart.add_argument(
        "--elevated", action="store_true",
        help="start it with full privileges via a logon task, so the hotkey also works "
             "over elevated windows; creating the task needs an elevated prompt once",
    )
    autostart.set_defaults(handler=_autostart)
    sub.add_parser(
        "devices", help="list input devices and resolve the chosen microphone"
    ).set_defaults(handler=_devices)

    sub.add_parser(
        "engines", help="list the recognisers and the set this machine runs"
    ).set_defaults(handler=_engines)

    mic = sub.add_parser("mic", help="choose the microphone, with a live level meter")
    mic.add_argument("--reset", action="store_true",
                     help="forget the choice and go back to MIC in config.py")
    mic.set_defaults(handler=_mic)

    sub.add_parser(
        "review", help="browse, replay and correct the dataset/ archive"
    ).set_defaults(handler=_review)

    fix = sub.add_parser(
        "fix", help="record a verdict on an archived dictation (its correction)"
    )
    fix.add_argument("stamp", nargs="?", default=None,
                     help="which recording, e.g. ptt_20260819_120000_1 "
                          "(default: the most recent)")
    fix.add_argument("--ok", action="store_true",
                     help="mark it correct as-is, without opening an editor")
    fix.set_defaults(handler=_fix)

    # Next to `fix` rather than near `review`: both are things typed in the minute after
    # a dictation went wrong, which is the only time either is wanted.
    recover = sub.add_parser(
        "recover", help="decode a dictation whose transcription failed, from kept audio"
    )
    recover.add_argument("stamp", nargs="?", default=None,
                         help="which kept recording, e.g. ptt_20260909_091926_1 "
                              "(default: the most recent)")
    recover.add_argument("--list", action="store_true",
                         help="print what was kept and decode nothing")
    recover.set_defaults(handler=_recover)

    migrate = sub.add_parser(
        "migrate-archive",
        help="give older dataset/ entries the one-JSON-per-recording record",
    )
    migrate.add_argument("--dry-run", action="store_true",
                         help="report what would be written, write nothing")
    migrate.add_argument("--data-dir", default=None,
                         help="which archive directory (default: dataset/)")
    migrate.set_defaults(handler=_migrate_archive)

    # First run on a new machine. `deploy/Setup.ps1` calls this once uv and the venv
    # exist; everything it does is re-runnable, so it is also the repair command.
    install = sub.add_parser("setup", help="first-run setup: model, icons, checks")
    install.add_argument("--repo", default=_DEFAULT_MODEL_REPO,
                         help=f"model to fetch (default: {_DEFAULT_MODEL_REPO})")
    install.add_argument("--skip-model", action="store_true",
                         help="leave models/ alone, e.g. when it was copied over")
    install.add_argument("--add-to-path", action="store_true",
                         help="put the project directory on the user PATH so `ptt` works "
                              "from any prompt")
    install.add_argument("--autostart", action="store_true", help="start with Windows")
    install.add_argument("--elevated", action="store_true",
                         help="with --autostart, use the elevated logon task; needs an "
                              "elevated prompt once")
    install.add_argument("--start", action="store_true",
                         help="launch the app when setup succeeds")
    install.set_defaults(handler=_setup)

    # `--check` is a flag rather than the whole command, so that `--apply` could be
    # added beside it without this subcommand's meaning ever having changed underneath
    # anyone. It has been, and a bare `ptt update` still checks.
    update = sub.add_parser("update",
                            help="is this checkout behind origin, and pull it if so")
    update.add_argument("--check", action="store_true",
                        help="fetch and print the verdict (the default)")
    update.add_argument("--apply", action="store_true",
                        help="git pull --ff-only, uv sync and restart PushToTalk")
    update.add_argument("--pause", action="store_true",
                        help="with --apply: keep the console up afterwards "
                             "(what the tray menu's Update passes)")
    update.set_defaults(handler=_update)

    sub.add_parser(
        "doctor", help="check the environment, gpu, model and microphone"
    ).set_defaults(handler=_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    handler = getattr(args, "handler", None)
    if handler is None:
        # Bare `python -m pushtotalk` (and the Windows autostart entry) means: run.
        return _run(args)
    return handler(args)
