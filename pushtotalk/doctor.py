"""Check that this machine can actually run the app, and say precisely what is wrong.

    ptt doctor

The checks are the ones a fresh machine fails, in the order the app itself hits them, and
each reports what it found rather than just pass/fail -- a driver version, a device name,
the seconds the model took -- because on this stack the number is usually the diagnosis.

The GPU check is deliberately a real transcription rather than a "is CUDA available"
probe. CTranslate2 resolves cuBLAS at the moment of the first encoder call, not at
construction, so a model that loads without complaint still fails on the first utterance
if the CUDA libraries are missing (see cudalibs.py). Only decoding something proves it.

Checks are ordinary functions returning findings, so `setup` can run the same ones and
the whole thing is testable without a GPU present.
"""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config as cfg
from . import model

# Blackwell (RTX 50xx) needs the r570 driver branch or newer; earlier ones have no
# sm_120 kernels and the first encode fails with CUBLAS_STATUS_NOT_SUPPORTED.
MIN_DRIVER = 570

OK = "ok"
WARN = "warn"
FAIL = "FAIL"


@dataclass
class Report:
    findings: list[tuple[str, str]] = field(default_factory=list)

    def ok(self, message: str) -> None:
        self._add(OK, message)

    def warn(self, message: str) -> None:
        self._add(WARN, message)

    def fail(self, message: str) -> None:
        self._add(FAIL, message)

    def _add(self, level: str, message: str) -> None:
        self.findings.append((level, message))
        print(f"  [{level:^4}] {message}")

    @property
    def failures(self) -> list[str]:
        return [m for level, m in self.findings if level == FAIL]

    @property
    def warnings(self) -> list[str]:
        return [m for level, m in self.findings if level == WARN]


# ------------------------------------------------------------------ 1. layout
def check_environment(report: Report, root: Path) -> None:
    from .version import describe

    report.ok(f"build {describe().line()}")
    report.ok(f"python {sys.version.split()[0]} at {sys.executable}")
    report.ok(f"project root {root}")
    # Both are project constraints, not preferences: a space breaks the quoting of the
    # autostart command and the .cmd launchers, and OneDrive rewrites files underneath a
    # running process.
    if " " in str(root):
        report.fail(f"the project path contains a space: {root} -- move the directory "
                    f"somewhere like C:\\Tools\\ptt-whisper")
    if "onedrive" in str(root).lower():
        report.fail(f"the project is inside OneDrive: {root} -- move it outside the "
                    f"synced tree")
    interpreter = root / ".venv" / "Scripts" / "pythonw.exe"
    if interpreter.is_file():
        report.ok(f"pythonw for the background instance: {interpreter}")
    else:
        report.fail(f"{interpreter} is missing -- run `uv sync` in {root}")


# ------------------------------------------------------------------ 2. packages
def check_packages(report: Report) -> None:
    for module, label in (
        ("faster_whisper", "faster-whisper"),
        ("ctranslate2", "ctranslate2"),
        ("av", "PyAV (mp3 archiving and resampling)"),
        ("sounddevice", "sounddevice (capture)"),
        ("numpy", "numpy"),
        # GigaAM's three, which are dependencies of this project whether or not that
        # engine is in the set: onnxruntime and pyyaml arrive transitively with
        # faster-whisper and ctranslate2 anyway, and relying on a transitive dependency
        # is how a package disappears in somebody else's release.
        ("onnxruntime", "onnxruntime (GigaAM)"),
        ("sentencepiece", "sentencepiece (GigaAM tokenizer)"),
        ("winrt.windows.media.control", "winrt (pausing media over SMTC)"),
    ):
        try:
            imported = __import__(module, fromlist=["__version__"])
        except ImportError as exc:
            report.fail(f"{label}: {exc}")
            continue
        report.ok(f"{label} {getattr(imported, '__version__', '')}".rstrip())


# ------------------------------------------------------------------ 3. gpu
def check_gpu(report: Report) -> None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.warn(f"nvidia-smi did not run ({exc}); DEVICE in config.py is 'cuda' on "
                    f"purpose, so without an NVIDIA GPU the next check fails loudly "
                    f"rather than falling back to a slow CPU path")
        return
    if result.returncode != 0:
        report.warn(f"nvidia-smi exited {result.returncode}: {result.stderr.strip()}")
        return
    line = result.stdout.strip().splitlines()[0]
    report.ok(line)
    try:
        major = int(line.split(",")[1].strip().split(".")[0])
    except (IndexError, ValueError):
        return
    if major < MIN_DRIVER:
        report.warn(f"driver branch r{major} -- fine on Ada and earlier, but an "
                    f"RTX 50xx needs r{MIN_DRIVER}+ for sm_120 kernels")


