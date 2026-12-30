# ptt-whisper

[![tests](https://github.com/vlad230596/ptt-whisper/actions/workflows/tests.yml/badge.svg)](https://github.com/vlad230596/ptt-whisper/actions/workflows/tests.yml)

> [!NOTE]
> **Written by Claude, for one person's machine and habits.** This is a personal tool
> published as-is: it was built and tuned against one GPU, one microphone, one language
> pair and one set of working habits, and the defaults are that person's defaults. There
> is no support, no compatibility promise and no warranty — expect to read `config.py` and
> change things before it fits you.

Hold **F1**, speak, release. The text appears at the caret in whatever window you were
looking at when you started talking — usually about half a second after you let go. Press
**F2** to show the review window on that dictation — replay it, rate it, read every answer
it has side by side (each recogniser that ran, plus any you re-run there), keep the best
one and edit it if it needs a word changed — and F2 again to hide it. F2 also **selects the
text it just pasted**, in the window it went into, so once the review window has something
better you press **Apply -> window** and it replaces the bad paste in place.

Whisper `large-v3` via faster-whisper, held in VRAM for as long as `model_policy` says
(by default until an hour of not dictating has passed), running on your own GPU. Nothing
is uploaded, nothing is logged anywhere but this folder, and the whole thing keeps working
with the network unplugged.

Tuned for Russian dictation with English technical terms kept in latin script and correct
case (`RemoteTracking` stays `RemoteTracking`, not «ремоут трекинг»), but the language and
the vocabulary are one line each in `config.py`.

## Install

**Windows 10/11, an NVIDIA GPU** with ~4 GB free VRAM, and ~4 GB of disk for the model.
Nothing else is needed up front: no CUDA toolkit (cuBLAS and cuDNN are pip packages), no
ffmpeg (PyAV bundles it), no Python and **no uv — the bootstrap installs it**. Get the code
either way — [the latest release zip](../../releases/latest), or `git clone` — and put it in
a path **without spaces and outside OneDrive**; both are checked and refused rather than
assumed.

> [!IMPORTANT]
> **Do not install the pieces by hand.** One step does all of it — uv, Python 3.13, the
> dependencies, the 2.9 GB model, the tray icons, the PATH entry, autostart, and an
> end-to-end check that actually loads the model and decodes on the GPU. Either
> double-click **`Install.cmd`**, or run the same thing yourself:
>
> ```powershell
> powershell -ExecutionPolicy Bypass -File deploy\Setup.ps1 -- --add-to-path --autostart --start
> ```
>
> It is idempotent — safe to re-run, and re-running it is also the repair command. Budget
> 15–25 minutes, almost all of it the model download.

Two things the installer cannot do for you, in the order you will hit them:

1. **`ptt` does not work in the shell you ran setup from.** The PATH entry it adds reaches
   *new* processes only; your current PowerShell keeps the environment it started with.
   Either open a new terminal, or use the local wrapper — PowerShell does not run commands
   from the current directory without it:

   ```powershell
   .\ptt start          # in the shell you just installed from
   ptt start            # in any shell opened afterwards
   ```

2. **Nothing is listening yet — there is no built-in default microphone.** `config.py`
   ships with no `MIC` at all, on purpose: a device name baked into the source would
   belong to whichever machine wrote it. So on a fresh machine setup ends with a
   `[warn]` on the microphone check rather than a device name that is not yours, and it
   is one command to fix:

   ```powershell
   .\ptt mic            # pick from a list, with a live level meter
   ```

   The choice is written to `settings.json` and takes effect immediately — no restart, and
   nothing to edit in Python. The same window's "ASR (this machine)" section is where a
   second machine with a different GPU changes `compute_type` or the model location; see
   [Choosing the microphone](#choosing-the-microphone).

Then hold **F1**, say something, release. If nothing happens, `ptt doctor` prints what it
found at every step rather than a verdict.

> [!TIP]
> **Turn on Windows clipboard history** — Settings → System → Clipboard, or press
> **Win+V** and click "Turn on". Every dictation takes the clipboard and does *not* put
> the previous contents back (see [What happens on a dictation](#what-happens-on-a-dictation)
> for why restoring it is unsafe). With history on, whatever you had copied is still one
> **Win+V** away — and so is every dictation you have made since, which doubles as a
> recovery path if a paste lands in the wrong place.

## What it solves

**Dictation that is actually fast enough to use.** The obvious way to build this — shell
out to a Whisper binary per utterance — pays for loading ~1.5 GB of CUDA DLLs and a 3 GB
model *every single time*: measured 6.2 s warm and 11.0 s cold before a word is decoded.
Here the process pays that once at startup and each utterance costs only inference: the
same 35 s recording went **20.9 s → 2.06 s**, and real dictations run 0.3–0.7 s of ASR for
2.5–8.7 s of speech.

**Dictation into the window you were actually looking at.** Recognition takes a moment, by
which time focus has often moved. The target window is captured on key-down, re-activated
before pasting, and focus is handed back afterwards. If the target is gone, the text is
left on the clipboard on purpose rather than pasted into the wrong place.

**Dictation that does not invent sentences out of silence.** An accidental tap on a quiet
room makes `large-v3` produce a confident *"Subtitles by the Amara.org community"*. VAD
filtering, a vocabulary-derived initial prompt and a blocklist backstop turn that into an
empty result — measured, with the same real utterance still decoding byte-identically.

**Privacy without a subscription.** No cloud STT, no telemetry, no account, no per-minute
billing. The single exception is the update check: on a normal install that is a `git
fetch` and a count of how many commits behind `origin/main` you are, which sends nothing
about you, your machine or your dictations -- and which `"update_check": false` in
`settings.json` switches off entirely.

## Built on

| Layer | Component | Version |
|---|---|---|
| ASR | faster-whisper (CTranslate2), model in VRAM for as long as `model_policy` says | 1.2.1 / ct2 4.8.1 |
| Model | faster-whisper-large-v3, float16, local copy | 2.88 GB |
| ASR (second, optional) | GigaAM v3 (Sber), ONNX int8 on the CPU — runs beside Whisper, see [GIGAAM.md](GIGAAM.md) | onnxruntime 1.28 |
| Model (second) | `v3_e2e_rnnt`, local copy, no VRAM | 310 MB |
| CUDA | cuBLAS + cuDNN from pip — no CUDA toolkit installed | cu12 ≥ 12.8 / cudnn ≥ 9.7 |
| Audio in | sounddevice (PortAudio, WASAPI first) | 0.5.5 |
| Audio out | PyAV for mp3 and resampling — no `ffmpeg.exe` anywhere | 18.0.0 |
| Windows | `ctypes` against user32/kernel32/gdi32/shell32/ole32 | — |
| GUI | Dear PyGui, for the microphone chooser only | 2.3.1 |
| Media | winrt, SMTC session control | 3.2.x |
| Runtime | CPython, managed by uv | 3.13.9 |

Pure Python. No pywin32, no AutoHotkey, no external processes at run time, no service.
Developed against an RTX 5080 (Blackwell, sm_120), where `float16` is mandatory —
CTranslate2 has no sm_120 IMMA kernels, so `int8` fails outright. That is a fact about
this GPU, not a universal one, so `compute_type` (with `model_dir` and the batching
pair) is a per-machine override in `settings.json` now — see [Choosing the
microphone](#choosing-the-microphone).

## Features

- **Push-to-talk on a global hotkey**, hold-to-record, with an on-screen status line and a
  tray icon that changes while recording. While the key is held the status line reads
  `[mic] REC 00:04.2` -- a little microphone that fills from the bottom with the input's
  live level, beside the counter -- so a dead or muted input is visible within a second
  or two instead of after the whole utterance, and if the level stays flat for five
  seconds it says so in words as well. The line sits next to the pointer and follows it
  while you speak. It never cancels the
  recording on that signal: quiet speech and a dead microphone are only told apart at
  a threshold, and a wrong guess would throw away a real dictation.
  The tray tooltip counts the same seconds, for when the status line is not where you
  are looking.
- **Pastes into the window you started in**, restores your focus afterwards, and falls
  back to the clipboard rather than pasting somewhere wrong.
- **Project vocabulary**: one `HOTWORDS` list feeds both `hotwords` and the initial
  prompt, which is what teaches the model exact casing for your own terms.
- **Hallucination filtering** — VAD + prompt + a pattern blocklist, with the raw text kept
  alongside the cleaned one whenever the filter actually changed something.
- **Batching is available, and off by default.** `batch_mode` decides: `"sequential"` (the
  default) always decodes in one pass, `"batched"` always parallelises, `"adaptive"` does
  it above 15 s of audio and not below, because batching a single VAD chunk is slower. The
  default is sequential because batching measurably costs punctuation on some recordings
  — see BACKLOG item 10 for the 107-file measurement behind it.
- **The music stops while you talk, by itself.** Anything currently playing through a
  Windows media session — Yandex Music, Spotify, a video in the browser, the Media Player
  app — is paused the moment you press the key and resumed when you release it, so you do
  not dictate over your own soundtrack or into a microphone that can hear it. It goes
  through SMTC, the channel the hardware media keys use, so it reaches the actual player
  instead of broadcasting a blind play/pause keystroke, and it *pauses* rather than muting
  — nothing plays on unheard. On by default (`PAUSE_MEDIA`); `PAUSE_MEDIA_APPS` narrows it
  to chosen players, and **`ptt devices`** prints the live session list with the ids to put
  in it.
- **The review window, one key away (F2) — and a way back into the window you dictated
  into.** The dictation came out wrong: press F2 and it is on screen, already selected,
  ready to be replayed, rated (Идеально / Нормально / Плохо), compared against every other
  answer on file, or decoded again under different settings. F2 again hides it. The window is built once and hidden rather
  than closed, so every appearance after the first takes about a tenth of a second instead
  of the couple of seconds a fresh process costs. **The same F2 press also goes back and
  selects the text it pasted** — it re-selects exactly that many characters and checks,
  character for character, that they are still there before leaving the selection standing
  — so the review window's **Apply -> window** button can paste a repaired version
  straight over it, in place, without you hunting for where the text landed. If anything
  has changed in the meantime the selection is undone and Apply stays greyed out with the
  reason on screen; nothing is ever pasted over a guess.
  See [Reviewing and correcting the archive](#reviewing-and-correcting-the-archive).
- **A settings window** (the tray menu's "Settings"), with a "Microphone" tab — one entry
  per physical jack rather than one per host API, saying which devices are silent,
  clipping, or refuse to open at all, and taking effect without a restart — plus
  "Engines", "Model", "Hotkeys" and "Pasting" tabs (see below).
- **It tells you when there is a new version, and updates itself when you click** --
  and that is the only thing here that talks to the internet. At startup and then every
  four hours it does a quiet `git fetch` and counts how far behind `origin/main` this
  copy is: no account, no API, nothing about you or your machine, nothing about your
  dictations ever. When there are new commits the tray icon grows a green badge, the
  tooltip says so, the tray menu's second line reads `Update — 3 commits behind
  origin/main`, and you get one status line about it -- once per version, and never over
  a recording. **Clicking that line updates the app**: it stops, `git pull --ff-only`,
  `uv sync`, and starts again, in a console window you can watch. It refuses -- with the
  reason on screen and nothing stopped -- if your tree has uncommitted changes, if HEAD
  is detached, if there is no upstream, if your branch has diverged, or if a dictation is
  in flight. A copy with no `.git` (an unpacked release zip) opens the releases page in
  your browser instead. `ptt update` checks on the spot, `ptt update --apply` does the
  whole thing from a console. Switch the check off with `"update_check": false` in
  `settings.json`, and nothing leaves the machine at all.
- **Self-installing**: `ptt setup` fetches the model, generates icons, wires up PATH and
  autostart; `ptt doctor` checks every step a fresh machine can fail.
- **Two autostart modes** — an ordinary Run-key process, or an elevated logon task for
  dictating into elevated windows without a UAC prompt at every login.
- **More than one recogniser at a time, if you want it.** The engine set is a
  per-machine setting (the settings window's "Engines" tab, one card per recogniser, or
  `asr_engines` in `settings.json`), and everything ticked decodes every dictation *at
  the same time* -- Whisper on the GPU, GigaAM v3 on the CPU. One card is marked
  **"pastes into your text"**, and that is the engine whose words reach the caret; every
  other engine's transcript is written into the recording's record and waits for you in
  the review window as another answer to compare, and touches nothing else. The two fail in different
  places -- Whisper keeps latin terms and digits, GigaAM keeps its punctuation and is
  ~4x faster -- which is the whole reason to run both; [GIGAAM.md](GIGAAM.md) has the
  530-recording measurement. Measured cost of adding the companion to an ordinary
  dictation: **+0.08 to +0.15 s**, because it finishes well before the engine already
  being waited for. Off by default: the default set is Whisper alone.
- **Every utterance archived** as an `.mp3` + one `.json`, which is the raw material for
  extending the vocabulary from your own misses. The JSON records every decode ever run
  against that recording, grouped by the settings that produced it, so repeating a decode
  adds a row rather than another copy of the settings — plus whatever a second recogniser
  said about the same dictation, and, once you keep one, which of those answers the kept
  text was taken from.
- **A review window (`ptt review`, or the tray menu's "Review dataset")** over that
  archive, which is a repair bench as much as a review table: search it, replay a
  recording, and re-decode it under a named preset or hand-edited settings — with either
  engine — until the text is right. **Run** as many times as you like, nothing is
  overwritten, and a progress bar says how far along the decode is. Everything the
  recording has to say is one list of **answers**: the engine that pasted, every engine
  that ran beside it, every Run you made, and any benchmark transcripts on file. Tick **A**
  and **B** on two of them and they are diffed word by word — red for what was removed,
  green for what was added, grey for what both agree on, so a lost full stop reads as one
  red mark instead of a wall of changed text. When one of them is the good one, right-click
  its row and keep it in one click; the record remembers which answer you kept, and how
  many words you changed afterwards. `ptt fix` is the console equivalent for the ten
  seconds right after a bad paste.
- **1867 tests**, including ones that build a real window and inject real keystrokes and
  clicks into it, so focus handling and Ctrl+V/Ctrl+C are covered rather
  than assumed.

## Running it

```
uv sync                      # once, and after any change to pyproject.toml
ptt start                    # launch in the background
ptt status                   # running? autostart on? controllable from here?
ptt stop                     # ask it to quit  (--force terminates)
ptt restart
ptt autostart on             # start with Windows, per user, no admin
ptt autostart on --elevated  # ...with full privileges, via a logon task (needs admin once)
ptt autostart off
ptt update                   # fetch and say how far behind origin/main this copy is
ptt update --apply           # ...and pull it, uv sync, restart  (refuses on a dirty tree)
ptt mic                      # choose the microphone, with a live level meter
ptt mic --reset              # forget the choice, go back to config.py's default (if any)
ptt devices                  # list microphones (+ media sessions) and resolve the chosen one
ptt engines                  # list the recognisers and the set this machine runs
ptt review                   # browse dataset/, replay, re-decode under new settings, diff the results
ptt fix                      # mark the most recent dictation correct, or open it to correct
ptt fix --ok                 # mark it correct as-is, no editor
ptt recover                  # decode a dictation whose transcription failed, from the kept audio
ptt recover --list           # ...say what was kept, decode nothing
ptt run                      # foreground, logs on the console
ptt --version                # which build this checkout is
```

`StartPushToTalk.cmd` and `Dev.cmd` still work and do the same as `ptt start` / `ptt run`.
In a shell opened before the install, all of these need the `.\` prefix — see
[Install](#install).

On a machine that has never run it, start from [Install](#install) instead: the bootstrap
script does only what cannot be done from inside the app — install uv and run `uv sync` —
and then hands over to `ptt setup`, which fetches the model, generates the icons, wires up
the PATH and autostart, and checks the whole thing end to end. Both halves are idempotent,
so `ptt setup` is equally the repair command.

```
ptt setup                    # re-run the install; changes nothing outside the project
ptt setup --skip-model       # ...without touching models\
ptt doctor                   # environment, packages, gpu, model, microphone, icons
```

### Which build is running

Nothing here is a version you maintain by hand. It comes from the git tag --
`git describe --tags --always --dirty` in a checkout, and the tag baked in by
`git archive` for a downloaded release, so `v1.2.3`, `v1.2.3-4-gabc1234` and
`471ab98-dirty` are all things you may see.

Next to it, wherever a *running* instance is being described, is **how long that instance
has been up** -- the half that changes when you restart, and so the half that tells you
whether the app in the tray is the one you just relaunched. The commit date is a separate
thing, labelled as such: it does not move between restarts of the same commit.

* The **first line of the tray menu**, greyed out, worked out each time you open the menu:

  ```
  PushToTalk 471ab98-dirty — running 3h 12m (since 20:22)
  ```

* **`ptt status`**:

  ```
  this checkout: PushToTalk 471ab98-dirty (commit 2026-08-27 09:41) [git]
  running: yes (pid 16004)
  running build: PushToTalk 471ab98-dirty
  started: 2026-08-29 23:43:50 -- running 4s
  ```

  `this checkout` and `running build` are separate lines because an instance left running
  from before your last edit is exactly the case worth catching. The start time is read
  from Windows, not from anything the app publishes, so it is right even for an instance
  started by an older build.

* **`ptt --version`** and **`ptt doctor`**, which print the build with its commit date.
* The **settings window's title bar**, and the first line of `logs\pushtotalk.log` for
  each run.

**And whether a newer one exists.** At startup and every four hours, a quiet `git fetch`
followed by a count of the commits between this checkout and its tracking branch. What it
does *not* do is nag a working copy: a checkout with **unpushed commits** is reported as
*ahead*, one whose history has **diverged** from the remote is reported as diverged and
says outright that there is nothing to pull, and local edits never turn either of those
into "out of date". A detached HEAD, a branch with no upstream, and a git that could not
answer are all reported as **unknown** rather than guessed at in either direction.
`ptt update` prints the whole judgement, including which file the two settings came from:

```
PushToTalk b417c76-dirty (commit 2026-09-05 00:25) [git]
update check = True (from config.py), every 4h (from config.py)
repository = vlad230596/ptt-whisper
checkout = main tracking origin/main -- with local edits
commits = 0 behind, 0 ahead
verdict: current: up to date with origin/main (with local edits)
```

It exits 0 for every one of those answers, including "the remote could not be reached":
being offline, on a VPN that is not up, or behind a proxy are answers, not failures. The
counting half is local and free, so a restart or a tray click always shows the current
number -- only the fetch is on the four-hour clock.

**`ptt update --apply`, or the tray menu's Update line, actually installs it**: stop the
running instance, `git pull --ff-only`, `uv sync`, start it again. It **refuses and
changes nothing** -- printing exactly what is in the way, and leaving the running instance
alone -- when the working tree has uncommitted changes, when HEAD is detached, when there
is no upstream, when the branch has diverged, when `uv` is not on `PATH`, or (from the
tray) when a recording or transcription is in flight. It exits non-zero when it refuses,
unlike the check.

The update runs as a **separate process with its own console window**, on purpose: it has
to outlive the instance it stops, `uv sync` can take minutes, and its output is git's and
uv's rather than this program's -- so there is somewhere to watch it, and a failure waits
for you to press Enter rather than vanishing. Everything it prints also lands in
`logs\update.log`. An install with **no `.git`** cannot pull itself forward, so the tray
line opens the releases page in your browser instead.

After an update, `ptt status`'s `this checkout:` / `running build:` pair is how you confirm
the instance in the tray is the code that was just pulled.

`ptt doctor` is the first thing to try when dictation stops working; it prints what it
found at each step rather than a verdict. [deploy/DEPLOY.md](deploy/DEPLOY.md) has the
requirements, the same steps by hand, what to carry over from the old machine, and a
symptom-to-cause table.

**There is no Windows service, deliberately.** A service runs in session 0, which cannot
install a keyboard hook for the interactive desktop, cannot see the foreground window and
cannot paste into it. `ptt` manages an ordinary detached user process instead, with the
same start/stop/status/autostart surface a service would have given you.

**Two autostart mechanisms, and they are not interchangeable.** The Run key starts an
ordinary process — enough unless you dictate into windows that are themselves elevated,
which an ordinary process cannot hook. For that, `--elevated` registers a logon task with
highest privileges, which is the only way to get an elevated start without a UAC prompt at
every login. `ptt status` reports both so a machine cannot quietly end up running the
weaker one.

**If you run it elevated, control it from an elevated prompt.** Windows blocks window
messages from a lower integrity level to a higher one, so `ptt stop` from an ordinary
shell cannot reach an elevated instance. It says so rather than timing out. The tray menu
always works, since it comes from your own input.

| Hotkey | What it does |
| --- | --- |
| **F1** (hold) | Record; release to transcribe and paste |
| **Space** while holding F1 | Lock the recording: let go of F1 and keep talking. The recording line shows `[Space] lock` while you hold, then `[Esc] [F1] stop` once locked |
| **Esc** or **F1**, while locked | Stop a locked recording; it is transcribed and pasted as usual. Space and Esc are only taken in those two states |
| **F2** | Show the review window on the newest dictation, and re-select the text that was just pasted so **Apply -> window** can replace it; press it again to hide the window — see [Reviewing and correcting the archive](#reviewing-and-correcting-the-archive) |

Settings and Quit have no hotkey at all — they are tray-menu clicks only, which was always
true regardless of whether a chord happened to also be bound. The tray menu still says
**Settings** (it opens "Microphone"/"Engines"/"Model"/"Hotkeys"/"Pasting" tabs) and **Review
dataset**, which
shows the same window F2 does. Above those sits the greyed build line and, under it, the
**Update** line -- greyed and reading "No new version" until there is one, and clickable
once there is (see [Which build is running](#which-build-is-running) for what clicking it
does). There is a third item, **Cleanup text (experimental)** —
the same window on its second tab, carrying whichever recording is selected. It asks a
local language model to strip filler words and restore punctuation, loads that model when
you open the tab and unloads it when the window hides. It is a bench, not a feature that
edits your dictations: against a careful reference the best model measured got roughly two
edits in five right, so nothing it produces is pasted anywhere by itself. Everything known
about it is in [LOCAL_LLM.md](LOCAL_LLM.md); it needs a llama.cpp build and a `.gguf`
installed before it will do anything.

Beside **Quit** sits **Restart**, which does what `ptt restart` does — stop this instance
and start a fresh one — without needing a console. It refuses while you are dictating, for
the same reason the Update line does. The one state where it does not refuse is the one it
was added for: after the machine has slept, the GPU context of a long-running instance is
destroyed and nothing but a new process can bring it back, so the line reads **"Restart
(required — GPU context lost)"** and clicking it is the fix.

`ptt devices` replaces the old device-list/media-session hotkey, and there is no test
mode any more -- both were console-era debugging aids the chooser and the `dataset/`
archive now cover better.

Everything tunable is in [`pushtotalk/config.py`](pushtotalk/config.py) — microphone,
hotkeys, project vocabulary, the hallucination filter, timings, and which media players
get paused while you dictate. The comments there record what was measured, not just what
was chosen; read them before changing a number.

> [!IMPORTANT]
> **Editing Python to change a setting is temporary, and so is `F1`.** The key bindings and
> the rest belong in a settings file that can be edited without touching the source;
> `config.py` holding them is a stage this project has not moved past yet. `settings.json`
> already covers the microphone, `compute_type`/`model_dir`/`batch_mode`/`batch_above_sec`/
> `batch_size` and each engine's `*_policy`/`*_idle_min` under the chooser's "Model" tab,
> which recognisers run and which of them pastes under its "Engines" tab,
> `HOTWORDS`
> (by hand — the review window's
> hotwords box is a per-decode experiment now and deliberately does not save; see
> [Reviewing and correcting the archive](#reviewing-and-correcting-the-archive)), and the
> two remaining hotkeys
> themselves under the chooser's "Hotkeys" tab — twenty-six keys so far (Settings/Review/
> Quit no longer have a chord to override at all). That last one is
> view-and-edit only: saving writes `settings.json` but only takes effect after a restart,
> because the keyboard hook is built once at startup and there is no live
> teardown/reinstall of it yet. That live re-registration remains open work; item 5 in
> [BACKLOG.md](BACKLOG.md) is that.
>
> `HOTKEY_REC = "F1"` in particular is a poor default and is only the default because it
> was convenient here: F1 is swallowed globally, so a debugger's step-over and VS Code's
> "Go to Next Problem" stop working while this runs (the same tradeoff `F8` used to be).
> Pick a key you do not use — something
> like `Ctrl+Alt+Space`, or a side button mapped by your mouse driver — before deciding
> whether the tool is any good. Change it either in `config.py` or in the chooser's
> "Hotkeys" tab, then restart.

## Choosing the microphone

The tray menu's **Settings**, or `ptt mic`, opens a window listing every microphone with
a level meter on the selected one: speak, and the bar should follow your voice. It says
which devices are silent, which are clipping, and which refuse to open at all. "Use this
microphone" takes effect immediately — there is nothing to restart, and a choice made
from a console reaches a running instance at the next dictation. "Reset to default" goes
back to whatever `config.py` says (nothing, unless you hand-add a `MIC = "..."` line) —
the same thing `ptt mic --reset` does from a console.

Each microphone is listed once, not once per host API: WASAPI, DirectSound and MME all
expose the same jack, and which one gets opened is decided by `HOST_API_ORDER` rather
than by you.

The choice is written to `settings.json`, which is otherwise empty until you make one:
there is no built-in default microphone any more, because a device name baked into
`config.py` would belong to whichever machine wrote it. `ptt devices`, `ptt doctor` and
the log all say whether the current microphone came from `settings.json` or `config.py`
— or say `unconfigured` if neither has one, which `ptt doctor`/`ptt setup` treat as a
warning to fix rather than a failure.

A second tab, **"Engines"**, is where you decide which recognisers run. It opens with two
sentences saying what happens on every dictation as things stand ("Every dictation is
decoded by whisper and gigaam-v3 at the same time. whisper is the one whose text is
pasted; gigaam-v3 runs beside it on the CPU and waits for you in the review window —
press F2 to see both"), and under them one card per recogniser: its colour stripe — the same colour that engine keeps
everywhere else in the app — a tick-box for whether it runs, what it costs (which device,
how much memory), a sentence on what it is good and bad at, and a **"pastes into your
text"** marker. Exactly one engine carries that marker, and clicking it on another card
moves it; there is no separate dropdown for it any more. GigaAM's model directory, its
thread count and its download button live inside its own card and are hidden while it is
unticked. The set and the pasting engine reach the next dictation with no restart; the two
GigaAM fields apply at the next load of that model, which the tab says on saving.

The **"Model"** tab is the "ASR (this machine)" section, for the recognition
settings that are genuinely per-GPU rather than per-user: `compute_type`, `model_dir`,
`batch_mode`, `batch_above_sec`, `batch_size`, `speech_pad_ms`, `audio_source`. They work the same way — `settings.json` overrides
`config.py`, and the field shows which one is in force — but the restart story differs
from the microphone's: `compute_type` and `model_dir` need PushToTalk restarted, because
the model is loaded once at startup and there is no live-reload path; `batch_above_sec`
and `batch_size` are read fresh on every dictation, so "Save" makes them take effect
immediately, same as the microphone. The window says which applies after you save.
Developed against an RTX 5080, where `float16` is mandatory (see [Built
on](#built-on)) — a machine with a different GPU is exactly what this section is for.

The same tab also has a **"Model lifetime"** block, which is about *when* a model is in
memory rather than how it decodes. There is **one policy per engine** — `model_policy` for
Whisper, `gigaam_policy` for GigaAM — and each is one of three:

| | what it does | what it costs |
|---|---|---|
| `always` | loads the model at startup and keeps it | ~3.1 GB of VRAM for the whole session |
| `cached` | loads it on the first dictation, drops it after `model_idle_min` idle minutes | ~2.5 s on the first dictation of a session, and again after every idle stretch |
| `per_dictation` | loads it for each dictation, drops it as soon as the text is pasted | ~2.5 s on *every* dictation |

Whisper's default is **`cached`, at 60 minutes** — the reason the app can go in autostart
on a machine where dictation is used twice a day without holding 3 GB of VRAM in between.
Those numbers are measured on an RTX 5080 (`float16`, `large-v3`, warm file cache): a load
is 2.4–2.7 s, an unload is 0.04 s and gives 3104 of 3239 MiB straight back, and a
reloaded model decodes the same audio to byte-identical text. The hour is a
preference, not a measurement, and `config.py` says so; the idle-minutes field is
hidden for the two policies that never wait. All of them apply to the next dictation with
no restart — the only thing a restart decides is whether `always` got to preload.

**GigaAM's default is `always`, and that one is not a taste.** Its model costs ~500 MB of
ordinary RAM rather than VRAM, so keeping it is cheap — but loading it is not: building the
encoder session holds Python's global lock for about 0.9 s, which is three times longer
than Windows lets a hotkey hook take to answer. A load that happens *during* a dictation
therefore leaves the dictation key unhandled for that second, and the key's own
auto-repeat reaches whatever window you are dictating into — with the default F1, that is
the application's Help. `always` pays the second once, at startup, before the hotkey is
live. Switching it to `cached` or `per_dictation` gets the RAM back at that cost on the
first dictation after each unload.

`ptt devices`, `ptt engines` and `ptt doctor` print each engine's policy and where it came
from, under the engine it belongs to. None of them can say whether a *running* instance is
holding a model at that moment: they are separate processes, and the running one publishes
only its build.

The **"Hotkeys"** tab shows the two bindings that have a chord — dictate, and show
or hide the review window (F2, see [Reviewing and correcting the
archive](#reviewing-and-correcting-the-archive)) — pre-filled from whichever of
`settings.json` or `config.py` is in force, editable, and validated the same way a chord
typed at the keyboard would be (`hotkeys.parse_chord`), including a check that the two
do not end up on the same key *and* the same modifiers (`Ctrl+Alt+M` and `Alt+Ctrl+M`
collide; `F1` and `Ctrl+Alt+F1` do not — the latter is the documented, intentional
exception where a chord on `HOTKEY_REC`'s own key wins over dictation whenever its
modifiers are held). Settings and Quit have no chord to show here — they are tray-menu
clicks only. Unlike the ASR fields,
there is no live half here: every save is restart-only, because the keyboard hook is
built once when PushToTalk starts and there is no live teardown/reinstall of it — the
window says so on every successful save.

The last tab, **"Pasting"**, holds one number: how long to wait before Ctrl+V when the
target is a Remote Desktop window (`remote_clipboard_delay`, 300 ms by default). The remote
machine has a clipboard of its own that Windows updates a moment after ours. Raise the wait
if a dictation does not appear there, or the previous one appears instead. It applies to
the next dictation, and other windows are never slowed.

## Reviewing and correcting the archive

**F2**, the tray's **Review dataset** and **`ptt review`** all show the same window over
`dataset/`. F2 is the fast path: it selects the newest dictation, and pressing it again
hides the window. Closing it — the X, Escape, or the **Hide** button — hides it too: the
process stays alive, so the next F2 takes about a tenth of a second instead of the couple
of seconds building it costs, and it ends when PushToTalk does.

The window reads the newest sixty recordings before it opens and the rest on a thread
behind it, so the list is usable immediately and fills in underneath itself; after that it
only re-reads a recording whose files have actually changed, which is what makes a second
F2 cost milliseconds. A dictation finished while the window is open is pushed to it and
appears without being asked for. **Rescan** re-reads everything unconditionally.

**The left column is the archive and the right column is the one dictation you are
working on.** Search the dictations by their text and click one; the rail lists them
newest first, two lines each — the time, how long it was, a **!** when the transcript has
the exact unpunctuated/all-caps shape this project has been chasing, **winner** when you
have already kept something for it, one letter per recogniser that answered (bright for
the one whose text was pasted, dim for one that merely ran beside it, so "is there a
second answer to look at?" is answered without opening the recording), and the first line
of the text underneath.

Everything else is about the selected recording. The line at the top of the right column
is its time, its date, its length, how many engines answered and whether anything has been
kept; beside it are **Play** / **Stop** and the three rating buttons — **Идеально /
Нормально / Плохо**, written into its `<stamp>.json`. Under that is why the window
exists: **fixing a transcript by picking a better answer, or by decoding it again, rather
than by retyping it.**

**Everything the recording has to say is one list of answers**, one row each: the engine
whose text was pasted into your document, every engine that ran beside it, every **Run**
you have made here, and any transcript for this recording in a benchmark file under
`logs/external/`. The last row is the **Winner** — the answer you decided to keep — and it
is there before you have kept anything, saying so. A row carries a colour stripe for the
engine that produced it (whisper indigo, gigaam-v3 teal, the winner gold, anything this
build does not recognise grey — the same colour that engine keeps everywhere else in the
app), what that answer *was* to this recording (pasted, companion, re-run, benchmark,
kept), the settings that actually differ between the Whisper decodes, how long it took to
decode, its length, whether it is the one the winner was taken from, and a note when
something stands out about it (no sentence punctuation at all; an engine that failed, and
why).

**Tick A and B to compare two of them.** The two ticked answers go into the panes below
and are diffed word by word: red for what the left has and the right does not, green for
what the right added, grey for what both agree on. Punctuation is its own token, so a
transcript that lost its full stops shows as a handful of red marks rather than as every
sentence having changed. With nothing clicked, A starts on the winner if one is kept and
on the pasted answer otherwise, and B on the first answer from a *different engine* —
which is the comparison two recognisers exist to give you; with only one engine's answers
on file it falls back to the newest of them. A Run moves B onto the answer it just
produced and leaves A alone, so the thing you are comparing against stays put. A dropdown
above each pane does the same job by name, and **Copy** puts that pane's text on the
clipboard (the coloured panes are not mouse-selectable, so this is the way to get text out
of them). One line above the panes says how far apart they are — *"8 words and 2
punctuation marks differ"*, in the same units the winner's own row counts in.

**Keeping one is a right-click.** Most of the time the text you want is not something you
typed — it is the other engine's answer, or a decode that came out right under other
settings. The menu on a row offers **Make this the winner** (writes it straight away),
**Take it and edit** (loads it into the winner pane and saves *nothing*, for when it needs
a word changed first), **Copy text**, and **Show in the left / right pane**. The **Make
winner** button beside each pane does the same for whatever that pane is showing.

**The winner pane is the one you can type in.** Edit it, and the winner's own row counts
how far it has moved from the answer it was taken from — `+1 −1 ~2 words`, with
punctuation marks tallied separately, and a word swapped for another counted as one
*change* rather than as a removal plus an addition. The counts are worked out from the two
texts each time they are shown and never stored, so they cannot drift from the texts they
describe. The winner's own right-click menu has **Keep these edits**; **Revert to what is
kept** puts the saved text back when you have typed over it and changed your mind, and the
grey line beside that button says which of three states the pane is in: nothing kept for
this recording yet, this *is* the winner on file, or edited since it was kept.

**The record remembers which answer the winner came from**, not only its text:
`<stamp>.json` keeps a `winner_from` naming that decode or that companion, so "which
settings got this one right" is a question the archive can answer later. The **Kept**
column marks that one row. Where there is nothing on file to point at — a correction made
with `ptt fix`, a recording kept before this existed, a text taken from a benchmark file
or from the Cleanup tab — every row whose text matches is marked instead, which is the
honest answer when nobody wrote down which one it was.

Keeping a winner is the only thing that writes a verdict — absent means not reviewed,
identical to what was pasted means confirmed correct, differing means a recorded
correction — and Run is never one of them.

**Decoding it again: Run.** Pick a **Preset** — the same named arms `tools/sweep.py` uses
(`pad600`, `temp0`, `no_condition`, `batched`, `mono`, `prompt`, …) — or edit any of the
eleven ASR options by hand, choose which recogniser to run it **with**, and press **Run**.
A progress bar next to the button shows how far along
the decode is (elapsed seconds while the model loads the first time, then a real
percentage), and the window stays responsive throughout. The result is appended to the
recording's `<stamp>.json` and appears as another answer. Nothing is overwritten and
nothing is a dead end: press Run
again with the same settings to see whether a difference was the setting or the GPU, change
one option and press it again, and every attempt stays on file with the settings that
produced it. Running **never** writes `settings.json` — the overrides live for exactly one
decode, so an experiment here cannot repoint the dictation the background instance is
doing at the same moment.

Running it **with GigaAM** decodes the same audio again and ignores the options grid —
that engine has no decoding parameters at all — and the panel says so when you pick it.
Its answer is filed beside the dictation's own rather than as a Whisper attempt, which is
what makes "decode this old recording with the other engine now" work for the hundreds
archived before that engine existed. Several attempts by one engine are separate rows
(`[gigaam-v3]`, `[gigaam-v3 #2]`, …).

**And when it is right, put it back where the bad text is: `Apply -> window`.** Each pane
has its own Apply button next to its **Copy** and **Make winner**, and it pastes *that
pane's* text over the dictation in the window you dictated into — the one F2 selected when
you opened this window. The line above the panes says what would be replaced ("Apply replaces the 147
characters last pasted into notes.md - Code, from ptt_20260907_...") so you can see which
document you are about to change. The button is greyed out, with the reason on that same
line, when nothing was armed (press F2 right after a dictation, with the window you
dictated into in front), when the paste was longer than `SELECT_BACK_MAX_CHARS` (500
characters — re-selecting more than that takes longer than it is worth), when that window
has since been closed, when there is no PushToTalk running to do the pasting (a standalone
`ptt review` browses and re-decodes exactly as before, it just cannot paste), or when the
pane is empty. The text is re-checked against the window immediately before it is
replaced, so if you typed there in the meantime nothing is overwritten and the button
tells you to press F2 again. Applying is **not** a verdict: it changes your document, not
the archive.

One practical note: the very first F2 of a session has to start the review process, and
there is nothing listening yet to hand the armed target to — so that first window opens
with Apply greyed out, and the next F2 arms it.

**`ptt fix`** is the same verdict mechanism from the console, for the moment right after
a paste comes out wrong — the ten seconds where a correction is actually worth making,
not a review session hours later. `ptt fix --ok` marks the most recent dictation correct
as-is; `ptt fix <stamp>` targets a specific one; `ptt fix` with neither seeds a
`<stamp>.fixed.txt` scratch file from the archived transcript (unless one already exists,
in which case it is left alone) and opens it in the default editor — save it there to
record the correction. That scratch file is the one exception to "exactly two files per
recording": `os.startfile` hands the editor a path and returns, so there has to be a path
whose contents an ordinary Ctrl+S turns into a correction. F2 is the same idea without
the console, for right after a bad paste rather than in a later session. A correction made
this way lands in the same field the review window's winner does, and shows up there as
the winner — with no origin recorded, because the console has no list of answers to have
picked one from.

**Send to Cleanup ->** hands the pane you are looking at to the experimental Cleanup tab,
which says above its box which dictation and which answer the text came from, and can keep
its rewrite as this recording's winner. That one also records no origin: a language
model's rewrite is not one of the answers on file, and pointing the record at one would
claim that it was.

None of this is a fine-tuning pipeline yet; it is the material one would need for one,
and the browsing/correcting/re-running half of BACKLOG.md item 6. The other half —
an automated character-error-rate regression sweep across every recorded correction,
run before and after a change to `HOTWORDS` or the model — is still open.

## What happens on a dictation

1. The keyboard hook swallows F1 and remembers which window had focus.
2. Any playing media session is paused through SMTC (the channel the media keys use),
   and resumed when the recording stops.
3. Audio is captured in-process, resampled to 16 kHz if the device insists on its own
   rate, and checked for a dead microphone.
4. faster-whisper transcribes it — batched above 15 s, sequential below.
5. Segments that match the hallucination patterns are dropped; the rest is joined into
   one line.
6. The text goes on the clipboard, is pasted with Ctrl+V into the remembered window, and
   focus goes back to wherever you moved on to. **The dictation keeps the clipboard** --
   the previous contents are not put back.
7. The utterance is archived to `dataset/` as two files: the `.mp3` and one `.json`
   holding the transcript, the recording duration, the real ASR decode time, and the
   exact settings that produced it. Pressing F2 puts that recording on screen, where a
   rating, or the answer you keep, goes into the same file. The JSON keeps a *list* of
   decodes, so the same recording can be re-decoded later under different settings
   without losing what is already there — plus whatever a second recogniser said about
   the same dictation, and which of all those answers the kept text was taken from. There is nothing else on disk per recording:
   exactly the `.mp3` and the `.json`. Recordings archived in the older multi-file format
   are folded in by `ptt migrate-archive`, which is idempotent and never deletes
   anything — removing the old files afterwards is a separate, deliberate step.

If the text cannot be delivered — the window is gone, or it refuses focus — it is left on
the clipboard on purpose. A Ctrl+V away beats a lost dictation.

Restoring the old clipboard afterwards, which both this program and the AutoHotkey version
used to do on a 600 ms timer, is *not* safe and has been removed. Ctrl+V is delivered
asynchronously: a target under load reads the clipboard after the timer has already fired
and pastes the previous contents instead of what you just said. Reproduced at a 900 ms
stall, and fixed by the timer at 5 s — so the cause was the timer, not the write, which is
synchronous and immediately readable even on a saturated CPU. A longer timer would only
narrow the window, and it would still overwrite anything you copied in the meantime.

## Known limitations

**Sometimes a whole dictation comes back with no punctuation and no capitals.** Every now
and then — not reproducibly, and seemingly unrelated to what was said or how long it was —
an utterance arrives as one run-on line: no sentence breaks, no commas or full stops, every
word lower-cased, including the first one and the terms from `HOTWORDS` that are otherwise
capitalised correctly. Saying the same thing again normally comes back formatted properly.

This is almost certainly the engine rather than anything downstream: Whisper decides
punctuation and casing during decoding, `text.py` only drops whole segments and never
rewrites either, and the archived `.mp3` for such an utterance plays back perfectly clean.
Suspected cause, unproven: a decode where the initial prompt stops steering the output —
Whisper is known to produce unpunctuated lower-case text when its context does not
establish a written style, and a temperature fallback after a failed decode is the usual
trigger. Not fixed, and not currently worked around.

**The archived `.mp3` cannot be used to reproduce it.** Re-decoding four affected archives
six times each came back fully punctuated and correctly cased every single time — decoding
is perfectly deterministic in both directions (bad archives always redecode clean, clean
archives always redecode clean), so it is not ordinary sampling jitter. The suspected
reason: `archive.store` mp3-encodes the *same* array that was transcribed, but through
lossy `float32 → int16 → libmp3lame → float32`, and that is evidently enough to move a
borderline decode (temperature-fallback or a VAD chunk boundary) onto the other branch,
even though the audio sounds identical. Reproducing it needs a bit-identical float32 dump
taken at the moment of a live bad decode, not a replay of the mp3 archive.

**The first word can be clipped, and how badly depends on the machine.** The capture stream
is opened when you press the key, so whatever the device takes to open — negotiation, the
WASAPI period, resampling — is speech that was never recorded. It is unnoticeable on one
machine here and regular on another, which is the shape of the problem: there is a
`TAIL_MS` grace period for speech that trails the key release and nothing yet for speech
that precedes the first sample. Workaround until there is: press, take a breath, then talk.
Item 8 in [BACKLOG.md](BACKLOG.md) has the mechanism, what to measure and the three ways
out.

**`F1` is swallowed globally.** VS Code's "Go to Next Problem" and every debugger's
step-over stop working while this runs, and so does any app's own F1-as-Help. Change
`HOTKEY_REC`; see the note above about it being a poor default (the same tradeoff `F8`
used to be).

**Elevated windows need the elevated autostart.** An ordinary process cannot install a
hook that sees input destined for a higher-integrity window.

**The microphone is a substring match against a device name**, so it is machine-specific,
and an HD Audio input endpoint *disappears* from the list entirely when nothing is plugged
into the jack — which presents as "matches nothing" rather than as silence. That is
deliberately an error at the next dictation instead of a silent fallback to some other
device. The tray menu's Settings is the fix (no hotkey opens it any more). Two
microphones whose names are a prefix of one another would fold into one entry in the
chooser.

**Sleeping the machine kills the running instance's GPU access, and only a restart brings
it back.** A suspend destroys every CUDA context in every live process; a new process is
fine, which is why the GPU itself looks perfectly healthy afterwards. So the first
dictation after a resume can fail with "the GPU context of this PushToTalk process is
gone". It now says exactly that instead of a library error, the tray tooltip and the
Restart line say a restart is needed, and — the part that matters — **your words are not
lost**: the audio is kept in `logs/failed_captures/` and `ptt recover` decodes it and puts
the text on the clipboard. This is not detected in advance, only when a dictation meets
it; if you sleep the machine daily, restarting PushToTalk after a resume avoids ever
seeing it.

**`ptt update --apply` typed into a console cannot see a dictation in flight.** The tray
menu's Update line refuses while you are recording or while a transcription is running; the
console command has no way to ask the running instance about either, and stopping it goes
through its own shutdown, which aborts a recording in progress. Use the tray line, or do
not run `--apply` while holding F1.

**An install with no `.git` cannot update itself.** There is nothing to `git pull`, and
replacing a running program's own files in place is a different job -- so the tray line
opens the releases page in your browser and leaves the rest to you. Item 26 in
[BACKLOG.md](BACKLOG.md) is what a real one would take.

**Not every device can be metered.** A Bluetooth headset here fails to open under WDM-KS
with COM initialised and everything else right; the chooser says so in the window rather
than pretending the device is silent.

**Short acronyms in fast speech stay unreliable.** Extend `HOTWORDS` from your own misses
in `dataset/`.

## Tests

```
uv run pytest                        # 1867 tests
uv run pytest -m "not integration"   # 1827 of them, skipping the ones that take focus
uv run python tools/selftest.py      # end to end: injects a real F1 into the real app
```

The paste tests build their own window with an edit control and inject real keystrokes
and clicks into it, so focus handling and Ctrl+V/Ctrl+C are covered
rather than assumed. `selftest.py` starts the actual program and presses F1 for real —
the hook only ignores input carrying its own signature in `dwExtraInfo`, which is what
makes that possible. Run it in a quiet room and keep your hands off the keyboard.

The clipboard and paste tests **skip on a locked workstation**: Windows denies clipboard
access to ordinary processes while the lock screen has the foreground. That is a real skip,
not a silent pass — unlock and re-run to actually exercise them.

The icons are generated, not committed as opaque binaries:

```
uv run python tools/make_icon.py    # writes assets/pushtotalk{,-rec}.ico
```

`tools/` holds only what a developer needs and a user does not: `make_icon.py` and
`selftest.py`. Installing, checking and fetching the model are `ptt setup` / `ptt doctor`,
inside the package, where the tests reach them.

Ideas not done yet live in [BACKLOG.md](BACKLOG.md).

## Layout

| File | Responsibility |
| --- | --- |
| `config.py` | Every tunable, with the measurements behind it |
| `settings.py` | The one file the app writes: microphone, engine set + per-machine ASR settings, over `config.py` |
| `app.py` | Orchestration and the thread model |
| `hotkeys.py` | Low-level keyboard hook, chord parsing, the message loop |
| `recorder.py` | Microphone capture, rate negotiation, resampling, the level meter |
| `micui.py` | The microphone chooser window (Dear PyGui, on its own thread) |
| `engines.py` | Which recognisers exist, what each competes for, and the factory |
| `asr.py` | The Whisper engine: load, unload, decode |
| `gigaam.py` | The GigaAM v3 engine (Sber, ONNX int8, CPU) and its installer |
| `text.py` | Segment joining and the hallucination filter |
| `paste.py` | Clipboard, focus, synthetic Ctrl+V/Ctrl+C, and re-selecting the last paste (Shift+Left x N, verified by a Ctrl+C) |
| `media.py` | Pausing and resuming players over SMTC |
| `archive.py` | mp3 + one JSON per recording via PyAV, and reading it back (decodes, companions, the kept answer and where it came from, verdicts, ratings, timing) |
| `presets.py` | Named ASR override sets, shared by `ptt review` and `tools/sweep.py` |
| `external.py` | Another engine's transcripts of the same recordings, as further answers to compare |
| `textdiff.py` | Word-level diff of two transcripts, and the edit counts beside the kept one |
| `review.py` | The review window (F2, `ptt review`): browse, replay, rate, re-decode with either engine, compare every answer, keep one, apply it back into the window you dictated into |
| `reviewipc.py` | The loopback channel between app and window: borrow the loaded model, apply a repaired text, show/hide |
| `osd.py`, `tray.py` | Status line and notification-area icon |
| `winapi.py` | The Win32 surface, declared once with correct argtypes |
| `cudalibs.py` | Loading the pip CUDA libraries so CTranslate2 can find them |
| `cli.py` | The `ptt` commands |
| `version.py` | Which build this is, resolved from the git tag rather than typed in |
| `updater.py` | Whether this checkout is behind `origin/main`, and pulling it forward |
| `service.py` | Start/stop/status of the background instance, autostart entries |
| `setup.py` | First-run install: model, icons, PATH, autostart |
| `doctor.py` | Every check a fresh machine can fail, in the order the app hits them |
| `model.py` | Where the Whisper model lives, whether it is complete, fetching it |

## Two things that will bite if you forget them

**The hook callback must stay fast.** Windows silently removes a low-level keyboard hook
whose callback runs longer than `LowLevelHooksTimeout` (300 ms by default), and the
hotkey then just stops working with no error anywhere. The callback in `hotkeys.py`
classifies the key and queues it; everything slow happens on the worker thread. Keep it
that way.

**COM must be initialised on any thread that starts a capture.** WASAPI is COM-based and
PortAudio leaves the apartment to the caller. Without `winapi.ensure_com()` the stream
fails with a misleading `Unanticipated host error ... WdmSyncIoctl`, which points at a
host API you are not even using.
