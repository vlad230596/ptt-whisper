"""Start, stop and autostart the background instance.

**Not a Windows service, deliberately.** A real service runs in session 0, which cannot
install a keyboard hook for the interactive desktop, cannot see the foreground window and
cannot paste into it. Every one of this program's jobs is session-bound, so what is
managed here is an ordinary detached user process -- with the start/stop/status/autostart
surface a service would have given you.

Finding the running instance needs no PID file: the tray icon's hidden window has a
registered class name, and one exists if and only if the app is up. That also makes
stopping it graceful -- WM_CLOSE goes through the app's own shutdown path, which removes
the tray icon and stops any recording in progress.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import winreg
from pathlib import Path
from typing import Callable

from . import winapi as W
from .tray import CLASS_NAME

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "PushToTalk"

DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000
# The one launch in this project that *wants* a window: `ptt update --apply`, spawned
# from the tray. It is a rare, user-initiated, multi-minute operation whose output comes
# from git and uv, and a person watching it needs to see progress and any failure -- see
# updater.spawn_apply and CLAUDE.md's update decision for why that is a documented
# exception to the console work above rather than a regression of it.
CREATE_NEW_CONSOLE = 0x00000010

# ------------------------------------------------------ why not DETACHED_PROCESS
# Every background launch here used to pass `DETACHED_PROCESS | CREATE_NO_WINDOW`, and
# that combination is what put a console window on screen for the whole life of the app.
# Measured on this machine, spawning the venv's pythonw.exe four ways and counting new
# `ConsoleWindowClass` windows:
#
#     DETACHED_PROCESS | CREATE_NO_WINDOW   -> a visible console, titled with the
#                                              interpreter's path, for as long as it runs
#     CREATE_NO_WINDOW                      -> none
#
# The reason is `pythonw()` below: uv's venv `pythonw.exe` is a *console-subsystem*
# trampoline that re-launches the base interpreter as a child -- and it launches base
# `python.exe`, not base `pythonw.exe`. Creation flags are not inherited, so that
# grandchild is a console program started with default flags. `DETACHED_PROCESS` leaves
# the trampoline with no console at all, so Windows allocates the grandchild a brand new
# one, with a window. `CREATE_NO_WINDOW` instead gives the trampoline a console that has
# no window, the grandchild inherits *that*, and nothing is ever shown.
#
# `CREATE_NO_WINDOW` alone is as detached as `DETACHED_PROCESS` was for the purpose it
# was there for: the child gets its own console rather than the parent's, so closing the
# console `ptt start` was typed into does not send it a control event.

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# The project's own virtual environment, which is where `uv sync` puts it and therefore
# where every launch here has to look. Not `sys.prefix`: see `pythonw()`.
VENV_DIR = PROJECT_ROOT / ".venv"


def pythonw() -> Path:
    """The windowed interpreter that can *run this application*.

    "Windowed" is the intent, not a guarantee. Under uv this path is a trampoline
    compiled for the *console* subsystem which re-execs the base `python.exe` -- verified
    here by reading the PE subsystem byte (3, not 2) and by watching the process tree:
    `.venv/Scripts/pythonw.exe` -> the base interpreter under `uv/python/cpython-3.13-...`,
    and the *console* `python.exe` at that, not its pythonw sibling.
    So a caller must not assume launching this shows nothing; see the flag note above,
    and `cli`'s `--hide-console` for the launches that cannot pass creation flags at all.

    **It asks the project, not `sys.prefix`, and that is a bug this shipped rather than a
    preference (2026-09-07).** `sys.prefix` is the environment *this* process happens to
    run in, and there is one caller for which those two are not the same: `ptt update
    --apply` runs deliberately on the **base** interpreter (see `base_python()`), so that
    `uv sync` is not replacing files its own interpreter holds open. From there
    `Path(sys.prefix) / "Scripts" / "pythonw.exe"` does not exist and the old second
    candidate, `Path(sys.executable).with_name("pythonw.exe")`, *does* -- the base
    `pythonw.exe`, which has no site-packages of ours. So the restart at the end of a
    successful update launched PushToTalk outside its venv, where it died on
    `ModuleNotFoundError: No module named 'av'` while importing `archive`. That import is
    ahead of `setup_logging()`, so it left **no line at all** in `pushtotalk.log`, no
    Event Log entry (a clean exit is not a crash) and no window -- which is exactly what
    `start()` then reported, 20 s later, pointing at an empty log. Reproduced by running
    `updater._restart` from the base interpreter, and confirmed by launching that
    interpreter by hand and reading the traceback `start()` sends to DEVNULL.

    So: the current environment first, but only when it really is a venv, so that a
    developer running out of some other one keeps getting their own; then the project's
    `.venv`, which is the answer the base interpreter needs; then the interpreter's own
    sibling, which is right for a non-venv install and is only reached when this project
    has no venv at all.
    """
    candidates = []
    if sys.prefix != sys.base_prefix:  # we are inside a venv -- use it
        candidates.append(Path(sys.prefix) / "Scripts" / "pythonw.exe")
    candidates.append(VENV_DIR / "Scripts" / "pythonw.exe")
    candidates.append(Path(sys.executable).with_name("pythonw.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)  # last resort: a console will flash


def base_python() -> Path:
    """The interpreter this venv was built *from*, outside the venv.

    Wanted by exactly one caller, and for a mechanical reason: `ptt update --apply` runs
    `uv sync`, and `uv sync` may have to replace files inside `.venv` -- the interpreter,
    `python313.dll`, any loaded `.pyd`. A process running the venv's own python holds
    those open, so the update would be syncing over its own feet. `sys.base_prefix`
    points at the uv-managed CPython the venv was created from
    (`.../uv/python/cpython-3.13-windows-x86_64-none/python.exe` here), and that
    interpreter holds nothing in `.venv` at all.

    It works because the update path needs **no third-party package**: `pushtotalk.cli`,
    `config`, `settings`, `version` and `updater` are standard library only, and
    `python -m pushtotalk` run with the project root as the cwd finds the package there.
    Verified directly with the base interpreter on this machine, not assumed.

    Falls back to `sys.executable` when there is no base interpreter to be found (a
    non-venv install, or a layout uv has changed): a sync that has to fight for its own
    files is still better than no update path at all, and `uv sync` usually has nothing
    to change anyway.
    """
    candidate = Path(sys.base_prefix) / "python.exe"
    if candidate.is_file() and candidate != Path(sys.executable):
        return candidate
    return Path(sys.executable)


def autostart_command() -> str:
    """What the Run key and the logon task are pointed at.

    `--hide-console` is not decoration: neither mechanism can pass creation flags, so the
    trampoline described in `pythonw()` gets a real console window from the shell. The
    flag is the app hiding its own -- see `cli._hide_own_console`.
    """
    return f'"{pythonw()}" {AUTOSTART_ARGS}'


AUTOSTART_ARGS = "-m pushtotalk run --hide-console"


# ------------------------------------------------------------------ discovery
def find_instance() -> int:
    """The running instance's hidden tray window, or 0."""
    return W.FindWindowW(CLASS_NAME, None) or 0