# ------------------------------------------------------------------ 4. model
def check_model(report: Report) -> None:
    from . import engines, settings

    running, engines_source = settings.effective_engines()
    paste_engine, _paste_source = settings.effective_paste_engine()
    check_engine_set(report, running, paste_engine, engines_source)
    if engines.WHISPER in running:
        model_dir, source = settings.effective_model_dir()
        directory = Path(model_dir)
        gaps = model.missing(directory)
        if gaps:
            report.fail(f"model incomplete: {', '.join(gaps)} (from {source}) -- run "
                        f"`ptt setup` or `ptt setup --model-only`")
            # The lifetimes are still worth reporting on a machine whose Whisper weights
            # are incomplete: the other engine in the set may be the one doing the work.
            check_model_policy(report, running)
            return
        report.ok(f"{directory} (from {source}) ({model.size_gb(directory):.2f} GB)")
    check_model_policy(report, running)


def check_engine_set(report: Report, running: list[str], paste_engine: str,
                     source: str) -> None:
    """Which recognisers this machine runs, and whether each one's model is installed.

    A missing model for an engine that is *in the set* is a failure, not a warning: the
    set is what every dictation is fed to, so a model that is not there is a dictation
    that is about to go wrong. An engine that is merely *available* and not configured is
    not mentioned at all -- `doctor` decides whether something is wrong, and not having
    asked for GigaAM is not.
    """
    from . import engines, gigaam, settings

    labels = ", ".join(
        f"{name}{' (pasted)' if name == paste_engine else ''}" for name in running)
    report.ok(f"engines: {labels} (from {source})")
    shared = {device: names for device, names in engines.devices(running).items()
              if len(names) > 1}
    for device, names in shared.items():
        report.warn(f"{' and '.join(names)} both run on the {device}: they will not "
                    f"overlap, they will add up")
    if engines.GIGAAM in running:
        directory = Path(settings.effective_gigaam_model_dir()[0])
        gaps = gigaam.missing(directory)
        if gaps:
            report.fail(f"the GigaAM model is incomplete: {', '.join(gaps)} -- run "
                        f"`ptt setup` or install it from the chooser's Engines tab")
        else:
            report.ok(f"{directory} ({gigaam.size_mb(directory):.0f} MB)")


def check_model_policy(report: Report, running: list[str] | None = None) -> None:
    """How long each engine's model stays in memory -- see MODEL_POLICY and GIGAAM_POLICY
    in config.py.

    Reported in the *model files* step rather than next to the load in the inference step
    below, for two reasons: it is answerable without a GPU (so `ptt setup
    --skip-inference` still shows it), and what a load costs on this machine is already
    the line the inference step prints.

    One line per engine in the set since 2026-09-14, and only for engines in the set: a
    policy for a recogniser this machine does not run is not a fact about this machine.
    `running` defaults to the configured set so that a caller with one already in hand --
    `check_model`, which has just used it -- does not read settings.json twice.

    Whether a *running* PushToTalk is holding a model at this moment is deliberately
    not reported. `doctor` is a separate process; the running instance publishes only its
    build, in the tray window's text (see `service.instance_build`), and inventing an IPC
    to ask would be a new surface for one line of output. The policy is the half that can
    be answered honestly from here.
    """
    from . import settings

    if running is None:
        running, _source = settings.effective_engines()
    for name in running:
        try:
            policy, source, idle_min, idle_source = \
                settings.effective_engine_lifetime(name)
        except KeyError:
            # The engine registry and the settings table have drifted apart, which is a
            # bug in this build rather than a misconfigured machine -- but doctor's job
            # is to say what it found, so it says it.
            report.warn(f"{name} has no model-lifetime setting in this build")
            continue
        if policy == "cached":
            detail = f", loaded on demand and dropped after {idle_min:g} idle " \
                     f"minute(s) (from {idle_source})"
        elif policy == "always":
            detail = ", loaded at startup and kept there"
        else:
            detail = ", loaded for each dictation and dropped after the paste"
        report.ok(f"{name}: {policy!r} (from {source}){detail}")


# ------------------------------------------------------------------ 5. inference
def check_inference(report: Report) -> None:
    """Load the model and decode. Slow, and the check that actually proves the install."""
    from . import engines, settings

    if report.failures:
        report.warn("skipped -- fix the failures above first")
        return
    running, _source = settings.effective_engines()
    if engines.WHISPER not in running:
        # Not a failure and not a gap in the check: there is no Whisper model to prove
        # on a machine that does not run one. The engine set is already reported above,
        # and `check_engine_set` has already failed the run if the engine it *does* use
        # has no model.
        report.ok(f"skipped -- the engine set is {', '.join(running)}, no whisper in it")
        return
    from .asr import Engine

    engine = Engine()
    try:
        took = engine.load()
    except Exception as exc:  # noqa: BLE001 -- whatever it is, it is the answer
        report.fail(f"the model would not load ({type(exc).__name__}: {exc})")
        return
    report.ok(f"loaded {engine.compute_type} (from {engine.compute_type_source}) "
              f"on {cfg.DEVICE} in {took:.1f} s")
    report.ok(f"batch_mode={engine.batch_mode!r} (from {engine.batch_mode_source})")
    started = time.monotonic()
    try:
        engine.warm_up()
    except Exception as exc:  # noqa: BLE001
        report.fail(f"decoding failed ({type(exc).__name__}: {exc}); "
                    f"CUBLAS_STATUS_NOT_SUPPORTED here usually means compute_type="
                    f"{engine.compute_type!r} (from {engine.compute_type_source}) has no "
                    f"kernel on this GPU -- float16 is the default that works everywhere "
                    f"tried so far (see CLAUDE.md, 'float16 is mandatory, int8 is "
                    f"broken'); the chooser's \"Model\" tab changes it per machine, and "
                    f"CTranslate2's own upstream fix for this (CTranslate2#1865/#1937) is "
                    f"worth re-checking occasionally -- see BACKLOG item 9")
        return
    report.ok(f"decoded 0.3 s of silence in {time.monotonic() - started:.1f} s "
              f"-- the whole CUDA path works")


