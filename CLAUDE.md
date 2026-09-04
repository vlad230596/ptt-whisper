# Whisper Push-to-Talk Dictation

Local Russian push-to-talk dictation for Windows 11. Hold F1, speak, release — the
recognised text is pasted into the window that was focused when you started speaking.
Press F2 afterwards to show the review window on that dictation — replay it, rate it,
correct it, decode it again under other settings — and F2 again to hide it. Nothing leaves
the machine.

User-facing documentation is [README.md](README.md); ideas not yet done are in
[BACKLOG.md](BACKLOG.md); installing on another machine is
[deploy/DEPLOY.md](deploy/DEPLOY.md); everything known about running a second local model
to clean up the transcript is [LOCAL_LLM.md](LOCAL_LLM.md), and none of it is wired into
the app. This file is the working context: what must not be
broken, and why each decision is what it is.

## Goals and hard constraints

Set by the project owner and not up for silent revision:

- **Fully local.** No cloud STT, no telemetry.
- **GPU inference** on an RTX 5080 (Blackwell, sm_120 / CC 12.0).
- **Model `large-v3`**, Russian, with English technical terms coming out in latin script
  and correct case.
- **`float16` always** — see the first decision below. This one is a hardware fact, not a
  preference.
- **All paths without spaces and outside OneDrive.**

**Superseded, deliberately.** The original constraints — "engine is the standalone
Purfview Faster-Whisper-XXL exe", "no Python wrappers", "glue is AutoHotkey only" — were
relaxed by the owner and the project was rewritten in Python. Do not restore them and do
not treat surviving mentions in old `dataset/` notes as current. What replaced them is
below under *History*.

## Stack

| Layer | Component | Version |
|---|---|---|
| ASR | faster-whisper (CTranslate2), model resident in VRAM | 1.2.1 / ct2 4.8.1 |
| Model | faster-whisper-large-v3, float16, local copy | 2.88 GB |
| CUDA | cuBLAS + cuDNN from pip, no toolkit installed | cu12 ≥12.8 / cudnn ≥9.7 |
| Audio in | sounddevice (PortAudio, WASAPI first) | 0.5.5 |
| Audio out | PyAV for mp3 and resampling — no `ffmpeg.exe` anywhere | 18.0.0 |
| Windows | ctypes against user32/kernel32/gdi32/shell32/ole32 | — |
| GUI | Dear PyGui, for the microphone chooser only | 2.3.1 |
| Media | winrt, SMTC session control | 3.2.x |
| Runtime | CPython, managed by uv | 3.13.9 |

No pywin32, no AutoHotkey, no external processes on the dictation path. The one
exception is deliberate and quarantined: the review window's experimental Cleanup
tab runs a `llama-server` child while that tab is open -- see the decision below
and LOCAL_LLM.md.

## Layout

```
D:\Git\ptt-whisper\
├─ pushtotalk\        the application (see the module table in README.md)
├─ tests\             859 unit + integration tests, pytest  (all green)
├─ tools\             make_icon.py, selftest.py — developer tools only
│  └─ llmclean\       the post-ASR cleanup benchmark; findings in LOCAL_LLM.md
├─ deploy\            Setup.ps1 + DEPLOY.md — bootstrap for a new machine
├─ models\            faster-whisper-large-v3, fetched by `ptt setup`
├─ dataset\           ptt_<stamp>.mp3 + ptt_<stamp>.json (one record per utterance, schema 2)
├─ logs\              pushtotalk.log (rotating)
├─ assets\            generated .ico files
├─ ptt.cmd            CLI wrapper; StartPushToTalk.cmd (background), Dev.cmd (console)
├─ .gitattributes     one line: export-subst on pushtotalk/_build_stamp.txt (see version.py)
├─ settings.json      written by the app: mic + ASR + the two hotkey overrides (absent until any is set)
└─ pyproject.toml     + uv.lock, .python-version
```