def pid_of(hwnd: int) -> int:
    value = ctypes.c_ulong()
    W.GetWindowThreadProcessId(hwnd, ctypes.byref(value))
    return value.value


def is_running() -> bool:
    return find_instance() != 0


def instance_build(hwnd: int | None = None) -> str:
    """The build string the running instance published, or "" if it did not.

    The instance writes it into its hidden tray window's text at startup (see
    `tray.Tray`), so this is the build that is *actually running* -- which is not
    necessarily the build in this checkout, and telling those two apart is the entire
    reason the question gets asked. An instance started before this existed has the class
    name there instead, which is what the `CLASS_NAME` comparison filters out.
    """
    hwnd = find_instance() if hwnd is None else hwnd
    if not hwnd:
        return ""
    buffer = ctypes.create_unicode_buffer(256)
    W.GetWindowTextW(hwnd, buffer, len(buffer))
    text = buffer.value.strip()
    return "" if text == CLASS_NAME else text


# No chord is offered here: the quit hotkey this used to name (Ctrl+Alt+Q, HOTKEY_QUIT)
# was removed on 2026-08-20 when Settings/Review/Quit became tray-click only, so the
# advice outlived the thing it advised -- and it is reachable exactly when somebody has
# just moved to the elevated logon task and is looking for a way to stop the instance.
_ELEVATED_ADVICE = ("it runs at a higher integrity level (started elevated); use an "
                    "elevated prompt, or its tray menu -- Restart and Quit are there")


