# Deploying to a new machine

Copy the project files. Run one command. Everything else installs itself.

## Where the line is drawn

A fresh machine has no Python, so the app cannot bootstrap itself all the way. That is the
*only* thing [`Setup.ps1`](Setup.ps1) does:

```
Setup.ps1  ->  install uv  ->  uv sync  ->  ptt setup
   (~90 lines of PowerShell)                (pushtotalk/setup.py)
```

`uv sync` is where CPython 3.13 and every dependency arrive. From that point on the app is
responsible for its own installation: the model, the icons, the GPU check, the microphone,
the PATH entry and autostart all live in [`pushtotalk/setup.py`](../pushtotalk/setup.py)
and [`pushtotalk/doctor.py`](../pushtotalk/doctor.py).

They live there rather than in the shell script for three reasons: the checks reuse what
the app already knows (`config`, `recorder`, `asr`, `service`) instead of restating it in
another language; a failure is then reported by the same code that will hit it in
production; and the test suite covers it, which nothing written in PowerShell here does.
**If you are tempted to add project knowledge to `Setup.ps1`, it almost certainly belongs
in `setup.py` instead.**

## What the machine needs

| | Requirement | Why |
| --- | --- | --- |
| OS | Windows 10 1809+ or 11, x64 | low-level keyboard hook, SMTC media control |
| GPU | NVIDIA, driver **r570+** for RTX 50xx (r525+ otherwise) | `DEVICE = "cuda"`; there is no CPU fallback on purpose |
| VRAM | ~4 GB free | large-v3 in float16 |
| Disk | ~6 GB | 2.9 GB model, 2.2 GB venv, the rest headroom |
| Network | once, for the install | afterwards only the update check -- a quiet `git fetch` every 4 h, `"update_check": false` to stop it |

Not needed, despite what you might expect: **no CUDA toolkit** (cuBLAS and cuDNN are pip
packages listed in `pyproject.toml`), **no ffmpeg** (PyAV bundles it), **no Python**
(uv fetches its own 3.13), **no admin rights** unless you want elevated autostart.

**Get it here with `git clone`, not as a zip**, unless you have a reason not to. A clone is
what makes the machine able to update itself -- the update check counts the commits between
this copy and `origin/main`, and the tray menu's Update line pulls them. A copy with no
`.git` can still be installed and run perfectly well; it just cannot update itself, and
says so by opening the releases page in a browser instead. See *Keeping it up to date*
below.

## Doing it