# ------------------------------------------------------------------ 6. hardware
def check_microphone(report: Report) -> None:
    from . import recorder, settings

    try:
        devices = recorder.input_devices()
    except Exception as exc:  # noqa: BLE001
        report.fail(f"could not enumerate input devices ({type(exc).__name__}: {exc})")
        return
    if not devices:
        report.fail("no input devices at all -- is a microphone plugged in and enabled?")
        return
    mic, source = settings.effective_mic()
    try:
        resolved = recorder.Recorder(
            mic, cfg.SAMPLE_RATE, cfg.HOST_API_ORDER
        ).resolve_device()
    except recorder.MicNotConfigured:
        # Informational, not a failure: a fresh machine with nothing chosen yet is a
        # legitimate first-run state now that there is no config.py default to fall
        # back to. `ptt doctor`/`ptt setup` exit 0 on this, unlike a real mismatch below.
        report.warn("microphone not configured yet -- Ctrl+Alt+M or `ptt mic` chooses one")
    except recorder.DeviceNotFound:
        names = "\n".join(f"             {d['name']}" for d in devices)
        # Worth spelling out: an HD Audio input endpoint disappears from the list
        # entirely when nothing is in the socket, which presents exactly like a wrong
        # setting but is fixed with a cable rather than an edit.
        report.fail(f"microphone = {mic!r} (from {source}) matches none of these:\n"
                    f"{names}\n"
                    f"           run `ptt mic` to choose one, or plug the microphone in "
                    f"if it should be there")
    else:
        report.ok(f"microphone (from {source}) resolves to [{resolved['index']}] "
                  f"{resolved['name']} ({resolved['api']})")


def check_icons(report: Report) -> None:
    # The fallback differs per icon and the warning says which, because the two are not
    # equally bad: without the idle or recording icon the tray becomes a generic Windows
    # icon and stops looking like this program, while without the update badge it is only
    # the badge that is missing -- `tray.Tray._load_icon` falls back to the idle icon
    # there on purpose (see CLAUDE.md's update-check decision).
    for label, path, fallback in (
        ("idle icon", cfg.ICON_IDLE, "the stock Windows icon"),
        ("recording icon", cfg.ICON_RECORDING, "the stock Windows icon"),
        ("update badge icon", cfg.ICON_UPDATE, "the idle icon, so an available update "
                                               "shows in the tooltip and menu but not "
                                               "on the icon"),
    ):
        if Path(path).is_file():
            report.ok(f"{label}: {path}")
        else:
            report.warn(f"{label} missing: {path} -- run "
                        f"`uv run python tools/make_icon.py`; the tray falls back to "
                        f"{fallback} meanwhile")


# ------------------------------------------------------------------ driver
STEPS = (
    ("interpreter and layout", lambda r, root: check_environment(r, root)),
    ("python packages", lambda r, root: check_packages(r)),
    ("gpu and driver", lambda r, root: check_gpu(r)),
    ("model files", lambda r, root: check_model(r)),
    ("loading the model and decoding on the gpu", lambda r, root: check_inference(r)),
    ("microphone and icons", lambda r, root: (check_microphone(r), check_icons(r))),
)


def run(root: Path, *, skip_inference: bool = False) -> Report:
    """Every check, printed as it goes. Returns the report for the caller to judge."""
    report = Report()
    for index, (title, step) in enumerate(STEPS, start=1):
        if skip_inference and "decoding" in title:
            continue
        print(f"[{index}/{len(STEPS)}] {title}")
        step(report, root)
        print()
    return report


def main(root: Path) -> int:
    print(f"pushtotalk doctor -- {root}\n")
    report = run(root)
    if report.failures:
        print(f"NOT READY -- {len(report.failures)} problem(s):")
        for failure in report.failures:
            print(f"  - {failure.splitlines()[0]}")
        return 1
    if report.warnings:
        print(f"READY, with {len(report.warnings)} warning(s). Hold "
              f"{cfg.HOTKEY_REC} and speak.")
        return 0
    print(f"READY -- everything checks out. Hold {cfg.HOTKEY_REC} and speak.")
    return 0