def reachable(pid: int) -> tuple[bool, str]:
    """Whether this process may post window messages to that one.

    Compares mandatory integrity levels rather than probing with a message. Probing does
    not work: UIPI lets harmless messages such as WM_NULL through while blocking
    WM_CLOSE, so a probe reports success and the real command is then refused.

    Fails open -- if the level cannot be read, say yes and let the actual attempt report
    the precise error.
    """
    mine = W.current_integrity_level()
    theirs = W.process_integrity_level(pid)
    if mine is None or theirs is None:
        return True, ""
    if theirs > mine:
        return False, _ELEVATED_ADVICE
    return True, ""


# ------------------------------------------------------------------ lifecycle
def start(timeout: float = 20.0) -> tuple[bool, str]:
    """Launch the app in the background and wait until it registers its tray window.

    **It watches the child for death, not only the clock, and that is a diagnostic fix
    rather than a nicety (2026-09-07).** An app that dies before `setup_logging()` --
    which every module-level import in `app.py` is ahead of, so any missing package, any
    broken CUDA library, any `pin_msvc_runtime` failure -- leaves nothing whatsoever
    behind: its traceback goes to the DEVNULL below, a clean non-zero exit writes no
    Event Log entry, and the old code sat out the full `timeout` and then pointed at a
    `pushtotalk.log` with not one line about the attempt. That is exactly how the
    `pythonw()` bug documented above stayed invisible. Polling the handle is safe because
    the trampoline that `pythonw()` really points at *stays alive as the parent* of the
    real interpreter for the whole life of the app (checked in the process tree, and it
    is the same fact `App._stop_review_process` relies on), so a signalled handle means
    the app is genuinely gone. The window is still re-checked once afterwards, so a uv
    layout where the trampoline did exit early cannot turn a working start into a
    reported failure.
    """
    if is_running():
        return False, "already running"
    interpreter = pythonw()
    proc = subprocess.Popen(
        [str(interpreter), "-m", "pushtotalk", "run"],
        cwd=str(PROJECT_ROOT),
        creationflags=CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    log_path = PROJECT_ROOT / "logs" / "pushtotalk.log"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = find_instance()
        if hwnd:
            return True, (f"started (pid {pid_of(hwnd)}); the model loads in the "
                          f"background, the hotkey already works")
        code = proc.poll()
        if code is not None and not find_instance():
            return False, (f"{interpreter.name} exited with code {code} before "
                           f"registering its window -- it was started from "
                           f"{interpreter}; see {log_path}, and if that says nothing "
                           f"the failure is ahead of logging (run "
                           f"`{interpreter} -m pushtotalk run` by hand to see it)")
        time.sleep(0.1)
    return False, ("the process was launched but never registered its window -- "
                   f"see {log_path}")


def stop(timeout: float = 10.0, *, force: bool = False) -> tuple[bool, str]:
    hwnd = find_instance()
    if not hwnd:
        return False, "not running"
    pid = pid_of(hwnd)
    ok, why = reachable(pid)
    if not ok:
        return False, f"cannot stop pid {pid}: {why}"
    # Goes through the app's own shutdown: tray icon removed, recording aborted.
    ctypes.set_last_error(0)
    if not W.PostMessageW(hwnd, W.WM_CLOSE, 0, 0):
        error = ctypes.get_last_error()
        advice = f" -- {_ELEVATED_ADVICE}" if error == W.ERROR_ACCESS_DENIED else ""
        return False, f"WM_CLOSE to pid {pid} was refused (error {error}){advice}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_running():
            return True, f"stopped (pid {pid})"
        time.sleep(0.1)
    if not force:
        return False, (f"pid {pid} did not shut down within {timeout:.0f}s; "
                       f"retry with --force to terminate it")
    try:
        os.kill(pid, 9)
    except PermissionError:
        return False, (f"not allowed to terminate pid {pid} -- it runs at a higher "
                       f"integrity level; use an elevated prompt")
    except OSError as exc:
        return False, f"could not terminate pid {pid}: {exc}"
    return True, (f"terminated pid {pid} -- the tray icon may linger until you "
                  f"hover over it")


def restart() -> tuple[bool, str]:
    if is_running():
        ok, message = stop()
        if not ok:
            return False, f"restart aborted: {message}"
    return start()


def spawn_restart(spawn: Callable[..., object] | None = None) -> tuple[bool, str]:
    """Launch `ptt restart` as a separate process, and return at once.

    **A separate process, for the same mechanical reason `updater.spawn_apply` is one:**
    the first thing `restart()` does is `stop()`, and the instance cannot be the thing
    that waits for its own death and then starts a replacement. So the running app hands
    the whole sequence to a child and returns to its action loop; a Windows child outlives
    its parent (nothing here is in a job object), so the stop it performs does not take
    the restarter with it.

    Unlike `spawn_apply` this gets **no console**: there are no third-party tools whose
    output somebody needs to watch -- it is one `stop()` and one `start()`, both of which
    already log -- so `CREATE_NO_WINDOW` and the venv's `pythonw()` keep it to the
    project's ordinary no-window rule. And unlike the updater it does not touch `.venv`,
    so there is no reason to reach for the base interpreter.

    `spawn` is injectable so the tests can assert the argv and the flags without starting
    anything, the same seam `spawn_apply` has. Reports through the `(ok, message)` tuple
    every other function in this module reports through, and logs nothing itself -- this
    module has no logger on purpose, its callers do the reporting.
    """
    argv = [str(pythonw()), "-m", "pushtotalk", "restart"]
    launch = spawn or subprocess.Popen
    try:
        launch(argv, cwd=str(PROJECT_ROOT), creationflags=CREATE_NO_WINDOW,
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL, close_fds=True)
    except OSError as exc:
        return False, f"could not restart: {exc}"
    return True, "restarting PushToTalk ..."


def instance_started(hwnd: int | None = None) -> float | None:
    """When the running instance's process was created, as a POSIX timestamp.

    Asked of Windows (`GetProcessTimes`) rather than of anything the instance publishes,
    so it is right for an instance started by a build that predates all of this -- which
    is precisely the instance whose age is worth knowing. `None` when nothing is running
    or the process refuses to be opened.
    """
    hwnd = find_instance() if hwnd is None else hwnd
    if not hwnd:
        return None
    return W.process_start_time(pid_of(hwnd))


def status() -> str:
    from .version import describe, format_age

    hwnd = find_instance()
    lines = [f"this checkout: {describe().line()}"]
    if hwnd:
        pid = pid_of(hwnd)
        lines.append(f"running: yes (pid {pid})")
        published = instance_build(hwnd)
        lines.append("running build: "
                     + (published or "unknown -- started by an older build"))
        # The question this whole block exists for: five minutes ago, or three hours?
        # The commit date cannot answer it -- it is the same across every restart of the
        # same commit -- so it is not on this line at all.
        started = instance_started(hwnd)
        if started is not None:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started))
            lines.append(f"started: {when} -- running "
                         f"{format_age(time.time() - started)}")
        ok, why = reachable(pid)
        lines.append(f"controllable from here: {'yes' if ok else 'no -- ' + why}")
    else:
        lines.append("running: no")
    state, detail = autostart_status()
    lines.append(f"autostart (Run key, ordinary): {state}"
                 + (f" -- {detail}" if detail else ""))
    task_state, task_detail = autostart_task_status()
    lines.append(f"autostart (logon task, elevated): {task_state}"
                 + (f" -- {task_detail}" if task_detail else ""))
    lines.append(f"interpreter: {pythonw()}")
    return "\n".join(lines)


