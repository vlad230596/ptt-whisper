# Whisper Push-to-Talk Dictation

Local Russian push-to-talk dictation for Windows 11. Hold F1, speak, release — the
recognised text is pasted into the window that was focused when you started speaking.
Hold F2 afterwards to rate that dictation and, if you fixed the paste in place and
selected the correction first, record it too. Nothing leaves the machine.

User-facing documentation is [README.md](README.md); ideas not yet done are in
[BACKLOG.md](BACKLOG.md); installing on another machine is
[deploy/DEPLOY.md](deploy/DEPLOY.md). This file is the working context: what must not be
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

No pywin32, no AutoHotkey, no external processes at run time.

## Layout

```
D:\Git\ptt-whisper\
├─ pushtotalk\        the application (see the module table in README.md)
├─ tests\             372 unit + integration tests, pytest
├─ tools\             make_icon.py, selftest.py — developer tools only
├─ deploy\            Setup.ps1 + DEPLOY.md — bootstrap for a new machine
├─ models\            faster-whisper-large-v3, fetched by `ptt setup`
├─ dataset\           ptt_<stamp>.mp3 + .txt (+ .raw.txt/.fixed.txt/.meta.json/.rating.txt)
├─ logs\              pushtotalk.log (rotating)
├─ assets\            generated .ico files
├─ ptt.cmd            CLI wrapper; StartPushToTalk.cmd (background), Dev.cmd (console)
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

### `settings.json` is the only file outside `config.py` the app writes to — nine keys now
Picking a microphone from a list and then having to edit Python to make it stick is not a
setting flow, and a program that rewrites its own source is worse than one with two
settings files. So the chooser writes `settings.json`. It started as one key (`mic`,
overriding `MIC`) and now holds nine: `mic`, six ASR keys (`compute_type`, `model_dir`,
`batch_mode`, `batch_above_sec`, `batch_size`, `hotwords`, for the reasons under "float16
is mandatory on this GPU..." above and "The review window ... and `HOTWORDS` had to
become live first" below), and two hotkey keys (`hotkey_rec`, `hotkey_mark` —
view/edit/restart, see the "Hotkeys tab" decision below). **Down from eleven, and down
from four hotkey keys to two**, since the 2026-08-20 change that moved Settings/Review/
Quit off global chords entirely (tray-click only) removed `hotkey_mic`/`hotkey_quit`/
`hotkey_review` outright — there is nothing left to override for an action with no
chord — and added `hotkey_mark` for the new F2 rating flow (see below). `config.py`
remains the default for all nine and the hand-edited file. What keeps that from being
confusing is that **the source is always reported**: every `effective_*()` accessor in
`settings.py` (`effective_mic`, `effective_compute_type`, `effective_model_dir`,
`effective_batch_mode`, `effective_batch_above_sec`, `effective_batch_size`,
`effective_hotwords`, `effective_hotkey_rec`, `effective_hotkey_mark`) returns the value
*and* which file it came from. The microphone one is logged at startup, printed by `ptt
devices` and `ptt doctor`, and shown in the chooser; the ASR ones are shown in the
chooser's "Model" tab and by `ptt doctor`; the hotkeys are shown in the chooser's
"Hotkeys" tab; `hotwords` is shown and edited in the review window instead (see below) —
it did not make sense to duplicate a field that already exists there into the
microphone/model chooser too. Nothing in `settings.py` raises when *reading* — a
truncated or hand-mangled file, or an invalid value for one key, degrades that one value
to its `config.py` default and says so in the log, since the file only ever holds a
preference. `set_mic`/`set_asr_override`/`set_hotkeys` *do* raise on an invalid value
being written, same distinction `micui.py` and `cli.py` already made for the microphone.
Writes go through a temp file and `os.replace`. Do not add a second override mechanism
(registry, env vars); extend this one.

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
same is true of `batch_mode`/`batch_above_sec`/`batch_size`/`hotwords`, read fresh by
`asr.py` on every `transcribe()` call. `compute_type` and `model_dir` are not: the resident model is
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
rate-last-dictation) — see "F1/F2, and everything else moved to the tray" below for why
the other two were removed rather than just left in place. Pre-filled from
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

**F2 (`HOTKEY_MARK`) is a second global hotkey, for instant feedback on the last
dictation.** Workflow: dictate, notice the paste has an error, fix it in place in whatever
app you're in, select the corrected text, press F2. A popup (`rating.py`, new) offers
three choices — Идеально / Нормально / Плохо, always shown regardless of whether anything
is selected. `App._mark_last()` handles it: `App._last_entry` (an `archive.Entry`) is set
at the end of `_transcribe()` right after `archive.store()` succeeds — cheaper and more
correct than re-globbing `dataset/` for the newest file, and correct even if `ptt review`
ran in between — and F2 with nothing dictated yet this run shows "Nothing to rate yet"
via the OSD instead of opening the popup.

**Selection capture is a synthetic Ctrl+C, told apart from "nothing selected" by the
clipboard sequence number, and it never leaves a side effect.** `paste.send_ctrl_c()` is
`send_ctrl_v()`'s mirror (`VK_C`, same stray-modifier release, same `INJECT_SIGNATURE`
tagging so the hook ignores it). `App._capture_selection()` snapshots the clipboard
(`paste.snapshot()`), reads `GetClipboardSequenceNumber()` (new `winapi.py` binding —
nothing read it before this), sends the synthetic Ctrl+C, sleeps `MARK_COPY_DELAY_MS`
(new `config.py` constant, same justification shape as `PASTE_DELAY`: long enough for a
normal app to answer Ctrl+C), then checks the sequence number again. Unchanged means
nothing was selected — most applications, verified against a real Win32 edit control in
`tests/test_paste.py`, leave the clipboard completely alone when Ctrl+C fires with no
selection — changed means `paste.read_clipboard_text()` (new: reads `CF_UNICODETEXT`
specifically and decodes it, narrower than `snapshot()`, which is byte-format-agnostic and
exists for save/restore, not for reading text back) is the captured correction. Either
way, `paste.restore(saved)` runs unconditionally — this is a peek, not a paste, so
whatever the user actually had copied must still be there afterwards, the opposite of the
main dictation path, which deliberately never restores (see "The clipboard is not
restored afterwards" above). **Known limitation, not fixed:** an application that answers
Ctrl+C by writing something other than plain text (an image, a rich-text format only) is
indistinguishable here from "nothing selected" once `read_clipboard_text()` finds no
`CF_UNICODETEXT` — the flow degrades to "rating only, no correction offered" rather than
raising, which is the same house style as everything else in this file that only ever
held a preference.

**The popup is hand-painted GDI on the hook's own thread, like `osd.py`, not Dear PyGui —
the same reasoning `micui.py`'s module docstring already gives for the OSD, applied to a
second widget.** A settings window is opened deliberately and stays up for seconds; this
pops up unbidden after every dictation and must cost nothing noticeable, and it must not
risk a second live Dear PyGui context while `micui.py` or `review.py` might already have
one open in this process (see the DPG-context rule below). Three differences from
`StatusWindow` matter, all about *receiving* a click without stealing focus: `rating.py`
drops `WS_EX_TRANSPARENT` (the OSD is deliberately click-through; this must not be);
answers `WM_MOUSEACTIVATE` with `MA_NOACTIVATE` unconditionally (new `winapi.py`
constants) — `WS_EX_NOACTIVATE` alone only stops `ShowWindow`/`SetWindowPos` from
activating the window, not a real mouse click, which is exactly what a real click in
`tests/test_rating.py` is there to prove, not merely assert from the docs; and hit-tests
the three button rectangles on `WM_LBUTTONDOWN` via the real `PtInRect` (new `winapi.py`
binding — `rating.hit_test()` is a thin, testable wrapper over it, needing no window at
all, unlike the click-firing/hide/`WM_MOUSEACTIVATE` behaviour, which does). It auto-hides
on a `WM_TIMER` (`MARK_POPUP_TIMEOUT_MS`, new `config.py` constant) if nothing is clicked,
same `SetTimer`/`KillTimer` shape as the OSD's own timeout — a rating nobody acts on must
not linger on screen forever.

**Writing the rating/correction happens on the worker thread, not on the popup's click
callback.** The callback fires on the same thread as the keyboard hook (`rating.py`'s
window was created there, same as the OSD), and file I/O is exactly the kind of thing
that must stay off that thread — so `App._on_rating_clicked()` only stashes
`(entry, captured, token)` in `self._pending_rating` and queues `_ACTION_RATING_RESULT`;
`App._apply_rating()`, running on the worker, does the actual
`archive.write_rating()`/`archive.write_correction()`. A captured correction is only
written when it differs from the archived `.txt` after the same stripped-whitespace
comparison `archive.verdict()` already uses to tell "confirmed" from "corrected" —
`write_correction` is the exact function `ptt review`'s "Save correction" and `ptt fix`
already call, so there is still only one thing that produces a `.fixed.txt`.

**Two new archive sidecars, both optional and both read tolerantly.**
`archive.store()` gained keyword-only `duration_s`/`asr_ms` (`app.py` passes
`elapsed_ms / 1000`/the real decode time it already computed for the OSD and the log
line) and, when given, writes `<stem>.meta.json`. `archive.write_rating()` writes
`<stem>.rating.txt` (one of `ideal`/`normal`/`bad` — English tokens internally, the same
convention `archive.verdict()`'s `unreviewed`/`confirmed`/`corrected` already uses; the
Russian labels in `rating.py`'s `LABELS` are UI-only). `archive.read_meta()`/
`read_rating()` return `None` on a missing or corrupt file rather than raising, matching
this project's house style for anything that only ever held a preference — every entry
archived before this landed has neither sidecar, and that is "nothing recorded", not an
error. `Entry` gained `meta`/`rating` fields (present-or-`None`, populated in
`list_entries()` the same way `raw_txt`/`fixed_txt` are); `archive.entry_for()` is the
per-stem half of that logic pulled out so `App._transcribe()` can build the `Entry` for
the recording it just archived without globbing the rest of `dataset/` for it — `dataset/`
runs into the hundreds of pairs already.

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
`Rating` reads `archive.read_rating()`, em dash if none; `Flag` shows `"!"` when
`archive.looks_unpunctuated()` is true and/or `"[raw]"` when the hallucination filter
dropped something for that entry (both, either, or neither) — folding the old row label's
`[raw]` marker into this column rather than dropping it.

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

**It launches `ptt review` as a brand new detached process — `App._open_review()`
never imports or calls into `review.py` directly.** This is not a shortcut; it is the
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
`App._open_review()` reuses the same mechanism `service.start()` already uses to launch
the whole app: `service.pythonw()` for the windowed interpreter (no console), `-m
pushtotalk review` so it goes through the same `cli.py` argparse entry a console would,
`service.PROJECT_ROOT` as the cwd, `service.DETACHED_PROCESS | service.CREATE_NO_WINDOW`,
and all three standard streams to `DEVNULL` — the exact same five `subprocess.Popen`
arguments, not reimplemented. A spawn failure is caught and shown via `self._status(...,
error=True)`, the same pattern `_start_recording` and `_apply_mic` already use for their
own failures, rather than raising out of the worker thread's action loop. `review.py`
itself was not touched for this — no `open_in_thread`, no new entry point — it already did
the right thing for what it was built to be run as.

### The review window (`ptt review`) is a separate window, not a third tab — and `HOTWORDS`/`INITIAL_PROMPT` had to become live first
`dataset/` accumulates a `.mp3` + `.txt` pair per successful dictation (386 and growing)
but was write-only until now — BACKLOG.md item 6 called it exactly that. `ptt review`
closes the loop: browse the archive, replay a recording, correct or confirm its
transcription, edit `HOTWORDS` and re-transcribe the same recording on the spot to see
whether the edit actually helped, without hand-editing `config.py` and restarting the app
per attempt.

**A separate window, not a tab on `micui.py`'s chooser — the owner's call, not derived.**
Browsing, replaying and correcting a list that only grows is a different task from a
quick microphone or ASR-settings tweak, and the chooser's fixed size and "opened for a
few seconds via a hotkey" feel do not fit it. `review.py` copies `micui.py`'s threading,
DPI, font and context-lifetime conventions verbatim (own thread, lazy `dpg` import,
`create_context()`/`destroy_context()` per open, Segoe UI loaded explicitly, DPI scale
read after `winapi.set_dpi_aware()`) because those were measured there — see the section
below — not because re-measuring them here found a different answer. Run standalone via
`ptt review`, same as `ptt mic`: no dependency on a running background instance.

**`.fixed.txt` is BACKLOG.md item 6's scheme, and this window is a GUI front end over
it, not a second source of truth.** Absent means not reviewed; identical to `.txt` means
confirmed correct; differing means a recorded correction. `archive.list_entries()` +
`archive.verdict()` classify what is on disk; `archive.confirm_correct()` /
`archive.write_correction()` are the *only* two ways a `.fixed.txt` gets written, and
`ptt fix` (the CLI half, for the ten seconds right after a bad paste — item 6's own
argument for why this cannot wait for a review session) calls the same two functions, so
the two front ends cannot drift apart. Re-running a recording with edited hotwords never
writes `.fixed.txt` by itself; "Save correction" and "Mark correct as-is" are separate,
explicit clicks, so a side-by-side comparison can never be mistaken for a verdict.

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

### Archiving
Every successful utterance is kept as `dataset\ptt_<stamp>.mp3` + `.txt` (UTF-8, no BOM).
mp3 is encoded in-process by PyAV, ~3.2 KB per second of audio. A `.raw.txt` appears
**only** when the hallucination filter actually dropped something — that is the material
for refining the blocklist. Archiving never raises: a failed archive must not lose the
paste.

### A rolling, lossless, single-file capture of the most recent recording only
This session's decode-bug investigations (BACKLOG item 16, "Known limitations" above) kept
running into archived `.mp3` files that would not reproduce a bug seen live, or that
decoded differently across repeats of the identical file. Two hypotheses are live and
currently indistinguishable: the archived mp3 is lossy (`float32 -> int16 -> libmp3lame ->
float32`, the same round-trip already blamed for moving borderline decodes in the
lower-case/ALL-CAPS bugs above), or the GPU decode itself is nondeterministic near a
knife-edge. Telling them apart needs the *exact* bytes the model actually saw, which the
archived mp3 by construction is not.

`archive.write_last_capture()` writes those exact float32 samples, unconditionally, right
before every call to `Engine.transcribe()` — to `LOG_DIR`, not `DATA_DIR`: it is a debug
aid, not a dataset entry, and `list_entries()`/`ptt review` glob `DATA_DIR` for `ptt_*`
stems, so a stray file there would need filtering. There is exactly one file
(`LAST_CAPTURE_PATH`, `logs/last_capture.wav`), overwritten every dictation, never
accumulated — the owner's own framing, to keep this from becoming a second unbounded
archive. Format is WAV with a `pcm_f32le` stream, not `encode_mp3`'s int16-then-mp3 path
(that would reintroduce the exact lossy step this exists to avoid); PyAV supports it
directly, verified with a round-trip of random float32 samples decoding back
bit-identical, and a WAV is directly listenable/inspectable, unlike a bare `.npy`. Never
raises (same reasoning as `store()`), and logs one line with the path on success so its
existence is discoverable without reading source.

**Deliberate limitation: only the most recent recording.** The next dictation overwrites
it, so it must be copied elsewhere before then if the owner wants to keep it for a real
comparison against that recording's `.mp3`.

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

**COM must be initialised on any thread that starts a capture.** WASAPI is COM-based and
PortAudio leaves the apartment to the caller. Without `winapi.ensure_com()` the stream
fails with a misleading `Unanticipated host error ... WdmSyncIoctl`, naming a host API
that is not even in use.

## Verifying a change

```
uv run pytest                        # 377 tests, ~12 s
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
- **F2's selection capture only recognises plain text.** If the foreground app answers
  Ctrl+C with something other than `CF_UNICODETEXT` (an image, a rich-only format), it is
  indistinguishable from "nothing was selected" — the rating still gets recorded, only the
  correction is skipped. Not fixed; see the F1/F2 decision above.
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