1. Get the project onto the new machine — into **a path with no spaces, outside
   OneDrive**. `D:\Git\ptt-whisper` is the reference location. Both constraints are checked
   and refused, not assumed: a space breaks the quoting of the autostart command, and
   OneDrive rewrites files underneath a running process.

   ```powershell
   git clone https://github.com/vlad230596/ptt-whisper.git D:\Git\ptt-whisper
   ```

   A clone gives you exactly the right thing, because everything rebuilt for you is
   gitignored: `.venv\`, `models\`, `logs\`, `__pycache__\`, `assets\*.ico`,
   `settings.json`. If you copy a working directory by hand instead, leave those behind —
   they only slow the copy down, and `settings.json` names *the other machine's*
   microphone. `dataset\` is the one worth carrying over deliberately: it is your own
   recordings, useful for tuning the term list, and it is what `tests\test_text.py` reads
   when present.

2. Open PowerShell in the project directory:

   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\Setup.ps1 -- --add-to-path --autostart --start
   ```

   `-ExecutionPolicy Bypass` is needed because the file is unsigned and freshly copied.
   Everything after `--` is passed through to `ptt setup`:

   | Flag | Effect |
   | --- | --- |
   | `--add-to-path` | project directory onto the user PATH, so `ptt` works anywhere |
   | `--autostart` | start with Windows (Run key) |
   | `--elevated` | with `--autostart`, use the elevated logon task instead; needs an elevated prompt once, and is what lets the hotkey work over elevated windows |
   | `--start` | launch it when setup succeeds |
   | `--skip-model` | leave `models\` alone, e.g. when you copied it over |
   | `--repo` | fetch a different model |

   With no flags at all, setup changes nothing outside the project directory: it is also
   the repair command, so re-running it on a working machine is safe and cheap.

3. Tell it which microphone to use. The check at the end almost certainly ended in a
   `[warn]` on this, because `config.py` ships with no `MIC` at all — a device name baked
   into the source would belong to whichever machine wrote it, so a fresh machine waits
   for a choice instead of inheriting one:

   ```powershell
   .\ptt mic            # pick one from a list, with a level meter to prove it hears you
   .\ptt devices        # what this machine has, and what the choice resolves to
   .\ptt doctor         # re-run every check
   ```

   **The `.\` is not a typo, and it is only needed here.** `--add-to-path` writes the user
   PATH in the registry, which is read by processes when they *start*: the shell you ran
   setup from keeps the environment it was born with, so plain `ptt` there fails with
   `The term 'ptt' is not recognized`, and PowerShell does not fall back to the current
   directory either. Open a new terminal and `ptt <command>` works everywhere; stay in this
   one and prefix it. Setup's closing hints spell out whichever applies.

   `ptt mic` writes `settings.json` and takes effect at the next dictation — no restart.
   Adding a `MIC = "..."` line to `config.py` still works as a fallback default (e.g. a
   machine with no display), and `settings.json` still wins over it if both are set.

   If this machine's GPU is not an RTX 50xx, the chooser's **"ASR (this machine)"**
   section is also worth a look: `compute_type` defaults to `float16` because that is
   what this project's RTX 5080 needs (no sm_120 int8 kernels), but a GPU that does
   support int8 can use it there instead. Unlike the microphone, `compute_type` and
   `model_dir` need `ptt restart` to take effect — the model is loaded once at startup.

4. Hold **F1**, say something, release. Text appears where the caret was.

## Doing it by hand

The bootstrap is three commands; setup is one more.

```powershell
winget install --id astral-sh.uv -e         # or: irm https://astral.sh/uv/install.ps1 | iex
cd D:\Git\ptt-whisper
uv sync                                     # fetches Python 3.13 and every dependency
uv run python -m pushtotalk setup --add-to-path --autostart --start
```

After that, `ptt <command>` for everything: `setup`, `doctor`, `devices`, `start`, `stop`,
`restart`, `status`, `autostart`, `run`, `update`.

## Keeping it up to date

On a machine installed with `git clone`, updating is one click or one command, and both do
the same three things: stop the instance, `git pull --ff-only`, `uv sync`, start it again.

```powershell
ptt update                   # fetch and say how far behind origin/main this copy is
ptt update --apply           # ...and pull it, uv sync, restart
```

The tray menu's second line does it too: greyed and reading "No new version" until there
are commits to pull, then `Update — 3 commits behind origin/main` and clickable. It opens
**its own console window** so you can watch `git` and `uv` work, keeps it up on a failure
until you press Enter, and writes the same transcript to `logs\update.log`.

It **refuses and changes nothing**, printing what is in the way, when:

| in the way | what to do |
| --- | --- |
| the working tree has uncommitted changes | commit or stash them (`git status` to see what) |
| HEAD is detached | check out a branch |
| the branch has no upstream | `git branch --set-upstream-to=origin/main` |
| the branch has diverged from the remote | a fast-forward is impossible; sort the history out by hand |
| `uv` is not on `PATH` | install it (see *Doing it by hand* above) |
| a recording or transcription is in flight (tray only) | wait a moment and click again |

A refusal never stops the running instance, so a dirty tree costs a message and nothing
else. Two things worth knowing afterwards: `ptt status` prints `this checkout:` and
`running build:` separately, which is how you confirm the instance in the tray is the code
that was just pulled — and if `uv sync` changed dependencies, `ptt doctor` is the quickest
way to confirm the GPU path still works.

A copy with **no `.git`** cannot do any of this: download a new copy from the releases page
(which the tray line will open for you) and carry your settings across as below.

## Moving your settings across

Everything tunable is in one file, `pushtotalk\config.py`. Rather than copying it wholesale
from the old machine, copy the parts that are actually yours:

- `HOTWORDS` — the project vocabulary you have been growing from misrecognitions.
- `HALLUCINATIONS` — any patterns you added beyond the shipped list.
- `PAUSE_MEDIA_APPS`, `HOTKEY_REC`/`HOTKEY_REVIEW`, OSD appearance, if you changed them.

`settings.json` must not be copied either: it holds the microphone (and any ASR
overrides) chosen on the *old* machine, and would apply them on the new one — including a
`compute_type` picked for a different GPU. Delete it, or run `ptt mic --reset` and clear
the ASR fields in the chooser's "ASR (this machine)" section, then let this machine make
its own choices. A hand-added `MIC = "..."` in `config.py` is the one exception: that
*is* machine-specific and must not be copied, since it names a device on the old machine.
`MODEL_DIR`, `LOG_DIR` and `DATA_DIR` are derived from the project root, so they follow
the directory wherever you put it, unless a `model_dir` override in `settings.json`
points somewhere else (also machine-specific, also not to be copied).

## When something is wrong

`ptt doctor` first. It walks the same path the app does, in the same order, and prints what
it found at each step rather than a verdict. The cases it distinguishes:

| Symptom | Cause | Fix |
| --- | --- | --- |
| `The term 'ptt' is not recognized` | the PATH entry reaches only processes started after setup, and PowerShell never runs a command from the current directory | `.\ptt <command>` here, or open a new terminal |
| `microphone not configured yet` (warning, not a failure) | nothing has ever been chosen on this machine — normal on a fresh clone, since there is no built-in default | `ptt mic` and pick one |
| `microphone ... matches none of these` (failure) | a device *is* configured but the name differs, or the jack is unplugged — an HD Audio input endpoint disappears entirely when nothing is in the socket | `ptt mic` and pick one; the report says whether the name came from `settings.json` or `config.py` |
| `CUBLAS_STATUS_NOT_SUPPORTED` on the first decode | wrong `compute_type` for the GPU | `float16` is right for an RTX 50xx (no sm_120 int8 kernels); the chooser's "ASR (this machine)" section changes it for a GPU that does support int8 |
| `Library cublas64_12.dll is not found` | the pip CUDA packages did not install | `uv sync` again; see `pushtotalk\cudalibs.py` for why the DLLs are loaded by absolute path |
| model loads, decode hangs or crashes | driver too old for the GPU | update to r570+ on Blackwell |
| `model incomplete` | interrupted download, or an LFS pointer instead of the weights | `ptt setup` — it re-fetches only what is missing |
| F1 does nothing, no error anywhere | Windows unhooked a slow callback (`LowLevelHooksTimeout`, 300 ms), or another app grabbed F1 first | `ptt restart`; if it recurs, change `HOTKEY_REC` |
| works everywhere but in one window | that window is elevated | `ptt autostart on --elevated` from an elevated prompt |
| `ptt stop` cannot reach the instance | it is running elevated and you are not | use an elevated prompt, or Quit from the tray menu |

The log is `logs\pushtotalk.log` (rotating, 1 MB × 4). Every dictation records the device
it opened, the durations and the resulting text, which is usually enough to tell a capture
problem from a recognition one.

## Uninstalling

```powershell
ptt stop
ptt autostart off      # removes both the Run key and the logon task
```

Then delete the directory. Nothing else is written anywhere: no registry beyond that one
autostart value (and the PATH entry, if you asked for it), no ProgramData, no per-user
application data.