# ------------------------------------------------------------------ autostart
# Two mechanisms, because they are not interchangeable:
#
# * the Run key starts the app as an ordinary process. Simple, no admin needed, but the
#   result cannot install a hook over windows that are themselves elevated.
# * a scheduled task with "run with highest privileges" starts it elevated without a UAC
#   prompt at every login, which the Run key cannot do at all. Creating the task needs an
#   elevated prompt once.
#
# Which one you want depends on whether you dictate into elevated windows. `status`
# reports both so a machine cannot end up quietly running the weaker one.
TASK_NAME = "PushToTalk"


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["schtasks", *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )


# ----------------------------------------------- why the task is created from XML
# `schtasks /create /sc onlogon` gives a task Task Scheduler's defaults, and three of them
# are wrong for a program meant to run for the whole session:
#
# * **ExecutionTimeLimit PT72H.** The scheduler terminates the process 72 hours after it
#   started it -- no log line (TerminateProcess), no crash report, and the review window
#   left behind as an orphan. That is exactly how the instance vanished on 2026-09-26,
#   72 h after `schtasks /run` on 2026-09-23 15:27, with the last result 0x41306
#   ("terminated"). After an ordinary reboot the limit is rarely reached, which is why it
#   only showed up on a machine left signed in for days.
# * **DisallowStartIfOnBatteries / StopIfGoingOnBatteries.** On a laptop, unplugging
#   would stop dictation and logging on unplugged would not start it at all.
#
# `/create` has no switches for any of these, so the task is registered from a document.
# The element is absent from the defaults' own XML, so "absent" has to be read as 72 h.
_TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_NO_TIME_LIMIT = "PT0S"


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def task_xml(command: str, arguments: str, *, elevated: bool, user: str) -> str:
    """The logon task, as the document `schtasks /create /xml` registers. Pure."""
    run_level = "HighestAvailable" if elevated else "LeastPrivilege"
    user = _xml_escape(user)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{_TASK_NS}">
  <RegistrationInfo>
    <Description>PushToTalk dictation, started at logon.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>{run_level}</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>{_NO_TIME_LIMIT}</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_escape(command)}</Command>
      <Arguments>{_xml_escape(arguments)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def task_problems(xml: str, command: str, arguments: str) -> list[str]:
    """What is wrong with a registered task's XML, in words; empty when nothing is. Pure.

    A task created by an older build (or by hand) still starts the app, so it reads as
    "stale" rather than "disabled" -- the same distinction the Run key already draws.
    """
    import re
    import xml.etree.ElementTree as ET

    # schtasks prints the document already decoded but keeps its `encoding="UTF-16"`
    # declaration, which would then describe bytes that are not there.
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", xml)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        return [f"the task's definition could not be read ({exc})"]
    ns = {"t": _TASK_NS}

    def text(path: str) -> str | None:
        node = root.find(path, ns)
        return None if node is None or node.text is None else node.text.strip()

    problems = []
    limit = text("t:Settings/t:ExecutionTimeLimit")
    if limit != _NO_TIME_LIMIT:
        problems.append("Task Scheduler will stop it after "
                        + ("72 hours (the default)" if limit is None else limit))
    for key in ("StopIfGoingOnBatteries", "DisallowStartIfOnBatteries"):
        # Both default to true when absent.
        if (text(f"t:Settings/t:{key}") or "true").lower() != "false":
            problems.append(f"{key} is on")
    exe = (text("t:Actions/t:Exec/t:Command") or "").strip('"')
    args = text("t:Actions/t:Exec/t:Arguments") or ""
    if exe.lower() != command.strip('"').lower() or args.strip() != arguments.strip():
        problems.append(f"it runs {exe!r} {args!r}")
    return problems


def autostart_task_status() -> tuple[str, str]:
    """Returns (state, detail) where state is enabled / disabled / stale."""
    result = _schtasks("/query", "/tn", TASK_NAME, "/xml")
    if result.returncode != 0:
        return "disabled", ""
    problems = task_problems(result.stdout, str(pythonw()), AUTOSTART_ARGS)
    if problems:
        return "stale", ("; ".join(problems)
                         + " -- `ptt autostart on --elevated` recreates it")
    return "enabled", ""


def _current_user() -> str:
    domain, name = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    return f"{domain}\\{name}" if domain else name


def autostart_task_enable(*, elevated: bool = True) -> tuple[bool, str]:
    """Create the logon task. `elevated=False` exists so the mechanism is testable
    without admin rights -- the only difference is the privilege level."""
    import tempfile

    command = autostart_command()
    document = task_xml(str(pythonw()), AUTOSTART_ARGS, elevated=elevated,
                        user=_current_user())
    fd, path = tempfile.mkstemp(suffix=".xml", prefix="ptt-task-")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(document)
        result = _schtasks("/create", "/tn", TASK_NAME, "/xml", path, "/f")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        message = detail[-1] if detail else f"schtasks exited {result.returncode}"
        if elevated:
            message += " -- creating an elevated logon task requires an elevated prompt"
        return False, message
    return True, f"elevated autostart task created: {command}"


def autostart_task_disable() -> tuple[bool, str]:
    result = _schtasks("/delete", "/tn", TASK_NAME, "/f")
    if result.returncode != 0:
        return False, "no autostart task to remove"
    return True, "autostart task removed"


def autostart_enable() -> tuple[bool, str]:
    command = autostart_command()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
    return True, f"autostart enabled: {command}"


def autostart_disable() -> tuple[bool, str]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError:
        return False, "autostart was not enabled"
    return True, "autostart disabled"


def autostart_status() -> tuple[str, str]:
    """Returns (state, detail) where state is enabled / disabled / stale."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            current, _kind = winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return "disabled", ""
    expected = autostart_command()
    if current.strip().lower() == expected.strip().lower():
        return "enabled", ""
    # Points at something else -- a moved venv or an older install. Worth saying so
    # rather than reporting a plain "enabled" that starts the wrong thing.
    return "stale", f"registry says {current!r}, expected {expected!r}"