A git repository since 2026-08-13, when the project moved out of `C:\Software\Whisper` —
the working copy *is* the checkout, model and all. `.gitignore` keeps out what must not
travel: the venv (rebuilt by `uv sync`), the 3 GB model (fetched by `ptt setup`), the
logs, `settings.json` (this machine's microphone and whichever ASR/hotkey overrides are set) and
`dataset/` — the owner's voice
recordings, which stay on the machine that produced them and are the material for tuning
`HOTWORDS` and `HALLUCINATIONS`. So a fresh clone is code only, and `ptt setup` fills in
the rest.

`MODEL_DIR`, `LOG_DIR` and `DATA_DIR` in `config.py` are derived from the project root,
so the directory can be moved or copied and still runs. Everything else tunable is in
that one file, with the measurement behind each value in the comment above it — with
exactly one exception, `settings.json`, described below.

## Decisions, with the evidence behind them

### float16 is mandatory on this GPU, int8 is broken here — but it is now a per-machine setting
int8 on the RTX 5080 fails with `CUBLAS_STATUS_NOT_SUPPORTED`; float16 works (generic GEMM
+ PTX JIT). `DEVICE = "cuda"` is explicit so a CPU fallback fails loudly instead of quietly
making dictation slow.

This is a known upstream issue, not something diagnosed from scratch here:
[OpenNMT/CTranslate2#1865](https://github.com/OpenNMT/CTranslate2/issues/1865) (matched by
a second report on the same card, [Purfview/whisper-standalone-win#403](https://github.com/Purfview/whisper-standalone-win/issues/403)).
The root cause per the fix, [PR #1937](https://github.com/OpenNMT/CTranslate2/pull/1937),
is narrower than "no int8 kernels for sm_120": cuBLAS's int8 kernels fail when a matrix
dimension is not a multiple of 4, and Whisper's vocabulary (51865 or 51866 tokens) is not
one. The fix — disable int8 outright on sm_120 rather than pad around it — landed in
CTranslate2 **v4.6.2** (2025-12-05), which is older than the **4.8.1** this project pins.
So the pinned library already refuses int8 on the RTX 5080 by itself; `COMPUTE_TYPE =
"float16"` here is belt-and-suspenders, not the only thing standing between this project
and the crash. Worth re-verifying on the RTX 5080 itself — see BACKLOG item 9.

This is specifically the RTX 5080 (Blackwell, sm_120) finding, not a statement about int8
on every GPU — it is the cuBLAS-12.x-on-sm_120 kernel gap that is broken, not int8 as
such. Verified in the field on a second machine (GTX 1650 Ti, Turing, sm_75, 4 GB VRAM),
which has real DP4A int8 support and does not hit `CUBLAS_STATUS_NOT_SUPPORTED` at all:
`int8_float16` there decoded the real dictation samples in `dataset/` (short, medium and
long clips) to **byte-identical transcripts** against `float16`, **4.2×–4.8× faster**, at
roughly half the VRAM (3827 MiB → 1939 MiB). That is a per-machine result, not a reason to
change the project default — the RTX 5080 stays on `float16`.

What it changes is that `COMPUTE_TYPE` in config.py is now only the *default*, overridable
per machine — `compute_type` is one of six ASR settings `settings.json` can override
(chooser -> "Model" tab, alongside `model_dir`, `batch_mode`, `batch_above_sec`,
`batch_size`, `hotwords`), the same mechanism the microphone already used
(`settings.effective_compute_type()`). `ptt doctor` and `ptt devices` report which one is
in force and where it came from. Unlike the microphone, `compute_type`/`model_dir` need a
restart: the resident `WhisperModel` is built once at startup in `Engine.load()` and there
is no reload path, so switching either live is untested territory (unclear whether the old
model's CUDA/VRAM handles would even be released). `batch_mode`/`batch_above_sec`/
`batch_size`/`hotwords` are the opposite case — read fresh on every `transcribe()` call
(`settings.effective_batch_mode()` / `effective_batch_above_sec()` / `effective_batch_size()`
/ `effective_hotwords()`), so they apply to the very next dictation for free, no restart,
covered by `tests/test_asr.py`. `batch_mode` itself exists because a huge `batch_above_sec`
was being used on one machine as a hack to force pure sequential decoding, and a magic
number is not a real setting — `batch_mode = "sequential"` says it outright (`"batched"` is
the mirror image, always batched; `"adaptive"` consults `batch_above_sec`). See `asr.py`'s
`transcribe()` for the three-way branch, `settings.VALID_BATCH_MODES` for the values, and
the next decision below for why `"sequential"`, not `"adaptive"`, is now the *default*.

### The model stays in VRAM — this is what the rewrite bought
The subprocess engine mapped ~1.5 GB of DLLs and the 3 GB model on *every* utterance:
6.2 s warm, 11.0 s cold before a word was decoded. Now the process pays it once at
startup and each utterance costs only inference. Same 35.4 s recording: **20.9 s → 2.06 s
sequential, 11.2 s → 1.54 s batched.** Real dictations in the log run 0.3–0.7 s of ASR
for 2.5–8.7 s of speech.

### `vad_filter=True` is not optional, and it is not the default
faster-whisper's Python API leaves it off; the bundled exe had it on. Without it, an
accidental tap on a quiet room produces a confident hallucination — measured on 2.5 s of
silence and 2.5 s of room noise, both gave *"Subtitles by the Amara.org community"*, and
earlier runs echoed the initial prompt's term list back as a sentence. With it, both come
back empty. On real speech it changes nothing: the same 35 s utterance decoded to a
byte-identical 526 characters either way. The warm-up passes `vad=False` on purpose — VAD
would throw the silence away, the warm-up would "take" 0.0 s, and the first real
utterance would pay the cost the warm-up exists to avoid.

### `initial_prompt` built from `HOTWORDS` — the single most valuable setting
One list, used both as `hotwords` and, comma-joined, as the initial prompt. Measured:
exact-case term hits **7/8 → 8/8** (`RemoteTracking` was being lowercased by `hotwords`
alone), sentence punctuation restored, and a 100 %-reproducible hallucination eliminated.
Casing is taught by the prompt, so write each term exactly as it should appear.

### Batching is available above 15 s, but is no longer on by default
Batched inference decodes VAD chunks in parallel; below `BATCH_ABOVE_SEC` there is one
chunk, nothing to parallelise, and it is slower, which is still true and is what
`BATCH_ABOVE_SEC = 15` encodes. What changed is whether the *default* `BATCH_MODE` reaches
for batching at all above that threshold: the original single-clip measurement (35.4 s,
RTX 5080, float16: 2.06 s sequential -> 1.54 s batched, a 25% win) does not hold up as a
project-wide default — see the compute_type/batch_mode decision above and BACKLOG item 10
for the 44-file measurement that changed it to `"sequential"`. `"adaptive"` (this
paragraph's original behaviour) is still there, opt-in per machine.

**Re-measured on the reference RTX 5080 itself, 2026-08-20** (BACKLOG item 10 asked for
this explicitly): 107 dataset files over `BATCH_ABOVE_SEC`, same production options —
overall speedup 1.71x by total decode time, or 1.37x excluding 4 outlier files where the
sequential decode ran 3-7x slower than its own length predicted (a pattern that looks like
the temperature-fallback degeneration in "Known limitations" below, costing time rather
than producing visibly bad text). Median per-file speedup 1.18x. So this GPU does *not*
show the same near-1x picture the GTX 1650 Ti did — real speedup, in the 20-70%
range depending how the outliers are counted. But the punctuation-loss mechanism is present
here too: 9 of 107 files (8.4%, vs. 18% on the Turing card) lost more than half their
punctuation density when batched, and the transcript differed between pipelines on 86% of
files. The project-wide default is left at `"sequential"` regardless — that call belongs to
whoever weighs this machine's own speed-vs-punctuation-risk trade-off, not to this
re-measurement — but `settings.json`'s `batch_mode: "adaptive"` or `"batched"` is now a
better-informed per-machine choice on this hardware than it was before. Full per-file data
and the reconciling discussion are in BACKLOG item 10.

### The paste target is captured on key-down
Recognition takes a second or two, by which time focus has often moved. The target window
is remembered at key-down, re-activated before pasting, and focus is handed back
afterwards (`RESTORE_FOCUS`). If the target is gone the text is deliberately **left on the
clipboard** rather than pasted somewhere wrong.

### The clipboard is not restored afterwards
Both this program and the AutoHotkey version used to put the old contents back on a
600 ms timer. That races with the target's own clipboard read: under load the target reads
after the timer fires and pastes the *previous* contents instead of the dictation.
Reproduced at a 900 ms stall, fixed by removing the restore entirely. The write itself is
synchronous and immediately readable even on a saturated CPU, so the timer was the bug. A
longer timer would only narrow the window and would still clobber anything copied
meanwhile.

### CUDA libraries are loaded by absolute path before importing faster_whisper
CTranslate2 resolves cuBLAS with a bare `LoadLibrary("cublas64_12.dll")` at the moment of
the *first encoder call*, and that lookup ignores `os.add_dll_directory`. Verified: with
the directories added, model construction succeeds and the first `encode()` still fails
with "Library cublas64_12.dll is not found", while loading the same file by absolute path
through ctypes succeeds. Hence `cudalibs.preload()`, called before the import, once.
This is also why `tools/doctor.py` decodes something instead of probing for CUDA.

### Not a Windows service, and two different autostarts
A service runs in session 0: it cannot install a keyboard hook for the interactive
desktop, see the foreground window, or paste into it. `service.py` manages an ordinary
detached user process with the same start/stop/status surface. The Run key starts it
unelevated; a logon task with highest privileges is the only way to start it elevated
without a UAC prompt every login, and the only way it can hook over elevated windows.
`ptt status` reports both, so a machine cannot quietly end up on the weaker one.

### The version is resolved from the git tag, never typed in (2026-08-29)
The owner's ask, and the reason for it: *"мы делаем много разных экспериментов"* — with
several builds a day the useful question is not "what does `__init__.py` say", it is *is
the instance in the tray the code I just changed?* A hand-maintained string cannot answer
that; it is only correct on the commit that bumped it. So `version.py` resolves it, from
three sources in order, and `describe()` caches the result for the process:

* **`pushtotalk/_build_stamp.txt`**, when substituted. `.gitattributes` marks it
  `export-subst`, so the `git archive` that `release.yml` already publishes fills in
  `$Format:%(describe:tags)$`, `%H` and `%cI` as it packs. That is what makes a
  downloaded release know its own tag with no `.git` directory anywhere near it —
  verified against a real `git archive` of a commit object, not assumed. In a working
  copy the placeholders stay literal, which is precisely how the two are told apart
  (`parse_stamp` returns `None`, and there is a test that the file in the repo is still
  in that state).
* **`git describe --tags --always --dirty`** plus `git log -1 --format=%cI`, run in the
  project root. The normal case here, since the working copy *is* the checkout. No tag
  gives the short commit, a tag on the nose gives `v1.2.3`, commits past one give
  `v1.2.3-4-gabc1234`, and an edited tree says `-dirty` — which is the state the owner is
  in most of the time and the one most worth seeing.
* **`__version__`**, with no date and `source` reading `"package"`, when there is
  neither. Honest about knowing nothing more precise rather than inventing a date.

Two things there are load-bearing rather than tidy. **Every `git` subprocess passes
`CREATE_NO_WINDOW`** — this module is imported by a process running under a windowed
interpreter, and the next decision is entirely about what happens when a subprocess in
that position does not. And **`--version` is a custom argparse action, not
`action="version"`**, because the stock one wants its string when the parser is built,
which would make every `ptt stop` and `ptt status` pay for a `git describe` it never
prints.

**Where it shows up, and why the tray window text is one of the places.** The greyed
first line of the tray menu (`MenuItem(..., enabled=False)`, new in `tray.py`; Windows
will not return a greyed item from `TrackPopupMenu`, so it is a label and its action is
unreachable by construction), the settings window's viewport title, `ptt --version`, `ptt
doctor`, and one `log.info` at startup. `ptt status` is the interesting one: it prints
**two** lines, `this checkout:` and `running build:`, because those differ exactly when
the question is worth asking — an instance left running from before the last edit. The
running instance publishes its build in the *window text* of its hidden tray window and
`service.instance_build()` reads it back with `GetWindowTextW`. No PID file, no IPC, no
new port: `find_instance()` matches on the window **class**, so the text was free real
estate. An instance started by an older build has the class name there instead, and that
is reported as `unknown -- started by an older build` rather than guessed at — seen
working on the first run, against the app this change replaced.

**The commit date is not what the owner needed, and the first version of this shipped
it in the wrong place (corrected 2026-08-29, the same day).** `Build.short()` originally
read `471ab98-dirty (2026-08-27 09:41)` and that whole string went into the tray line, the
window text and the settings title. The owner read it and said the date looked like it was
not updating -- correctly: *"у меня много отправок, они перезапускаются. И тут я могу
понять, запустилась она 5 минут назад или 3 часа назад"*. A commit date is identical
across every restart of the same commit, so next to a running instance it reads as a build
stamp stuck in the past, and the question actually being asked -- **is this the instance I
just restarted?** -- it cannot answer at all.

So the date moved and changed meaning:

* `Build.short()` is now the version and nothing else, and that is what goes anywhere
  next to a running instance.
* `Build.line()` (for `--version`, `doctor`, the log) labels its date **`commit`**
  explicitly rather than leaving it bare, so the two can no longer be confused.
* The tray line and `ptt status` carry the **process's own start time** instead:
  `PushToTalk 471ab98-dirty — running 3h 12m (since 20:22)`, and `started: 2026-08-29
  23:43:50 -- running 4s`. `version.format_age` is the shared formatter -- two units at
  most, never a zero unit, since one significant figure is the whole requirement.

Two consequences worth knowing. **The tray line had to become a callable**
(`MenuItem.label: str | Callable[[], str]`, resolved by `MenuItem.text()` inside
`_show_menu`): the menu is built once and shown for the life of the app, so a string fixed
at construction can carry a version but not an age. A label that raises degrades to
`(unavailable)` rather than taking down the only menu that reaches Quit, and `text()` --
not the raw label -- is what the `"-"` separator check compares against. **And `ptt
status` asks Windows, not the instance**: `winapi.process_start_time` calls
`GetProcessTimes` on the window's pid, so it is right for an instance started by a build
that predates all of this, which is exactly the instance whose age you want to know. The
in-process tray line uses its own `App._app_started` wall clock instead -- wall clock
because the line prints a time of day too, and named apart from `_ProgressTicker._started`
and `_TrayTicker._started`, which are per-recording and monotonic.

Verified on the live menu rather than only in tests, by posting the tray's own
`_WM_TRAY`/`WM_RBUTTONUP` to the running instance and reading the popup back with
`MN_GETHMENU` + `GetMenuStringW`: item 0 is
`PushToTalk 471ab98-dirty — running 34s (since 23:43)`, greyed.

The review window deliberately did **not** get the build in its title: `review.WINDOW_TITLE`
is the string `_find_own_window()` matches on to subclass its own viewport (see "F2 shows
the review window"), and making it vary per build would put a moving part into a lookup
that exists to be exact.

### The stray console window: `DETACHED_PROCESS` was the bug, and uv's `pythonw.exe` is why (2026-08-29)
Reported by the owner: a console window sits there for as long as the app runs, both
after `ptt start` and when the review window opens. Everything in this project already
launched through `service.pythonw()` with `DETACHED_PROCESS | CREATE_NO_WINDOW`, which
reads like it could not possibly show a window. Measured rather than reasoned about:

**Under uv, `.venv\Scripts\pythonw.exe` is not a windowed interpreter at all.** It is a
trampoline — byte-identical to the venv's `python.exe`, 45,568 bytes, PE subsystem byte
**3 (console)**, not 2 — and the process tree shows what it launches:
`.venv/Scripts/pythonw.exe` -> the base `python.exe` under
`uv/python/cpython-3.13-...`, the **console** one, not its `pythonw` sibling. CLAUDE.md
already recorded half of this ("the `Popen` pid is not the interpreter's pid") without
noticing what it implied.

Creation flags are not inherited by a grandchild. So:

| flags on the trampoline | trampoline's console | grandchild | result |
|---|---|---|---|
| `DETACHED_PROCESS \| CREATE_NO_WINDOW` | none at all | Windows allocates it a fresh one | **a visible console window, for the life of the app** |
| `CREATE_NO_WINDOW` | one with no window | inherits that | nothing on screen |

Counted directly, by enumerating `ConsoleWindowClass` windows before and after each
spawn. `DETACHED_PROCESS` was doing the damage precisely by being thorough. Dropping it
costs nothing it was there for: `CREATE_NO_WINDOW` still gives the child its **own**
console rather than the parent's, so closing the window `ptt start` was typed into does
not send the background app a control event. Both `service.start()` and
`App._spawn_review()` are one flag lighter now, and both are pinned by a test that
asserts `DETACHED_PROCESS` is *absent*, not merely that the value happens to match.

**The two launches that cannot pass creation flags at all get `--hide-console` instead.**
The autostart Run key, the logon task (`service.autostart_command()`) and
`StartPushToTalk.cmd` are strings handed to a shell; there is no `creationflags` to set,
so the shell hands the console-subsystem trampoline a real console window. `ptt run
--hide-console` makes the app hide its own, in `cli._run` **before `app` is imported**, so
the flash lasts as long as interpreter startup and not as long as loading the audio and
CUDA machinery.

Two findings behind the shape of that flag, both measured:

* **Hiding, not `FreeConsole()`.** Freeing leaves the window standing, because the
  trampoline parent is still attached to the same console — `GetConsoleProcessList`
  reports two processes — and a console outlives any one of them detaching.
  `ShowWindow(GetConsoleWindow(), SW_HIDE)` works on the first try.
* **A flag, not a heuristic.** The obvious discriminators do not survive contact.
  `sys.stdout.isatty()` is **true** in the bad case, because the trampoline re-execs the
  real interpreter with the new console's handles and the parent's `DEVNULL` redirection
  is lost with it; and the attached-process count is 2 both there and for an honest `ptt
  run` typed into cmd. A flag says which launch this is and nothing has to infer it —
  which also means `run --hide-console` in a real console is a no-op rather than a
  surprise, since there is no window of ours to hide.

Changing `autostart_command()` makes an existing Run-key entry compare unequal to the
expected one, which `autostart_status()` already reports as **stale** with both strings
printed. That is the correct outcome, not a regression: the entry really does start the
old way. `ptt autostart on` rewrites it.

### The app installs itself; PowerShell only bootstraps it
`deploy/Setup.ps1` does the three things that cannot be done from inside the app on a
machine with no Python — install uv, `uv sync`, hand over — and nothing else. The model,
the icons, the GPU check, the microphone, the PATH entry and autostart are `setup.py`,
`doctor.py` and `model.py` inside the package, where they reuse `config`, `recorder`,
`asr` and `service` instead of restating that knowledge in another language, and where
the test suite reaches them. PowerShell in this project has no tests and should stay
small enough not to need any. Project knowledge added to `Setup.ps1` is in the wrong
place.

`doctor` decides *whether something is wrong*; that judgement is what
`tests/test_setup.py` covers — an LFS pointer masquerading as weights, a PATH entry that
would be appended twice, a path with a space. Note the threshold monkeypatch in that
file: `MIN_WEIGHTS_BYTES` is a gigabyte, and writing a plausible `model.bin` at full size
once per test filled the disk and failed the run.

Setup does **not** persist settings. Choosing a microphone is the one step every new
machine needs and the one thing a copied `config.py` always gets wrong, so setup resolves
and reports it — but writing it back belongs to the settings work in flight, not to a
second mechanism invented in the installer.

Setup's closing hints prefix the commands with `.\` whenever the project directory is
missing from the *running process's* `PATH` — asked of `os.environ` through `path_with`, not
of the registry, because a PATH entry is read by a process when it starts and the shell
reading the hints started before it was written. It cost the owner a "command not found" on
the second machine, followed by PowerShell's own refusal to run `ptt` from the current
directory. The same summary also deduplicates its problem list: the GPU is checked in step 1
and again by `doctor` in step 6, so the driver warning arrived twice and the count disagreed
with the list beneath it.

### CI runs the tests; a release is the source, not a bundle
GitHub Actions has no GPU, no microphone and no interactive desktop, so `tests.yml` can only
run `-m "not integration"` — which is exactly the split the suite already has, because the
device list is faked through monkeypatch and only the focus-stealing tests are marked. Do
not try to make the GPU path run there; `ptt doctor` on a real machine is that test.

`release.yml` publishes a `git archive` of the tag plus `Install.cmd`. It is deliberately
not a frozen application: the CUDA libraries are 1,985 MB of the 2,239 MB venv and the model
is another 2,880 MB, against GitHub's 2 GB per-asset limit — item 7 in `BACKLOG.md` has the
measurements and what a real bundle would take.

### `settings.json` is the only file outside `config.py` the app writes to — fifteen keys now
Picking a microphone from a list and then having to edit Python to make it stick is not a
setting flow, and a program that rewrites its own source is worse than one with two
settings files. So the chooser writes `settings.json`. It started as one key (`mic`,
overriding `MIC`) and now holds fifteen: `mic`, eight ASR keys (`compute_type`,
`model_dir`, `batch_mode`, `batch_above_sec`, `batch_size`, `hotwords`, `speech_pad_ms`,
`audio_source`, for the reasons under "float16 is mandatory on this GPU..." above, "The
review window ... and `HOTWORDS` had to become live first" below, and "audio_source /
raw_capture_keep" below), one key in a small group of its own (`raw_capture_keep` — not an
ASR decoding option, see that same decision), and two hotkey keys (`hotkey_rec`,
`hotkey_review` — view/edit/restart, see the "Hotkeys tab" decision below). **Down from
eleven, and down from four hotkey keys to two**, since the 2026-08-20 change that moved
Settings/Review/Quit off global chords entirely (tray-click only) removed
`hotkey_mic`/`hotkey_quit`/`hotkey_review` outright — there is nothing left to override
for an action with no chord — and added a second one for F2. That second key was
`hotkey_mark` (the rating popup) until 2026-08-28 and is `hotkey_review` now that F2 shows
the review window; `hotkey_mark` is still read as a fallback when the new one is absent
(`settings._LEGACY_HOTKEY_KEYS`). `config.py` remains the default for all twelve and the hand-edited file. What
keeps that from being confusing is that **the source is always reported**: every
`effective_*()` accessor in `settings.py` (`effective_mic`, `effective_compute_type`,
`effective_model_dir`, `effective_batch_mode`, `effective_batch_above_sec`,
`effective_batch_size`, `effective_hotwords`, `effective_speech_pad_ms`,
`effective_audio_source`, `effective_raw_capture_keep`, `effective_hotkey_rec`,
`effective_hotkey_review`) returns the value *and* which file it came from. The microphone
one is logged at startup, printed by `ptt devices` and `ptt doctor`, and shown in the
chooser; the ASR ones are shown in the chooser's "Model" tab and by `ptt doctor` (except
`audio_source`, `speech_pad_ms`, `batch_above_sec`/`batch_size` and `hotwords`, none of
which `ptt doctor` prints individually — only `compute_type`/`model_dir`/`batch_mode` are,
because those are the ones `Engine.load()`/`effective_options()` resolve once and stash on
the `Engine` itself; the others are read straight from `settings.py` per call and were
never wired into `doctor.py`'s report); the hotkeys are shown in the chooser's "Hotkeys"
tab. **`hotwords` has had no persistent editor since 2026-08-25**: the review window's
hotwords box is now one of eleven per-call override fields and deliberately does *not*
save (see "The review window is a repair bench" below), so the key is currently set by
hand in `settings.json` or left at `config.py`'s default. **`audio_source` and
`raw_capture_keep` (added 2026-08-25, see below) got their chooser field the same day**:
the "Model" tab's `audio_source` combo and `raw_capture_keep` input, both saved by the same
"Save ASR settings" button as the other six ASR fields even though `raw_capture_keep` is
not one of them — `_Chooser._apply_asr_values` still only ever calls
`settings.set_asr_override()` for the seven real ASR keys (`compute_type`, `model_dir`,
`batch_mode`, `batch_above_sec`, `batch_size`, `speech_pad_ms`, `audio_source`), and a
sibling `_apply_capture_values` calls `settings.set_capture_override()` for
`raw_capture_keep` alone, with `micui._combine_save_hints` joining the two hint halves
under the one button (`micui.py`'s `_CAPTURE_FIELDS` comment has the reasoning for keeping
the two settings.py calls apart while sharing the screen real estate). Nothing in
`settings.py` raises when *reading* — a
truncated or hand-mangled file, or an invalid value for one key, degrades that one value
to its `config.py` default and says so in the log, since the file only ever holds a
preference. `set_mic`/`set_asr_override`/`set_capture_override`/`set_hotkeys` *do* raise on
an invalid value being written, same distinction `micui.py` and `cli.py` already made for
the microphone. Writes go through a temp file and `os.replace`. Do not add a second
override mechanism (registry, env vars); extend this one.

`set_hotkeys` is deliberately a separate function family from `set_asr_override`
(`_HOTKEY_KEYS`, not folded into `_ASR_KEYS`) even though the shape rhymes: hotkeys are
not an ASR setting, and their validation is different in kind, not just in field names.
Each provided chord spec must parse via `hotkeys.parse_chord` — the same parser the
keyboard hook itself uses, so a spec that would fail at hook-install time is rejected at
save time instead — and on top of that, the two *resulting* effective hotkeys (the one
just written, plus whichever of the other one was not touched by this call) must not
collide. The comparison is on parsed `Chord` objects, not raw strings, on purpose:
`"Ctrl+Alt+M"` and `"Alt+Ctrl+M"` must collide (same `Chord`) while `"F1"` and
`"Ctrl+Alt+F1"` must not — the latter is `HOTKEY_REC`'s own documented, intentional
exception in `config.py` ("a chord on the same key as HOTKEY_REC wins over dictation when
its modifiers are held"), and a naive string-equality check would have no way to
distinguish that legitimate case from an actual duplicate.

There is no `config.py` default for the microphone any more (see `MIC`'s removal below);
`effective_mic()` can therefore return `(None, "unconfigured")`, which every caller —
`recorder.resolve()` (raises `MicNotConfigured`, a `DeviceNotFound` subclass), `app.py`,
`cli.py`, `doctor.py`, `setup.py`, `micui.py` — has to treat as a legitimate first-run
state, not an error. `compute_type`/`model_dir` still fall back to a `config.py` default
because removing the GPU-specific default the way `MIC` was removed would leave a fresh
machine with no working ASR settings at all, which is a worse first run than "no
microphone yet" (a warning) ever was.

The running instance re-reads `mic` on every key-down, which is what lets `ptt mic` in a
console repoint a background instance without a restart — see `App._sync_mic()`. The
same is true of `batch_mode`/`batch_above_sec`/`batch_size`/`hotwords`/`speech_pad_ms`/
`audio_source`, read fresh by `asr.py` on every `transcribe()` call, and of
`raw_capture_keep`, read fresh by `app.py` before every raw-capture write. `compute_type`
and `model_dir` are not: the resident model is
built once in `Engine.load()` at process startup and there is no reload/unload path, so
those two need an actual restart of PushToTalk, same as editing `config.py` always did —
the chooser says so in its hint text after saving. The two `hotkey_*` keys are a third
restart tier, for a different reason again: `App.__init__` reads both
`effective_hotkey_*()` accessors exactly once, and `App.run()` builds `HookListener` and
the tray menu from that snapshot — there is no live teardown/reinstall of
`WH_KEYBOARD_LL`, so a saved hotkey change needs a restart to reach the hook at all. The
"Hotkeys" tab's save hint is unconditional for this reason (see below) rather than mixed
restart/live the way the ASR tab's is.

The chooser window itself is a `dpg.tab_bar()` with three tabs — "Microphone" (the
device table, level meter, and its buttons/footer, unchanged), "Model" (the ASR section,
unchanged apart from the new `batch_mode` combo), and "Hotkeys" (view/edit/restart-only
for the two chords that still exist, see below). Viewport title is "PushToTalk -
settings". Pure layout: no new mechanism, same `_build()`, same callbacks, same tags. The
`batch_mode` combo hides only `batch_above_sec` when set to `"sequential"` (it plays no
part there); `batch_size` is a sibling widget outside that sub-group, so it always stays
visible — it still matters for `"batched"` and for `"adaptive"` once triggered, in every
mode — see `micui._batch_above_visible()` and `_on_batch_mode_changed`.

### The "Hotkeys" tab is view/edit/restart-only, not live rebinding — and it shrank to two fields on 2026-08-20
The owner asked specifically for the narrower scope: see the bindings, edit them, save to
`settings.json`, apply on the next restart. **Not** in scope here: conflict detection
against whatever else on the system might already be bound to the same chord, or safely
tearing down and reinstalling `WH_KEYBOARD_LL` while the app keeps running — that is
real, separate work, tracked as the still-open half of BACKLOG.md item 5. Originally four
`dpg.add_input_text` fields (dictate, settings, quit, review dataset); now two (dictate,
review window) — see "F1/F2, and everything else moved to the tray" below for why the
other two were removed rather than just left in place, and "F2 shows the review window"
for why the second field is the review window again rather than the rating popup it was
between 2026-08-20 and 2026-08-28. Pre-filled from
`settings.effective_hotkey_*()` and labelled with the source, they feed a "Save hotkeys"
button that calls `settings.set_hotkeys()` (mirroring the "Model" tab's
`_apply_asr_values`/`_on_asr_save_clicked` shape almost exactly —
`_apply_hotkey_values`/`_on_hotkeys_save_clicked`, `micui._HOTKEY_TAGS`,
`_HK_REC`/`_HK_MARK`). The one deliberate divergence from the ASR tab: `_asr_save_hint`
has to combine a restart clause and a live-apply clause because `compute_type`/
`model_dir` need a restart while `batch_mode`/`batch_above_sec`/`batch_size` do not;
both hotkeys need a restart, so the hotkeys tab's success hint is the single fixed string
`"Saved -- restart PushToTalk to apply."` rather than a second dual-clause formula copied
from the ASR tab for no reason.

### F1/F2, and everything else moved to the tray (2026-08-20)
The owner's call, not derived: only the dictation key stays a *global* hotkey; Settings,
Review dataset and Quit dropped their chords (`HOTKEY_MIC`/`HOTKEY_QUIT`/`HOTKEY_REVIEW`,
and the matching `settings.json` keys, are gone from `config.py`/`settings.py` entirely,
not merely unbound) and are reachable only by clicking the tray menu — which was always
true regardless of whether a hotkey happened to also be bound, so nothing about *reaching*
those three actually changed, only how many global chords compete for the same keys on the
whole system. `HOTKEY_REC` itself moved `"F8"` → `"F1"` in the same change, freeing F8 and
giving `HOTKEY_MARK = "F2"` (below) a keyboard-adjacent, easy-to-reach-one-handed slot.
F1 carries the same shape of caveat F8 had — it is "Help" in a lot of software and is
swallowed globally while this runs — a tradeoff made deliberately, the same one, not a new
risk. The tray `MenuItem` labels for Settings/Review/Quit dropped their `f"...({chord})"`
suffix accordingly: there is nothing to show once there is no chord.

**F2 was `HOTKEY_MARK`, a rating popup over the last dictation, from 2026-08-20 to
2026-08-28.** Dictate, fix the paste in place, select the correction, press F2: a
hand-painted GDI popup (`rating.py`) offered Идеально / Нормально / Плохо, and a synthetic
Ctrl+C — told apart from "nothing selected" by `GetClipboardSequenceNumber` — captured the
selection as the correction. It is gone: `rating.py`, `tests/test_rating.py`,
`MARK_COPY_DELAY_MS`, `MARK_POPUP_TIMEOUT_MS`, `App._mark_last`/`_capture_selection`/
`_apply_rating` and `App._last_entry` were all deleted on 2026-08-28, when F2 became "show
the review window" (see the next section). Rating a dictation you cannot replay or
re-decode is a guess, and the review window can do both. What survives on purpose:
`paste.send_ctrl_c()` and `paste.read_clipboard_text()`, which are tested primitives worth
keeping even with no caller, and `archive.write_rating()`/`read_rating()`, which the
review window's own buttons now call.

**Two new archive sidecars, both optional and both read tolerantly.**
`archive.store()` gained keyword-only `duration_s`/`asr_ms` (`app.py` passes
`elapsed_ms / 1000`/the real decode time it already computed for the OSD and the log
line) and, when given, writes `<stem>.meta.json`. `archive.write_rating()` writes
`<stem>.rating.txt` (one of `ideal`/`normal`/`bad` — English tokens internally, the same
convention `archive.verdict()`'s `unreviewed`/`confirmed`/`corrected` already uses; the
Russian labels — `review.py`'s `RATING_BUTTONS` today, `rating.py`'s `LABELS` when this
was written — are UI-only). `archive.read_meta()`/
`read_rating()` return `None` on a missing or corrupt file rather than raising, matching
this project's house style for anything that only ever held a preference — every entry
archived before this landed has neither sidecar, and that is "nothing recorded", not an
error. `Entry` gained `meta`/`rating` fields (present-or-`None`, populated in
`list_entries()` the same way `raw_txt`/`fixed_txt` are); `archive.entry_for()` is the
per-stem half of that logic pulled out so `App._transcribe()` could build the `Entry` for
the recording it just archived without globbing the rest of `dataset/` for it. That caller
is gone with the rating popup — nothing in `app.py` holds an `Entry` any more, the review
process rescans on every show — but `entry_for()` itself is still the per-stem reader
`list_entries()` and `archive.entry_record()` are built on.

**`archive.looks_unpunctuated()` promotes the heuristic for the run-on/all-lower-case bug
into a real, tested function.** No sentence punctuation anywhere in the text, and the
first letter is not upper-case — the exact shape described under "Known limitations"
below. A heuristic, not a detector (a legitimately short, unpunctuated utterance can
false-positive), which is an acceptable cost for something meant to catch the eye while
scrolling the review table, not to gate anything.

**The review table (`ptt review`) grew from one hand-formatted label per row to a real
`dpg.table`**, same shape as `micui.py`'s device table (`add_table_column` +
`table_row`, a `span_columns=True` selectable in the first column so the whole row stays
clickable): Date, Preview, Verdict, Rating, Chars, Duration, ASR, Flag. `row_label()` is
gone, replaced by one pure, individually-tested function per column
(`stamp_text`/`preview_text`/`flag_text`/`duration_text`/`asr_text`/`rating_text`) —
`Chars` is `len(text)`, always available; `Duration`/`ASR` read `archive.read_meta()` and
show an em dash for the (currently all pre-existing) entries with no `.meta.json`;
`Rating` reads `archive.read_rating()`, em dash if none, and is written by the three
rating buttons above the table (2026-08-28); `Flag` shows `"!"` when
`archive.looks_unpunctuated()` is true and/or `"[raw]"` when the hallucination filter
dropped something for that entry (both, either, or neither) — folding the old row label's
`[raw]` marker into this column rather than dropping it.

### F2 shows the review window, and that window is now kept alive and hidden (2026-08-28)
The owner's ask, in their own framing: opening Review should be faster than it is, and
*"ничего страшного, если она всегда у нас будет жить, мы ее будем просто скрывать"* — plus
F2 always opens Review. Both halves are decisions, not derivations; what follows is what
they cost and how they are implemented.

**What "slow" actually was, measured before changing anything.** A warm `ptt review` from
nothing is ~0.85 s end to end on this machine: 0.33 s imports (numpy + sounddevice
dominate; dearpygui itself is 0.01 s), 0.01 s `create_context()`, 0.11 s scanning 218
archived recordings, 0.16 s `_build()` (viewport, `setup_dearpygui`, Segoe UI, the table),
0.01 s the first frame. Spawned the way the tray actually does it — `pythonw.exe -m
pushtotalk review`, detached — the window is on screen **2.5 s** after the click, most of
the extra being process start. Against that, a show or hide of a window that already
exists measures **100–150 ms**, essentially all of it the hidden loop's own tick. That is
the whole change: one build per PushToTalk run instead of one per open.

**Closing hides. Nothing in the UI ends the process.** The Hide button (renamed from
"Close"), Escape and the title bar's X all queue a hide; the process ends when PushToTalk
does (`App._stop_review_process`, from `_shutdown`) or when it is killed. Dear PyGui has
no cancellable close callback — `set_exit_callback` fires while the viewport is already
going down, and a closed viewport cannot be reopened in the same context — so the X is
intercepted at the Win32 level: `review._install_close_hook()` subclasses the viewport's
window procedure (`SetWindowLongPtrA(GWLP_WNDPROC)`, `winapi.py` bindings, chaining
through `CallWindowProcA` — never `DefWindowProcA`, which would skip Dear PyGui's own
procedure entirely), answers `WM_CLOSE` by queueing "hide", and restores the original
procedure before `destroy_context()`.

**The A forms, not the W ones, and that is a bug this shipped rather than a style
choice (fixed 2026-08-29).** Reported by the owner as "I cannot type Russian into My
text". Dear PyGui's viewport window is an **ANSI** window — `IsWindowUnicode` is false on
a freshly created one, measured — and `SetWindowLongPtrW` on such a window does not merely
install a procedure, it *converts the window to Unicode*. Windows then stops translating
`WM_CHAR` for it the way Dear PyGui expects, and every non-Latin character typed into the
window is mangled: injecting "Привет" landed "Ïðèâåò" in the box, the cp1251 bytes read
back as Latin-1 code points. Measured across all four setter/chain combinations plus
comctl32's `SetWindowSubclass`, on a real viewport with real `SendInput` characters — the
**setter** is what decides, and only the two A-setter variants keep Cyrillic intact
(`SetWindowSubclass` uses the W form internally and is broken the same way, which is why
the "recommended" API is not the fix here). Verified afterwards by driving the real
`_install_close_hook` against a live viewport: the window stays ANSI, "ok Привет, мир"
arrives intact, and `WM_CLOSE` still queues a "hide" with the viewport still running.
There is no test that types into a real window — this suite deliberately never creates a
Dear PyGui context (`test_the_import_alone_does_not_touch_dearpygui`) — so the seam is
pinned instead, including a test that `winapi` does not expose the W forms at all, so
"tidying" them back is a failure rather than a silent regression. `create_viewport(..., disable_close=True)` is the
belt to that pair of braces: if the subclass ever fails to install, the X does nothing at
all rather than killing a process `app.py` expects to keep talking to. Verified directly,
not assumed: a real `WM_CLOSE` on the live window hides it and leaves
`is_dearpygui_running()` true, and a later show brings it back.

**The viewport window is found by title *and* pid.** Dear PyGui does not expose its
viewport's HWND, so it has to be found by `WINDOW_TITLE` — and `FindWindowW` returns
whichever window with that title Windows reaches first, which during this very change was
a review process left over from an older build. `_find_own_window()` walks every match
with `FindWindowExW` (new binding) and keeps the one whose `GetWindowThreadProcessId`
matches `os.getpid()`. Subclassing the wrong process's window would have hidden that one
and left this one's X dead.

**app.py talks to it over a second loopback channel, in the opposite direction to the
existing one.** `reviewipc.py` gained `serve_commands`/`send_command` alongside
`serve`/`try_transcribe`: same wire format, same never-raises contract, a different port
(`REVIEW_UI_PORT`, because the two servers live in *different processes*).
`App._reach_review` sends "show" (tray) or "toggle" (F2) and spawns `ptt review` only when
nothing answers — a refused connection is exactly how it learns there is no review process
yet, which also covers one this App did not spawn. **The toggle decision belongs to the
review process**, not to `app.py`: it is the only one that can see whether its window is
the foreground window at that moment, and asking over the wire and then deciding here
would be two round trips and a race. `_is_in_front()` is visible *and* foreground on
purpose — a review window sitting behind the editor being corrected is one to raise, not
one to hide.

**Nothing crosses a thread boundary into Dear PyGui.** `_on_command` runs on the accept
thread and may only put a string on a `queue.SimpleQueue`; `_drain_commands`, called once
per frame from the render loop, is what actually shows or hides. The `WM_CLOSE` handler
queues for the same reason from the other direction: it runs *inside*
`render_dearpygui_frame`, in the middle of Dear PyGui's own frame.

**While hidden the loop keeps running, at `REVIEW_HIDDEN_TICK_MS` (100 ms).** Measured
three ways over 2 s each — render at 10 Hz, a manual `PeekMessage` pump at 30 Hz, and a
bare sleep — all three cost **no measurable CPU** (`time.process_time()` stayed below its
own 15.6 ms granularity): a hidden swap chain presents to nothing. So the tick is not a
saving, it is a pace — it keeps the window answering Windows and picks up a queued show
within a frame. A hidden `render_dearpygui_frame()` does *block* for ~24 ms of wall time,
which is why the loop is not simply left running at vsync speed.

**Every show rescans and selects the newest recording**, the owner's choice of the three
offered: F2 exists for the dictation that just came out wrong. The search box is cleared
first, or a filter left from an earlier session would decide what "newest" means. The one
exception is a decode in flight (`self._run` not done), where re-selecting would pull the
settings, the panes and the editable text out from under it — that logs and keeps the
current selection.

**Selecting it and *showing* it selected are two different things, and the first shipped
without the second (fixed 2026-09-04).** Reported by the owner as the window opening
without their last dictation in view. Two causes, both consequences of the window being
hidden and reused rather than rebuilt:

* **Dear PyGui keeps last time's scroll offsets.** The recordings table is the *first*
  thing on a tab whose primary window scrolls the settings panel and both diff panes
  below it, so a show that keeps the previous offset selects row 0 and then looks at
  somewhere else entirely. `_scroll_to_top()` puts `_MAIN`, `_TABLE_HOST` and `_RUNS_HOST`
  back to 0 at the end of `_show_newest` — verified against a real Dear PyGui 2.3.1
  context that `set_y_scroll` takes on a primary window and a child window, including
  immediately after the container is repopulated the way `_populate_table` does, and
  re-checked with the Cleanup tab's `tab_bar` in place: a `dpg.tab` is not itself a
  scrolling container, so the primary window is still the one that holds that scrollbar
  and `_MAIN` is still the right tag to reset. It is skipped mid-decode along with the
  selection, for the same reason: yanking the viewport away from a running Run is the
  same surprise.
* **A `dpg.add_selectable` owns its highlight.** Clicking one sets it and nothing ever
  unsets it, so `_select(0)` from code lit nothing at all (and two clicked rows both
  stayed lit). `_highlight_row()` sets the new row and clears the previous one; it reads
  `self._selected_index`, so it runs before the caller moves that on.

**Raising it uses `paste.activate`, not a bare `SetForegroundWindow`.** When F2 is pressed
the review process is *not* the foreground one — whatever is being corrected is — and
Windows refuses the plain call in exactly that case. `paste.activate()` already does the
attach-to-the-input-queue dance, tested, for the paste target; it is called with a short
timeout (`_ACTIVATE_TIMEOUT_SEC`, 0.3 s) because it runs on the render thread, and a
window that is visible but behind is a much smaller problem than one that stops painting.

**And it attached the wrong queue, so for a week F2 only flashed the taskbar button
(fixed 2026-09-04).** The owner's report — "оно внизу моргает оранжевым, но не
открывается" — is precisely what a refused `SetForegroundWindow` looks like, and there is
no error anywhere to say so. `activate()` attached *the target's* thread, which for the
review window raising its own window is **its own thread**, and `AttachThreadInput` fails
outright on a thread attaching to itself: the foreground lock was never lifted. The queue
that has to be attached is the **foreground window's**. Measured rather than reasoned
about, with two processes and one of them hogging the foreground: attaching the target's
thread alone raised the window **0/1**, attaching the foreground thread **5/5** plus the
hidden-then-shown case, in ~60 ms. `activate()` now attaches both (a `set` minus our own
thread and 0), since in the paste path the target belongs to a third process and is not
the foreground one either, and the real function was re-run against the same harness to
confirm it now takes the foreground where it previously did not. The earlier "confirmed
on the live window" note was true of the run it was written from and not of the F2 case:
a show while the review process happened to already be the foreground process returns at
the first line and never reaches the dance at all.

**A second `ptt review` hands over instead of building a second window.** Now that the
window outlives being closed, two processes would fight over one command port and one
window title, with the hidden one unreachable. `open_window()` probes the command port
first (`_hand_over_to_running_window`) and, if something answers, raises that one and
returns — `ptt review` prints "a review window is already open -- raised it" and exits
**0**, since nothing failed. This replaces the 2026-08-26 `FindWindowW` +
`SetForegroundWindow` path in `app.py`, which is gone.

**Rating moved into the review window.** Three buttons next to Play/Stop
(`review.RATING_BUTTONS` — the popup's own Russian labels and the same
`ideal`/`normal`/`bad` tokens), writing through `archive.write_rating()`, still the single
path. A saved rating repaints two things and no more: the label beside the buttons, and
that row's own cell in the recordings table (`_rating_cell_tag`) — not the whole table,
which would also reset the selection and whatever is in "My text".

**`hotkey_mark` became `hotkey_review`, and the old key is still read.** `HOTKEY_MARK` →
`HOTKEY_REVIEW` in `config.py`, `_HOTKEY_KEYS`/`effective_hotkey_review()` in
`settings.py`, "Review window" in the chooser's Hotkeys tab. A `settings.json` written
during the eight days `hotkey_mark` existed would otherwise go silently unread, which is
the one thing that file must never do, so `_LEGACY_HOTKEY_KEYS` maps it as a read-only
fallback that says so in the log; `set_hotkeys` never writes it back.

**Shutdown terminates the process this App spawned** — it hides rather than closes, so
nothing else ever would, and it would outlive the app whose hotkey reaches it. One trap
found here and worth keeping: **the `Popen` pid is not the interpreter's pid.** uv's venv
`pythonw.exe` is a trampoline that runs the real interpreter as a child, so the window's
`GetWindowThreadProcessId` never matches `proc.pid` (which is also why `service.stop()`
works off the window's pid rather than off a spawn handle). `terminate()` on the
trampoline does take the child with it — verified on the live window — so
`_stop_review_process` stays a plain `terminate()` plus a bounded `wait()`, but anything
later that tries to identify the review process by pid must not use `proc.pid`.

### The tray's "Choose microphone" became "Settings" — but still a subprocess, never in-process
Once the settings window grew a "Model" tab (and later "Hotkeys"), the tray item that
opens it — `f"Choose microphone ({...})"` — was describing only a third of what it does.
The label is `"Settings"` now, with no chord suffix at all since Settings/Review/Quit are
tray-click only (see "F1/F2, and everything else moved to the tray" above). The CLI
command stays `ptt mic` regardless: the owner asked only about what is on screen, not
about renaming a stable command someone might already have muscle memory or a script for.

The owner also wanted the dataset review window reachable without a console — a "Review
dataset" tray item, wired through the action queue exactly the way "Settings" and "Quit"
already are (it no longer has its own hotkey either, same change).

**It launches `ptt review` as a separate detached process — `app.py` never imports or
calls into `review.py` directly** (since 2026-08-28 it does so only when no review process
answers; see "F2 shows the review window" above). This is not a shortcut; it is the
direct consequence of the one-DPG-context-per-process rule documented in `micui.py`'s own
module docstring: *"any dpg.* call before create_context() is an access violation"* and
context reuse was only ever proven safe *sequentially* (create, destroy, create again in
the same process) — never two live contexts at once. The settings window
(`micui.py`) may already have a live Dear PyGui context open in this same process at the
moment "Review dataset" is pressed, and `review.py`'s `open_window()` was built with its
own module-level lock scoped to make sense for a standalone `ptt review` process, not for
coexisting with another window's context in the same interpreter. Running it in-process —
even on a third thread — was never measured to be safe and is exactly the kind of thing
this project does not ship on a hypothesis (see the top of this file). So
`App._spawn_review()` reuses the same mechanism `service.start()` already uses to launch
the whole app: `service.pythonw()` for the windowed interpreter (no console), `-m
pushtotalk review` so it goes through the same `cli.py` argparse entry a console would,
`service.PROJECT_ROOT` as the cwd, `service.DETACHED_PROCESS | service.CREATE_NO_WINDOW`,
and all three standard streams to `DEVNULL` — the exact same five `subprocess.Popen`
arguments, not reimplemented. A spawn failure is caught and shown via `self._status(...,
error=True)`, the same pattern `_start_recording` and `_apply_mic` already use for their
own failures, rather than raising out of the worker thread's action loop. `review.py`
itself was not touched for this — no `open_in_thread`, no new entry point — it already did
the right thing for what it was built to be run as.

### The review window is a repair bench, not a review table (2026-08-25)
The owner's framing, and it changes what the window is for: *"мне этот режим нужен не
столько для review, сколько для исправления кривого текста"* — either retype a mangled
paragraph by hand, which is not worth doing, or change a couple of settings and try again
and probably get something acceptable on the second or third attempt. Everything below
serves that loop. Reviewing the archive is still there and unchanged; it is no longer the
point.

**Run, and Run again.** The settings panel exposes eleven of `asr.OVERRIDABLE`'s twelve
options (added 2026-08-25: `audio_source`, forced to `"raw"` rather than exposed as a
field — see "audio_source / raw_capture_keep" below for why) plus a preset combo, and the
Run button decodes the selected recording under exactly what is on screen. Pressing it
twice with nothing changed is *supported and useful*, not a misclick: it is the cheapest
way to ask whether a difference came from the setting or from the GPU — the question
BACKLOG items 14/16/17 each got wrong by drawing a conclusion from a single decode. The
record grows an attempt each time and never overwrites anything (see the Archiving
decision above for why the settings are only stored once).

**Run can also choose which file supplies the audio, when there is a choice to make
(2026-08-25).** BACKLOG item 21's whole investigation is "does the exact raw capture
decode worse than the same recording's archived, once-lossy mp3", and until now the only
way to run that comparison was by hand-copying files. The settings panel grew a "decode
from the raw capture instead" checkbox, hidden entirely unless
`archive.raw_capture_path_if_exists(cfg.RAW_CAPTURE_DIR, entry.stem)` finds one for the
selected recording — most stems will not, since `raw_capture_keep` defaults to keeping only
a few — and reset to unticked on every new selection, so a previous recording's choice can
never silently leak onto the next one. This is a different question from the
`audio_source` override already on the panel (mp3/raw *preprocessing*, whether
`Engine.transcribe()` round-trips its input through mp3 again — forced to `"raw"` here
regardless, per the paragraph above) and is deliberately never called "audio source" in the
UI text, to keep the two apart on screen; see `review.py`'s module docstring and
`_run_audio_source`. The choice actually made is recorded on the resulting decode as
`capture_source` (`archive.VALID_CAPTURE_SOURCES = ("archived_mp3", "raw_capture")`) — an
attempt-level field, like `raw_text`, not part of run identity (`_RUN_KEYS` stays
`(preset, settings)`), a deliberate, named gap: two Runs under identical ASR settings but
different capture sources fold into the same run and share its `repeat` numbering, and
`capture_source` on the attempt itself is what actually answers "which bytes made this
text" rather than the run they landed in. It shows up as the runs table's "Audio" column
(`capture_source_text`) and as a trailing `[raw]` on the pane combo's decode label
(`decode_label`). `tools/sweep.py` was given an explicit `capture_source="archived_mp3"`
on every decode for the same reason it forces `audio_source="raw"` — it only ever reads
`archive.decode_mp3(entry.mp3, ...)`, never the raw-capture ring — so a sweep row and a
review row read the same way in that column instead of a sweep row having no answer.

**The overrides are per call and never touch `settings.json`.** `asr.OVERRIDABLE` +
`Engine.effective_options(overrides)` already existed for `tools/sweep.py`; this reuses it
unchanged. The alternative — write the setting, decode, write it back — would repoint the
*live* dictation the background instance is doing at that moment, since `asr.py` re-reads
settings.json on every `transcribe()`. That is also why the old "Re-run with these
hotwords" button, which did save to settings.json, is gone rather than kept alongside:
one of the two behaviours had to be the rule, and the safe one won. Persisting a preference
is what the Settings window is for.

**The presets moved out of `tools/sweep.py` into `pushtotalk/presets.py`.** Same eight
arms, same measurements in the same comments, re-exported under sweep's own names so that
file reads unchanged. Two definitions of `pad600` would make a result found in the window
and a sweep arm of that name incomparable, which is the exact after-the-fact-reconstruction
failure BACKLOG item 18 is about. `_preset_for_record()` is the other half of keeping that
honest: the preset name is recorded with a decode **only while the fields still match it
exactly** — `pad600` with `batch_size` nudged is not `pad600` and must not be labelled so.
`tools/sweep.py`'s `already_done()` gained a `source == "sweep"` filter for the same
reason: a hand-run experiment must not make an overnight sweep believe it has covered that
arm.

**The comparison is a split screen, and one side can be your own text (2026-08-25).** The
owner's second pass on this window: two panes side by side, each with its own combo
choosing what it shows, rather than one inline diff of a fixed A and B. The combo offers
every decode plus two fixed entries — `My text (editable)`, a live text box, and
`Reference (saved)`, whatever correction is on file. `Save as Reference` writes the
editable box into the record's `correction`, which is the same field `ptt fix` writes; `-> mine` pulls a pane into the box first, which is the step between "attempt #4 is
the good one" and saving it. `Copy` per pane exists because the coloured panes are
`add_text` items and Dear PyGui will not let you select those with the mouse — without a
button they would not be copyable at all.

Three things about the panes are not obvious and are load-bearing:

* **The editable input is created once at build time, one per pane, shown one at a time.**
  Recreating it per render would delete the widget being typed into. For the same reason
  `_on_my_text_changed` repaints only the *opposite* pane. Two widgets rather than one
  moved between parents, with `_set_my_text` keeping both in step: one buffer (`_my_text`)
  shown by two widgets and diffed against by a third thing is exactly the shape where
  updating one of the three is a bug.
* **A pane opposite the editable box draws the *whole* inline diff, not its own half.**
  An input widget cannot be coloured, so if the left pane held the deletions and the left
  pane were the editable box, the deletions would be shown nowhere at all. See
  `textdiff.side`'s `"both"`.
* **A decode's combo label always starts with `#`.** The label *is* the combo's value, and
  a decode whose text happened to read `My text (editable)` must still be a distinct
  entry. There is a test for that specific collision.

**The diff is word-level and punctuation is its own token.** Two decodes of a 300-word
dictation differ in a handful of tokens and reading both paragraphs to find them does not
work. `textdiff.py` (pure, no dpg, 13 tests) runs `difflib.SequenceMatcher` over tokens
from `\w+|[^\w\s]` — words *and* marks, separately, which is not a detail: the failure this
project keeps chasing is a transcript that loses its punctuation, and with a full stop
glued to the word before it every sentence would come out as a delete/insert pair, burying
the actual change. Split apart, a lost full stop is one red token and the words around it
stay grey. `autojunk` is off, or SequenceMatcher discards the commas and function words as
"popular" in any long Russian text — precisely the tokens this has to be exact about.

`textdiff.wrap()` exists because Dear PyGui wraps a single `add_text` but never a
horizontal group, and a coloured diff is one `add_text` per run of one colour. So the line
breaks are decided in a pure function (testable) rather than discovered on screen, and each
line's group is bound to a zero-`ItemSpacing` theme — without it every colour change opens
a gap in the middle of a sentence. The space *between* tokens is a real space inside the
string, not layout.

**The panes default to the live decode and the newest attempt** — "what came out when I
dictated it" against "what I just tried", on screen with no click. A Run then moves the
*right* pane to the attempt it produced and leaves the left one alone: keep the reference
on the left, keep trying on the right. The decodes table below is informational only now
(the combos are the selector, and two mechanisms for one choice is worse than one); its
Settings column shows only the keys that actually *vary within this recording*
(`varying_keys`), because printing all fourteen effective options per row would be
unreadable and mostly identical between rows. A decode with no settings at all (a migrated
historical one) reads "unknown", never an em dash, and takes no part in deciding what
varies.

**Decoding moved off the render thread, so the Run button can have a real progress bar.**
It used to block the window for the length of the decode; now `_on_run_clicked` starts a
worker and returns, `_poll_run` runs once per rendered frame, and `_Run` is the only thing
the two threads share — **the worker never touches Dear PyGui**, it only writes fields the
render thread reads back. `done` is written last and is the one field whose ordering
matters; a half-written float shown for one frame of a progress bar is not worth a lock.

The estimate behind the bar is `app.py._ProgressTicker`'s arithmetic — elapsed ÷ (speech
seconds × real-time factor), capped at 0.99, with `on_start` narrowing the denominator to
what VAD calls speech and `on_progress` overriding the estimate once there is a real
fraction. One deliberate difference: the RTF is the **median of the archive's own
decodes**, calibrated against *recording* length rather than speech seconds, because that
is what is actually on file (every decode has `asr_ms`, every record a `duration_s`). So
unlike a fresh dictation session, which has no calibration until its second utterance, the
very first Run already gets a real bar — 0.106 s of decode per second of recording, from
1475 samples, on this machine. Each finished Run feeds its own sample back in.

**The model-load phase gets no percentage, and that was a bug first.** The first version
let `fraction()` run during the load; a cold load walked the bar to 99% before decoding had
started, which is exactly the lie a progress bar must not tell. `_Run.decoding` gates it:
until the decode itself begins the overlay is elapsed seconds and the bar is a sawtooth
(`indeterminate`), which is honest about knowing nothing and still visibly alive.

### The review window (`ptt review`) is a separate window, not a third tab — and `HOTWORDS`/`INITIAL_PROMPT` had to become live first
`dataset/` accumulates a `.mp3` + `.json` pair per successful dictation (386 and growing)
but was write-only until now — BACKLOG.md item 6 called it exactly that. `ptt review`
closes the loop: browse the archive, replay a recording, correct or confirm its
transcription, and re-transcribe it on the spot to see whether a settings change actually
helped, without hand-editing `config.py` and restarting the app per attempt.

**A separate window, not a tab on `micui.py`'s chooser — the owner's call, not derived.**
Browsing, replaying and correcting a list that only grows is a different task from a
quick microphone or ASR-settings tweak, and the chooser's fixed size and "opened for a
few seconds via a hotkey" feel do not fit it. `review.py` copies `micui.py`'s threading,
DPI, font and context-lifetime conventions verbatim (own thread, lazy `dpg` import,
`create_context()`/`destroy_context()` per open, Segoe UI loaded explicitly, DPI scale
read after `winapi.set_dpi_aware()`) because those were measured there — see the section
below — not because re-measuring them here found a different answer. Run standalone via
`ptt review`, same as `ptt mic`: no dependency on a running background instance.

**BACKLOG.md item 6's verdict scheme lives in the record's `correction` field now, and
this window is a GUI front end over it, not a second source of truth.** Absent means not
reviewed; identical to the transcript means confirmed correct; differing means a recorded
correction. `archive.list_entries()` + `archive.verdict()` classify what is on disk;
`archive.confirm_correct()` / `archive.write_correction()` are the *only* two ways a
correction gets written, and `ptt fix` (the CLI half, for the ten seconds right after a
bad paste — item 6's own argument for why this cannot wait for a review session) calls the
same two functions, so the two front ends cannot drift apart. Running a decode never
writes a correction by itself; "Save as Reference" and "Mark correct as-is" are separate,
explicit clicks (and "-> mine" only fills the editable box), so a comparison can never be
mistaken for a verdict. "Save as Reference" deliberately saves `_my_text` rather than
"whatever the right pane is showing": a reference is something a person decided on, and
pointing a combo at a decode is not deciding.

**`ptt fix` seeds `.fixed.txt` before opening it, rather than opening `.txt` and hoping.**
`os.startfile` launches the default editor and returns immediately; it cannot itself turn
a save into a `.fixed.txt`. Opening `<stamp>.txt` and expecting the owner to "Save As"
`<stamp>.fixed.txt` — what item 6's spec text literally says — depends on a step that is
easy to forget under exactly the "ten seconds after a bad paste" pressure the feature is
for. So when no `.fixed.txt` exists yet, one is seeded from `.txt` first (via
`confirm_correct`, the same function "Mark correct as-is" uses) and *that* copy is opened
— an ordinary Ctrl+S then does the right thing. An existing `.fixed.txt` is opened as-is,
never reseeded, so a previous correction is never clobbered by running the command again.

**`HOTWORDS`/`INITIAL_PROMPT` were not actually live before this, which would have made
"edit and re-run" silently useless.** `asr.py` already re-read
`batch_mode`/`batch_above_sec`/`batch_size` from `settings.py` on every `transcribe()`
call, but it still read `cfg.HOTWORDS` and `cfg.INITIAL_PROMPT` directly — and
`INITIAL_PROMPT` was a module-level constant computed once from `HOTWORDS` at *import*
time (`"Термины проекта: " + ", ".join(HOTWORDS.split()) + "."`). Overriding `hotwords`
alone in `settings.json` would therefore have changed the word list fed to `hotwords=`
but left the *prompt* — the thing that actually teaches casing, per the decision above on
`initial_prompt` — stale. Fixed by adding `hotwords` as a seventh `settings.json` key
(mirroring `model_dir`: non-empty string, no restart needed, read fresh) and moving the
one-line prompt formula into `settings.initial_prompt_for(hotwords)`, a pure function of
whatever hotwords string is in effect, called by `asr.py` on every `transcribe()` right
after `settings.effective_hotwords()`. **Measured on a real GPU decode, not just
`test_asr.py`'s fakes**: on an archived 4 s recording ("Закоммите изменения в git и
запусти numpy."), the default hotwords decode both terms exactly cased (`git`, `numpy`);
overriding `hotwords` to an unrelated single term on the *same, already-loaded* `Engine`
— no reload, no restart — changed the very next `transcribe()` call's output to `гид` and
`NAMP`, proving the override reaches real CTranslate2 inference rather than only the
settings-layer accessor.

`config.py`'s own `INITIAL_PROMPT` constant keeps its own copy of that one-line formula
rather than calling `settings.initial_prompt_for()`: `config.py` has no dependency on
`settings.py` today and `settings.py` already imports `config.py`, so the reverse would
be circular. Duplicating one short expression was judged cheaper than restructuring that
import direction.

A second key, `compute_type`, was added the same way (2026-08-16) for exactly the same
reason the file exists at all: `COMPUTE_TYPE` is a property of the GPU in the machine, not
of the project, and this machine's GTX 1650 Ti is not the RTX 5080 the config.py default
is tuned for (see "float16 is mandatory, int8 is broken" above for the measurement).
`settings.effective_compute_type()` is `effective_mic()` with the key name changed —
same tuple-of-value-and-source return, same "not a non-empty string is not set" handling,
same degrade-and-log-a-warning on a corrupt file, same merge-on-save so it and `mic` never
clobber each other in the one file. `Engine.load()` calls it instead of reading
`cfg.COMPUTE_TYPE` directly, and logs the value and its source next to the existing
model-loaded line; `ptt doctor` and `ptt devices` print it next to the microphone the same
way. There is no `ptt compute-type` command, because there is no equivalent for `mic`
either at the console — `ptt mic` only opens the graphical chooser, so a second
console-only setter for `compute_type` would be an inconsistent surface; the key is
written to `settings.json` directly for the one machine that has measured a reason to.

### The chooser is Dear PyGui, on its own thread, and everything about that was measured
A level meter is an animation; hand-painting one in GDI the way `osd.py` does would be
hundreds of lines for a bar that moves. Before writing any of it, on this machine with
dearpygui 2.3.1: `create_context()`/`destroy_context()` survives being repeated in one
process (so the window can be reopened for the life of the app); it renders from a
secondary thread while the main thread runs the hook's own message loop; and it works
under `pythonw.exe`. That is why the chooser is in-process — no extra process, and the
"no external processes at run time" rule stands.

Three traps found the same way, all of which cost a debugging session if forgotten:

* **Any `dpg.*` call before `create_context()` is an access violation**, not an
  exception: no traceback, no log line, exit code 0xC0000005. Not even
  `get_dearpygui_version()`. Hence the lazy import inside `run()`.
* **The built-in font is ASCII-only** — Cyrillic renders as `????????`, which on a
  Russian Windows is every device name. Segoe UI is loaded instead; 2.x builds glyph
  ranges automatically, and `add_font_range_hint` is a deprecated no-op there. The
  chooser's own strings stay ASCII anyway, so the fallback path is still readable.
* **Read the DPI after `SetProcessDpiAwarenessContext`,** not before: `GetDpiForSystem`
  reports 96 to a process that is not yet aware, and the window comes out sized for a
  100 % display on a 125 % one.

The chooser runs on a thread of its own rather than on the dictation worker, or dictation
would stop working for as long as the window was open.

### One entry per microphone, not one per host API
The same jack appears three times (WASAPI, DirectSound, MME), and MME truncates names to
31 characters. `physical_devices()` folds them with the same tolerant match `resolve()`
uses and shows the longest spelling; the host API is not offered as a choice because
`HOST_API_ORDER` decides it. What is stored is therefore a name, which survives the
PortAudio indices being renumbered when anything is plugged in. Device names are stored
exactly as Windows reports them — one real headset here has a CR/LF *inside* its name, so
there is a `display_name()` for showing it and no normalisation anywhere else, or the
substring match would stop matching.

### The OSD progress bar's self-calibrating RTF estimate is real but loose — measured, fixed once, not assumed
`app.py`'s `_ProgressTicker` shows "Transcribing ... N%" before any real per-segment
progress exists, estimating from this session's own `(asr_ms/1000)/speech_seconds`
(`App._current_asr_rtf()`). Backtested 2026-08-20 against all 386 `dataset/*.mp3` files
replayed in chronological order, sequential pipeline, simulating exactly what the live
ticker would have predicted before each file and comparing to the real decode time
(BACKLOG item 15 has the full method, the saved per-file data and the fix's own
resolution note): the original algorithm, a running exponential moving average
(`App._asr_rtf`, alpha 0.5), scored mean absolute error **53%** with a consistent **+31%**
bias — it over-predicted decode time, so the bar under-reported progress and then finished
sooner than its own trajectory implied, rather than stalling near 100%. Root cause: a
handful of utterances decode several times slower than their length predicts (the same
temperature-fallback shape as the tail-degeneration bugs in "Known limitations", costing
time instead of visible corruption), one of them so far off — 60x the typical realtime
factor, on one very short utterance — that it alone dragged the EWA from 0.05 to 1.71 in
one update; an EWA only fades a sample like that by half each subsequent file, so it never
fully let go of it. Tried, in increasing complexity, against the same 386-file replay: a
different EWA alpha (0.2–0.9, never below ~47% MAE), EWA with the sample clipped to a
multiple of the running estimate before blending (best ~32% MAE / +8% bias), a trimmed mean
of the last 8–30 samples (~29–31% MAE, +4–10% residual bias). A plain **median of the last
`cfg.RTF_HISTORY_LEN` (10) per-utterance samples**, no outlier detection at all, won outright:
**27.9% MAE, +1.7% bias**, and its worst single-file error across the whole replay was 159%
against the EWA's >4000% right after the 60x spike — because a sample that stays a minority
of the window simply cannot move a median much. Duration-bucketed calibration was not
attempted: the plain median already closed the gap, so there was nothing left to justify the
extra machinery. `App._asr_rtf` (a scalar) is now `App._asr_rtf_history` (a bounded deque)
plus `App._current_asr_rtf()` (`statistics.median` of it, or `None` before the first
dictation — the "no bar with no data yet" behaviour is unchanged). `_ESTIMATE_CAP` (0.99)
is untouched and still keeps the bar from claiming completion early, which still matters
given the residual scatter a median does not remove.

### The recording line is one live widget, not three features — and its geometry is frozen
BACKLOG items 2 (elapsed counter), 12 (early "the mic is dead" warning) and 13 (live level
meter) were written as three entries and are one line on screen; each of the three says so
about the other two. They landed together, 2026-08-24, as `osd.StatusWindow.show_live()`
plus one provider, `App._rec_frame`.

**The tick belongs to the OSD, not to `app.py`.** The OSD window already lives on the
keyboard hook's message-pump thread, so a repeating `SetTimer` there needs no cross-thread
marshalling and dies cleanly with the window; a `threading.Timer` in `app.py` would need
both. The cost of that choice is that `provider()` runs **on the hook's thread**, which is
the one thread in this program with a hard latency budget — Windows silently removes a
low-level keyboard hook whose callback exceeds `LowLevelHooksTimeout` (300 ms), and the
hotkey then just stops working with no error anywhere. So the frame was measured, not
assumed: **1.6 µs per call**, of which `Recorder.read_level()` is a lock, three reads and a
sqrt. Nothing that blocks, allocates unboundedly or touches the disk may be added to it.

**The tray tooltip counter is on a different thread for a reason that is about the tail,
not the median — and the median was measured before the claim was made.** Item 2 asks for
`PushToTalk — recording 4.2s` in the tooltip, and the first pass here refused it on the
grounds that a `Shell_NotifyIcon` per tick would not fit the hook thread's budget. Timed,
`NIM_MODIFY` is a **1.1 ms median / 1.7 ms max** over 200 calls on an idle machine: ~700x
the frame it would have joined, but 0.4% of 300 ms, so that refusal was wrong as stated.
What is actually disqualifying is that the call is a synchronous IPC to explorer.exe with
no ceiling of its own — a busy or restarting explorer answers when it answers, and a stall
there unhooks the keyboard silently. So `_TrayTicker` is a daemon thread at
`TRAY_TICK_MS` (1000), where a stall costs a late tooltip and nothing more, and
`Tray.set_status` gained the lock that makes its "safe from any thread" docstring true now
that two threads reach it. It is stopped and **joined** before the idle tooltip is written,
or a tick in flight would land after it and freeze a finished recording's time there.

**One row, since 2026-08-29: `[mic] REC 00:04.2`.** The owner's ask — put the microphone
on the same line as the timer. It used to be two rows, the text with the glyph on a
reserved strip beneath it. `live_size` reserves the glyph's *column* now instead of that
strip, `live_text_left` says where the text begins and `glyph_top` centres the glyph on
the row; the glyph itself is untouched (same four regions, same clip, same per-DPI cache).
The window is 40 px tall at 96 dpi instead of 66, and wider by the glyph plus one gap.
What did not change is the invariant: the space is reserved whether or not there is a
level to draw, so neither the window nor the text inside it moves when the first sample
lands a tick or two in.

**And it follows the pointer now (2026-08-29), which it never did before.** The owner's
ask: the recording line was placed once, wherever the mouse happened to be at key-down,
and stayed there for the whole recording. `_follow` runs on each live tick, and the
distinction it draws is the one the "frozen geometry" rule below was always actually
about — it **moves** the window and never resizes it. A box that changes width when the
counter goes `9.9s` → `10.1s` is unreadable; a box that follows the mouse is not. Crossing
onto a monitor at another scale is the single exception, and it reuses `WM_DPICHANGED`'s
own numbers rather than inventing a second rule. Nothing happens at all while the pointer
is still — the common case mid-dictation, since you are talking, not moving the mouse —
and when it has moved the cost on the keyboard hook's thread is **23 µs median, 115 µs
max** over 300 calls (`GetCursorPos` + `MonitorFromPoint` + `GetDpiForMonitor` +
`GetMonitorInfo` + `SetWindowPos`) against that thread's 300 ms ceiling; the resolve half
alone is 4.3 µs, so the early return is nearly free. Only the live line follows: an
ordinary `show()` line has no tick of its own to hang it on.

**The geometry is measured once and never again.** `show_live` takes a `label_template` and
a `value_template`, measures the window against them, places it once, and thereafter only
`InvalidateRect`s — no `SetWindowPos`, no re-place, no following the mouse. A window that
resized when the counter went `9.9s` → `10.1s`, or when the label grew to the warning, is
worse than no counter at all. Two templates rather than one because the line is drawn in
two faces and the same string is a different width in each: `"00:00.0"` measures 46 px in
Segoe UI and 56 px in Consolas at 11 pt/96 dpi, so a single template would size the box
wrong by ~10 px whichever font it was measured in. An integration test pins this directly —
it collects `GetWindowRect` on every pump iteration and asserts a single value while the
value's width, the label, the bar and the alert colour all change underneath. The single
exception to "never again" is `WM_DPICHANGED`, which is the opposite case rather than a
hole in the rule: when the scale under the window changes, *holding* the pixel size is
what would change the size on screen.

**Measure for the monitor the window is going to, never the one it is leaving.** This is
BACKLOG item 23, reported from ordinary use as "the `REC` line sometimes shows only the
bottom half of its digits", and it is a real bug this project shipped. The OSD window is
created once at (0, 0) and thereafter follows the pointer, so `dpi_for_window` answers for
*wherever the previous line happened to be* — and this machine has a 144-dpi 4K display
next to a 96-dpi 1080p one (`EnumDisplayMonitors` + `GetDpiForMonitor`, checked). Measure
at 96, place on the 144-dpi monitor, and the client comes out 201×40 where the layout
needs 299×60; the old two-row `live_text_bottom` then subtracted a 15 px pad and a 39 px
glyph strip out of that 40 px height and returned **-14**, an inverted band, and
`DT_VCENTER` placed the 30 px line fourteen rows above the top edge of the window — which
is precisely "only the bottom half of the digits". `StatusWindow._target_monitor()`
resolves the pointer, its monitor and that monitor's DPI (`winapi.dpi_for_monitor`,
`GetDpiForMonitor`, with a `system_dpi()` fallback rather than a bare 96) *before*
anything is measured, and hands `_place` the point and monitor it already has, so
measuring and painting cannot disagree by construction. Reproduced deliberately in both
directions by warping the cursor across the two monitors rather than waited for; three
tests, each checked to fail without its own half of the fix.

**The two-font split is honest about being unproven.** Item 2 decided the value should be
drawn in a monospace face (`OSD_FONT_MONO`, Consolas — it ships with Windows, Cascadia Mono
only comes with Windows Terminal) because Segoe UI's digits are not tabular. Implemented as
decided, but measured here **every Segoe UI digit is 8 px at 11 pt/96 dpi, the same as
Consolas**; the faces differ only on `.` and `:`, which are constant characters. At this
size the fixed slot is what stops the digits moving, not the font. Kept anyway because it
is right at other sizes and DPIs and for any face with proportional digits — but do not
cite it as a measured fix. Its one real cost: the faces have different line heights (20 px
vs 18 px), so `DT_VCENTER` leaves their baselines a pixel or two apart, fixed for the whole
run so nothing moves.

**A `None` level means "nothing arrived", and the bar and the warning treat it
differently — deliberately.** `Recorder.read_level()` returns `None` when no capture block
arrived in that window at all, and `(0.0, 0.0)` when blocks arrived and were digital
silence. That distinction is not theoretical: on real WASAPI the stream delivers nothing
for the first ~40 ms of every recording. `LevelMonitor.read()` deliberately keeps
conflating the two — someone watching the chooser's bar cannot act on the difference —
which is why the accumulator itself (`_LevelAccumulator`, shared by both so the arithmetic
exists once) reports `None` and each caller decides.

The **bar** holds its last fraction through a `None`: flipping it off and back on for one
missed window is exactly the flicker the frozen geometry exists to prevent, and before the
first sample there is simply no bar (not a fake empty one). The **warning** does the
opposite — a `None` can *start* a silence run but can never *clear* one. That asymmetry was
a correction, not the first design: refusing to start a run on a `None` (on the reasoning
that an absence of measurement is not a measurement of absence) left a stream that opens
and then delivers *nothing at all* as the one input that never warned, while a merely muted
device — which does deliver blocks, of zeros — did. Since any above-threshold sample clears
whatever run a `None` started, the opening tick can never reach the end of the window on a
live microphone, so both cases now come out right.

**It reports and never cancels.** `_finish`'s end-of-recording `MIN_RMS` check is untouched
and remains the authoritative word on whether anything was captured. Nothing on this path
may stop or discard a recording: "quiet speech" and "dead mic" are only told apart at that
same threshold, and a false auto-cancel loses a real dictation outright, which is a worse
failure than a warning that turns out to be wrong. `recorder.SilenceTracker` therefore has
no surface for stopping anything — `update`/`reset`, nothing else — and takes `now` as an
argument rather than reading a clock, so the five-second window is walked in tests without
sleeping through it.

The level-to-bar curve is `micui.py`'s, copied rather than reinvented: `recorder.dbfs()`
against `METER_FLOOR_DB`, then `(db - floor) / -floor`, clamped. A linear RMS mapping would
leave ordinary speech barely moving the needle. New constants: `REC_TICK_MS` (100),
`OSD_FONT_MONO`, `SILENCE_WARNING_MS` (5000). Still not built, and still worth doing:
item 13's microphone-glyph-shaped fill, which needs a bitmap mask or stacked shapes because
GDI has no cheap vector fill-clip.

### An alert is a red banner, and "nothing recognised" is one of them (2026-08-29)
The owner's report, about the warning the section above describes: it was on screen for
minutes and they never saw it. Two things were wrong, and they are different problems.

**Salmon text is not a warning.** Both `show(..., error=True)` and a live frame's `alert`
used to change only `SetTextColor`, on the same charcoal background as every ordinary
status line. The OSD is a 40 px tooltip near the pointer, read out of the corner of the eye
by someone who is talking and looking somewhere else; the background is the only part of it
large enough to register that way. So an alerting line now fills the whole client rect with
`cfg.OSD_BG_ALERT` and draws `cfg.OSD_FG_ON_ALERT` on it — one brush more (`_alert_brush`,
built once and destroyed in `WM_DESTROY`, because `_on_paint` runs on the keyboard hook's
own thread ten times a second and a per-tick GDI object is both a cost and a leak waiting
to happen), and `alert` resolved in `_on_paint` *before* the `FillRect` that has to know
it. `OSD_FG_ERROR` is deleted rather than kept: it is unreadable on the new background, so
leaving it in the file would only invite a future line to use it. Verified by four
integration tests that read the window's own **corner** pixels — the one region no glyph,
bar or reserved column can reach.

**And the case that cost the minutes never went near that warning.** The log for
2026-08-29 23:31:48–23:32:02 shows three takes in a row where VAD removed 100% of the
audio: the microphone was live enough to clear `MIN_RMS` (rms 0.0029 against 0.0002 on the
one raw capture that survived the ring, in bursts, 53% of its 100 ms windows at exactly
0.0), so `SilenceTracker` — which needs five *continuous* seconds under the threshold —
never started a run, and `_finish`'s end-of-recording check passed too. The honest fix is
not to make either of those smarter: BACKLOG item 12 is explicit that this must stay a
level check and never become a speech detector, because "quiet speech" and "dead mic" are
only told apart at that threshold. It is to make the *result* loud. `App._transcribe`'s
empty-transcript branch was a grey 1.8 s "Silence — nothing recognised"; it is now a red
banner naming the microphone and the seconds just thrown away, up for
`cfg.NOTHING_HEARD_MS` (9 s, against 1.2–1.8 s for an ordinary line and 5 s for "No audio
captured"). What is still not solved, deliberately: a device delivering bursts of quiet
noise produces no *live* warning at all, only this after-the-fact one — one wasted
utterance instead of several.

### A dead input is not always a silent one — the second tracker, and the sweep behind it (2026-08-31)
The paragraph above ends "what is still not solved, deliberately", and the next morning
produced the input that made solving it necessary: `logs/raw_captures/ptt_20260831_100154_1.raw.wav`,
12.6 s dictated into a Bluetooth speaker's microphone endpoint that was delivering a **flat
59 Hz mains floor** — rms 0.004, peak 0.044, nine times as much spectral energy below
300 Hz as in the whole speech band — and no voice at all. rms 0.004 is **20× `MIN_RMS`**, so
`SilenceTracker`'s run was cleared on every tick; its longest continuous sub-threshold
stretch was 1.0 s against the 5.0 s the warning needs. Twelve seconds, no warning, and the
red banner from the day before only afterwards.

**The negative result is the load-bearing one.** Four sliding-window rules — loudest
window, max-to-min spread, 90/10 spread, peak-over-median — were backtested against all 248
archived dictations plus one real and seven synthetic dead inputs, and **every one of them
put a real dictation on the wrong side of the real dead capture**. They fail for one
reason: during a pause in a real dictation the input *is* just the noise floor, so five
seconds of it carry no information at all. Do not re-propose a sliding-window level rule
for this; the measurement is in BACKLOG item 12 with the table.

**What separates is a different question, asked latching rather than sliding**: has this
input, *at any point since the recording began*, been as loud as a microphone with somebody
talking into it? A pause proves nothing, but the speech before it already did. On the same
corpus the gap is real and empty — the quietest archived dictation long enough to warn at
all peaks at **−28.3 dBFS**, the dead capture peaks at **−43.1 dBFS** — and
`cfg.MIN_SPEECH_RMS = 0.01` (−40 dBFS, 50× `MIN_RMS`) sits 11.7 dB below the first and
3.1 dB above the second, with **1 of 249** recordings showing a spurious warning (9.9 s,
self-cleared, and from the same evening as a demonstrably half-dead microphone). The
false-positive count is flat from −44 to −34 dBFS, so the threshold sits at the end of that
plateau which keeps headroom on the side with 249 samples rather than the side with one.
The mp3 round-trip the corpus is built from shifts the metric by −0.40 dB, checked against
the one recording that exists in both forms.

**`recorder.QuietInputTracker` is a sibling of `SilenceTracker`, not a replacement, and
`App._rec_frame` ORs them** — both updated every tick, never short-circuited, since each
verdict is a function of every sample it has been shown. Neither subsumes the other: an
input that **dies halfway through** an utterance has already cleared the latch, and only
the sliding below-`MIN_RMS` rule can still see it; an input that was never carrying the
speaker never trips that rule at all. The log line names which one fired, because they say
different things about the device. Everything item 12 fixed in 2026-08-24 still holds — it
reports, it never cancels, and `_finish`'s `MIN_RMS` check stays authoritative. That
constraint is what makes a threshold this close to speech affordable at all: being wrong
costs a banner that clears itself, never a dictation.


### Archiving: two files per utterance, and the settings travel with the result
Every successful utterance is kept as `dataset\ptt_<stamp>.mp3` plus one
`dataset\ptt_<stamp>.json`. mp3 is encoded in-process by PyAV, ~3.2 KB per second of
audio. Archiving never raises: a failed archive must not lose the paste.

**It used to be a pile — `.txt`, `.raw.txt`, `.fixed.txt`, `.meta.json`, `.rating.txt` —
and the owner asked for audio and one JSON instead (2026-08-24).** That is the visible
half. The half that matters is *why* the JSON holds **many** decodes rather than one:
BACKLOG items 14, 16, 17 and 18 are one long investigation into decode degeneration, and
every one of them ran aground on the same two things — a result whose settings had to be
reconstructed after the fact from a `settings.json` that had since changed, and a
conclusion drawn from a single decode that did not survive being repeated. A record that
keeps every decode, each with the settings that produced it, ends both.

**Schema 2 groups those decodes by their settings (2026-08-25), and that is the owner's
call about duplication, not a storage optimisation.** Schema 1 was a flat `decodes` list
where every element carried its own full `settings` block, so eight repeats of one preset
wrote the same fourteen-key dict eight times and the interesting part — which repeat
produced which text — was buried in it. Schema 2 keeps exactly the same information:

    {"schema": 2, ..., "rating": ..., "correction": ...,
     "runs": [{"preset": ..., "settings": {...} | null,
               "attempts": [{"at", "source", "repeat", "text", "raw_text", "asr_ms"}, ...]}]}

A *run* is one (preset, settings) pair; its `attempts` are the decodes under it. Repeating
a decode with settings already on file therefore adds one row and nothing else — which is
exactly the review window's Run button pressed twice, and the thing that made the format
worth changing.

**The grouping is storage only, and nothing outside three functions knows about it.** A
*decode* is still the unit every caller works in: `make_decode()` builds one flat dict,
`append_decode()` folds it into the right run (`_fold_decode`), and `iter_decodes()`
unfolds them back with the run's `preset`/`settings` merged into each. `read_record()`
returns schema 2 whatever is on disk, `_load_for_update()` upgrades before every write, and
`ptt migrate-archive` does the whole archive at once — so `app.py`, `tools/sweep.py`,
`tools/sweep_report.py` and the review window never see a schema. `upgrade()` deliberately
folds a flat `decodes` list *onto* whatever `runs` are already there rather than replacing
them: an instance still running pre-schema-2 code can append a flat list to a record this
one has already grouped, and resetting `runs` there would silently delete every earlier
decode. There is a test for exactly that.

**It is measured, and today it is 6% *larger*, not smaller.** All 171 records migrated
losslessly (verified decode-for-decode against a backup: 1475 decodes, 0 differences) and
grew from 1.93 MB to 2.04 MB, because every decode currently on file is a unique (preset,
settings) pair — one attempt per run, so the grouping pays only the nesting overhead. The
saving starts at the second repeat of any one arm, which is the workflow this exists for;
quoting it as a size win today would be false.

`settings` is what was **actually in effect**, never what was requested — it comes from
`Engine.effective_options()`, the same function `transcribe()` builds its kwargs from, so
the reported values cannot drift from the used ones. For the 160 entries migrated from the
old sidecars it is `null`, visibly and deliberately: their settings are genuinely unknown,
and guessing them from today's config would recreate the exact failure this format exists
to end.

**Durability is a requirement, not a nicety.** `append_decode()` writes the whole record to
a temp file, fsyncs it and renames it into place before returning — measured ~24 ms per
append, fsync-dominated. An overnight sweep stopped after six passes leaves six passes on
disk. Unlike `store()`, it *raises* on a write failure: silently losing a decode that cost
GPU minutes is worse than stopping. Cross-process safety is an advisory `O_CREAT|O_EXCL`
lock file plus a process-local lock, verified with 6 interpreters × 40 appends to one
record (240/240 landed, in order, no leftovers). Its limits are real and worth knowing: a
lock that cannot be taken in 10 s is bypassed with a warning rather than losing the write,
the directory entry is not fsynced (so a power cut between fsync and rename can still lose
the newest append; a killed process cannot), and a corrupt record is moved aside to
`.json.corrupt` rather than overwritten.

**The legacy sidecars are gone (2026-08-25), on the owner's explicit call: exactly two
files per recording, nothing else.** The migration itself never deleted anything — it was
`ptt migrate-archive` run twice (idempotent, and the second run picked up 6 recordings
dictated meanwhile by the still-stale background instance), then a verification pass
proving the record is a complete superset of every sidecar it was about to replace: each
`.txt` byte-equal to its migrated `live` decode, each `.fixed.txt` to `correction`, each
`.rating.txt` to `rating`, each `.meta.json`'s `duration_s`/`asr_ms` present. 0 problems
across 169 recordings, then 215 files removed, leaving 169 mp3 + 169 json and no stem with
anything else. Two backups were taken first and are in the session scratchpad.

The record-first readers (`entry_text`, `entry_correction`, `read_rating`, `read_meta`,
`legacy_record`) **keep their sidecar fallbacks**, deliberately: an instance running
pre-change code still writes the old format until it is restarted, and those stems need to
be readable until the next `ptt migrate-archive` folds them in. Once no such instance
exists anywhere, that fallback is dead code and can go — but deleting a reader is cheap to
regret and cheap to keep.

`raw_text` keeps its old meaning: present only when the hallucination filter actually
dropped something, which is the material for refining the blocklist. Note what the format
change did to the two tests in `tests/test_text.py` that guard it — they used to re-filter
one `.txt` per recording and now walk every decode in every record, so a 1300-decode sweep
is 1300 chances to catch a blocklist pattern that has grown too broad instead of 169.

### `audio_source` / `raw_capture_keep` — the mp3 round-trip becomes the default audio the model decodes, and the debug capture becomes an N-deep ring
BACKLOG item 21 (its own file has the full investigation log) found the same direction
repeatedly, on independently-repeated, deterministic decodes: the exact raw float32
capture is *more* prone to Whisper's decode-degeneration bug (run-on/unpunctuated text,
ALL-CAPS tails, foreign-script leakage) than the same audio after an mp3 round-trip
(`float32 -> int16 -> libmp3lame -> float32`) — most recently confirmed 5/5 vs 5/5 on
`ptt_20260825_153105_2` (raw: always bad, mp3: always good, both fully deterministic,
zero temperature fallbacks either way, so this is not a sampling/temperature-fallback
effect on this stamp). The owner's read: plausibly not "mp3-ness" specifically, but the
lossy encode's psychoacoustic/quantisation step acting as an implicit noise filter — not
proven, only the effect is. Given how consistent the direction has been, the owner made an
explicit, deliberate call after seeing the analysis: make the mp3 round-trip the project
*default* now, rather than the cautious off-by-default opt-in every other unproven lever
in this file (`speech_pad_ms=500`, `batch_mode="adaptive"`) stays until it survives a
corpus sweep. This is a stated exception to that rule, not a quiet departure from it.

**`audio_source`** (`config.py`'s `AUDIO_SOURCE`, default `"mp3"`; the alternative is
`"raw"`) is a new `asr.OVERRIDABLE` entry and `settings.json` key
(`settings.effective_audio_source()`/`VALID_AUDIO_SOURCES`), read fresh by
`Engine.transcribe()` on every call, same live-apply tier as `batch_mode`/`speech_pad_ms`.
It is audio *preprocessing*, not a `WhisperModel`/`BatchedInferencePipeline` kwarg, so it
does not appear in `_model_kwargs()`: when the effective value is `"mp3"`,
`transcribe()` round-trips its `audio` parameter through the new `archive.mp3_roundtrip()`
(`encode_mp3` + `decode_mp3` back-to-back through a temp file — reusing both exactly
rather than reimplementing the codec path, the same pair `dataset/<stem>.mp3` itself goes
through) into a distinct local, `decode_audio`, before either pipeline sees it; `audio`
itself is never mutated in place. **`archive.store()` never sees this transformed copy.**
`app.py`'s `_transcribe()` always archives the untouched `audio` it captured — the same
variable passed to `Engine.transcribe()`, which performs the round-trip on its own local
copy internally rather than mutating the caller's array — so the permanent
`dataset/<stem>.mp3` is always one lossy generation away from the true raw source, never
two. A second, needless mp3 encode of already-round-tripped audio would be exactly the
kind of confound BACKLOG item 21 exists to avoid. `tools/sweep.py` and the review window's
Run button both force `audio_source="raw"` as an explicit override regardless of preset,
because their own input is already `archive.decode_mp3()` of the permanent archive —
already once-lossy — so taking the new `"mp3"` default there would silently apply a
second, redundant round-trip on top of already-degraded audio, wasteful and testing
nothing real. `presets.py` deliberately has no `audio_source` preset arm for the same
reason: both of its callers would always override it right back to `"raw"`, making it a
silent no-op rather than the deliberate experiment it would look like.

**`raw_capture_keep`** (`config.py`'s `RAW_CAPTURE_KEEP`, default `2`) replaces the single
always-overwritten debug file this section used to describe
(`archive.write_last_capture()`/`LAST_CAPTURE_PATH`, now removed) with an N-deep ring,
`archive.write_raw_capture()`/`read_raw_capture()`, at `LOG_DIR/raw_captures/` (new
`config.py` path, `RAW_CAPTURE_DIR`) rather than `DATA_DIR`: still a debug aid, not a
dataset entry, for the same reason as before — `list_entries()`/`ptt review` glob
`DATA_DIR` for `ptt_*` stems. One file per recording, `<stem>.raw.wav`, keyed by the same
stem the eventual `dataset/<stem>.json` will use (if the take is not silent — see below),
same WAV/`pcm_f32le` shape as the file it replaces (factored into private
`_write_wav_f32`/`_read_wav_f32` helpers, shared with the new ring code, so the tested
codec path is not duplicated). After each write, the ring is pruned to the newest `keep`
files by the *stem's own embedded timestamp* (`archive._parse_timestamp`, the same regex
`list_entries` sorts the dataset by), not file mtime — so pruning agrees with the rest of
this module's idea of "newest" even under an out-of-order write. `keep=0` writes nothing
at all, at zero disk cost, for a machine that wants out of this entirely. `raw_capture_keep`
is a `settings.json` key of its own, in a small group (`_CAPTURE_KEYS`) kept apart from
`_ASR_KEYS` on purpose: it never reaches `Engine.transcribe()`, it only tells `app.py` how
many recent captures to keep, so folding it into the ASR group would misdescribe it — same
reasoning `_HOTKEY_KEYS` is already kept separate for. `2` here is deliberately
conservative, "one, two, three" in the owner's own framing for a machine that does not
care about this investigation; the owner's own machine overrides it to a large value to
accumulate real data going forward.

**`app.py`'s `_transcribe()` now computes `stem` once, unconditionally, near the top —
before the raw-capture write — and reuses that same variable for `archive.store()` later,
rather than computing it twice** (the second computation, after a non-empty transcript was
confirmed, is gone). This is what lets the raw capture be keyed by the stem its eventual
dataset entry will use, and its side effect is deliberate, not incidental:
`App._next_seq()` now advances even on a take that turns out silent and gets no dataset
entry at all, which matches its own docstring ("keeps two recordings inside the same
second from sharing an archive name") — a silent take and a real one must not collide on
the same stem either.

**This closes BACKLOG item 21's own "step 2" data-collection gap, going forward, for
free.** Every dictation with `raw_capture_keep > 0` now produces a real matched raw/mp3
pair: the raw ring file (`archive.write_raw_capture`) and `archive.store()`'s
independently-encoded permanent mp3, both from the same true untouched raw source, both
timestamped by the same `stem` — with no extra GPU time, since decoding already happens
once regardless. What this does not do by itself is run a fresh corpus sweep or
repeat-decode determinism check of the new default at scale (BACKLOG items 10/14/16/17/18/
20's own rule) — the data to run that now accumulates automatically, but running it is
still open work, tracked in BACKLOG item 21.

### The review window is a singleton, and it can borrow the main app's loaded model (2026-08-26)
Prompted by a real confused session: a long back-and-forth trying to pin down whether
`batch_mode` was actually reaching the engine, reading as "settings don't always apply."
Investigating the archive JSON directly (`ptt_20260826_122849_5.json`) showed the settings
mechanism was never broken — `batch_mode` genuinely changed value across the recorded runs
and the transcript changed with it exactly as expected. Four real problems were underneath
the confusion instead:

**`audio_source` and `capture_source` used the same two words, `mp3`/`raw`, for two
unrelated axes, right next to each other on screen.** `overrides_from_fields` has always
forced `audio_source` to `"raw"` (ASR preprocessing, not an editable field in review at
all — see that function's own comment); `capture_source` (which *file* — archived mp3 or
the raw-capture ring — supplied a decode's bytes, chosen by the "decode from the raw
capture instead" checkbox) is a completely different question. But because every review
decode's `audio_source` differs from the *live* decode's (`"mp3"` there, project default),
`varying_keys()` picked it up as "differing" and printed `audio_source="raw"` on every
review row in the "Settings that differ" column — beside a column, then labelled "Audio",
showing `capture_source` as `mp3`/`raw` for the unrelated reason above. Fixed two ways:
`_populate_runs()` now drops `"audio_source"` from the keys it hands to
`settings_summary()` (a review-local exclusion — `varying_keys()` itself is untouched,
still a general, tested pure helper), and the column is renamed "Capture", with a static
text line above the runs table spelling out the distinction.

**A new detached `ptt review` process was spawned on every tray click, no check for one
already running.** Fixed here by tracking the `subprocess.Popen` and bringing the existing
window forward by title; **superseded on 2026-08-28**, when the window stopped closing at
all and `App._reach_review` began asking the review process itself over
`reviewipc.send_command` — the title lookup and `App._foreground_review_window` are gone
(see "F2 shows the review window" above). What the diagnosis found still stands and is why
that change was worth making: this was most of what read as "pressing Run twice reloads
the model". The two "clicks" were almost certainly in two different process lifetimes
(window closed and reopened between them), not two clicks in one session — within one
session `self._engine` was already being reused correctly.

**Review can now borrow the main app's *already-loaded* model instead of loading a second
copy of large-v3 into VRAM, per the owner's explicit choice** (offered the cheaper
"just keep the review process alive longer" alternative first; chosen anyway, aware it
touches `app.py`'s worker thread and adds a new local IPC surface). New module
`reviewipc.py`: a loopback-only (`127.0.0.1`, `config.py`'s `REVIEW_IPC_HOST`/
`REVIEW_IPC_PORT`/`REVIEW_IPC_TIMEOUT_SEC`), stdlib-only (`socket`/`json`/`struct`, no
pywin32) request/response protocol, one connection per decode. `App._start_review_ipc()`
binds it once the app starts (non-fatal if the port is taken — live dictation must never
depend on this); `App._handle_review_decode()` runs on whichever thread accepted the
connection but never calls `Engine.transcribe()` itself — it stashes the request and
queues `_ACTION_REVIEW_DECODE`, and `App._run_review_decode()`, on the *existing* worker
thread, does the actual decode. **This is the load-bearing safety property**: every
`Engine.transcribe()` call, live dictation or a review Run, is serialised through the one
thread that already owns the resident model, so there is no new concurrent-CUDA-call risk
to the live dictation hot path — the socket-accept thread only ever moves bytes.

On review.py's side, a new checkbox ("use the running PushToTalk's model when available",
on by default — reviewing and dictating at the same time is not a real workflow, so there
is nothing to protect by defaulting it off) makes `_run_worker` try
`reviewipc.try_transcribe()` before touching a local `asr.Engine` at all. Try-then-fall-
back either way: not running, connection refused, timed out, or declined because the main
app's own model has not finished loading yet all just mean "load a local model," the only
thing this window has ever done before this existed — the existing "no dependency on a
running background instance" invariant is unchanged, only cheaper when there happens to be
one. The progress bar loses per-segment granularity on a shared-engine run (the
`on_start`/`on_progress` callbacks can't cross the process boundary) and falls back to the
same RTF-based elapsed-time estimate a single-chunk local decode already used.

**Logging, added throughout `review.py`, was the other half of ending the confusion**:
`_on_preset_changed` logs the preset applied; `_run_worker` logs the resolved overrides,
`capture_source`, and which engine path is about to be used *before* the decode starts (so
a slow or crashed run still leaves a trail), and logs chars/time/repeat once it finishes.
Previously the only way to verify what a Run actually sent to the engine was re-reading
the archive JSON by hand.

**Separately, the editable "My text" pane was rendering as one unbroken line with a
horizontal scrollbar instead of word-wrapping.** `_build_panes()`'s two
`dpg.add_table_column()` calls had no `init_width_or_weight`, so under
`mvTable_SizingStretchProp` the `add_input_text(..., width=-1)` inside could resolve to an
oversized width before the table's proportional sizing had settled on the first frame —
`add_input_text` has no separate wrap flag in dearpygui 2.3.1 (`multiline=True` alone is
supposed to word-wrap once the width is sane). Fixed with an explicit
`init_width_or_weight=1` on both columns (equal 50/50 stretch, the standard idiom) so the
table has a concrete width to compute from immediately. A layout-timing hypothesis from
static reading of the installed package, not confirmed against the live GUI.

**That hypothesis was wrong, and the real fix is in `textdiff` (2026-09-03).** Reported
again from ordinary use — the box still edited as one endless line — and settled by
asking the library instead of reading it: `inspect.signature(dpg.add_input_text)` has no
`wrap` parameter at all, and ImGui's multiline input scrolls sideways rather than
wrapping. There is nothing to set, so `init_width_or_weight=1` fixed a different problem
(it does give the table a concrete width) and could not have fixed this one. The wrapping
is now done to the *string*: `textdiff.soft_wrap` on the way into the widget and
`textdiff.unwrap` on the way back out, with `_my_text` keeping the real text so diffs and
saves are unaffected. It is applied on a programmatic set and deliberately not while
typing, which would move the caret mid-keystroke. Its one cost is documented in the
function: a single newline typed by hand does not survive the round trip, because soft and
hard single newlines are indistinguishable — acceptable for transcripts, which arrive as
one paragraph, and paragraph breaks (blank lines) do survive.

### The review window's Cleanup tab is the one place an external process is allowed (2026-09-02)
The owner asked for an experimental surface for the post-ASR cleanup layer: a second tab
in the review window, reachable from the tray and from the recordings tab with the
selected phrase already in it, model loaded on entering the tab and dropped on leaving or
hiding. Built; `LOCAL_LLM.md` has every measurement behind the defaults.

**It runs a `llama-server` child, which contradicts the stack rule above, and that was a
forced choice rather than a convenience.** `llama-cpp-python` has no CPython 3.13 Windows
CUDA wheel at any of the cu124/cu126/cu128 indexes, so in-process llama.cpp does not
exist for this interpreter. CTranslate2 *is* in-process and needs no new dependency, but
it decodes a 4B at ~22 tok/s against llama.cpp's ~91 on the same card and cannot read
GGUF at all -- which would also turn "pick an installed model" into "convert it first".
So the rule is broken narrowly: in the review process, which is already a separate
process; only while that tab is open; never during a dictation. The child dies with the
tab, with the window's hide, and with the process (`llmclean.LlmServer.stop`, called from
`_hide` and from `run`'s `finally`).

**The lifecycle is the feature, and it is verified on the live app, not assumed.** Sending
the new `cleanup` command showed the window, switched tab and loaded the model -- one
`llama-server`, GPU at 9048 MiB. A `hide` killed it: zero processes, 5266 MiB, and the
window still answered a later `show`. That is what "unload on minimise" has to mean when
the model is 2.5-8 GB of VRAM.

**Three settings keys, in a fourth group of their own** (`settings._LLM_KEYS`:
`llm_model`, `llm_models_dir`, `llamacpp_dir`), kept apart from `_ASR_KEYS` for the same
reason `_CAPTURE_KEYS` and `_HOTKEY_KEYS` are: none of them reaches
`Engine.transcribe()` or the keyboard hook. `llm_model` deliberately has **no** config.py
default -- it names a multi-gigabyte file that has to be installed first, so "unconfigured"
is a legitimate first-run state exactly as it is for the microphone. The two directory
keys exist so a machine that already downloaded tens of gigabytes does not have to copy
them next to the Whisper model.

**The result is plain text; the diff is a view of it.** First pass showed only the
coloured diff, and the owner's report was the decisive one: "I cannot copy the result,
it copies as a diff." So the right-hand side is a read-only `add_input_text` by default --
selectable, so Ctrl+C works natively -- with a `show diff` checkbox that swaps in the
coloured version. The Copy button copies `_llm_output`, the model's own text, and
deliberately not whatever the side is currently showing.

**The Run bar reports real progress, which needed streaming.** First pass used the
indeterminate sawtooth for the whole job, so a 500 ms cleanup swept end to end several
times and read as broken. `LlmServer.clean(progress=...)` now streams and counts tokens,
and the fraction is `tokens / input_tokens` capped at 0.99: a cleanup emits about what it
was given, whereas the `n_predict` ceiling is nearly twice that and would leave the bar
stuck near 50% on every success. The sawtooth survives only where there is genuinely
nothing to measure -- loading a model, and a run before its first token.

**The model's VRAM cost is shown next to it, as a difference.** `llmclean.gpu_used_mib()`
runs `nvidia-smi` once before and once after a load; measured 3754 MiB for
Qwen3-4B-2507-Q4_K_M. It is labelled "about" because anything else that allocated during
that window lands in the difference, and it is measured per load, never per frame.

**What the tab does not do:** save the prompt (edits apply to the next Run and are
deliberately transient, like the recordings tab's per-call ASR overrides), write anything
into `dataset/`, or touch the clipboard except through the explicit Copy button. Nothing
it produces is pasted anywhere by itself -- against the golden reference the best model
measured 42.2% deletion precision, so roughly three edits in five still disagree with a
careful editor. This is a bench, not a feature that edits your dictations.

**The install "+" uses plain `urllib`,** not `huggingface_hub`: that would have been the
app's only reason to take the dependency. It accepts a local `.gguf`, an https URL, or the
`owner/repo:file.gguf` form the model cards use, downloads to `<name>.part` and renames,
so an interrupted download is never offered as an installed model.

### The hallucination blocklist is a backstop
large-v3 emits subtitle-credit phrases over trailing near-silence. No VAD method or
threshold affected it (silero v4/v5, auditok, webrtc, thresholds, tail trimming); the
initial prompt suppressed it in every repeat run, and `vad_filter` stops most of it being
generated at all. `HALLUCINATIONS` stays as defence in depth.

## Two things that will bite

**The hook callback must stay fast.** Windows silently removes a low-level keyboard hook
whose callback exceeds `LowLevelHooksTimeout` (300 ms default), and the hotkey then just
stops working with no error anywhere. `hotkeys.py` classifies and queues; everything slow
happens on the worker thread. Keep it that way.

That thread now runs **two** things per recording, not one: the hook callback itself and
the OSD's 100 ms live tick, which calls `App._rec_frame` (measured at 1.6 us -- see the
recording-line decision above). They share the same 300 ms budget. Anything added to
either is added to both.

**COM must be initialised on any thread that starts a capture.** WASAPI is COM-based and
PortAudio leaves the apartment to the caller. Without `winapi.ensure_com()` the stream
fails with a misleading `Unanticipated host error ... WdmSyncIoctl`, naming a host API
that is not even in use.

## Verifying a change

```
uv run pytest                        # 859 tests, ~24 s
uv run pytest -m "not integration"   # skip the ones that take focus
uv run python tools/selftest.py      # injects a real press of the dictation key (F1)
ptt doctor                           # environment, GPU, model, microphone
```

The paste tests build their own window with an edit control and inject real keystrokes, so
focus handling and Ctrl+V are covered rather than assumed. The hook ignores only input
carrying its own signature in `dwExtraInfo`, which is what makes `selftest.py` possible.
Clipboard and paste tests **skip on a locked workstation** — a real skip, not a silent
pass.

## Status

In daily use. Recognition, capture, pasting, media pausing and autostart are all confirmed
on live speech.

## Known limitations

- **Unpunctuated, all-lower-case output on an occasional utterance — mechanism confirmed
  2026-08-17, on a stamp that reproduces it deterministically.** Reported by the owner on
  2026-08-13, from ordinary use: now and then a whole dictation arrives as one run-on line —
  no sentence breaks, no punctuation, every word lower-cased including `HOTWORDS` terms that
  are normally cased correctly. Repeating the same sentence gives correct output. The cheap
  experiment this entry used to call for (decode the archived `.mp3` repeatedly) has now been
  run, on `ptt_20260817_181701_22.mp3` — 38.4 s, one of the affected utterances. Five repeat
  decodes through the same code path the app uses (`Engine.transcribe`, batched because the
  clip is over `BATCH_ABOVE_SEC`) came back **byte-identical** every time: this is a
  deterministic decoding-path bug on *this* stamp, not a sampling one, so `temperature` is
  not the lever for it.
  The same audio decoded through `WhisperModel.transcribe` directly (sequential, bypassing
  `BatchedInferencePipeline`) came back correctly punctuated and cased, split into six
  sentence-sized segments at the actual pauses. The difference is VAD chunking: batched
  inference's default `VadOptions.min_silence_duration_ms` is 2000 ms, and this utterance
  has no pause that long for nearly 30 continuous seconds, so VAD folds the entire stretch
  into one chunk. `BatchedInferencePipeline` decodes that chunk in one pass with no
  internal resegmentation into sentences — which is exactly where the punctuation and
  casing come from in the sequential path (its own timestamp tokens plus
  `condition_on_previous_text` across shorter segments). Batching does not resegment what
  it decodes; it only parallelises VAD-sized chunks. So the bug needs two conditions at
  once: an utterance long enough to batch (over `BATCH_ABOVE_SEC`) *and* fluent enough to
  contain no 2-second pause for most of its length — which is also why it is occasional
  rather than constant.
  Poking at `min_silence_duration_ms` inside the batched path (tried 2000/500/200 against
  the same clip) did not give a clean dial: passing the *same* value the default already
  uses (2000) produced a third, different, also-broken segmentation (a "Thank you for
  watching" hallucination folded into the first segment) — the batched VAD/merge behaviour
  is more sensitive to how it's invoked than to the threshold itself, so it is not a safe
  parameter to tune per-utterance. See `BATCH_ABOVE_SEC` / `BATCH_SIZE` in config.py for
  where any fix would land, and BACKLOG item 10 for the sequential-vs-batched speed
  comparison run against a 44-file dataset — batching's measured win there was much
  thinner than the punctuation cost, which is why `BATCH_MODE` now defaults to
  `"sequential"` rather than `"adaptive"` (see the compute_type/batch_mode decision above).
  Because the pair is archived automatically, the evidence for the next occurrence already
  exists — ask for the stamp rather than asking the owner to reproduce, **but see the note
  below**: a parallel investigation on a different machine found that reproducing this class
  of bug from the archived `.mp3` is not always this reliable, so a stamp that fails to
  reproduce is not by itself proof the bug is gone.

  **A parallel investigation on this machine (2026-08-19) found the opposite result on its
  own stamps, and that is evidence about the reproduction method, not a contradiction of the
  root cause above.** Four affected `dataset/` pairs from this machine
  (`ptt_20260812_104609_76`, `ptt_20260803_104857_74`, `ptt_20260810_190704_11`,
  `ptt_20260811_154151_57`) and two clean controls were each decoded 6 times with the
  production model, VAD, hotwords and batching threshold. Every decode was byte-identical
  across all 6 repeats, in both directions — no jitter, confirming the pipeline itself is
  deterministic here too. But **none of the four bad archives reproduced the bad transcript
  even once**; all six redecoded fully punctuated and correctly cased. The suspected reason:
  `archive.store` mp3-encodes the *same* `audio` array that was transcribed, but through
  lossy `float32 → int16 → libmp3lame → float32` — evidently enough, on every case tried
  here, to move a borderline decode onto the other branch. This is not a dead end specific to
  this investigation: the ALL-CAPS/sequential-path item just below independently hit the
  *same* non-reproduction-from-mp3 result for a *different* bug on a *different* machine,
  which is what turns "one stamp didn't reproduce" into "the mp3 round-trip is a real
  confound for this whole family of knife-edge decode bugs" rather than a one-off. See that
  item (BACKLOG item 14) for the fuller discussion of what a reliable reproduction would
  need instead (a bit-identical float32 dump taken at the moment of a live bad decode) —
  not repeated here to avoid saying it twice.
- **A second, distinct tail-degeneration bug: ALL-CAPS instead of lower-case, on the
  *sequential* path** — see BACKLOG item 14. Same broad shape (very long, pause-free
  speech losing casing/punctuation control near the end) but confirmed *not* the batching
  bug above: batching was not in effect on this machine when it happened (this predates the
  `batch_mode` generalisation; the equivalent state today is `batch_mode` resolving to
  anything other than `"batched"`/`"adaptive"`-over-threshold), and 6 repeat decodes of the
  archived clip through the exact production code path came back byte-identical and
  correctly cased — the bug did not reproduce from the archived (lossy mp3) audio at all,
  the same non-reproduction result the paragraph above independently found for the
  lower-case bug on a different machine's stamps. Best-supported hypothesis is Whisper's own
  documented temperature-fallback context collapse (a bad segment poisons everything after
  it via `condition_on_previous_text`, with no later reset), not anything specific to this
  project's chunking — see item 14 for the evidence, the two upstream reports, and the
  diagnostics `asr.py` now logs (`pipeline=`, per-utterance `avg_logprob`/`no_speech_prob`/
  `temperature_fallbacks`, and a `WARNING` with the full per-segment breakdown if the
  shape recurs) so the next occurrence doesn't need another repro session.
- **The front of the utterance is unprotected, and the loss is machine-dependent.**
  Reported 2026-08-13 on a second machine: the first word is regularly clipped. `TAIL_MS`
  guards the trailing edge; nothing guards the leading one, because `Recorder.start()` opens
  and negotiates the stream *after* the key goes down, so the device-open cost is speech
  that was never captured. Unmeasured so far — item 8 in `BACKLOG.md` says what to time and
  the three fixes, and note its consequence for the settings work: this is the second
  provably per-machine value after the microphone, so `LEAD_MS` belongs in the settings file
  rather than in `config.py`.
- **The two shell-launched paths still flash a console for a moment.** `--hide-console`
  hides the window as early as Python can reach — in `cli._run`, before `app` is imported
  — so the autostart entry and `StartPushToTalk.cmd` show it for roughly the interpreter's
  own startup rather than for the life of the app. A console *object* also stays attached
  to the process afterwards (hidden, and kept alive by the trampoline parent, which is why
  `FreeConsole` is not the tool — see the stray-console decision above). Removing the flash
  entirely needs a genuinely GUI-subsystem launcher in the venv, which uv does not
  currently produce: its `pythonw.exe` is the console trampoline, and a copied base
  `pythonw.exe` cannot resolve `python313.dll` from `.venv\Scripts` (verified: exit 127,
  "cannot open shared object file"). `ptt start` and the review window have no flash at
  all, because they can pass `CREATE_NO_WINDOW` themselves.
- **`F1` is swallowed globally**, so VS Code's "Go to Next Problem"/"Trigger Parameter
  Hints" and any app's own F1-as-Help stop working while it runs — the same tradeoff `F8`
  was before the 2026-08-20 change, moved rather than removed. Change `HOTKEY_REC` if that
  matters.
- **Elevated windows** need the elevated logon task; an ordinary process cannot hook them.
- **The microphone is a substring match against a device name** and is therefore
  machine-specific. An HD Audio input endpoint also *disappears* from the device list
  when nothing is plugged into the jack, which presents as "matches nothing" rather than
  as silence — deliberately an error at the next dictation, not a silent fallback to some
  other device. The tray menu's Settings is the fix (no chord opens it any more).
- **"Unconfigured" is now a legitimate first-run state, not just "wrong device".** Since
  `MIC` was removed from `config.py` (see the `settings.json` decision above), a fresh
  clone with nothing chosen yet resolves to `(None, "unconfigured")` rather than to the
  previous owner's device name. `ptt doctor`/`ptt setup` report that as a **warning** and
  exit 0; a device name that *is* configured but matches nothing is still a **failure**
  and exits 1 — the two must not be conflated, which is what `recorder.MicNotConfigured`
  (raised for `mic=None`, before any substring matching runs) exists to keep separate.
- **Folding devices by name is tolerant, and tolerance costs**: two microphones whose
  names are a prefix of one another would appear in the chooser as one entry. It has not
  happened here, and the alternative loses the MME truncation.
- **Not every device can be metered.** A Bluetooth headset on this machine fails to open
  under WDM-KS (`WdmSyncIoctl ... GLE 0x48F`) with COM initialised and everything else
  right; the chooser reports it in the window rather than pretending it is silent.
- **The review window's process survives a crash of PushToTalk.** It is ended by
  `App._stop_review_process` on a clean quit; if the app is killed instead, the hidden
  window stays behind with nothing left to raise it (its own F2 lives in the app that
  died). It answers `ptt review` from a console, which raises it, and Task Manager ends
  it. Deliberately not solved with a watchdog: the failure needs the app to die
  abnormally *and* the review window to have been opened at least once.
- Short acronyms in fast speech remain unreliable; extend `HOTWORDS` from `dataset/`
  misses.

## History — what was removed, so it does not come back

Until 2026-07-29 this was AutoHotkey v2 glue driving `ffmpeg` (DirectShow capture) and
Purfview's Faster-Whisper-XXL `.exe` per utterance. It worked, and the measurements it
produced are the ones quoted above, but it had a **~6 s floor on every dictation**: the
exe has no resident/server/stdin mode — verified across all 113 flags — so the model was
loaded from scratch each time. The Python rewrite removed that floor and made the whole
thing testable. On 2026-08-07 the dead stack was deleted (6.35 GB): `engine\`, `ffmpeg\`,
`dl\`, `tools\AutoHotkey\`, `PushToTalk.ahk`, plus the `ffmpeg` entry in the user PATH.

Conclusions from that era that still bind, because they are about the model and not the
engine: float16 only, the initial-prompt casing effect, VAD does not fix the subtitle
hallucination, and batching only pays above ~15 s. Conclusions that died with it: the
`-flush_packets 1` / `TAIL_MS` fight against `taskkill` losing buffered audio (capture is
in-process now and loses nothing — `TAIL_MS` is only a grace period for trailing speech),
`--rehot` transliterating terms into Cyrillic, and every AutoHotkey trap.
