# Whisper Push-to-Talk Dictation

Local Russian push-to-talk dictation for Windows 11. Hold F1, speak, release — the
recognised text is pasted into the window that was focused when you started speaking.
Press F2 afterwards to show the review window on that dictation — replay it, rate it,
correct it, decode it again under other settings — and F2 again to hide it. F2 also goes
back and **selects what it just pasted**, in the window it went into, so the review
window's Apply button can paste a repaired version straight over it. No audio and
no text ever leaves the machine; the only thing that goes out is a `git fetch` asking
whether this checkout is behind `origin/main` — described below, and switchable off.

User-facing documentation is [README.md](README.md); ideas not yet done are in
[BACKLOG.md](BACKLOG.md); installing on another machine is
[deploy/DEPLOY.md](deploy/DEPLOY.md); everything known about running a second local model
over the transcript -- rewriting it, and since 2026-09-08 flagging what looks mis-heard in
it -- is [LOCAL_LLM.md](LOCAL_LLM.md). Both of those live behind the review window's
experimental Cleanup tab and nowhere near the dictation path; nothing there edits a
dictation by itself. Everything measured about **a second ASR engine** over this same
archive -- Sber's GigaAM v3, benchmarked 2026-09-11 -- is [GIGAAM.md](GIGAAM.md). **That
one is no longer only a bench**: since 2026-09-13 it is a real engine (`gigaam.py`) that
can run beside Whisper on every dictation, and `settings.json` says which recognisers run
and whose text is pasted -- see *"Two recognisers at once"* below. It is off by default
and the default engine set is Whisper alone, so a machine that does nothing dictates
exactly as it did. This file is the working context: what must not be
broken, and why each decision is what it is.

**Before running anything that takes the screen or the keyboard — the `integration`
tests, `tools/selftest.py`, any of the app's windows — ask the owner first.** This is
their working machine. See *Verifying a change* at the end of this file.

## Goals and hard constraints

Set by the project owner and not up for silent revision:

- **Fully local.** No cloud STT, no telemetry. **One named exception, added
  2026-09-07 and switchable off:** the update check. On a git checkout -- the normal case
  -- it is a `git fetch` and a local commit count, carrying nothing about the user, the
  machine or the dictations; on an install with no `.git` it is one anonymous GET of the
  public GitHub releases API. See *"A new version" means commits on `origin/main`* below
  for what goes out and why that bullet and this one are not in conflict.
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
| ASR | faster-whisper (CTranslate2), model in VRAM for as long as `MODEL_POLICY` says | 1.2.1 / ct2 4.8.1 |
| Model | faster-whisper-large-v3, float16, local copy | 2.88 GB |
| ASR (second, opt-in) | GigaAM v3 (Sber), ONNX int8, CPU only -- `gigaam.py`, runs beside Whisper | onnxruntime 1.28.0 |
| Model (second) | `v3_e2e_rnnt` ONNX int8, local copy, no VRAM | 310 MB |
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
and LOCAL_LLM.md. Nothing here talks to the network either, with one equally named
exception: the update check -- a `git fetch` on a checkout, and on an install with no
`.git` one anonymous GET on stdlib `urllib`. No new dependency either way; the update
*action* shells out to `git` and `uv`, both of which the project already requires. See the
two update decisions below.

## Layout

```
D:\Projects\ptt-whisper\
├─ pushtotalk\        the application (see the module table in README.md)
├─ tests\             1867 unit + integration tests, pytest
├─ tools\             make_icon.py, selftest.py — developer tools only
│  └─ llmclean\       the post-ASR cleanup benchmark; findings in LOCAL_LLM.md
├─ deploy\            Setup.ps1 + DEPLOY.md — bootstrap for a new machine
├─ models\            faster-whisper-large-v3 + gigaam-v3, fetched by `ptt setup`
├─ dataset\           ptt_<stamp>.mp3 + ptt_<stamp>.json (one record per utterance, schema 4)
├─ logs\              pushtotalk.log (rotating) + review.log (the review process's own) + update.log + update_state.json
│  ├─ external\       another engine's transcripts of these recordings, one .jsonl each
│  ├─ raw_captures\   the exact float32 capture of the last RAW_CAPTURE_KEEP dictations
│  └─ failed_captures\ the same, for dictations that could not be transcribed -- `ptt recover`
├─ assets\            generated .ico files (idle, recording, update-badged)
├─ ptt.cmd            CLI wrapper; StartPushToTalk.cmd (background), Dev.cmd (console)
├─ .gitattributes     one line: export-subst on pushtotalk/_build_stamp.txt (see version.py)
├─ settings.json      written by the app: mic + engine set + ASR + model lifetime + the two hotkey overrides + the update check (absent until any is set)
└─ pyproject.toml     + uv.lock, .python-version
```

A git repository since 2026-08-13, when the project moved out of `C:\Software\Whisper` —
the working copy *is* the checkout, model and all. `.gitignore` keeps out what must not
travel: the venv (rebuilt by `uv sync`), the 3 GB model (fetched by `ptt setup`), the
logs, `settings.json` (this machine's microphone and whichever ASR/model-lifetime/hotkey
overrides are set) and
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

Still true, and since 2026-09-07 no longer unconditional: `MODEL_POLICY` decides how long
"resident" lasts, and its default (`"cached"`) drops the model after an idle hour
and reloads it in 2.4-2.7 s on the next dictation. The 6-11 s floor this paragraph is
about was per *utterance* and included mapping the DLLs; a reload inside a live process
does not. See the next decision.

### The model does not have to stay in VRAM (2026-09-07)
**Everything below is about the Whisper model specifically. Since 2026-09-14 the policy is
per engine** -- `MODEL_POLICY`/`MODEL_IDLE_MIN` govern this one and `GIGAAM_POLICY`/
`GIGAAM_IDLE_MIN` the other, read through the same watchdog by
`settings.effective_engine_lifetime()`; see "One model-lifetime policy per engine" below
for why a single policy could not be right for both.

The owner's ask, and the reason it is not a micro-optimisation: *"я хочу, чтобы
приложение всегда было в автозапуске, но на некоторых компьютерах я его специально не
добавлял, потому что не хочу, чтобы у меня была загруженная модель постоянно"*. The
decision above -- keep it resident -- is what makes dictation fast, and it is also the
reason the app is *not* in autostart on the machines where it is used twice a day.
`MODEL_POLICY` makes that a setting instead of an either/or: `"always"` (the old
behaviour), `"cached"` (load on first use, drop after `MODEL_IDLE_MIN` idle minutes) and
`"per_dictation"` (drop as soon as the text is pasted). The default is **`"cached"` at 60
minutes**, the owner's call; unlike almost everything else in `config.py`, the hour is a
*preference, not a measurement*, and its comment says so. It was 15 for a day: the owner
raised it after using it, on the grounds that their dictations are genuinely sparse and a
half-hour gap is still one session -- the failure mode of too short is paying 2.5 s that
was avoidable, which is exactly the cost this setting exists to avoid.

**`Engine.unload()` was the load-bearing part, because this file used to say outright
that it could not be done** -- "unclear whether the old model's CUDA/VRAM handles would
even be released". So it was measured before anything was built on it, with
`llmclean.gpu_used_mib()` (nvidia-smi) around a real load / decode / unload / reload of
`dataset/ptt_20260819_150725_24.mp3` (36.7 s), on the reference RTX 5080, float16,
large-v3. The baseline is not zero because the owner's own PushToTalk was running
throughout, holding its own copy:

| | VRAM |
|---|---|
| idle (a running instance already resident) | 5105 MiB |
| after `load()` | 8198 MiB |
| after `warm_up()` and a real decode | 8344 MiB |
| after `unload()` | 5240 MiB |
| after `load()` again | 8216 MiB |
| after `unload()` again | 5248 MiB |

**3104 of the 3239 MiB come back**, an unload costs **0.04 s** and a reload **2.4-2.7 s**
with a warm file cache, and four load/decode/unload rounds in one process decoded that
clip to **byte-identical** text every time. The end-to-end path was then run through the
real `App` (scratch `SETTINGS_FILE`/`DATA_DIR`, `paste.deliver` stubbed): under
`per_dictation` a fresh `App` starts with `engine.ready` False, `_transcribe` loads on
demand and decodes (2.6 s load + 4.3 s decode for that clip), the model is still resident
at the paste and gone 0.04 s after it, 9051 -> 5947 MiB; under `cached` with
`model_idle_min` set to 0.05 the model survives the dictation, `_model_is_idle()` is False
immediately after it and True three seconds later, and the next dictation reloads and
produces the same transcript again.

**`gc.collect()` is in `unload()` and is not what frees the memory.** Measured: dropping
`_batched` and `_model` alone already returned it (5240 MiB before the collect, 5240 MiB
after), because CPython refcounting reaches CTranslate2's C++ destructor the moment the
last reference goes. It stays as insurance -- the two objects reference each other, so a
traceback or a stray frame holding one of them is exactly the cycle a collection breaks --
and because the whole call costs 0.04 s. Note which half of `unload()` is inside the
`try`: the reference drops cannot fail and are what does the work, so only the collection
is guarded, and a collection that raises still reports a successful unload.

**What does *not* come back: ~8 MiB per load->decode->unload round, linear, no plateau
over 30 rounds.** Isolated rather than guessed at -- ten load/unload rounds *without*
decoding do not creep at all (flat at +115 MiB), and ten decodes on one *resident* model
do not creep either (flat at ~8340-8390 MiB), so it is something the first decode after
each load allocates that the unload does not reclaim. At 8 MiB it is a footnote against
the 3.1 GB being reclaimed, but it is real and it scales with the number of *rounds*,
which is the strongest argument for `"cached"` over `"per_dictation"` as the default:
`"cached"` pays it once per burst of work rather than once per sentence. BACKLOG item 25
has the per-round tables and what to try next.

**A fourth restart tier, and it is the "no restart at all" one.** `compute_type`/
`model_dir` need a restart, the two `hotkey_*` keys need a restart, the ASR/capture keys
apply to the next dictation -- and `model_policy`/`model_idle_min` are read fresh on every
dictation *and* every watchdog tick, so the only part of a policy change a restart decides
is whether `"always"` got to preload. That is also why `_ensure_model()` deliberately does
**not** branch on the policy: it asks whether the model is resident, then whether a
startup preload is in flight, and loads it itself otherwise. Branching on the policy would
strand a dictation the moment someone switched `"cached"` -> `"always"` in a running
session, because nothing would ever preload and it would wait for a preload that was never
going to come.

One side effect of there being a reload path at all: under `"cached"`/`"per_dictation"`,
`compute_type` and `model_dir` *do* reach the running process, at the next load after an
unload, since `Engine.load()` re-reads both. The chooser still says "restart to apply",
because that is the answer that is true under every policy.

**The lazy load does not warm up, and that is measured rather than a shortcut.** On a
fresh process, load + `warm_up()` + decode of that clip was 2.74 + 0.50 + 2.61 s against
2.72 + 2.73 s for load + decode alone: the warm-up does not make the first decode cheaper,
it only moves the cost in front of the person waiting for their own words. `WARMUP` still
governs the startup preload, where nobody is waiting.

**The watchdog decides and queues; the worker unloads.** `_IdleUnloader` is a daemon
thread on a coarse `MODEL_IDLE_TICK_SEC` (30 s) tick -- coarse because the thing being
measured is tens of *minutes*, and a thread of its own because the two threads that could
otherwise have carried it (the keyboard hook's, and the OSD's live tick which runs on it)
are the two with the 300 ms `LowLevelHooksTimeout` over them. It puts
`_ACTION_UNLOAD_MODEL` on the existing action queue, so the unload runs on the **worker**
thread and is serialised against every `Engine.transcribe()` in the process, exactly the
way a review decode already is. `_model_is_idle()` checks `engine.ready` first, so on a
machine that is not dictating the tick never even opens `settings.json`; it re-checks the
policy on the worker side too, because minutes pass between the tick and the handler and
an `"always"` arriving meanwhile has to win. `per_dictation`'s own unload is in
`_finish_recording`'s `finally` -- after the paste, never before it, and reached even by a
dictation that failed on the way, since a policy that only released after *successful*
dictations would hold the model for the worst possible reason.

**A review decode counts as use, and that needed the IPC's decline rule fixed.**
`_handle_review_decode` used to refuse whenever `engine.ready` was False. Under a lazy
policy that is the normal state, and refusing would send the review window off to load a
*second* copy of large-v3 into VRAM -- precisely what this feature exists to prevent. It
now declines only while the **startup preload** is in flight (the old condition's actual
meaning: the app is about to have the model anyway), and otherwise queues as usual;
`_run_review_decode` calls `_ensure_model()` on the worker thread. The contract is
unchanged -- the accept thread still never touches the engine and never blocks on it
beyond `REVIEW_IPC_TIMEOUT_SEC`, which is 120 s against a 2.4-2.7 s load -- and the decode
resets the idle clock, because "idle" means nothing has used the model, not that nobody
has dictated.

**What is deliberately not built.** `ptt doctor` reports the policy (in the *model files*
step, so it survives `--skip-inference`) but not whether a *running* instance is holding
the model right now: doctor is a separate process, the instance publishes only its build
in the tray window's text, and inventing an IPC for one line of output is not worth it.
`ptt devices` prints the policy the same way it already prints `compute_type`/`batch_mode`,
and `model_idle_min` only under `"cached"`, where it means something.

### The model loads on key-down, not on key-up (2026-09-07)
The owner's ask, and the arithmetic that makes it more than a tweak: *"кажется, что
загружать модель в кэш надо, когда я только нажал кнопку диктовки, а не когда отпустил.
Тогда в большинстве случаев она будет загружена к концу диктовки"*. A load is 2.4-2.7 s
and a dictation is usually longer, so overlapping the two removes the wait from the common
case outright rather than shortening it. Before this, the first `Engine.load()` under a
lazy policy happened inside `_transcribe` -- after the key came up -- and the first
dictation of every burst paid the whole load with the person watching an empty screen.

`App._begin_model_load()` is called from `_start_recording`, and it reuses the machinery
the startup preload already had: set `_preloading`, run `_load_model` on a thread,
`_ensure_model`'s existing "a load is in flight -- wait for it" branch collects the
result at key-up. Measured on the reference RTX 5080 through `tools/selftest.py`'s real
F1 press: an 8 s hold logs `model loaded during the recording in 2.5 s` and goes straight
to `Transcribing ...`, and a 0.8 s hold -- the case that releases first -- shows
`Waiting for the model to finish loading ...` and then completes normally. **The
recording does not slow the load**: 2.5 s in both of two consecutive runs *during*
capture, against the same 2.4-2.7 s measured with nothing else happening (one 5.0 s
outlier came from a run immediately after the test suite had cycled the model thirty
times, not from contention with the audio thread).

**On a thread, not on the worker, and that is the load-bearing part.** The worker is what
handles key-up, so a worker sitting inside `load()` would leave the recorder capturing
past the release for as long as the load took -- seconds of whatever-came-after glued onto
the utterance. That is a far worse bug than the delay being removed, which is why this
does not simply move the existing `_ensure_model()` call earlier.

**Everything the startup load says out loud, this one must not.** `_load_model` took a
`startup` flag rather than being copied. `_status()` is an ordinary `show()` and an
ordinary show *cancels live mode* (see the recording-line decision), so announcing a
successful load would replace the elapsed counter and level bar mid-dictation with a line
about an internal detail. A *failed* one is quiet for a different reason: the recording is
still running and `_ensure_model` is about to report the same failure where it belongs, in
front of the missing transcript, and two banners for one problem is one too many. The
warm-up rides with the same flag, for the reason `WARMUP` is documented on -- at startup
nobody is waiting, here it would only delay `_model_ready` for a dictation that may end at
any moment.

**It deliberately does not branch on `model_policy`**, for the same reason `_ensure_model`
does not: the only questions are whether a model is already resident and whether a load is
already running. Under `"always"` both guards are normally true and it returns at once --
and when a startup preload has *failed*, both are false and this quietly retries it, which
beats the old behaviour of waiting for the next dictation to rediscover the same thing.

**Two consequences elsewhere, both real bugs rather than bookkeeping.**

* **`_ensure_model`'s wait was a deadlock, and this change turns it from unreachable into
  routine.** `_model_ready` is only set on *success*; a failed load cleared `_preloading`
  and left a worker already inside `_model_ready.wait()` blocked for the life of the
  process -- the very failure the old docstring claimed to have fixed, which it had only
  fixed for the *next* caller. It needed a failed startup preload *and* a dictation
  arriving during it; a key-down load makes it a plain race on every dictation. The wait
  now polls `_preloading` as well (`_LOAD_WAIT_POLL_SEC`, 0.1 s -- not a latency knob,
  since a model arriving sets the event and returns immediately; it only bounds how long a
  failed load holds the worker). An event that is only set on success cannot also mean
  "finished". There is a test that hangs-as-a-failure without it.
* **The review-IPC decline had to narrow to the startup preload specifically.**
  `_preloading` is now set for 2.4-2.7 s of every dictation, and `_handle_review_decode`
  declining on it would send the review window off to load a second copy of large-v3 into
  VRAM -- exactly what that path exists to avoid. Hence `_startup_preloading`, a strict
  subset set only by `run()`. Declining the startup one still makes sense (9.5 s plus a
  warm-up); declining a key-down load does not, since the worker serves the review decode
  right after it.

**What this does not change.** A take that turns out silent still pays a load it did not
use -- `_transcribe` needs the model to find that out, so the audio has to be decoded
either way, and under `"cached"`/`"per_dictation"` the unload paths reclaim it as before.
And a device that fails to open loads nothing at all: `_begin_model_load()` is called
*after* `Recorder.start()` succeeded, so a missing microphone does not pull 3 GB into VRAM
for a dictation that is not happening.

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

### The MSVC runtime is pinned to the system copy, and `MODEL_POLICY = "cached"` is what made that necessary (2026-09-07)
The first-loader-wins rule the decision above is about bites a second time one layer
down, and this one was a **crash that shipped**, found the same day the model-lifetime
work landed. Reported by the owner: F1, "Loading the model into VRAM ...", then the app
was simply gone.

**What happened.** The loader keys modules by *base name*: the first `MSVCP140.dll` in
the process wins the name for every later consumer, whatever path it came from. Two
packages in this venv ship their own older copy next to their extension modules --
`winrt/msvcp140.dll` at **14.29** and `dearpygui/vcruntime140_1.dll` at **14.28**,
against **14.51** in System32 here. Under the old `MODEL_POLICY = "always"` the model
was built at startup, so `ctranslate2.dll` always claimed `MSVCP140.dll` from System32
before anything touched winrt, and every session in the log won that race by accident.
`"cached"` moved the first `Engine.load()` behind the first dictation -- and a dictation
**pauses the media session on the way in**, which imports `winrt`, which claims the name
with 14.29. CTranslate2 then binds to 14.29 and dies inside the model load: Event Log
`APPCRASH`, `0xC0000005` in `MSVCP140.dll` +0x13080, faulting module path pointing
straight at `.venv\Lib\site-packages\winrt\MSVCP140.dll`. No Python traceback, because
an access violation is not an exception -- which is why the log just stops mid-line and
why "probably a crash" was the only thing visible from outside.

**Reproduced deliberately in both directions rather than reasoned about**, in a
subprocess so the crash could be measured: import winrt then load the model -> exit code
**0xC0000005**, every time, the same code the Event Log recorded; load the system copy by
absolute path first -> the same model loads in **7.8 s** and the process lives. Asking
the loader directly (`GetModuleHandleW` + `GetModuleFileNameW`) shows the mechanism with
no inference: winrt first leaves the process on winrt's copy *and ct2 inherits it*; ct2
first leaves it on System32's *and winrt happily uses that*. Newest-wins is the safe
direction, which is what makes the fix a fix rather than a coin flip -- the
redistributable is backward compatible, the bundled copies are not forward compatible.

**`cudalibs.pin_msvc_runtime()` loads the runtime from System32 by absolute path, and
`asr.py` calls it at module import.** Not from `preload()`, which is far too late: that
runs inside `Engine.load()`, by which point the dictation has already paused the media
session. Importing `pushtotalk.asr` is the narrowest point that is *always* earlier than
any `WhisperModel` -- a process cannot build one without it -- and it is earlier than
both traps in every entry point (`app.py` imports `asr` at startup and touches winrt only
per dictation; `review.py` imports `asr` at module top and `dearpygui` lazily inside
`run()`). The directory comes from `GetSystemDirectoryW`, not a hardcoded path, because
that is also the right answer under WOW64.

**It verifies where each name actually landed instead of reporting a success it did not
achieve.** A late pin cannot be undone -- `LoadLibrary` with a full path still returns
the module already loaded under that base name -- so the function reads the name back and
warns. The warning fires only when the winner is **inside site-packages**, i.e. a
package's stale bundle, and that distinction is measured rather than tidy: `vcruntime140`
and `vcruntime140_1` are *already* loaded from the interpreter's own installation by the
time any of our code runs (numpy pulls the second one in), so those two names can never
be won here and dearpygui's 14.28 copy never gets them either. Warning about the
interpreter's own runtime on every startup would have made the one warning that matters
unreadable. They stay in `_MSVC_RUNTIME` because winning them costs one no-op call and
losing them is not a problem.

**Verified end to end on the real app, not only in a subprocess**: `tools/selftest.py`
injects a real F1, and the run goes recording -> media pause (winrt loads -- checked
directly, it loads even with nothing playing) -> "Loading the model into VRAM ..." ->
**model loaded on demand in 2.5 s** -> transcript, with `msvcp140` resolving to System32
throughout.

**And it is caught by tests now, which the owner asked for by name.** The crash needs a
GPU to *happen*, but its precondition does not: whether CTranslate2 is going to bind a
stale runtime is decided entirely by which copy won the base name, and the loader answers
that in milliseconds with no model in sight. So `tests/test_cudalibs.py` runs the real
import orders in a subprocess -- `import pushtotalk.app` then winrt, the exact dictation
sequence -- and asserts the resolved path is not inside `site-packages`. Checked by
removing the pin again: it fails in about a second with
`ctranslate2 would bind the copy bundled at ...\winrt\MSVCP140.dll`, which is the
message that would have stopped this shipping. Three more guard the general case rather
than this one instance: that importing `app` leaves winrt and dearpygui untouched (hoisting
either ahead of `asr` would lose the name again), that `review.py`'s own order is safe,
and that **any** package in the venv shipping an exact-named copy of the MSVC runtime is a
name `_MSVC_RUNTIME` pins -- so a new dependency that brings its own `msvcp140_1.dll`
fails the build and asks for a decision instead of crashing on a GPU months later.
numpy's `msvcp140-<hash>.dll` is deliberately not a finding: a private name no other
consumer can resolve to is the correct way to bundle one.

**Two loose ends from the same commit were fixed alongside it**, both being consequences
of the same "the model no longer loads at startup" change. `assets/pushtotalk-update.ico`
had never been generated, so the new update badge silently fell back to the idle icon
(`tools/make_icon.py` writes it). And `tools/selftest.py` -- one of the four documented
ways to verify a change -- **failed on the project's own default policy**: its step 2
waited for the startup warm-up that `"cached"` never performs. It now asks
`settings.effective_model_policy()` and only waits under `"always"`, and its result loop
sits through `Loading the model` / `Waiting for the model` rather than reading either as
the dictation's outcome.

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

### `settings.json` is the only file outside `config.py` the app writes to — twenty-six keys now
Picking a microphone from a list and then having to edit Python to make it stick is not a
setting flow, and a program that rewrites its own source is worse than one with two
settings files. So the chooser writes `settings.json`. It started as one key (`mic`,
overriding `MIC`) and now holds twenty-six: `mic`, **four engine keys** (`asr_engines`,
`paste_engine`, `gigaam_model_dir`, `gigaam_threads` — which recognisers a dictation is
fed to, which one's text is pasted, and where the second one's weights live;
`_ENGINE_KEYS`, added 2026-09-13, see "Two recognisers at once" below), eight ASR keys (`compute_type`,
`model_dir`, `batch_mode`, `batch_above_sec`, `batch_size`, `hotwords`, `speech_pad_ms`,
`audio_source`, for the reasons under "float16 is mandatory on this GPU..." above, "The
review window ... and `HOTWORDS` had to become live first" below, and "audio_source /
raw_capture_keep" below), one key in a small group of its own (`raw_capture_keep` — not an
ASR decoding option, see that same decision), **four model-lifetime keys — one pair per
engine** (`model_policy`/`model_idle_min` for Whisper, `gigaam_policy`/`gigaam_idle_min`
for GigaAM — when a model is in memory at all rather than how it decodes, see "The model
does not have to stay in VRAM" above and "One model-lifetime policy per engine" below for
why the second pair defaults to `"always"` where the first defaults to `"cached"`), two
hotkey keys (`hotkey_rec`,
`hotkey_review` — view/edit/restart, see the "Hotkeys tab" decision below), three for
the experimental cleanup layer (`llm_model`, `llm_models_dir`, `llamacpp_dir` — see the
Cleanup tab decision below; these were part of the count before but were never enumerated
here), one for pasting (`remote_clipboard_delay`, `_PASTE_KEYS`, added 2026-12-30 — see
"A Remote Desktop window gets 300 ms before Ctrl+V" below), and **two for the update check** (`update_check`, `update_check_hours` — whether to
check for a newer version at all and how often, `_UPDATE_KEYS`, added 2026-09-07;
`update_check` is the only boolean in the file, hence `_effective_bool`, see *"A new
version" means commits on `origin/main`* below). **Down from
eleven, and down from four hotkey keys to two**, since the 2026-08-20 change that moved
Settings/Review/Quit off global chords entirely (tray-click only) removed
`hotkey_mic`/`hotkey_quit`/`hotkey_review` outright — there is nothing left to override
for an action with no chord — and added a second one for F2. That second key was
`hotkey_mark` (the rating popup) until 2026-08-28 and is `hotkey_review` now that F2 shows
the review window; `hotkey_mark` is still read as a fallback when the new one is absent
(`settings._LEGACY_HOTKEY_KEYS`). `config.py` remains the default for all of them except
`mic` and `llm_model` (neither has one any more -- see `MIC`'s removal below and
`_LLM_KEYS`), and remains the hand-edited file. What
keeps that from being confusing is that **the source is always reported**: every
`effective_*()` accessor in `settings.py` (`effective_mic`, `effective_compute_type`,
`effective_model_dir`, `effective_batch_mode`, `effective_batch_above_sec`,
`effective_batch_size`, `effective_hotwords`, `effective_speech_pad_ms`,
`effective_audio_source`, `effective_raw_capture_keep`, `effective_model_policy`,
`effective_gigaam_policy`, `effective_gigaam_idle_min` (and
`effective_engine_lifetime`, which is the pair-per-engine lookup over the last four),
`effective_model_idle_min`, `effective_hotkey_rec`, `effective_hotkey_review`,
`effective_llm_model`, `effective_llm_models_dir`, `effective_llamacpp_dir`,
`effective_update_check`, `effective_update_check_hours`) returns the
value *and* which file it came from. The microphone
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
preference. `set_mic`/`set_asr_override`/`set_capture_override`/`set_model_override`/`set_hotkeys`/`set_update_override`
*do* raise on an invalid value being written, same distinction `micui.py` and `cli.py` already made for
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
`raw_capture_keep`, read fresh by `app.py` before every raw-capture write, and of
`model_policy`/`model_idle_min`, read fresh on every dictation and every idle-watchdog
tick (see "The model does not have to stay in VRAM" above). `compute_type`
and `model_dir` are not: `Engine.load()` reads them, and under the historical
`model_policy = "always"` that happens once at process startup, so those two need an
actual restart of PushToTalk, same as editing `config.py` always did —
the chooser says so in its hint text after saving. (Under `"cached"`/`"per_dictation"`
there is a later `load()` after each unload, so they do eventually reach a running
process; the hint still says restart because that is true under every policy.) The two `hotkey_*` keys are a third
restart tier, for a different reason again: `App.__init__` reads both
`effective_hotkey_*()` accessors exactly once, and `App.run()` builds `HookListener` and
the tray menu from that snapshot — there is no live teardown/reinstall of
`WH_KEYBOARD_LL`, so a saved hotkey change needs a restart to reach the hook at all. The
"Hotkeys" tab's save hint is unconditional for this reason (see below) rather than mixed
restart/live the way the ASR tab's is.

The chooser window itself is a `dpg.tab_bar()` with five tabs — "Microphone" (the
device table, level meter, and its buttons/footer, unchanged), "Model" (the ASR section,
the capture field, and since 2026-09-07 a "Model lifetime" block -- one policy combo
and one idle-minutes input *per engine* since 2026-09-14: a `model_policy` combo
and a `model_idle_min` input, hidden for the two policies that never wait —
`micui._model_idle_visible`, the same call `_batch_above_visible` makes for
`batch_above_sec`; saved by the same one Save button through a *third* settings.py call,
`set_model_override`, with `_combine_save_hints` now variadic to join the three hint
parts), and "Hotkeys" (view/edit/restart-only
for the two chords that still exist, see below), plus "Engines" (2026-09-13) and "Pasting"
(2026-12-30). Viewport title is "PushToTalk -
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

### F2 arms the last paste, and Apply pastes the repair back over it (2026-09-07)
The owner's ask, and the sentence in it that is the whole design: *"я постоянно сейчас ищу,
где что вставилось, и это не очень удобно"* — press F2, have what was pasted already
selected, work on it in the review window, and then *"нажимаю кнопочку применить изменения,
и она применяется прямо там"*. Before this, F2 showed the window and the owner then had to
find where the text had landed and retype or re-paste it by hand.

Two halves, and they are separate mechanisms on purpose: `app.py` arms a target, and the
review window applies a string to it. The app is the only process that can do either — it
remembers the target window, it owns the worker thread everything else is serialised on,
and it is the one holding the verified selection.

**The selection is `Shift+Left` × len(text), and the verification is what makes it
safe.** Right after a paste the caret sits at the end of what was pasted, so the last
`len(text)` characters *are* the paste — if nothing has moved since. That "if" is the
entire risk, so it is never assumed: a synthetic `Ctrl+C` reads the selection back and it
is compared **byte for byte** with what was pasted (`paste.select_back` +
`paste.copy_selection`, built out of `send_ctrl_c`/`read_clipboard_text`/
`GetClipboardSequenceNumber` — the three primitives deliberately kept alive with no caller
when the rating popup was deleted, which is exactly what they are for). Match: the
selection is **left standing** (that is the visible half of the feature — the owner sees
what Apply will replace) and the target is armed. Mismatch: the selection is collapsed
back to where the caret was and **nothing is armed**. Guessing would mean Apply
overwriting whatever happened to be selected, which is worse than making them press F2
again — so `arm_refusal` is a pure function with one branch per way this can be wrong, and
every one of them ends in "arm nothing".

**Never injected into the wrong window, and the check that guarantees it is not the one
you would expect.** The keystrokes go to whatever is focused *now*, not to a handle, so
arming requires the foreground window to *be* the paste target. That single condition also
answers the F2-is-a-toggle problem for free: when the review window is in front — the case
where F2 means "hide", and where the keys would land in "My text" — the foreground window
is not the target, so nothing is injected. No extra round trip asking the review process
whether it is visible, which CLAUDE.md already rejected for the toggle decision itself.
Arming happens **before** the command is sent, for the same reason: once that window is
up, it has the focus.

**The cost is real, it is the hook chain, and it is why there is a ceiling.** Measured end
to end (select back, Ctrl+C, read the clipboard, compare) against a real EDIT control with
one low-level keyboard hook installed on this machine:

| chars | 40 | 159 | 300 | 500 | 700 | 900 | 1200 |
|---|---|---|---|---|---|---|---|
| select + verify | 85 ms | 428 ms | 853 ms | 1385 ms | 1944 ms | 2577 ms | 3499 ms |

Linear, ~2.8 ms per character, and byte-identical at every size. It is **not** the ctypes
array or the `SendInput` call as such: injected events walk the LL keyboard hook chain
synchronously, one at a time — and this program is itself a member of that chain — so
~0.5 ms/char is paid getting them in and ~2.3 ms/char is the target processing them. So
`SELECT_BACK_MAX_CHARS = 500` is a **latency** limit, not a correctness one: it keeps the
delay in front of the window (which itself takes 100–150 ms to appear) at 1.4 s worst
case, and still covers 331 of the 402 archived dictations (82%; median 159 characters, p90
837). Past it F2 shows the window with nothing armed and says why, which is the honest
answer — a four-second wait for a selection is worse than no selection. The verification
copy's timeout has to scale for the same reason (`SELECT_BACK_COPY_TIMEOUT_SEC` + 3 ms per
character): the Ctrl+C is queued *behind* the 2N arrow keys.

**The obvious halving does not work, and that was measured rather than reasoned about.**
Sending N Left key-*downs* with no key-ups (N+3 events instead of 2N+2) is twice as fast
to issue and selects the wrong thing — the verification copy came back non-identical at
40, 159, 300 and 500 characters — and worse, it leaves the target in a state where the
*next*, correct attempt fails too: a clean re-run of the up/down form verified at 900 and
1200 characters where the run immediately after the down-only form had not. That is also
what made the first measurement of the 900-character case look like a hard wall that is
not there.

**Collapsing is one plain `Right`, not a symmetric `Shift+Right` × N.** Windows collapses
a selection to the arrow's own end, and `select_back` always selects *backwards* from the
caret, so the right-hand end is where the caret was. That still holds when the selection
came up short because the text began sooner than expected — the case the symmetric undo
gets wrong, since once its selection collapsed it would carry on selecting *forwards* and
leave a wrong selection standing, the one outcome this path must never produce. Verified
on a real EDIT control in both shapes (`tests/test_paste.py`). It is only ever sent with a
selection standing, because with nothing selected `Right` *moves* the caret.

**The verification copy clobbers the clipboard, deliberately.** Snapshotting and restoring
around it would reintroduce exactly the race in "The clipboard is not restored afterwards"
above, and what it would restore is, in the normal case, the dictation itself. Stated here
and in `paste.py`'s docstring rather than done quietly. It also means the arm path has to
catch `paste.ClipboardBusy` — a `RuntimeError`, not an `OSError`, so naming it is the
whole fix: without it, another application holding the clipboard open turned F2 into the
worker's "Error: ..." banner and no review window at all.

**Apply sits next to the pane and applies that pane's text** — the owner's call
(*"Кнопка рядом с правой панелью"*), and the reason it is not one button somewhere central
is that the two panes are usually a reference and an attempt, so *which one* is being
applied is the whole question. *(**Superseded 2026-09-14**, by its own argument: the panes
are A and B now, on the rows and on the button's label, so which one is being applied is
answered before the question is asked. There is one `Apply B -> window` in the action bar
-- `review._APPLY_BTN` -- and `_L_APPLY`/`_R_APPLY` are gone. Everything else in this
paragraph still holds, of B.)* It was beside each pane's existing `Copy` / `-> mine`,
greyed out with the reason on a line above the panes when
there is nothing armed, when the armed window has gone, when this is a standalone `ptt
review` with no instance to ask, or when that pane is empty (`apply_blocked_reason` /
`apply_hint`, both pure). The hint names the window, the character count and the stem,
because Apply overwrites text in somebody else's document and *which* document is not a
detail.

**Apply re-verifies before every paste, even one F2 verified thirty seconds ago.** The
owner may have typed in that window since; the comparison is the only thing standing
between "replace my bad dictation" and "replace whatever is selected now". Which half of
the check runs depends on whether a selection is standing: with one (F2 armed it and
nothing has pasted since) a `Ctrl+C` alone answers it, and re-selecting there would be
wrong rather than merely wasteful — `Shift+Left` from an existing selection *extends* it,
so it would select twice the text and then correctly report a mismatch. After a paste has
collapsed it, the characters are selected again first. **One retry sits between the two**
(`_verify_last_paste`): a single click anywhere in that window collapses the selection
without telling this process, and answering "nothing was selected" to that would make the
owner press F2 twice for one question — so the belief is dropped and the characters are
selected properly. It cannot turn a mismatch into a false match, because the second
attempt selects from wherever the caret is *now*. That second path is what makes a
*second* Apply work with no second F2: the paste's own text becomes the new "last paste",
the app re-arms itself on it, and it says so in the response so the review window can
follow (`_apply_text` → `{"ok": True, ..., "target": armed_payload(...)}`).

**The wire is the existing review→app port with an `op` field, not a third socket.**
`reviewipc.serve` gained an optional `apply_call` and `_handle_one` dispatches on
`header["op"]`, defaulting to `"decode"` — which is what every review window built before
this sent, so an old peer is read exactly as before. In the other direction `send_apply`
deliberately omits `n_samples`: an *older* app reads that key unconditionally, so leaving
it out makes that server drop the connection and `send_apply` answer `None` ("nothing
listening"), instead of the alternative — an `n_samples: 0` an old server would hand the
engine as an empty decode and answer `ok` to, which would read here as a paste that never
happened. `send_apply` also differs from `try_transcribe` in returning a *refusal* as-is
rather than flattening it to `None`: there is no local fallback to hide behind, and the
reason ("a dictation is in progress", "the text has changed — press F2 again") is the whole
message the person needs.

**The threading is the review decode's, unchanged.** The accept thread only stashes the
request and queues `_ACTION_REVIEW_APPLY`; the **worker** thread does the activate,
verify and paste, so it is serialised against every dictation and every review decode
exactly as `_ACTION_REVIEW_DECODE` already is. A dictation in flight (`_recording` or
`_busy`) is **refused rather than queued**: by the time the worker got to it, the next
dictation would have pasted over the very text it was going to replace. On the review
side the click blocks the render thread for the round trip (measured well under a second;
`REVIEW_APPLY_TIMEOUT_SEC` only bounds a hang) — unlike Run, which can take minutes and
therefore has a worker thread and a progress bar, a click that pauses for a few hundred
milliseconds is not worth a second concurrency mechanism.

**Two smaller things that are load-bearing.** The command queue in `review.py` now carries
`(command, payload)` rather than a bare string — still plain data put by the socket thread
and read by the render thread, so the "nothing crosses a thread boundary into Dear PyGui"
rule is intact — and a **payload that says nothing about a target is different from one
that says "not armed"**: the tray's own Show sends no `armed` key and leaves whatever the
window knew alone, while F2 always sends one or the other. A toggle that *hides* ignores
the payload for the same reason, since the "not armed" riding along with it is a
description of this window being in front, not of the target.

**And Apply never records a verdict.** "Save as Reference" and "Mark correct as-is" stay
the only two ways a correction is written (see the repair-bench decision below); pasting a
repair into an editor is not a decision about the transcript. There is a test on each side
that asserts nothing in the apply path calls `archive.write_correction`/`confirm_correct`.

**What is deliberately not solved**, all three in BACKLOG item 27: the very first F2 of a
run has to *spawn* the review process, and there is nothing listening yet to hand the
payload to, so that one opens with Apply disabled and the next F2 arms it; a paste over
`SELECT_BACK_MAX_CHARS` is never armed at all; and the ~2.8 ms/char is a hook-chain cost
that a `PostMessage`-based injection could largely avoid — at the price of a mechanism that
would need testing against every kind of editor before it could be trusted, which is
exactly the sort of thing this project does not ship on a hypothesis.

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

**The comparison is a split screen, and one side can be your own text (2026-08-25;
the combos and "your own text" are both superseded -- see "One list of answers" below,
which made the table the selector and deleted the free-text buffer).** The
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

### The reference is usually a decode, not a typed correction (2026-09-07)
*(The insight stands and is what the winner is built on; the names in this section do not
-- "reference" is "winner" now, and the record says which answer it came from rather than
only its text. See "One list of answers, and the one you keep is the winner" below.)*
The owner's reframing, and it is the whole insight here: *"иногда это исправленная мной
диктовка, но зачастую это просто сделано на других параметрах. И хочется ее просто правой
кнопкой мыши кликнуть на нее и сказать, что ты теперь референс. А если это не устраивает,
то так же быстро одним кликом, какой-нибудь Convert to Reference, и там я уже
редактирую."*

Everything above was built as though a reference were something typed. It is not, most of
the time -- it is one of the decodes already on file, produced by a Run under other
settings, and nobody edited anything. Reaching it took three deliberate steps (point a
pane at it, `-> mine`, `Save as Reference`) for a case that deserves one click.

**No new concept and no new field, deliberately.** The owner floated *"возможно стоит
вообще внедрить новое понятие референс"*; the honest answer is that the record already
*is* that -- `correction`, written only by `archive.confirm_correct` /
`archive.write_correction`, read by `archive.verdict`, shared with `ptt fix`. So this is
UI affordances over the existing field, not a schema bump. The one thing the field genuinely
cannot answer is *which decode* a reference came from, which is why several rows can be
marked at once (below) and why that gap is now written down as BACKLOG item 28 rather than
patched over.

**A right-click menu on a decode row**, from `_build_run_menu`: "Make this the reference"
(one click, writes), "Convert to reference and edit" (loads it into "My text" and writes
**nothing** -- the owner's own *"там я уже редактирую"*, and the status line says in so
many words that nothing was saved), then "Copy text" and "Show in the left/right pane".
The last two are not a second selection mechanism: they set the same pane label the combo
holds and sync the combo to it, so there is still one piece of state -- a second way of
typing it, from the row you are already looking at. Left-clicking a row is deliberately
*not* a selector; the combos stay the one selector (see the paragraph above about the
decodes table being informational), so the click clears its own highlight and says where
the actions are, because silence would read as a dead row.

**"Make this the reference" branches between the two archive functions, and that branch is
load-bearing.** A decode whose text is what the recording already transcribed to goes
through `confirm_correct`; anything else through `write_correction`. Both would land the
same bytes in the same field, but `archive.verdict`'s three states have to keep meaning
what they mean -- "confirmed" for *it was already right*, "corrected" for *another decode
was better* -- and reaching the first through `write_correction` would say neither. Those
two remain the only ways a verdict is recorded.

**Four things measured against a real dearpygui 2.3.1 context rather than read in the
docs**, which is the rule this project already learned twice (`add_input_text`'s
non-existent `wrap`):

* **`dpg.popup(parent=<table_row>)` is refused outright** -- *"Item Handler Registry
  includes inapplicable handler: mvClickedHandler"*, item type `mvTableRow`. A popup needs
  a real clickable item, so the `#` cell is now an `add_selectable(span_columns=True)`,
  the same construct the recordings table already uses, and the whole row is the hover
  target (rect 662 px wide against the `When` cell's own 112 px).
* **The popup is *not* a fourth cell.** It is created as a top-level `mvWindowAppItem`
  with `parent: None`; the row's children slot holds exactly the cells declared. So the
  columns lay out as before -- checked, because a popup rendered inline would have shifted
  every row.
* **And because it is top-level, `delete_item(_RUNS_HOST, children_only=True)` does not
  take it.** Neither does it take the *item-handler registry* `dpg.popup` binds to the row
  to carry the clicked handler. Three repopulates of a three-row table went **3 -> 9**
  popup windows and **3 -> 9** registries, and this table is rebuilt on every selection,
  in a window that is now never closed. `_build_run_menu` therefore remembers both ids
  (the registry is read back from `get_item_info(row)["handlers"]`, since `dpg.popup` does
  not hand it over) and `_delete_run_menus` drops them before the next build. Deleting the
  popup does take its menu items; it leaves the registry, which is why both are tracked
  and not just the window.
* **The clicked handler really is bound to the right button** (`button == 1` on the
  registry's child), which is the one thing a wrong `mousebutton=` would turn into a menu
  that swallows left clicks instead of opening.

**A saved reference repaints five things and not the table.** `_after_reference_write`
follows `_rating_cell_tag`'s precedent -- repopulating the recordings table would reset the
selection and whatever is in "My text", and going through `_reload_keeping_selection` would
do both. So: the selected `Entry` is re-read (`_refresh_selected_entry`, because
`archive.Entry` carries the record it was built from as a *snapshot* -- `entry_correction`
on the old object keeps answering with the pre-write value, pinned by a test in
`tests/test_archive.py`), the **Ref** column on every decode row, the verdict in the
recordings table's own cell and in the selected-recording label, the indicator, and any
pane pointed at `Reference (saved)`.

**The Ref column marks *every* decode whose text is the reference, and that is honest
rather than lazy.** The record stores the reference as text, not as a pointer to a decode,
so when two Runs produced the same string there is no fact on file about which was kept.
`is_reference`/`reference_text` are the usual one-pure-function-per-column pair, tested
individually like `capture_source_text` and `rating_text`.

**Editing the reference got an indicator and a way back, not more buttons.** The editable
buffer was already seeded from `correction` on selection, but nothing said whether what is
in it is what is on file, and nothing could put it back once typing, `-> mine` or
"Convert to reference and edit" had overwritten it -- short of reselecting the recording,
which throws the rest of the screen away with it. So: `reference_status` (three states --
none saved, is the saved one, differs and unsaved), one grey line next to the button that
would change it, and a "Revert to saved" button. The status is recomputed on every
keystroke, which is why `_reference` is *cached* on the `_Review` rather than re-read:
`archive.entry_correction` stats a legacy sidecar, and this is next to a full word diff
that already runs per keystroke.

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
talking into it? A pause proves nothing, but the speech before it already did. That shape
is still the only formulation that beat the sliding-window family, and it is what
`recorder.QuietInputTracker` implements.

**The level it was set at, however, was wrong by a unit, and the correction below is the
important part of this section (2026-09-07).** The original calibration read: the quietest
archived dictation long enough to warn "peaks at −28.3 dBFS", the dead capture "peaks at
−43.1 dBFS", nothing between them, `MIN_SPEECH_RMS = 0.01` (−40 dBFS) sitting 11.7 dB below
the first and 3.1 dB above the second, **1 of 249** recordings spuriously warning. The two
figures are not the same quantity: −28.3 dBFS is a **peak** level and −43.1 dBFS is a
**window RMS** — the same file's peak is quoted three paragraphs above as 0.044, i.e.
−27.1 dBFS — and the tracker only ever compares window RMS. So a threshold was placed in
a gap that does not exist in the quantity it is applied to.

Reported by the owner from ordinary use, on two consecutive dictations that both
transcribed perfectly (210 and 276 characters, continuous speech with no five-second gap
anywhere): *"здесь явно есть моя речь ... Он не должен срабатывать."* Both sit at **−41.0
and −39.9 dBFS** of loudest-window RMS, i.e. at or below the threshold. Replaying the real
captures through the real tracker reproduced the warning exactly.

Re-measured on the quantity the code actually uses, over the **384** archived dictations
long enough to warn:

| | under 0.01 |
|---|---|
| by loudest window **peak** — what the old figures were | **0 of 384** |
| by loudest window **RMS** — what the tracker compares | **85 of 384** |
| raising the warning (nothing over 0.01 in the first five seconds) | **137 of 384 (35.7%)** |

**One real dictation in three.** The threshold is **0.002** (−54 dBFS) now, chosen off the
distribution rather than off a gap: 0 of 384 on the permanent archive, and 5 of the 123
exact raw captures still warn — every one of which produced **no transcript at all**, so
they are true positives, not the cost of the change. The quietest real archived dictation
is −49.2 dBFS (4.8 dB of headroom); the two reported dictations sit 12.9 and 14.1 dB above
it. The candidate sweep is monotone with no plateau to sit on the end of — 0.001 → 0,
0.002 → 0, 0.003 → 1, 0.004 → 6, 0.005 → 16, 0.007 → 50, 0.01 → 137 — so this is the
knee, not a flat region.

**What the correction costs, stated rather than buried: the mains-hum endpoint this whole
section is about is no longer caught.** Its loudest window RMS was −43.1 dBFS, against real
speech reaching down to −49.2 dBFS, so it sits *inside* the speech distribution: at the
0.007 that would catch it, 13% of the real archive false-positives. It was never separable
by a level rule, and the appearance that it was came entirely from the unit mismatch. What
would separate it is spectral — CLAUDE.md already records that the capture had nine times
as much energy below 300 Hz as in the whole speech band — and that is not built. Note also
that the capture itself is **gone** (it produced no transcript, so no `dataset/` entry, and
`raw_capture_keep` was 2 at the time), so any spectral rule will need a fresh sample of the
failure before it can be validated against the case that motivated it.

`tests/test_recorder_level.py` carries the regression: the reported recordings' measured
levels replayed through the real tracker, the threshold guarded against the archive's
quietest real dictation, and a test that the value is compared against RMS and not peak.
`tests/test_app.py` keeps the lost ground on the record — `_HUM` is still the measured
dead-input fixture and there is a test asserting it no longer warns, so the trade-off
cannot be forgotten, and the tests that need a still-caught level use `_DEAD_QUIET`
(0.0019, the real `ptt_20260903_101314_8`, 5.5 s and no transcript).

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

### The Cleanup tab has a second prompt that finds mistakes instead of fixing them (2026-09-08)
The owner's ask, and the failure behind it: *"не для исправления, а для подсветки ошибок
... оно по смыслу выпадает, но агент, который правит, он это молча просто пропускает,
потому что не задумывается над смыслом."* The two artifacts they named, from
`dataset/ptt_20260908_000738_1`: **«смотреть на такие помолчания»** where «по умолчанию»
was said, and **«В отеле, если я купил на 3000, но в магазине не оказалось товаров»**
where «второе» was said. A rewrite pass reads for fluency and both of those are fluent, so
it leaves them exactly as they are -- and the transcript keeps saying that hotels are the
default. Asking whether a sentence *means* anything is a different question, so it is a
different prompt, and it changes nothing.

**Two prompts, one Run, one model in VRAM.** `llmclean.FLAG_PROMPT` alongside
`SYSTEM_PROMPT`, a `Rewrite` / `Flag mistakes` radio on the tab, and the same
`llama-server` child, the same lifecycle, the same worker thread. No second server and no
second settings key: the mode is a transient choice like the prompt text next to it.

**Chunk size is the feature, and it is a recall knob rather than a token budget.** The
transcript is 2162 characters -- ~700 tokens, comfortably inside `LLM_CTX` -- and reading
it whole still fails. Swept on that recording, 3 greedy repeats per arm, counting how
often *both* named artifacts came back: **400 characters 3/3; 700, 1000, 1400 and
whole-text all 0/3**, every failing arm missing the same one («в отеле», the one that
needs the model to think about meaning rather than spelling). A model handed the whole
recording skims it; handed a paragraph it reads it. The cost is precision -- 26 findings
against 10 -- and 15.4 s against 4.3 s. Recall is the right side to buy on for something
whose job is to catch the eye: a miss is invisible, a false positive is one glance.

**How steep that is caught a bug in this code before the acceptance run did.** The first
`split_chunks` packed pieces up to *and slightly past* 400 characters, producing 5 pieces
where the swept chunker made 7 of the same recording -- and scored **0/3**, the 700-char
arm's failure exactly. `LLM_FLAG_CHUNK_CHARS` is a **ceiling**, not a target, there is a
test that pins it, and the config comment says which sizes were measured not to work.

**Three things about the prompt are measured, and two of them are negative results.**

* **Prohibitions suppress the work -- the same finding as `SYSTEM_PROMPT`, on a different
  task.** Two stricter variants telling the model that colloquialisms, numbers and English
  terms are normal speech roughly halved the false positives and **both stopped finding «в
  отеле»**. The shipped prompt does not forbid those categories and a test asserts it
  still does not, so tightening it means re-running the sweep.
* **Few-shot examples backfire against a fenced input.** A variant carrying two worked
  examples reported *its own examples* as findings in the transcript, twice. Removed.
* **The "вероятно сказано" column earns its place by improving where the model points, not
  by being right.** Asking for a replacement cut false positives from 14 to 5, because a
  spurious flag is hard to name a replacement for. The guesses themselves are frequently
  wrong -- «паузы» for «помолчания», «отель» for «в отеле» -- so the window calls it a
  guess, and nothing in this pass edits anything.

**Nothing new crosses a thread boundary.** `flag()` is a third `_LlmJob.kind` on the
existing worker, writing fields the render thread reads back, `done` last -- the contract
`_Run` and the rewrite job already had. Its progress callback carries four numbers rather
than two (`tokens, expected, piece, pieces`), because "piece 2 of 8" is the honest half of
a bar whose token estimate is a guess.

**The result is a list, and the highlight is a view of it** -- the same split the rewrite
side already made after the owner reported that they could not copy a diff. The read-only
pane holds one line per finding (quote, guess, reason) and is what Copy copies; the
checkbox swaps in the source with the flagged spans painted amber, through the existing
`_C_OUT_HOST` child window. `textdiff.mark` produces those runs in the same
`[(kind, display)]` shape `word_diff` does, so `wrap` and the painting code cannot tell
which produced what they are drawing.

**A span is an offset into the text as it was, so editing the source drops them.** One
keystroke in the Source box slides every highlight onto the wrong word, and pointing
confidently at the wrong word is worse than showing nothing -- so `_on_llm_source_changed`
clears the findings and the pane goes back to saying nothing until the next Run. Switching
modes deliberately does *not* clear anything: looking at the same answer the other way
round is the obvious thing to try, and it must not cost a second run.

**A quote that cannot be found in the text is kept, not dropped.** Models paraphrase
instead of copying (one run wrote «дай добавим» for «давай добавим»), and such a finding
usually points at something real -- it just cannot be highlighted. `Finding.located` keeps
the two cases apart, the list says `[not found in the text]`, and the stats line counts
them separately, so the highlighted view and the list can never silently disagree.

**What this is measured to do, and what it is not.** On the recording the owner named, all
four of its known artifacts come back 3/3 (26 findings, 8 pieces, 15.4 s); on their own
dictation about this task, 3/3 (8 findings, 3.6 s); on a 146-character control with nothing
wrong with it, 3 findings, all punctuation quibbles. So it is roughly **one flag per 80
characters** -- it points at the right places and at plenty of others. And the two named
artifacts are not found equally well, which the 3/3 hides: «помолчания» comes back as
exactly those ten characters, while «в отеле» comes back all three times as the same
160-character clause with a guess about «2,5», a different part of the same sentence. The
right sentence, the wrong reason. That funds a person scanning for where to look, which is
what stage one is; it does not fund an edit, which is why LOCAL_LLM.md's "this is a bench,
not a feature that edits your dictations" still stands for both prompts.

### "A new version" means commits on `origin/main`, not a release (2026-09-07)
The owner's ask: *"я хочу уведомление, ну или хотя бы да, в идеале значочек, что есть
новая версия, периодически ее проверять на гитхабе."* The cadence is theirs too — **at
startup and then every four hours, on by default.** What "a new version" *is* changed once
the first implementation measured the ground, and that change is the important part of this
section.

**Two measurements killed the release-based check as the primary path.**

* **This repository has no tags and no releases at all** — verified against the live API:
  `GET /repos/vlad230596/ptt-whisper` answers 200 (public and reachable), `/tags` returns
  `[]`, and `/releases/latest` answers **HTTP 404**, which is what that endpoint does when
  there is nothing published (it also excludes drafts and pre-releases). The owner pushes
  commits straight to `main`. So a release check could only ever answer "unknown", forever.
* **The unauthenticated API allows 60 requests per hour per IP, and this machine's is
  already spent.** Six checks a day is 0.4% of one hour's allowance *from this process* —
  but the limit is per **IP**, and `GET /rate_limit` reported `X-RateLimit-Used: 60`,
  `Remaining: 0` before this feature existed, from other traffic behind the same corporate
  NAT. The first real call of `latest_release()` against the finished code came back
  **HTTP 403 in 228 ms**, not the 404 the empty repository would have given.

So the owner's decision: **for a git checkout — the normal case, since the working copy
*is* the checkout on every machine they use — ask git.** `git fetch` quietly, then count
how far behind the tracking branch this checkout is. **No GitHub API call on that path at
all**: no rate limit, no `urllib`, and it works on a private repository or behind a proxy
where the API would not. The release API stays as the fallback for an install with **no
`.git`** (an unpacked release zip), where there is no other source and nothing to pull
anyway; `latest_release()`, `parse_version()`, `parse_build()` and `compare()` are
unchanged, and their tests still mean what they meant.

**One `git status`, not three commands.** `git status --porcelain=v2 --branch` returns the
oid, the branch, the upstream, `# branch.ab +N -M` *and* the dirtiness in one subprocess —
**42–45 ms** over three runs on this checkout — where `rev-parse` + `rev-list --count` +
`describe --dirty` would have been three or four. `--porcelain=v2` specifically, because
the `branch.ab` header does not exist in v1. The counts were **cross-checked against
`git rev-list --left-right --count HEAD...@{upstream}`** — the formulation the task
proposed — in a throwaway clone driven through behind / ahead / diverged / dirty /
untracked / detached / no-upstream, and the two agreed on every one of them.

**`git fetch` is still a network operation and a write into `.git`,** so it keeps
everything the HTTP call had: the same daemon-thread cadence, the same `is_due` gate, and
an explicit timeout — `UPDATE_FETCH_TIMEOUT_SEC` (30 s) against a measured 783 ms for a
real `git fetch --dry-run` here, and `UPDATE_GIT_TIMEOUT_SEC` (10 s) for the local reads.
It also gets `GIT_TERMINAL_PROMPT=0` and `stdin=DEVNULL`: a repository wanting credentials
must fail fast rather than block a background thread on a prompt nobody can see — or
worse, block the apply path with the app already stopped. And **every git subprocess passes
`CREATE_NO_WINDOW`**, for the reason `version.py` documents at length; there is a test that
the number is the same one that module uses.

**The vocabulary is five verdicts now, not three, and the two new ones exist because a
development machine must never be nagged.**

| this checkout | verdict | what it says |
|---|---|---|
| 3 behind, 0 ahead | **available** | `3 commits behind origin/main` — the only verdict that badges the tray |
| 0 behind, 0 ahead | **current** | `up to date with origin/main` |
| 0 behind, 2 ahead | **ahead** | `2 commits ahead of origin/main -- nothing to pull` |
| 3 behind, 2 ahead | **diverged** | `... have diverged -- 2 commits here, 3 commits there; nothing to pull` |
| detached HEAD, no upstream, git could not answer, no `.git` | **unknown** | which one it was, in words |

`available` means precisely *"there is something this program could pull"*, which is what
keeps the badge and the clickable menu line honest: `ahead` and `diverged` are real
differences from the remote with nothing to fetch forward, and `git pull --ff-only` would
refuse the second outright. `-dirty` never changes the verdict — uncommitted edits say
nothing about what is on the remote — but it is named in the reason, because "up to date
(with local edits)" is a materially different sentence and because it is why an *apply*
will refuse.

**Dirtiness is tracked changes only, and untracked files are counted but never a
refusal.** `dirty` deliberately means what `git describe --dirty` means, so the word says
the same thing here as it does in this build's own version string. `git pull --ff-only`
only fails on an untracked file it would actually have to overwrite, and refusing on any
untracked file at all would make the update unusable on a machine with a stray note in the
tree — if it does fail for that reason, git says so in the console.

**On a checkout the counts are never cached, and that asymmetry is the point.** The state
file (`logs/update_state.json`) holds only `checked_at` — when we last *fetched* — and
`announced`. The behind/ahead numbers are read out of `.git` every single time, because a
42 ms local command cannot go stale and a cached copy could disagree with the repository.
So a restart, a tray click or a menu opening gets the current truth for free, and only the
network half is on a four-hour clock; a tick *inside* the window still re-reads the counts,
which is how a pull done by hand shows up within ten minutes rather than four hours. The
API fallback still caches the tag, because there the answer genuinely lives on the other
side of the network — and it is **re-judged against the current build** rather than stored
as a verdict, since what a remembered tag means changes the moment this checkout moves past
it.

`announced` is the **upstream commit** on the git path (the tag on the API path), so three
new commits announce once, five newer ones announce again, and a pull takes `behind` to
zero, which ends the question rather than resetting it. `announce_key()` falls back to
`origin/main~3` when `rev-parse --short` failed, so a failed second subprocess costs the
precision and not the feature.

**Nothing on the checking side raises.** A missing git, an offline machine, a proxy eating
the connection, a rate limit, a corrupted `.git`, a repository with no releases: all of
them are one `log.info` and a `Status` reading `unknown` or the last-known counts. A failed
fetch does not erase anything — the counts are still read from whatever the previous
successful fetch left in `refs/remotes/`, so an offline machine keeps the badge it earned
and only the clock moves.

**Two settings keys, in a group of their own** (`settings._UPDATE_KEYS`: `update_check`,
`update_check_hours`), kept apart from `_ASR_KEYS` for the same reason `_CAPTURE_KEYS`,
`_MODEL_KEYS` and `_LLM_KEYS` are: neither reaches `Engine.transcribe()` or the keyboard
hook. `update_check` is the only **boolean** in that file, which is why it needed an
accessor of its own (`settings._effective_bool`), and why it is strictly a JSON
`true`/`false`: every non-empty string is truthy in Python, so accepting `"false"` — the
most likely way to hand-edit this wrongly — would do the exact opposite of what was meant.
Both are read fresh on every watchdog tick, so switching the check off stops the next fetch
without a restart.

**The thread is a fourth daemon of the same shape as the three tickers, and the reason it
is a thread of its own is one step stronger than theirs: it does network I/O.** Neither
thread that could otherwise have carried it can afford that — the keyboard hook's thread
has Windows' 300 ms `LowLevelHooksTimeout` over it, and the worker thread is the one a
dictation queues behind. `_UpdateWatcher` publishes an immutable `updater.Status` through
one callback and asks a second whether a banner may go up; it decides nothing about the UI.
Its first act is the no-network publish; then it sleeps `UPDATE_FIRST_CHECK_SEC` (15 s) so
that the seconds in which the hook is installed, the model is mapped and the tray icon
appears belong entirely to those; then it ticks every `UPDATE_CHECK_TICK_SEC` (10 minutes)
and asks `is_due`. The tick is coarse for the same reason `_IdleUnloader`'s 30 s tick is
coarse against fifteen minutes: the thing being measured is hours. A tick that raises is
logged and the loop continues — a dead watchdog costs the badge forever, a tick that failed
once costs nothing.

**Four indications, and each one had a decision in it.**

* **The tray icon gets a third variant.** `tools/make_icon.py` writes
  `pushtotalk-update.ico` as well: the same microphone with a green disc in the upper-right
  corner, the one part of the glyph the microphone does not reach. Green rather than
  another blue, because at 16x16 the badge is about six pixels across and hue is all that
  is left to tell it apart from the thing it sits on. A gap is knocked out of the glyph
  around the badge *before* the 4x downsample, or the two merge and it reads as a bulge on
  the cradle rather than as a separate mark. The compositing is straight-alpha source-over
  done by hand, because the ICO payload is straight BGRA and premultiplying here would
  show as a dark halo. **A missing badge file falls back to `ICON_IDLE`, not to the stock
  Windows icon** — `Tray._load_icon` grew a `fallback` argument for exactly this: the tray
  is the only always-visible sign the app is alive, so an unbuilt badge must cost the
  badge, never the microphone. **Recording wins over the badge** (`Tray._icon_key`): the
  red microphone answers "is it listening to me right now", which is the question being
  asked while the key is held, and news about a commit four hours old can wait the few
  seconds.
* **The tooltip carries it as a suffix**, `PushToTalk — idle — 3 commits behind
  origin/main`, never as a replacement: the state is what someone hovering the icon
  mid-dictation is looking for, and Windows gives the tooltip 127 characters.
  `Tray.set_update` touches the **icon only** and leaves the text to `set_status`, because
  it runs on the watchdog's thread, which does not know what the app is currently doing;
  `App._publish_update` then rewrites the tooltip from the state it remembers — except
  while a recording is running, where `_TrayTicker` owns the tooltip and rewrites it every
  second anyway. `set_update` is also a no-op when the flag has not changed, so a check
  every four hours that finds the same answer never talks to explorer at all.
* **The tray menu line had to make `MenuItem.enabled` a callable too.** The menu is built
  once and shown for the life of the app — the same constraint that made `label` a callable
  for the build/uptime line (see the version decision above) — and this line has to
  *become clickable* when an answer arrives that did not exist when the menu was built. So
  `enabled: bool | Callable[[], bool]`, resolved by `is_enabled()` exactly the way `text()`
  resolves the label, and degrading to **disabled** if it raises: an item whose own
  precondition could not be evaluated must not be clickable. It sits directly under the
  build line, because it answers the next question about the same subject. With no news it
  is a greyed `No new version`; with news, `Update — 3 commits behind origin/main`,
  clickable. Verified on a real Win32 menu rather than only against the test stubs — built
  through the real `CreatePopupMenu`/`AppendMenuW` and read back with `GetMenuStringW` +
  `GetMenuState`. `TrackPopupMenu` itself is the one call that could not be driven here,
  because it needs `SetForegroundWindow` to succeed and a background console process cannot
  make that happen.
* **One OSD banner per newly-discovered commit.** Not `error=True`: the red banner was
  measured into being loud for *failures* (see the alert decision above), and a newer
  commit existing is not one — spending the loudest thing on screen on it would make it
  mean less the next time capture dies. `cfg.UPDATE_BANNER_MS` is 6 s, between an ordinary
  status line and `NOTHING_HEARD_MS`. It is refused outright while `_recording` or `_busy`
  is set: the OSD during those seconds is the recording line, the progress bar and the
  paste result, and none of them may be displaced by news that will still be true in ten
  minutes. A refused banner is **not** recorded as announced, and the watchdog re-offers
  the same status on its next tick, so a deferral costs ten minutes rather than four hours.
  "Once per version" lives in the state file rather than in a flag on the `App`, so the
  same commit does not announce itself again at every startup — and the initial publish
  deliberately does not announce at all, because nothing was discovered there.

### The Update action: `git pull --ff-only` + `uv sync` + restart, in a separate process (2026-09-07)
The owner's ask and their own prescription: *"я хочу кнопку обновить прямо из приложения,
то есть там где вот кликаю на правую кнопку мыши на контекст"*, updating by `git pull
--ff-only` + `uv sync` + restart. `updater.apply()` and `ptt update --apply` are that;
the tray line's click is what starts it.

**It has to be a separate process, and that is mechanical rather than stylistic.** The
running instance cannot update itself: `service.stop()` is about to end it, and `uv sync`
may have to replace files inside `.venv` that a live PushToTalk holds open — the
interpreter, `python313.dll`, every loaded `.pyd`. So `App._show_update` spawns and returns
to its action loop; a Windows child outlives its parent and nothing here is in a job
object, so the updater survives the stop it performs.

**And the spawned process runs the *base* interpreter, not the venv's.** `service.base_python()`
returns `sys.base_prefix / "python.exe"` — the uv-managed CPython the venv was created
from, `...\uv\python\cpython-3.13-windows-x86_64-none\python.exe` here — which holds
nothing in `.venv` at all, so `uv sync` is never asked to replace a file its own
interpreter has open. That works because the update path needs **no third-party package**:
`pushtotalk.cli`, `config`, `settings`, `version` and `updater` are standard library only,
and `python -m pushtotalk` with the project root as the cwd finds the package there.
Verified by running that interpreter and importing both modules, not assumed. It falls
back to `sys.executable` if there is no base interpreter to find.

**The refusals are the feature, and they are worked out *before* anything is stopped.**
`updater.blockers()` returns every reason in plain words — no `.git`, git could not read
the checkout, detached HEAD, no upstream, diverged, a dirty tree, and `uv` not on `PATH` —
and `apply()` returns without touching a thing if there are any. Two details:

* **All of them, not the first.** A tree that is both dirty and diverged has two problems,
  and the person is going to meet the second one the moment they fix the first.
* **The `uv` check is in `blockers()` rather than discovered later**, because `apply()`
  stops the running instance *before* it pulls, and a missing `uv` found after that point
  would leave the machine with a half-updated checkout and no dictation. Everything
  knowable in advance is asked in advance.

**A dirty tree is the common case on the owner's own machine, so the refusal is a sentence
and not a failed merge.** `the working tree has uncommitted changes -- commit or stash them
first`. And the refusal is computed **in the app's own process**, on the worker thread, at
the cost of one 42 ms `git status` — *not* by spawning a console that then refuses, which
would be a window appearing and closing for the most likely outcome of a click. Only a
state that can actually proceed gets a spawn. There is a test per refusal reason asserting
that `stop()` was never called and nothing ran.

**Order, and why it is this order:** read the state and refuse → nothing to pull is
**`ok=True`**, not a failure (`git pull` would print "Already up to date" and a restart for
nothing is worse than no restart) → stop the instance *if one was running*, remembering
that it was, because a machine where the app was not running must not have it started by an
update → `git pull --ff-only`, never a merge → `uv sync`, after the pull because that is
where the new lockfile came from → start it again. A **stop that fails aborts before the
pull**: pulling underneath a live process is the state this whole dance exists to avoid.
A pull or sync that fails still **starts the app again**, because leaving the owner with no
dictation is worse than leaving them on a checkout that at least runs, and the failure is
on screen and in the log either way.

**Never over a dictation.** `App._show_update` refuses while `_recording` or `_busy` is set
and says so, rather than queueing — queueing would mean the app vanishing some seconds
later for a reason the person had stopped connecting to their click. Note the one gap,
stated rather than papered over: `ptt update --apply` **typed into a console** cannot see
those flags (there is no IPC for them and inventing one for this is not worth it), and
`service.stop()` goes through the app's own shutdown, which aborts a recording in progress.
That path is a deliberate human action; the tray path, which is the one that exists for
convenience, has the guard.

**The update process shows a real console window, and that is a documented exception to
the stray-console work above rather than a regression of it.** `service.CREATE_NEW_CONSOLE`,
asked for by name. The argument: this is a rare, user-initiated, multi-minute operation
whose output belongs to third-party tools — there is no OSD line that can carry `uv sync`
resolving two hundred packages, and the app that would have shown one is about to be
stopped. So the console is where progress and failure are visible. `_stream` runs each
command with `stderr` folded into `stdout` and reports **line by line as it arrives**,
because a console that shows nothing for two minutes and then everything at once is the
console this exists to avoid. There is deliberately **no timeout** on those two steps:
`uv sync` on a cold cache pulls ~2 GB of CUDA wheels, so any wall-clock ceiling would be a
guess that breaks a legitimately slow install — and unlike the background fetch, this runs
where a hang is visible and closing the window is the escape. `--pause` (which is what the
tray spawn passes, a flag rather than a heuristic, the same argument `run --hide-console`
made) keeps the window up afterwards: on **failure** it waits for Enter, because a failure
nobody saw is exactly what the console is for; on success it lingers
`UPDATE_CONSOLE_LINGER_SEC` (6 s) so "restarted" can be read.

**Everything printed also goes to `logs/update.log`**, per line rather than buffered to the
end, so a transcript survives a process that dies inside `uv sync`. A **file of its own,
not `pushtotalk.log`**, and the reason is mechanical: the update runs in a second process
while the instance that owns `pushtotalk.log`'s `RotatingFileHandler` is still alive, and
two processes on one rotating file means a rename that fails when the other holds the
handle — and the moment they overlap is exactly the beginning of an update. It is also the
one file worth handing over whole when an update goes wrong. Plain append, no rotation: a
few KB per update, a few updates a month.

**An install with no `.git` gets a browser instead** — the owner's own call, *"если .git
нет — просто открывает страницу релиза"*. `os.startfile(updater.releases_page())`, no new
import, and a failure to open is logged rather than raised out of the worker thread's
action loop. A real self-update for such an install (download, verify, replace files that
are in use) is BACKLOG item 26 and is deliberately not attempted here.

**`ptt update` with no flags checks and says how to apply**, rather than acquiring the
meaning "install it": `--check` was spelled out as a flag in the first version precisely so
that `--apply` could join it without the command's meaning changing underneath anyone.
`--check` **exits 0 for every answer** — up to date, behind, ahead, diverged, unreachable
are five answers, not one answer and four errors, and a non-zero exit would report a
development machine's own normal state as a failure. `--apply` is the opposite rule and
exits **non-zero when it refuses**, because a refusal is the answer to an action somebody
asked for and a caller has to be able to tell. Typing either asks git even when
`update_check` is false: the setting governs the *background* watchdog, and refusing an
explicit request would be answering a question nobody asked.

**After a successful update the restarted instance is a different build, and `ptt status`
already says so** — its `this checkout:` / `running build:` pair exists for exactly this,
and it reads correctly across an update because `service.instance_build()` asks the running
window rather than the checkout.

**What is deliberately not built.** A chooser tab for the two settings (they are
`settings.json`-only, like `hotwords`); an `update_check` line in `ptt doctor` (doctor
decides whether something is *wrong*, and not having checked yet is not); any notification
API beyond the OSD (`Shell_NotifyIcon`'s balloon tips would be a new Win32 surface for
something the badge and one banner already say); live rebinding of anything; and a
self-update for the no-`.git` install (BACKLOG item 26).

**What is verified and what is not.** The read-only half was run for real on this checkout:
`ptt update --check` does a live `git fetch` and reports `0 behind, 0 ahead` /
`current: up to date with origin/main (with local edits)` in **1.09 s**, with no API call.
The counting, every verdict and every refusal were driven against **real git** in a
throwaway clone (behind, behind+dirty, untracked-only, ahead, diverged, detached,
no-upstream, no-`.git`), cross-checked against `git rev-list --left-right --count`, and a
**real `git pull --ff-only`** was streamed through `_stream` there with `uv sync` and
`service` faked. `App._show_update` was driven against the live dirty checkout and produced
the dirty refusal and the two "not while dictating" refusals with nothing spawned. **The
real end-to-end apply — an actual `uv sync` and an actual stop/start of the owner's running
instance — is unverified**, deliberately: running it would have stopped a live instance and
changed a working tree holding three tasks' worth of uncommitted work. **The first real one
failed at the restart, on the one step that gap covered — see the next decision.**

### The restart at the end of an update launched the wrong interpreter (2026-09-07)
The first real `ptt update --apply` the owner ran did everything except come back.
Reported as *"судя по всему само обновление не прошло. Окно закрылось, где были всякие
команды, значка я не вижу"* — and the update had in fact **succeeded**: `logs/update.log`
records the fast-forward `e7d20a7..1a56a53`, eleven files changed, `uv sync` clean, and
then `starting PushToTalk again: the process was launched but never registered its window`.
That log had **not one line** about the attempt. No tray icon, because there was no app.

**`pythonw()` asked `sys.prefix`, and the updater is the one caller for which that is not
this project's venv.** The decision above runs `apply()` on the **base** interpreter on
purpose, so `uv sync` is not replacing files its own interpreter holds open. From there
`Path(sys.prefix) / "Scripts" / "pythonw.exe"` does not exist, so the old second candidate
won: `Path(sys.executable).with_name("pythonw.exe")` — the **base** `pythonw.exe`, which
has none of this project's packages. So the restart launched PushToTalk outside its venv,
where it died on `ModuleNotFoundError: No module named 'av'` importing `archive`.

**Three separate things then conspired to make it leave no evidence at all**, and that is
the part worth remembering:

* The traceback went to `service.start()`'s `stderr=subprocess.DEVNULL`.
* A failed import is a **clean non-zero exit**, not an access violation, so unlike the
  MSVC crash two decisions above there is no `APPCRASH` in the Event Log — checked, the
  Application log has nothing for that minute.
* `setup_logging()` was the first statement of `app.main()`, i.e. **after** every
  module-level import in `app.py`. So the one thing that could have recorded it had not
  been reached.

**Diagnosed by bisecting the interpreter rather than by reading.** A plain stop-then-start
from the venv python succeeds in 0.6 s, so the first suspicion — that `stop()` returns as
soon as the tray *window* is gone while the dying process still holds the single-instance
mutex — was measured and cleared: the window goes at 18 ms, the mutex is free at 114 ms and
the process is gone at 143 ms, against ~400 ms before a new process reaches
`claim_single_instance()`, and interpreter teardown is 25 ms whether or not dearpygui and
sounddevice are loaded. Running the actual failing step, `updater._restart`, from the
**base** interpreter reproduced it exactly — 20.1 s and a failure — and printing
`pythonw()` from both interpreters showed the split outright: the venv's own
`pythonw.exe` from the venv, the uv-managed base one from the base. Launching that second
one by hand printed the `import av` traceback that `start()` had been swallowing. After
the fix the same `_restart` takes **0.6 s** and leaves a running instance.

**The fix is three parts, because the cause and the silence are different bugs.**

* **`pythonw()` asks the project, not the process.** Current environment first *but only
  when `sys.prefix != sys.base_prefix`*, so a developer running out of another venv still
  gets their own; then `service.VENV_DIR` (`PROJECT_ROOT/.venv`, where `uv sync` puts it),
  which is the answer the base interpreter needs; then the interpreter's own sibling,
  which is right for a genuine non-venv install and is now only reached when this project
  has no venv at all. All four callers — `start()`, `autostart_command()`, `status()` and
  `App._spawn_review()` — wanted the venv, so the fix is in the one function.
* **`start()` watches the child, not only the clock.** It keeps the `Popen` and reports
  `pythonw.exe exited with code 1 before registering its window -- it was started from
  <path>`, naming the interpreter and telling the reader to run it by hand if the log is
  empty. **0.21 s instead of 20 s**, measured by pointing it back at the base interpreter.
  Polling the handle is safe because the trampoline `pythonw()` returns *stays alive as
  the parent* of the real interpreter for the app's whole life — confirmed in the process
  tree, and the same fact `App._stop_review_process` already relies on — and the window is
  re-checked once after a signalled poll, so a uv layout whose trampoline exited early
  cannot turn a working start into a reported failure.
* **`setup_logging()` moved into `logsetup.py` so `cli._run` can call it *before*
  importing `app`.** Stdlib plus `config` only, and there are tests pinning that, because
  an import in there that could fail is an import ahead of the log file it exists to open.
  The import of `app` is now inside a `try` that logs the traceback and re-raises.
  Verified against the real failure: the `ModuleNotFoundError` is in `pushtotalk.log` with
  its full traceback. It is idempotent, since `app.main()` still calls it for every other
  way `main()` is reached, and two `RotatingFileHandler`s on one file would double every
  line and give two handlers the same file to rotate.

This is the third time in this file that "the first loader / the current process wins"
has been the bug — after CTranslate2's `cublas64_12.dll` and the MSVC runtime base name.
The general lesson is the same one: **what this process happens to have is not what the
next process needs.**

### ...and the fix could not reach the update that shipped it, so the restart is now its own process (2026-09-09)
The decision above was pulled by the tray's own Update button and the app **still did not
come back** — reported as *"После обновления по кнопке в приложении, опять не
запустилось"*. The update itself
was clean: `logs/update.log` records the fast-forward `1a56a53..9ede206`, 21 files, a
`uv sync` with nothing to do — and then the same
`starting PushToTalk again: the process was launched but never registered its window` as
the time before, with the *new* logging finally putting the cause in `pushtotalk.log`:
`the application could not be imported -- it was started with ...\Python313\pythonw.exe`,
`ModuleNotFoundError: No module named 'av'`.

**The fixed `pythonw()` was on disk and was not the one that ran.** The updater spawned at
13:59:57 and imported `pushtotalk.service` at 13:59:58; `git pull` landed at 13:59:59.
Python binds a module at import, so `_restart` called the **pre-pull** `service.start()`,
whose `pythonw()` still asked `sys.prefix` — and `apply()` deliberately runs under the
*base* interpreter (see `service.base_python`), where `sys.prefix` is
`AppData\Local\Programs\Python\Python313` and there is no `Scripts\pythonw.exe`, so the
second candidate won and started the app outside its venv. Two failures, two different
causes, one gap: **the last step of an update is the one step whose code is guaranteed to
be stale.** Any future change to `service.pythonw`, `service.start` or `_restart` would
have failed the same way on the update that delivered it.

**So `_restart` spawns `python -m pushtotalk start` instead of calling `control.start()`**
(`updater.restart_argv`), through the same `step` runner as the pull and the sync — so the
child's own `started (pid ...)` streams into the console and `logs/update.log` line by
line like everything else. A new process reads the code that was just installed, which is
the entire property being bought; it is not about which interpreter *runs* the restart,
since `service.pythonw()` resolves the app's interpreter from `VENV_DIR` either way.

**`sys.executable`, not the venv's python.** This process is running it, so it is
guaranteed to exist — including after a `uv sync` that failed and left `.venv` in whatever
state it left it in — and `python -m pushtotalk start` needs no third-party package to
reach `service.start()`, the same standard-library-only argument `base_python` already
rests on.

**The fallback is narrow on purpose.** `_stream` answers **-1** when the command could not
be launched at all, and only that falls back to the in-process `control.start()`, so an
update never ends having made no attempt. A start that *ran* and returned any other
non-zero is **not** retried here: the retry would be the older code, which is what the
spawn exists to get away from. The `Service` protocol keeps `start` for that one case —
`is_running` and `stop` run before the pull and are the right copy by definition.

Verified with the interpreter that actually does this on this machine: the base
`Python313\python.exe` running the new code resolves `pythonw()` to
`D:\Git\ptt-whisper\.venv\Scripts\pythonw.exe`, and a real `stop` followed by a real
`...\Python313\python.exe -m pushtotalk start` from the project root exited **0** and left
a running instance. `tests/test_updater.py` carries the bug as a test — the restart must be
a third command, `control.start` must not be called, and `restart_argv()` must be
`sys.executable -m pushtotalk start`.

### A dictation that fails keeps its audio, and a lost CUDA context says so (2026-09-09)
Reported from ordinary use: *"я надиктовал 5 минут назад существенный объём текста, но
после диктовки появилось окно, что не получилось что-то сделать с cuda"* — and the
dictation was nowhere. The owner's facts all checked out, and the reason all three of
them were true at once is that **three separate defects lined up**, each of which alone
would have cost only a little.

**What happened.** The machine slept at 03:07:14 and resumed at 03:07:17, then suspended
and resumed again at 09:08:03 (Kernel-Power 42/107/130 in the System log). The app had
been running since 23:26 the previous night with CUDA long since initialised — it loaded
the model at 23:35 and unloaded it at 01:14. At 09:19:26 the owner pressed F1, spoke for
**57 seconds**, and got

    RuntimeError: CUDA failed with error unknown error

A suspend invalidates every CUDA context in every live process and there is no way back
*in that process*: the context is destroyed, not faulted, and CTranslate2 exposes nothing
that could rebuild it. A new process is fine, which is exactly why `nvidia-smi` showed a
perfectly healthy GPU (1364 MiB used, 0%) minutes later and why nothing looked wrong.

**Defect 1: the audio was thrown away, and that is the expensive one.**
`_transcribe()`'s first statement was `_ensure_model()`, ahead of the raw-capture write —
for no reason beyond the order the two features had been written in. The raw capture is a
copy of bytes already in memory and depends on the model for nothing, so a load that
raised left the function before anything reached the disk: no `dataset/` entry (there is
no transcript to build one from), no raw capture, nothing to re-decode after the restart
that fixed the GPU. **Audio is the only thing on this path that cannot be recomputed**, so
it is now written before anything that can fail.

**And the ring alone is not enough, which is the part that needed a second mechanism.**
`raw_capture_keep` defaults to **2**, and the first thing anybody does when a dictation
fails is dictate it again — two retries and the lost recording has been pruned away by the
attempts to replace it. So a failed dictation is also written to `cfg.FAILED_CAPTURE_DIR`
(`logs/failed_captures/`, `FAILED_CAPTURE_KEEP = 5`), a ring only another failure can
displace. It needs **no new archive code**: `archive.write_raw_capture` already takes the
directory and the depth as arguments, so it is the same tested writer, pruner and WAV
codec pointed somewhere else. Deliberately independent of `raw_capture_keep`, including
when that is 0: what somebody opts out of there is debug data about *successful*
dictations, whose audio is in `dataset/<stem>.mp3` for good anyway — a failed dictation's
audio is here or nowhere. `FAILED_CAPTURE_KEEP = 0` opts out of this one.

`ptt recover` is the other end: it decodes the newest kept capture (or a named stem, or
`--list`s them) with **a fresh engine of its own**. That last part is not laziness — the
failure this exists for is a context destroyed in *another* process, so borrowing a
running instance's model the way the review window does would be asking the one process
that cannot decode anything. It is a console command rather than a place in the review
window because that window browses `dataset/`, and a dictation with no transcript has no
entry there — which is the whole reason its audio needed rescuing.

**Defect 2: the app knew 1.9 seconds in and said nothing for the other 55.** The
key-down load's failure was silent *by documented design*, on the reasoning that
"`_ensure_model` is about to report the same failure where it belongs, and two banners
for one problem is one too many". That reasoning holds only while the load might still
succeed. Here the two banners are not two for one problem — they are **55 seconds apart**,
and the first one is the only one that can stop somebody talking. A failed key-down load
is now a red banner with `timeout_ms=0`, so it stays for the rest of the recording.
Cancelling live mode is the right trade rather than a cost: an elapsed counter over a
dictation that cannot be decoded is the least useful thing that could be on that screen.
The success case stays silent, for the reason it always was.

That banner needed one ordering change to be reliable. `_status()` is an ordinary `show()`
and an ordinary show *cancels live mode*, so with `_begin_model_load()` called before
`_show_recording()` there was a window — narrow, but real — in which a load failing early
had its banner immediately painted over by the recording line. Both calls are
non-blocking state writes plus a `PostMessage`, so `_begin_model_load()` moved *after*
`_show_recording()`: the load loses microseconds of overlap and gains a guaranteed
ordering. **It still reports and never cancels the recording**, the same rule the silence
warning follows — `_ensure_model` retries at key-up and a failure that has cleared
meanwhile still produces the transcript.

**Defect 3: the process stayed indistinguishable from a healthy one.** Tray icon,
tooltip, hotkey — all alive; only dictating into it revealed otherwise, and "idle" (which
`_finish_recording`'s `finally` writes immediately after the failure) is a claim that the
next F1 will work. So `asr.CudaContextLost` exists, `App._cuda_lost` latches it once and
never clears it, and four things change while it is set: `_tooltip` replaces the state
outright (it outranks even the update news), the tray's Restart line reads "Restart
(required — GPU context lost)", `_ensure_model` **raises instead of loading**, and
`_begin_model_load` starts nothing. The latch is one-way because there is no in-process
recovery: every later load fails identically, and rediscovering that costs ~2 s in front
of a dictation plus a banner naming a library error instead of the one action that helps.

**The classification is narrow, and what is kept out of it is the safety property.**
`asr.is_cuda_context_lost` matches the message, because that is all there is — CTranslate2
raises a plain `RuntimeError` with `cudaGetErrorString()` interpolated in and no error code
to switch on. **Only `unknown error` is observed here**; the rest of `_CUDA_CONTEXT_LOST`
is the same class of failure named by CUDA's own taxonomy, included because a machine that
sleeps can produce any of them. Deliberately *not* matched: `out of memory` (transient —
another process freeing VRAM fixes it, so it must stay retryable),
`CUBLAS_STATUS_NOT_SUPPORTED` (the sm_120 int8 gap — a configuration problem a restart
reproduces exactly), and `no CUDA-capable device is detected` (a different sentence to say
to somebody than "it slept"). Each of those would be actively misdiagnosed by the restart
advice a match triggers, and two would have their real fix hidden by it.

`transcribe()` is wrapped as well as `load()`, and not for symmetry: under
`MODEL_POLICY="always"` a model built before the machine slept is still `ready` afterwards,
so there is no load left to fail and the dead context surfaces on the **decode**. The
generator drain is inside that handler rather than after it, because faster-whisper decodes
lazily and the failure lands on the first `generate()` — i.e. while the loop pulls, not at
the call that created it.

**Restarting became reachable without a console.** `service.spawn_restart()` +
`_ACTION_RESTART` + a tray line above Quit — a separate process for the same mechanical
reason `updater.spawn_apply` is one (the first thing `restart()` does is `stop()`, and the
instance cannot wait for its own death and then start a replacement). Unlike the updater it
gets **no** console (one `stop()` and one `start()`, both of which already log) and the
venv's own `pythonw()` rather than the base interpreter, since nothing here touches
`.venv`. It refuses over a dictation exactly as `_show_update` does — **except** when
`_cuda_lost` is latched, where `_busy` is routinely set (the failure surfaces *inside* a
dictation, so the click that follows the banner arrives while the worker is still finishing
that one off) and there is nothing left to protect anyway.

**One small correctness fix came out of testing this.** `_ring_sort_key` now includes the
stem's trailing sequence number. `_parse_timestamp` resolves to whole seconds and threw
`_<seq>` away, so the order of two same-second captures was whatever `glob` returned and
the pruner deleted an arbitrary one of them — and for `FAILED_CAPTURE_DIR` that could be
the file somebody is about to run `ptt recover` on. The sequence number exists for exactly
this (`App._next_seq`). The listing and the pruner now share one key, so they cannot
disagree.

**What was verified for real, and what was not.** The tray menu was read back off the
screen through the live Win32 popup (`MN_GETHMENU` + `GetMenuStringW`, the technique the
version work already used): nine items, `Restart` at position 7, enabled, above `Quit`.
`ptt recover` was run against two genuine captures from the previous night's dictations
and decoded `ptt_20260909_001433_9` to text **byte-identical to the log line that
dictation produced** — real model load, real GPU. The whole failure path was then driven
through the real `App` with the real recorder and a `model_dir` pointed at an empty
directory: 4.2 s of real microphone audio (rms 0.00625) landed in
`logs/failed_captures/`, the key-down banner went up mid-recording with `timeout=0`, the
final banner named the stem and `ptt recover`, no `dataset/` entry was written, and
`_cuda_lost` correctly stayed unlatched — that failure is a missing `model.bin`, not a
dead context. **Not verified:** the resume-induced failure itself, which needs the machine
to sleep; and the clipboard half of `ptt recover`, because this session's tooling is
denied both `OpenClipboard` and `SendInput` (GLE 5), so what got exercised there was the
degradation path rather than the success one.

**Two flaws were found by running it rather than by reading it**, which is the argument
for having run it. `ptt recover` printed the transcript before copying it, and `print()`
of a Russian transcript raised `UnicodeEncodeError` on a cp1252 stdout — taking the whole
command down *after* a successful 3 GB model load and decode, with the words in memory and
nowhere to go. The clipboard now comes first (it is the half that carries the text exactly)
and `_print_text` degrades to replacement characters instead of raising. And the failure
banner said "run `ptt recover` after the restart" for every failure, which tells somebody
whose `model_dir` is merely wrong to restart for nothing; the restart advice belongs only
to the lost-context message, which already carries it.

### The decodes table is in time order, and the review window logs somewhere (2026-09-10)
Reported as *"я как-то сломал review mode"*: a 3.7 s dictation came out in English, and
after seven Runs on it -- *"в какой-то момент у меня просто встали записи. Сейчас я вижу
только восьмую запись пустую ... Но я видел их точно много."* Nothing was broken in the
archive. `dataset/ptt_20260910_172805_35.json` holds all eight decodes, read back and
rendered through this window's own pure functions to reproduce exactly what was on
screen. What was wrong was where the window looked.

**Storage order is not screen order, and `_poll_run` read it as though it were.** A
record groups its decodes by (preset, settings) and folds a repeat into the run it
belongs to (schema 2 -- see the archiving decision above), so an attempt under settings
already on file lands in the **middle** of `archive.iter_decodes()`. That recording's
runs, in the order the file holds them: batched (the live decode), batched from the raw
source, sequential (3 attempts), sequential + `multilingual=False` (2), and
`vad_filter=False` (1 attempt, which produced **no text at all**). So the flat list's
last element was the empty `vad_filter=False` decode, and each of the three Runs after it
folded into an earlier run:

    #1 17:28:06  #2 17:28:24  #3 17:28:31  #4 17:28:54  #5 17:29:13  #6 17:28:42  #7 17:28:52  #8 17:28:49 (empty)

`_poll_run` did `self._right = decode_label(len(self._decodes) - 1, self._decodes[-1])`,
so all three of those Runs pointed the right pane at **decode #8, the empty one** --
"восьмую запись пустую" -- and the status line said `#8 (21 chars)`, contradicting
itself. From the outside that is indistinguishable from Run having stopped working.

**Two fixes, and they are deliberately separate.**

* **`in_time_order`** is what the window shows: a stable sort on `at`, so the newest
  attempt is last and the `#` column reads as the log of attempts the repair bench
  actually is. Grouping stays a decision about the *file* -- it is what stops eight
  repeats writing the same fourteen-key settings dict eight times -- and
  `archive.iter_decodes`'s own docstring already said to sort on `at` when chronological
  order across runs is what matters. A decode with no `at` (a migrated record, which has
  exactly one) keeps its place at the front rather than being moved or dropped. One
  consequence worth naming: repeats of one arm are no longer adjacent, which the
  "Settings that differ here" column already distinguishes anyway. The cost is also that
  `_load_decodes`'s own comment -- "a decode label carries its index, so appending never
  invalidates an existing one" -- was **only true in this order**, and is now.
* **`decode_index_at(decodes, run.decode_at)`** is how `_poll_run` finds the row it
  produced: by the microsecond timestamp `make_decode` gave that attempt, which the worker
  stashes on the `_Run` after the append. In time order the newest *is* last, so the sort
  alone would have hidden the symptom -- asking for the decode that was written is what
  makes this correct rather than what makes it happen to work, and it is what puts the
  right number in the status line. It falls back to the last row, since a pane naming
  nothing is worse than one naming something.

**And the review process had been logging into nowhere the entire time.** `ptt review`
never called `setup_logging()` -- `cli._run` does it for the app and `app.main()` covers
every other way `main()` is reached, and this path did neither -- so every line
`review.py` logs was discarded: the resolved overrides, the capture source, which engine
path a Run took, the model load. Those lines were added specifically so that "which
settings did that Run actually use" would never again need the archive JSON read by hand
(see the singleton/shared-model decision above), and they were never reaching a file.
It is why this incident left **not one line anywhere**, and why the diagnosis had to be
made from the app's log plus the record on disk. `setup_logging(path)` takes the file
now, `cfg.REVIEW_LOG_FILE` is `logs/review.log`, and the import of `review` sits inside
the same `try` that logs a traceback which `cli._run` has, for the same reason.

**A file of its own, not `pushtotalk.log`**, and the reason is the mechanical one
`update.log` already has: the review window is a *second* long-lived process running
beside the instance that owns `pushtotalk.log`'s `RotatingFileHandler`, and two processes
rotating one file means a rename that fails while the other holds the handle. Rotating
rather than plain append, unlike `update.log`: a long review session with a sweep in it
is not a few KB.

**What is deliberately not fixed here.** The runs table does not scroll to the row a Run
just added -- the newest is at the bottom now, but the host is a 150 px child window, so
with enough decodes it can still be below the fold. And the English transcript that
started the session is a separate matter: `HOTWORDS` is empty in `config.py` today, so
`INITIAL_PROMPT` is `""` and the setting documented above as *the single most valuable*
is not in effect at all -- on 2.4 s of speech after VAD, that is exactly where it would
have mattered.

**Verified by tests rather than by driving the window** (the owner's own review process
was live at the time, and this session cannot inject input): each half of the fix has a
test that was checked to fail without it -- the three-Run sequence that folds back into
an earlier arm, asserting both that the table is chronological and that the right pane
and the status name the decode just produced.

### Another engine's transcripts are a pane, not decodes; arrow keys page the table (2026-09-11)
The owner's ask, after benchmarking Sber's GigaAM v3 over the whole archive: *"я бы сейчас
хотел вручную в Diff Mode сравнить нашу лучшую транскрипцию, либо Reference, либо
единственную, которая есть, с результатом этой модельки ... для этого мне надо, чтобы по
стрелочке на клавиатуре у меня пролистывались диктовки."* Two halves, and they are
separate mechanisms.

**The foreign transcripts do not go into the archive, and that is the load-bearing
decision.** Folding them in as decodes would have cost nothing in UI code -- the panes,
the runs table, the Ref column and the diff would all have worked untouched. It is
refused because a record's `settings` block is `asr.Engine.effective_options()`, a
*Whisper* decode's options, of which another engine has none: a decode claiming to be one
would mislead every reader of the record (`varying_keys`, the Settings column,
`tools/sweep.py`'s `already_done`), and `VALID_SOURCES` would have to grow a member that
means "not one of ours". The asymmetry that settles it is that writing into hundreds of
the owner's records is not undoable, while deleting a file is.

So `external.py`: one `<source>.jsonl` per engine in `cfg.EXTERNAL_DIR`
(`logs/external/`), one line per recording, `stem` + `text` and an optional decode time.
What that first engine turned out to be good and bad at is [GIGAAM.md](GIGAAM.md).
`logs/` for both of RAW_CAPTURE_DIR's reasons -- `archive.list_entries()` globs
`DATA_DIR` for `ptt_*` and must not meet anything else, and logs/ is gitignored, which is
where transcripts of the owner's voice belong.

**The time is read from `ms`, `infer_ms` *or* `asr_ms`.** Three spellings of one number,
so a benchmark file drops in exactly as its own run wrote it and anything exported from
this project's own records reads too. A conversion step whose only job is renaming a key
is a step that gets skipped.

**Nothing raises**, the same house rule as every other read-a-preference path here: a
missing directory, an unreadable file, a malformed line or a line for a recording that is
not in `dataset/` all mean "this source has nothing for that recording". A file with
nothing usable in it contributes **no source at all**, rather than a label that resolves
to an empty pane -- a pane that is blank for no stateable reason is worse than no pane.

**The label is bracketed (`[gigaam-v3]`) because the combo holds three kinds of entry.**
A decode's label always starts with `#` (which already has its own collision test) and
the two fixed entries are fixed strings, so brackets are what keep a source named
`My text (editable)` from being a third thing with the same name.

**`default_panes` changed, and only when there is something new to show.** Left is the
**reference when one is saved** and the live decode otherwise -- the owner's own "лучшую
транскрипцию, либо Reference, либо единственную, которая есть" -- and right is the first
external source that has this recording. With no sidecar on disk, both halves are exactly
the previous behaviour (live decode against the newest attempt), which has a test of its
own. The panes reset on every selection, so without this the feature would mean setting
two combos per recording, i.e. not a feature.

**The summary line carries both decode times** (`5.68s -> 1.56s`, `ms_text`'s em dash
where there is none). Speed is half of what a comparison against another engine is for,
and the recordings table's ASR column only ever shows that recording's *live* decode --
which is not necessarily either of the two things on screen.

**Up/Down page the table, and the guards are the feature.** `_step_selection` refuses
while a Run is in flight (the reason `_show_newest` refuses: re-selecting pulls the
settings, the panes and the editable text out from under a decode still writing to them),
on the Cleanup tab, and while any text box has the keyboard -- `_typing()` asks
`is_item_focused` of every input including the settings panel's, because Up/Down inside
one of them is a caret move and nothing else can tell the two apart. "Cannot tell"
answers False deliberately: a paging key that never works is a worse failure than one
that occasionally moves a selection, which is one keystroke to put back and writes
nothing. With nothing selected yet, the first arrow selects the newest recording rather
than doing nothing.

**Scrolling the row into view is derived arithmetic, not a measurement.** Dear PyGui has
no "scroll this item into view", so `_scroll_row_into_view` works the row's position out
of the container: content height is `y_scroll_max + visible height`, rows are uniform, so
one row is that over the row count plus the header. Good to a pixel or two, which is all
this needs -- a row already on screen moves the scroll not at all (both branches are
skipped), and one that is not comes just inside the edge.

**What is not verified, and it is the whole on-screen half.** The tests cover every guard
and every pane resolution through the fake dpg, which by this file's rule never creates a
context. Not covered, because it needs a window on the owner's screen: that
`add_key_press_handler` on `mvKey_Up`/`mvKey_Down` fires once per press rather than per
frame (and what holding the key down costs, since each step re-reads one record and
rebuilds the runs table), that `is_item_focused` answers True for a focused multiline
input in dearpygui 2.3.1, and that the derived row height actually keeps the row on
screen. A review window from before this change also has to be ended before any of it can
be seen -- `open_window()` hands over to whatever is already listening on the command
port, so the running process keeps serving the old code until PushToTalk restarts.

### Two recognisers at once: the engine set, the paste engine, and companions (2026-09-13)

The owner's ask, and the first scenario in it: *"Давай создавать архитектуру под
мультимодель. То есть у нас сейчас есть Виспер, есть Сберовская. И сразу давай
закладывать модели-компаньоны ... первый сценарий будет одновременно запуск на cpu
Сберовского и на gpu Виспру."* The section above -- *"Another engine's transcripts are a
pane, not decodes"* -- was the read-only half of this, two days earlier: GigaAM's answers
arrived as a benchmark file and the app knew nothing about them. This is the other half.

**The vocabulary, because three words could each mean all of it** (`engines.py`):

* an **engine** is one recogniser -- a name in `engines.NAMES`, an object with
  `ready`/`load`/`unload`/`transcribe`/`effective_options`, and a `Spec` saying what it
  costs;
* the **engine set** (`asr_engines`) is every engine a dictation is fed to, and they run
  **concurrently** -- that is the entire point;
* the **paste engine** (`paste_engine`) is the one whose transcript reaches the caret.
  Every other engine in the set is a **companion**: its transcript is written into the
  recording's record and shown in the review window's panes, and it touches nothing else.

**The paste engine is a field of its own, on the owner's explicit call** (*"это
настраивается, то есть отдельное поле настройки: что уходит в вставку"*) rather than "the
first engine in the list". Running a second recogniser to look at its answer later is a
much smaller decision than handing it the caret, and one key meaning both would make the
small decision carry the big one. The default set is **Whisper alone** -- a fresh clone
has no GigaAM weights, and a default naming a model that is not installed would turn a
missing file into a failed dictation.

**The headline claim, measured rather than argued** -- on the machine this session ran
on, a 24-core desktop with an **RTX 4060 Ti**, which is not the RTX 5080 most of the
numbers elsewhere in this file were taken on. One `App`, both
models resident, three archived recordings, three rounds, alternating the set:

| recording | whisper only | + gigaam-v3 | delta |
|---|---|---|---|
| 25.8 s | 3.01 s | 3.10 s | **+0.08 s** |
| 62.5 s | 5.88 s | 6.03 s | **+0.15 s** |
| 94.1 s | 26.2-35.0 s | 32.3-36.1 s | *see below* |

The companion is free because it finishes first: on that 62.5 s recording Whisper took
5.7 s on the GPU and GigaAM 1.8 s on the CPU, started at the same moment. The ~0.1 s that
*is* paid is CPU contention with Whisper's own CPU-side work (VAD, the mp3 round trip),
not waiting. **The third row is not a measurement of this feature** and must not be quoted
as one: that recording hits the temperature-fallback degeneration bug (its log shows
`temperature=1.0` and a run of `≫` segments -- see *Known limitations*), and its
whisper-only time varied by **9 seconds** across three identical runs. A delta measured
against a number that moves that much says nothing.

**The threading is the one already here, extended by the smallest thing that works.**
Whisper stays on the **worker thread** -- every `Engine.transcribe()` in this process is
serialised there, against every other dictation and against the review window's borrowed
decodes, so there is exactly one thread making CUDA calls on the resident model. Each
companion gets a thread of its own (`app._CompanionRun`), started in `_transcribe`
**before** the Whisper decode, which is what makes them overlap rather than add up. A
companion never touches the GPU, which is what makes that safe.

`engines.Spec.device` exists to say when that stops being true: two engines on one device
serialise on it and buy nothing. Nothing refuses that combination -- comparing two GPU
models is a legitimate thing to want -- but `settings.set_engine_override` warns,
`ptt doctor` warns, and `ptt engines` prints the device beside each name. It is
unreachable with the two engines this build ships, one `cuda` and one `cpu`, and the test
for it repoints the registry rather than pretending otherwise.

**A companion archives itself, and the hand-off is where the race is.** The companion
usually finishes *before* `archive.store()` has created the record, and whether there will
be a record at all is not known until the primary decode comes back -- a take that turns
out silent is archived nowhere. So the worker tells the run which it was once it knows:
`keep(stem)` or `discard()`. Whichever of the two threads arrives second does the append,
under the run's own lock, so neither waits for the other. `archive.append_companion` is
safe from there: it takes the same cross-process record lock `append_decode` does.

**Nothing a companion does can cost a dictation.** A companion that raises records the
reason as its `error` and is otherwise invisible -- the paste, the primary transcript and
the record are exactly what they would have been with no companion configured. A companion
that cannot even be *constructed* (an engine name from a newer build's settings.json) is
logged and skipped. The single exception is a companion that is also the paste engine,
where `_transcribe` waits for it and reports its failure like any other decode failure.
The mirror case matters as much and is new: **a Whisper failure is only this dictation's
failure when Whisper is the paste engine**, so with a companion in that role a dead CUDA
context costs the comparison and not the words.

**Schema 3: `companions`, a flat list beside `runs`.** The owner's choice of the three
offered. Purely additive -- no existing field changed meaning, and no existing reader of
`runs` had to learn anything -- which is the whole reason it is not `runs` gaining an
`engine` field. Two arguments decided it:

* **A run's `settings` block *is* `asr.Engine.effective_options()`.** Another engine's
  options are a different set of keys entirely, so a run claiming to be one would mislead
  `varying_keys`, the review window's "Settings that differ here" column and
  `tools/sweep.py`'s `already_done`. Each would have needed an engine filter, and each
  forgetting one would be a quiet wrong answer rather than a loud one.
* **The grouping `runs` exists for buys a companion nothing.** It is there so that eight
  repeats of one preset do not write the same fourteen-key dict eight times -- and GigaAM
  has *no decoding parameters at all*. A flat list is the honest shape for something with
  nothing to group by.

This does **not** overturn the decision above it. A transcript *benchmarked* from outside
stays a file in `logs/external/`, because backfilling hundreds of the owner's records is
not undoable. A companion is different in kind: this app produced it, for this dictation,
at the moment the record was created.

**One field beyond the list, and it closes a real inconsistency: `paste_engine` on the
record.** With `asr_engines: ["whisper", "gigaam-v3"]` and `paste_engine: "gigaam-v3"` the
decode in `runs` is Whisper's and the text that reached the caret is a companion's.
Without this field `archive.entry_text` would confidently name the wrong one, and the
review table, the verdict, the run-on flag and `ptt fix` all read through it. `entry_text`
now asks three questions in order: what pasted, then the primary decode, then the newest
companion -- and the third is not a nicety either, it is the only answer on a machine
whose engine set has no Whisper in it, where `runs` is empty by construction
(`archive.store_audio` archives the mp3 and the transcript arrives as the companion).
None means "the primary decode", which is what every record written before this means too.

**Four settings keys in a group of their own** (`settings._ENGINE_KEYS`: `asr_engines`,
`paste_engine`, `gigaam_model_dir`, `gigaam_threads`), on the same argument every group in
that file rests on -- a save call and a hint line should answer one question. Not folded
into `_ASR_KEYS` even though `gigaam_model_dir` rhymes with `model_dir`: every key there is
an argument to *faster-whisper's* `transcribe()` or to the `WhisperModel` constructor, and
none of these four is. `asr_engines` is the only **list** in the file, which is why it
needs an accessor of its own; a list is the honest shape, since order is meaningful (the
first engine is the one the worker thread runs) and a comma-separated string would have
invented a parser for something JSON already has.

Two rules are specific to this group:

* **An unknown engine name is dropped, not fatal.** The likeliest way to meet one is a
  settings.json written by a newer build; losing one engine there is a far better outcome
  than losing the key and falling back to a config.py default this machine may not want.
  If dropping leaves nothing, config.py wins -- an empty set would be a dictation decoded
  by nothing.
* **The pair has to stay consistent, and that is checked on both sides.** On the read
  side a `paste_engine` outside the set degrades to the set's first member and says so;
  on the write side `set_engine_override` refuses the combination outright, and checks
  whichever half was *not* passed against what is already on file. The file is allowed to
  be briefly inconsistent -- both keys can be hand-edited one at a time -- but the app must
  never resolve that silently.

**Restart tiers, and this group adds no new one.** The tab itself is one card per engine since
2026-09-14 -- stripe, checkbox, device/cost pill, blurb, and a "pastes into your text"
marker where the combo used to be, with GigaAM's own two fields inside its card and
hidden when it is not ticked -- over exactly the same `set_engine_override` call and the
same snapshot diffing. `asr_engines`/`paste_engine` are read
fresh by `App._engine_plan()` on every key-down and every dictation, so a change reaches
the next dictation. `gigaam_model_dir`/`gigaam_threads` are read by `gigaam.Engine.load()`,
so they take effect at the next *load* of that model -- the next dictation under
`"cached"`/`"per_dictation"`, a restart under `"always"`, where a companion once loaded is
never dropped. The chooser's hint says exactly that rather than "restart to apply". (Since
2026-09-14 the policy in question is `gigaam_policy`, that engine's own, and its default is
`"always"` -- so a restart is the usual answer here rather than the exception.)

**The key-down load covers the whole set**, for the same arithmetic that put Whisper's
there: a GigaAM load is 1.09-1.11 s against a dictation that is usually longer. Whisper is
skipped outright when it is not in the set -- a machine configured for
`asr_engines: ["gigaam-v3"]` must not pull 3 GB into VRAM for a model nothing will ask.
A companion's load failure is deliberately *quiet* (one log line, no banner), unlike
Whisper's: Whisper's key-down load owns the transcript and its failure means there will not
be one, whereas the decode thread meets the same failure a moment later and records it where
it belongs.

**The idle watchdog had to stop asking Whisper.** `_model_is_idle` read `self._engine.ready`,
which on a GigaAM-only machine is False forever, so nothing would ever be unloaded;
`_any_engine_ready()` spans the set, and `_unload_model` drops the companions too --
a lifetime policy says when a model is in memory *at all*, and ~500 MB of RAM on a machine
that dictates twice a day is the same complaint the policy was built for, only smaller.
An unload landing mid-decode on a companion thread is safe rather than lucky: `unload()`
only drops references, and `gigaam.Engine` passes its sessions and tokenizer *down* into
the decode rather than reading them off `self`, precisely so a decode already holding its
own keeps working to the end.

**The review window shows a companion as a pane, through the machinery `external.py`
already had.** `external.overlay` builds a per-selection view of the file sources plus this
record's own companions -- and it does not let one shadow the other. The collision is real:
`logs/external/gigaam-v3.jsonl` is the benchmark of the very engine that now also runs
beside every dictation, and on a recording covered by both there are two different answers
from one name, decoded from different bytes by different onnxruntime builds. The live one
becomes `[gigaam-v3 (live)]` and both are reachable. A companion with no usable text
contributes no source at all, the same rule a file with no usable line gets: an entry that
resolves to a blank pane is worse than no entry, because the pane cannot say why it is
blank.

**One new dependency, and it is `sentencepiece`.** `onnxruntime` and `pyyaml` were already
in the tree (faster-whisper and ctranslate2 pull them), but all three are now declared
explicitly: relying on a transitive dependency is how a package disappears in somebody
else's release. `pushtotalk.engines` itself imports **nothing** at run time beyond the
standard library -- `settings.py` imports it for `NAMES` and `cli.py` imports `settings`
for every command including `ptt stop`, so a module-level `import numpy` there would put
~150 ms of import in front of commands that never decode anything. There is a subprocess
test for that.

**What was verified for real.** The whole path was driven through the real `App` with a
real 62.5 s archived recording, a scratch `DATA_DIR`/`SETTINGS_FILE` and `paste.deliver`
stubbed, in all four configurations: both engines with Whisper pasting (record holds
Whisper's decode *and* a 524-character GigaAM companion, 1.78 s against Whisper's 5.72 s);
both with GigaAM pasting (`paste_engine` on the record, `entry_text` returns the
companion's text and not the decode's); GigaAM alone (`runs` empty, mp3 archived,
`app._engine.loads == 0` -- no VRAM touched at all); and Whisper alone, which behaves
exactly as it did before any of this. `ptt engines`, `ptt devices`, `ptt doctor` and
`setup._step_engines` were each run. **Not verified:** anything on screen. The chooser's
new "Engines" tab and its install button have tests for their pure helpers only -- this
suite never creates a Dear PyGui context -- and nothing here was driven through a real
window, because that needs the owner's machine and their go-ahead.

### The review window reads a page, backfills the rest, and is told when to look again (2026-09-13)

Reported from ordinary use -- the review window takes too long to open -- with a
hypothesis attached: *"у меня есть предположение, мы просто с диска грузим кучу файлов"*,
and a prescription, lazy loading plus a push from the app when a new dictation lands.
The hypothesis was right about *where* the cost is and wrong about which open it ruins,
which is the interesting part and is why the instrumentation shipped alongside the fix
rather than instead of it.

**Measured first, on this machine's own 561 recordings.** `archive.list_entries` parses
all 9.8 MB of records to answer any question at all: **223 ms warm**, and it is called
by `_reload`, which ran on the **first open and on every single show**. Against that,
`os.scandir` over the same directory with each entry's mtime is **1.2 ms** -- Windows
fills `DirEntry.stat()` in from the directory listing, so the mtimes are free -- and
building the table's 561 rows of nine widgets is 37 ms.

**That is the whole of the per-show cost, and it is a twentieth of the first open.** The
first version of this section said the rest was the process and its imports, on
arithmetic assembled from pieces measured separately with no window on screen. The owner
said plainly that they wait about five seconds for every first open, which did not fit
-- and they were right and the arithmetic was wrong. What the first real measurement
found is the section below: 4 of those 4.7 seconds were two loopback connections to a
port nobody was listening on. Nothing in *this* section is what made a cold open slow.
Do not quote the lazy load as a fix for it.

**The instrumentation is the part that outlives this change**, and it is one line per
operation rather than one per phase (`_Stopwatch`), because the question is always which
phase of the several, and a line that has to be assembled out of six others cannot be
compared with the same line from last time. Real lines, from the run that settled it:

    review window ready 2696 ms after this process was created -- interpreter + imports
      2459ms, dpg context 0ms, index 62ms, build 160ms, first frame 14ms
    review: 569 recordings in D:\...\dataset, 60 read up front -- scan 2ms, order 6ms,
      60 records 49ms, external 4ms
    review: the rest of the archive is in -- 509 recordings in 422 ms

`_process_age_ms` is `GetProcessTimes` on our own pid -- the same call `ptt status` uses
to age a running instance -- because everything before `run()` is otherwise invisible
from inside the process it happened to, and on the open that has to spawn one it is most
of the wait. The table's own draw is logged only past `_SLOW_TABLE_MS` (20 ms): it is
rebuilt on every search keystroke, and a line per keystroke is noise.

**The index is now two-stage, and the split is where F2's own meaning is.** The newest
`REVIEW_FIRST_PAGE` (60) recordings are read before the window is built -- 17 ms -- and
everything older is read on a thread and **appended** to the table as it arrives. F2
exists to reach the dictation that just happened, so the first screenful is both the
cheapest thing to read and the only part anybody looks at while the window comes up.
Measured end to end on the real archive: `_first_load` **30 ms against 223 ms**, and the
remaining 501 records land 196 ms later under a window that is already usable. Setting
`REVIEW_FIRST_PAGE = 0` restores the old read-everything-first behaviour.

**Appended, not repopulated, and that is load-bearing rather than an optimisation.** The
stems are ordered before the thread starts -- the timestamp is in the name, so ordering
costs no file read at all (`archive.stems_newest_first`) -- which means every row the
backfill delivers is strictly older than everything already drawn. So the rows on screen
keep their numbers, their tags, the selection and the scroll position while the archive
fills in underneath them. A rebuild would take all four away, repeatedly, while somebody
was reading.

**And then the archive is not read again unless something moved.** `archive.scan_stems`
is one `os.scandir` returning a signature per stem -- every file belonging to it, with
its size and mtime -- and `_refresh_rows` diffs that against the last one and opens only
the records that actually changed. A show that finds nothing new costs **5.5 ms against
206 ms**, and does not redraw a single row. Two details are deliberate:

* **The signature is every file of the stem, not the record's mtime.** `.fixed.txt` and
  `.rating.txt` are still read as a fallback for migrated recordings, so a signature that
  watched only the record would leave a `ptt fix` invisible to an open window.
* **`force` widens what counts as *changed* and nothing else.** The Rescan button re-reads
  every record -- a signature is a size and an mtime, so a rewrite that changed neither is
  the one thing it cannot see -- but what has *gone* is always asked of the real previous
  scan. Computing it from the forced-empty "previous" made the one path that exists to be
  thorough the only one that could not notice a deletion. Found by re-reading the diff,
  not by the tests, and there is a test now.

**The push is a fifth command on the existing channel, and it says "look again", not
"show yourself".** `reviewipc.COMMANDS` gains `"archived"`; `App._notify_review` sends it
with the stem after the paste, and `review._on_archived` does the same cheap incremental
refresh a show would. What it actually buys is the window that is *open* on another
screen while dictating: it lists the dictation seconds after it was spoken instead of at
the next show. A hidden window would have found it anyway, which is why nothing on either
side has to trust the message beyond "look again now" -- there is no state that can drift
if a push is lost.

Three things about it are refusals rather than features:

* **It never spawns a review process.** Nobody asked for a window, and a machine that has
  not opened one this run must not have one started for it by dictating.
* **It stays silent until a review process has been seen at all** (`App._review_seen`, set
  when one answers a show), rather than opening a socket per dictation to rediscover that
  there is nothing there.
* **It is on a thread of its own.** `send_command` blocks for up to
  `REVIEW_UI_TIMEOUT_SEC`, and the caller is the worker thread -- the one the next
  dictation queues behind and the one `_finish_recording` has to get back to in order to
  unload the model under `per_dictation`. A wedged review process must cost the dictation
  nothing at all.

And on the review side, a push that arrives **during a decode** is deferred rather than
applied (`_rows_stale`, folded in by `_poll_rows` on a later frame): renumbering the rows
under a Run pulls the selection, the panes and the editable text out from under it, which
is exactly why a *show* refuses there too.

**What was verified.** The index measurements were taken against the real 561-recording
archive by driving the real `_Review` directly with no Dear PyGui context, and the whole
path was then run for real on the owner's machine with their go-ahead: a cold `ptt start`
with no review process anywhere, an F2, and both logs captured. That run is what produced
the lines above, and what disproved this section's own first explanation. Still not
verified on screen: that the backfill's rows land correctly in a table somebody is
looking at (the log says 509 arrived in 422 ms; nobody watched them arrive).

### One model-lifetime policy per engine, and why GigaAM's default is "always" (2026-09-14)

Reported from ordinary use: F1 had started opening **Help** while dictating -- *"наверное,
в двух случаях из трёх"* -- and the dictation itself still worked. The decision above --
*"The model loads on key-down, not on key-up"* -- is what made it reachable, and the
decision above that -- *"Two recognisers at once"* -- is what made it happen.

**The mechanism, measured before anything was built.** The hook callback is Python, so
Windows cannot deliver a key event to it until it gets the GIL; a thread holding the GIL
past `LowLevelHooksTimeout` (300 ms, unset on this machine i.e. the default) makes the
system give up and hand the keystroke to the focused window. A probe thread measuring the
largest gap between its own iterations, against each thing `_start_recording` sets going:

| | wall | worst GIL gap |
|---|---|---|
| `gigaam.Engine.load()` on a thread | 1.21 s | **905 ms** (+ a 138 ms block) |
| `asr.Engine.load()` (CTranslate2) on a thread | 2.91 s | 54 ms |
| `gigaam.Engine.transcribe()` on a thread | 0.09 s | 0.3 ms |
| `recorder.start()` / `media.pause()` | 0.02 s | 0.2 / 1.5 ms |

**All of it is one session, the encoder, inside pybind**, and there is no knob: 834 ms at
`ORT_ENABLE_ALL`, 1164 ms at `ORT_DISABLE_ALL`, 637 ms reloading a graph already optimised
and written out with `optimized_model_filepath`. The decoder and joint sessions are 3-5 ms
each. CTranslate2 releases the GIL properly, which is the whole reason `MODEL_POLICY` can
afford to be lazy by default and this one cannot -- and it is why the first suspicion,
eight onnxruntime threads competing for CPU (BACKLOG item 31b's own guess), was wrong: the
*decode* is invisible to the hook and `gigaam_threads` is beside the point.

**Why Help and not a dead hotkey, which is the part that identifies the bug.** The load
starts at key-*down*, after the hook has already swallowed that press. What lands inside
the freeze is the **auto-repeat**, which the hook otherwise swallows (`if repeat: return
1`). `KeyboardDelay=1` is ~500 ms to the first repeat and `KeyboardSpeed=31` is ~32 ms
apart, both read from the registry here, so the 0.15-1.2 s freeze catches the first repeat
and about twenty more -- each reaching the focused window as a plain `WM_KEYDOWN` for
VK_F1. That also explains why the dictation still worked: the freeze is over long before
key-up.

**Why it was most dictations rather than one a session, and this is a second bug.**
`_touch_model()` was only ever called by Whisper's load and decode. On a machine where
Whisper cannot run -- the owner's, after a sleep destroyed its CUDA context -- the single
idle clock stood still at process start, every 30 s watchdog tick read "idle for hours",
and GigaAM was dropped seconds after each dictation and reloaded on the next one. The log
for 00:28-01:01 shows 6 loads across 11 dictations, which is the reported "two out of
three".

**What shipped: `MODEL_POLICY` stopped meaning "the process" and started meaning "one
model".** `gigaam_policy`/`gigaam_idle_min` are a second pair in `settings._MODEL_KEYS`,
taking the same three values and read by the same watchdog, and
`settings.effective_engine_lifetime(name)` is the one place that maps an engine onto its
pair -- so `app.py`, `ptt doctor` and `ptt devices` cannot describe the same machine
differently. There is a test that every member of `engines.NAMES` is in that table, so a
third engine fails the suite and asks for a decision instead of silently inheriting
Whisper's policy, the same guard shape `_MSVC_RUNTIME` already has.

**The default is `"always"`, and unlike every other default in this file that is a
correctness call rather than a preference.** It pays the second once, at startup instead of
at key-down, which is what takes it off the path of a dictation.
`"cached"`/`"per_dictation"` still work and are still right for a machine that wants the
~500 MB back; what they cost is a burst of leaked auto-repeats on the first dictation after
each unload. The real fix -- a hook that does not need the GIL at all -- is BACKLOG item
32, with the options that would work and the two that would not.

**The ordering it was built on does not hold, and the startup second lands behind a live
hook after all (measured 2026-09-21, from an ordinary `ptt start`).** This section used to
claim the ordering was load-bearing: the preload is started *before* `listener.install()`,
the main thread needs the GIL to reach that line, so the load delays the install by its own
duration and there is no hook to time out while it runs. Both halves are wrong, and the
app's own log says so without any instrumentation -- `keyboard hook installed` at
12:49:38.086 against `gigaam-v3 loaded at startup in 1.59 s` at 12:49:39.677. The install
won by 1.5 s.

The timeline, measured headlessly with a GIL probe thread against the same line order
`run()` uses:

| | |
|---|---|
| `Thread.start()` on the loader | 0 ms |
| **the main thread reaches `listener.install()`** | **13 ms** |
| the lazy `import onnxruntime` / `yaml` / `sentencepiece` done | 220 ms |
| `InferenceSession("encoder")` entered | 278 ms |
| the GIL held for 155 ms, then for **603 ms** | 433-1056 ms |
| decoder, joint and tokenizer (3-5 ms each) -- `load()` returns | 1068 ms |

**Everything before the encoder session is Python-level, and Python-level code cannot
block another thread.** The load's first statements are those lazy imports, and CPython
hands the GIL over every `sys.getswitchinterval()` -- 5 ms here -- so the worst gap the
probe saw across that whole phase was 35 ms. The only thing that blocks is the C++ session
construction inside pybind, and it does not begin until ~0.28 s in, by which point the main
thread has been through the tray, the idle watchdog, the review IPC, the update watcher and
the install many times over. There was never a race to win: reaching the install is ~13 ms
of work and the freeze is ~0.27 s away.

**So the exposure `"always"` was supposed to remove is moved rather than removed: one
~0.8 s window per process start, beginning ~0.3 s after startup, with the hook installed
and unable to answer.** That is still far narrower than what it replaced -- once per *run*
rather than once per dictation, at a moment when nobody is normally holding F1, and under
the logon autostart it falls inside logon where nothing is being dictated into. After a
hand-typed `ptt start`, `ptt restart` or the tray's Restart line it is genuinely reachable,
and an F1 pressed in it leaks to the focused window exactly as BACKLOG item 32 describes.

**What would make the original claim true is one line, and it is deliberately not applied
here**: `join()` the loader (or load it on the main thread) before entering
`with listener`. That buys the ordering the comment always assumed, and the argument for it
is the one this section already makes -- a hook that is not installed yet cannot leak
anything. It is not done because the trade has not been measured on the case `"always"`
exists to serve, a logon where the hook should be live as early as possible, and because
replacing one ordering argument with another is a worse answer than item 32's, which makes
the hook immune to whatever any thread does. See BACKLOG item 32.

**Not a group of its own.** They are `_MODEL_KEYS`, not `_ENGINE_KEYS`, even though
`gigaam_policy` rhymes with `gigaam_model_dir`: the question is this group's ("when is a
model in memory"), not that one's ("which recognisers run and where their weights live").
They stay on the chooser's Model tab for the same reason -- a second
`settings.set_model_override()` caller on the Engines tab would split one group across two
Save buttons. What the block's heading has to carry instead is which numbers belong to
which model, since the two answers are now genuinely different.

**Three things fell out of making the decision per engine, and all three were latent
bugs.**

* **Dropping a companion cleared `_model_ready`.** That event is Whisper's own "there is a
  model to decode with", which `_ensure_model` waits on; clearing it because GigaAM went
  was a lie about 3.1 GB still sitting in VRAM. `_unload_engines` clears it only when
  Whisper is what went.
* **The queued unload only re-read the policy, not the whole question.** So an unload
  queued a moment before a key-down ran *between* key-down and key-up -- the worker is idle
  there, the recorder is not -- and dropped a model that key-up immediately reloaded.
  `_unload_model` now re-runs the idle arithmetic and refuses while `_recording`/`_busy`,
  which is the half the clock cannot see (a key-down that finds Whisper already loaded
  never touches its clock).
* **`model_policy = "always"` preloaded Whisper even when Whisper was not in the engine
  set.** A GigaAM-only machine pulled 3.1 GB into VRAM at startup for a model nothing would
  ask -- the rule `_begin_model_load` already followed at key-down, now followed at startup
  too.

**What was verified, and what was not.** All the numbers above were taken headlessly on
this machine against the real models, and the whole per-engine mechanism is covered by
tests through the fake engines (`uv run pytest -m "not integration"` green, 1625 tests).
`ptt engines` and `doctor.check_model` were run for real against the owner's own
settings.json and report GigaAM as `'always'`. **Not verified: the thing the owner will
actually see.** Proving the auto-repeat no longer leaks needs a running instance, a held
F1 and a window with a Help handler, and this session cannot inject input (`SendInput`
answers GLE 5 in the tool sandbox) -- and the currently running instance predates all of
this *and* has a dead CUDA context, so it has to be restarted before any of it is in
force. Nothing on the chooser's Model tab has been on screen either, which is the standing
gap for every Dear PyGui change here.

### "Is a review window running?" is a kernel object, because a closed port takes two seconds to say no (2026-09-14)

The section above measured everything it could reach without putting a window on screen
and concluded the first open was dominated by process startup. The owner did not accept
it -- *"я уверен, что ждал секунд пять... для полного экспириенса тебя надо закрыть
полностью и запустить заново"* -- and they were right. Run for real, from a cold start
with no review process anywhere, the click-to-window path is **4.72 s**, and it decomposes
nothing like the arithmetic said:

| | |
|---|---|
| F2, arming the paste | 24 ms |
| **`App._reach_review`'s probe to REVIEW_UI_PORT** | **2.006 s** |
| spawning the process | 5 ms |
| **the spawned process's own probe to the same port** | **~2.0 s** |
| interpreter + imports | ~0.46 s |
| index (the section above) | 62 ms |
| build | 160 ms |
| first frame | **14 ms** |

**The font atlas theory was wrong too** -- Segoe UI's 0.96 MB and 561 rows cost 160 ms of
`build` and a 14 ms first frame. Nothing in the window is slow.

**What is slow is being told "nobody is listening".** On this machine a TCP connect to a
closed loopback port is **not refused for ~2.01 s**. Measured across four ports (9, 44444,
51974, 51999) and two timeouts: with `timeout=5` and `timeout=10` the answer is
`ConnectionRefusedError` at 2.01-2.03 s every time, so it is a *delayed* refusal rather
than a drop, and the delay is a property of the machine (almost certainly a security
product on the Windows Filtering Platform), not of any timeout this project sets. A
**live** listener accepts in 0-4 ms, which is why every open after the first felt fine
and only the first felt broken.

That answer was being asked for twice per cold open, because two different processes ask
it: `app.py` before deciding to spawn, and the spawned process itself in
`_hand_over_to_running_window` before deciding to build. **Both were designed around
"a refused connection is exactly how this learns there is no review process yet"** -- a
sentence that appears in this file twice and in `reviewipc.py`'s docstring, and that is
true everywhere except here.

**So presence is asked of a named mutex instead** (`winapi.claim_mutex` /
`mutex_exists`, `cfg.REVIEW_MUTEX_NAME`), which is **1.5 us** against 2,010,000 us. Not
a new idea in this project: `app.claim_single_instance` has always done exactly this for
the app itself. The IPC is untouched -- the mutex only gates *whether to open a socket at
all*, and once it says yes the connection is to a live listener and therefore instant.

Why a mutex rather than the window, which `FindWindowW` finds in 2.3 us and which
`review._find_own_window` already looks up:

* **It exists from the first line of the process**, where the window does not exist until
  `_build()` -- about 2.5 s later. A presence test that only works once the window is up
  is blind during precisely the stretch somebody is waiting through, which is the stretch
  this is about. So `open_window()` claims it *before* building anything.
* **No collision with a stale process of another build.** This file already records that
  trap: `FindWindowW` by title returned a review window belonging to an older build, which
  is why `_find_own_window` had to match on pid as well.
* **It survives the window being hidden**, which is that window's normal state.
* **Its lifetime is the OS's.** Windows destroys a named object when the last handle
  closes, so a process that is killed or crashes stops announcing itself with no cleanup
  code and nothing stale left behind -- unlike a pid file. Confirmed on the real thing:
  killing a review process released it immediately.

**`mutex_exists` closes the handle it opens, and that is load-bearing rather than
tidiness.** A prober that kept one would keep the object alive after its owner exited, so
it would answer True forever and no review window could ever be started again. There is a
test that spawns a real child, has it claim a name, and asserts the name is gone once the
child is -- the one shape of test that can catch this.

**A short connect timeout is the second line, not the first** (`REVIEW_CONNECT_TIMEOUT_SEC`,
0.5 s, split from the operation timeouts in `reviewipc._connect`). The mutex leaves exactly
one gap: a process that has claimed it but not yet bound its port, i.e. the ~2.5 s of its
own startup. Without the split, a connect landing in that gap pays the full ~2 s again --
and `try_transcribe` would pay it against `REVIEW_IPC_TIMEOUT_SEC`'s 120 s budget, which
only *looks* like a two-minute hang and is really the same 2 s (the refusal arrives
regardless of the timeout). Connecting and answering are two different questions: a
loopback accept is 0-4 ms whoever is listening, while the answer may legitimately take a
decode.

**A mutex that exists with nothing answering the port now means "hand over" on both
sides**, where it used to mean "build a second window" on one of them. That is strictly
more correct: the state is a process still starting up, and a second window is not the fix
for it. On `app.py`'s side this also replaced the `self._review_proc.poll()` test, which
had a real blind spot -- `_review_proc` is None for a `ptt review` started from a console,
and the mutex is claimed by the process itself regardless of who started it. The same
blind spot is why `_notify_review`'s `_review_seen` bookkeeping is gone: with presence
costing 1.5 us there is nothing left to remember.

**One thing went wrong while building this, and it is worth keeping.** Reordering
`_reach_review` to ask the mutex first made two tests -- which mocked only `send_command`
-- fall through to the real `_spawn_review()`, and a **real review window opened on the
owner's screen mid-test-run**. Exactly what this file's "ask before taking the screen"
rule exists to prevent, and silent, because a spawn that succeeds looks like a test that
passed. `tests/test_app.py` now has an autouse fixture that fails any test which tries to
launch a process whose command line mentions `pushtotalk` or `pythonw`; it deliberately
lets everything else through, because `version.describe()` shells out to git on nearly
every test in that file and a guard nobody can live with is a guard that gets deleted.

**And making it fast is what exposed the next thing: the first window of a run selected
nothing.** Reported straight after -- *"открылось пустое окно ... я ожидал увидеть мою
последнюю диктовку выбранной ... а сейчас как будто бы никакая не выбрана"*. Not caused
by any of this: `_build` had never selected a row, and its own comment said so ("the
build never selects a row, only a show command does"). The assumption underneath was
wrong -- a **spawned** review process never receives a show, because `_reach_review`
sends the command first and spawns only when nothing answers, so the payload goes to a
process that is not listening yet (the same gap BACKLOG item 27 records for the armed
target). So the very first review window of every run came up with no row lit and both
comparison panes empty, and it had done since the window was built this way; it was
simply invisible behind the seconds it used to take to appear. `_select_newest()` is now
called by `_build` as well as by every show -- one method rather than the same two lines
twice, because the two paths have to agree.

**What is verified and what is not.** The delayed refusal, the 1.5 us mutex, the 2.3 us
window lookup and the whole 4.72 s decomposition are measured on this machine. The mutex
itself was exercised end to end -- claimed, seen by another process, and seen to vanish
when its holder was killed. **The fixed path has not been timed on screen**: that needs
the review process from before this change ended and another F2, on the owner's machine
and with their go-ahead. The arithmetic says 4.72 s -> ~0.7 s, and arithmetic assembled
from pieces is exactly what this section exists to warn about.

### One list of answers, and the one you keep is the winner (2026-09-14)

The owner's call, and the sentence that deleted a concept rather than adding one: *"мой
текст вырожденный случай ... я редактирую какой-то из вариантов, и тогда, скорее всего,
это референс, но раз я полез его редактировать, то я определения не буду делать хуже.
Поэтому давай избавимся от устаревшего май текста."* Typing a transcript from nothing
does not happen. Taking the better of two engines' answers and fixing two words in it
does -- which is what every decision above about "My text (editable)" was quietly
assuming it was not.

**Three parallel ideas of "a text for this recording" became one.** The window held a
decodes table, a pane combo with two fixed entries, and an editable buffer with no
provenance at all; choosing between them meant knowing which mechanism held which.
`review.Answer` is the single shape now, and `build_answers` puts every text a recording
has in one list: the engine whose answer was **pasted**, every companion that ran beside
it, every Run made here, whatever a benchmark file in `logs/external/` holds -- and the
**winner**, the one the owner kept. Every row of the table, both panes, the A/B selection
and the diff all read that one list.

**The table is the selector now**, which is a reversal of the 2026-08-25 decision that
made the combos the one mechanism and the decodes table "informational only". That
decision was right about *not having two* and wrong about which one to keep: the combos
could name entries the table had no rows for, so the two could never be read as one
thing. A and B are two cells on the row itself, the combos survive as the keyboard's way
to the same state (and as the label of what a pane is showing), and `_on_ab_clicked`
swaps the sides rather than letting both name one answer -- "both sides" is a state you
could only ask for from here by accident.

**The winner is the record's existing `correction` field.** No second store, no rename:
it is what `ptt fix` writes and what `archive.verdict` reads, and `confirm_correct` /
`write_correction` are still the only two functions that put text in it. What is new is
schema **4**'s one additive key, `winner_from` -- `{"kind": "decode", "at": ...}` or
`{"kind": "companion", "engine": ..., "at": ...}` -- naming *which answer* the text was
taken from. That is the one thing the field genuinely could not answer, written down as
BACKLOG item 28 at the time rather than patched over.

**What is deliberately not stored is how much was edited.** Both texts are already on
file -- the origin answer and the winner -- so the counts are a pure function of two
strings, recomputed on read by `textdiff.edit_counts`. A number written down beside two
strings can disagree with them; a derived one cannot. It also makes the whole feature
additive: one pointer, and nothing to migrate.

**The counting rule is the owner's**, and its shape is the interesting part: *"отдельно,
наверное, стоит считать удаление, добавление и смену. Но я думаю, справедливее по словам
делать."* So: **words**, not characters, and three kinds kept apart -- added, removed and
**changed**, where a word swapped for another is one *change* rather than a removal plus
an addition. `difflib`'s opcodes give that split for free over the tokenizer `word_diff`
already uses: `replace` pairs off `min(len(before), len(after))` as changed and the
surplus on whichever side is longer as the other two. Punctuation is tallied **apart from
words**, because losing a full stop is this project's own signature failure (see *Known
limitations*) and folding it into "changed words" would hide exactly what the window
exists to surface.

Three things about it were measured rather than designed, and two are worth knowing before
touching it:

* **`delete` and `insert` need no branch at all** -- one side of the pair is empty, so the
  same three lines that handle `replace` give exactly `removed` or `added`.
* **Within one opcode, added and removed can never both be non-zero**, so a line reading
  `+1 −1` can only come from two separate opcodes.
* **A shared word at either end silently keeps tokens out of the arithmetic**:
  `"два слова" -> "три разных слова"` is 1 changed + 1 added, not 2 + 1, because `слова`
  is `equal`. The first draft of that docstring asserted the wrong number and was
  corrected by running it.

**Two real bugs were found by porting the tests, not by reading the code**, which is the
argument for having ported them rather than rewriting them:

* **Every Whisper decode was being filed as a companion.** `archive.winner_origin`
  decides which of the two kinds it is writing from *whether it was given an engine
  name* -- its own docstring says a decode must be recorded without one -- and every
  decode `Answer` carries `engine="whisper"` because that is true and useful everywhere
  else on screen. Handing it over meant `resolve_winner_origin` went looking in
  `companions`, found nothing, and the winner's row said "taken from an answer no longer
  on file" about an answer sitting two rows above it. The common case -- take a Run's
  output, edit two words, keep it -- wrote provenance the very next repaint could not
  read. `review.answer_provenance` is now the one place that decides, and it passes the
  engine only for a companion.
* **`default_panes` stopped finding the other engine exactly when something had been
  kept.** The winner has no engine of its own, so "the first answer from a different
  engine" matched the first answer of *any* engine -- the pasted one. The comparison the
  multi-engine set exists to make was silently unavailable in the one case where the owner
  had already decided. The rule measures against the engine that **pasted** now, not
  against the left pane's own.

**Colour is the engine and never means anything else** -- whisper indigo `#8F9BF5`,
gigaam-v3 teal `#62C8B8`, the winner gold, an engine this build does not know neutral
grey. Two hues rather than two blues because the mark is a 3 px stripe and hue is all
there is to tell them apart while reading a diff between them; an unknown name (a
settings.json from a newer build, which `settings.effective_engines` drops rather than
fails on) has to read as "no colour for this" rather than borrow another engine's. The
recordings list carries one letter per engine that answered, bright for the one that
pasted and dim for one that ran beside it, which answers the question that decides whether
a recording is worth opening at all: *is there a second answer to look at?*

**Run takes an engine now**, which is capability rather than layout: the combo beside it
offers every name in `engines.NAMES`, and a non-Whisper run files its answer as a
**companion** with `source="review"` rather than as a decode -- a run's `settings` block
*is* faster-whisper's options and another engine has none, the same argument that made
`companions` a flat list beside `runs` in schema 3. Two consequences:

* **`build_answers` shows every companion attempt, not the newest per engine.** That
  distinction only started mattering here: a second GigaAM attempt would otherwise have
  replaced the first on screen while both sat in the record, which is the shape of the
  2026-09-10 bug one layer along. Keys are `[gigaam-v3]`, `[gigaam-v3 #2]`, ... in append
  order, which never reorders.
* **The review process loads its own copy of that engine**, unlike Whisper, whose 3 GB in
  VRAM is the whole reason `reviewipc` exists. GigaAM is ~500 MB of CPU RAM, and a second
  copy is cheaper than a second IPC surface.

**Cleanup can keep its result now**, where before the only way out of that tab was the
clipboard. It writes with **no origin**: a language model's rewrite is not one of the
answers in the record, and pointing `winner_from` at one would claim it was. The tab also
says which dictation and which answer its Source box is a copy of -- and takes the text
from the **right pane** rather than the recording's own transcript, because which answer
is worth cleaning is a choice the panes have already made.

**A test-isolation bug was found on the way and is worth remembering.** Three
`tests/test_app.py` tests did not repoint `cfg.SETTINGS_FILE`, so they read *this*
machine's real `settings.json` -- where `paste_engine` is `"gigaam-v3"` -- and took a
companion's answer as the pasted text for a companion that never ran, reporting "Nothing
heard" for a dictation they had just fed real audio to. Green on a fresh clone and red on
the machine this project is written on, which is the worst possible way round. That file
now has an autouse fixture pointing the setting at a path that does not exist.

**The layout is two columns, and it was built from screenshots rather than from the
tests.** The first version of this section ended "nothing has been on screen", and the
owner's answer was to have the window opened and photographed -- *"тебе надо самому
открыть окно ... и увидеть, что оно выглядит не так"* -- and then, seeing it, *"нужно не
доделывать, а переделывать"*. It was rebuilt: a fixed-width rail of dictations on the
left, everything about the selected one on the right. The rail is one two-line row per
recording -- time, length, flag, winner badge, engine letters, and a preview underneath
-- and the right column is a header line, the answers table, the summary, the panes, the
action bar and one sentence saying which engines ran. The nine-column table this replaced
put Date, Verdict, Rating, Chars, Duration, ASR and Flag on every row of a list nobody
reads them from; four of those are in the header now, where they describe the one
recording being worked on, and the rest are gone.

**One Apply button, not one per pane** -- a reversal of the 2026-09-07 call above
(*"кнопка рядом с правой панелью"*), and for the reason that call itself gave. Its
argument was that a pane's meaning came from a combo, so *which* pane was being applied
was the whole question. A and B are on the rows now and on the button's own label
(`Apply B -> window`), so the question is answered before it is asked, and a second button
would be a second mechanism for one choice -- which is what this whole layout argues
against. `_refresh_apply` therefore decides on B alone.

**One Notes column, not three.** Kept, the settings that differ and the run-on flag were
a column each, all three empty on most rows; that width is what made the old table too
wide to sit beside anything. `note_text` is the one function that fills the cell. Two of
the three are **joined rather than ranked**, which is a correction made after reading a
real row: the setting is what a row *is* in a sweep and the flag is how its text turned
out, and ranking them meant the one decode that came back unpunctuated was also the one
row that would not say which arm produced it. "Kept" still wins alone, because it is about
the winner and not about that row.

**Five things were wrong in ways only a screenshot could show, and the tests were green
for all five.** This is the argument for the loop -- launch, capture, zoom, fix -- rather
than for more tests:

* **The block glyph `U+258C` (the stripe) drew as the missing-glyph diamond.** Segoe UI
  has it; **Dear PyGui's font atlas does not** -- 2.x builds its ranges from the font and
  does not reach Block Elements. This file previously asserted the opposite as a layout
  claim to be checked, and it was wrong. `STRIPE` is `"|"` now, the same character
  `micui._STRIPE_GLYPH` independently arrived at for the engine cards.
* **The selected row in the rail was invisible.** An explicit `width=` on the selectable
  beat `span_columns`, so the highlight was a box around the time rather than the row --
  and the list is paged with the arrow keys, where "nothing is selected" is a much worse
  reading than a wrong row. Fixed by dropping the width and binding a theme whose
  `mvThemeCol_Header` is a real blue rather than a few values off the row background.
* **Every long line in both comparison panes was clipped at the right edge.**
  `_pane_width_chars` asked the pane how wide it was; the answer is **0 for the whole of
  the first render**, because the panes are filled from `_build`, before Dear PyGui has
  laid anything out, and nothing refilled them afterwards. So it fell back to a flat 150
  characters, a third wider than the pane, and the last words of every wrapped line were
  drawn outside it. The width is derived from the viewport in `_relayout` now -- the same
  arithmetic that already gave the panes their height -- and a resize rewraps them.
  `_DIFF_PX_PER_CHAR` was re-measured off the screenshot while fixing it: 48 characters of
  ordinary Russian occupy 410 px in Segoe UI at 16 px x 1.5 DPI scale, i.e. **5.7 px per
  character per scale unit**, against the 7.8 that had been assumed.
* **The count of dictations froze at 60**, the first page, because only `_first_load` set
  it and the backfill that delivers the other five hundred did not.
* **The reason Apply was disabled ran off the right edge of the window.** It is a
  sentence, and it was on the button row; it has a wrapped line of its own now.

**What is verified and what is not.** `uv run pytest -m "not integration"` is green at
**1768 tests**, and the parts that carry a real risk are pinned by tests that were checked
to fail without them: the provenance round trip for both kinds, the winner's counts moving
with the buffer, "Apply never records a decision", the answers table in time order, and
the suite's own three previously-machine-dependent failures. The layout claims above are
verified **on screen**, on the owner's machine and with their go-ahead, by capturing the
real window (`BitBlt` off the desktop -- `PrintWindow` gives a black client area for a
swap chain, which is what Dear PyGui draws through). Still not verified: the Cleanup tab,
which has not been opened since any of this, and that holding an arrow key pages the rail
at a sane rate now that each step repaints a wider right-hand column. And a review process
running from before a change has to be ended before any of it can be seen, because
`open_window()` hands over to whatever already holds the mutex and that one keeps serving
the old code until PushToTalk restarts.

### Space while holding F1 latches the recording; Esc or F1 ends it (2026-10-12)

The owner's ask: occasionally a dictation is long enough that holding the key through it
is the problem. Of the options offered (double-tap, a separate chord, latch-while-held, a
tray item) the owner picked **latch-while-held**, with **Esc** to stop -- and the dictation
key itself as a second way out. Two decisions are in that shape:

* **Latching is decided mid-recording, not up front.** You start the way you always do
  and only commit when it turns out to be long, so nothing is lost and there is no new
  gesture to start with. A double-tap would also have needed the first tap's release held
  back for a few hundred ms to see whether a second one follows.
* **Space and Esc are swallowed only in the state that gives them a meaning**: Space only
  while F1 is held, Esc only while a latched recording runs. Everywhere else they reach
  the focused window untouched, which is what makes binding two keys this common
  affordable at all. `cfg.HOTKEY_LATCH`/`HOTKEY_LATCH_STOP`, config.py only (not
  settings.json -- the owner has not asked to rebind them); `""` turns the latch off.

**The hook owns the keys, the app owns whether a recording is latched.** The decision about
each key event has to be made inside the callback -- a swallowed key cannot be un-swallowed
later -- so `HookListener._latch_event` is a small state machine on three bools, run before
`_classify`. It reports `LATCH` and `LATCH_STOP`, swallows Space's auto-repeat and release
(otherwise a held Space types spaces into the very window being dictated into), swallows the
F1 release that follows a latch, and swallows the release *and* auto-repeat of an F1 press
that only stopped one. The app side is three handlers on the worker thread. The one
interaction between the two halves that matters: **a latch that lands on no recording is
handed back** (`App._latch_recording` -> `listener.unlatch()`). That happens when the
F1 press was refused at the door because the previous dictation was still being finished,
or because the device failed to open. Without it the hook would go on swallowing Esc for a
recording that does not exist, until the next F1. `_finish_recording` and the worker's
error path unlatch for the same reason.
`PTT_UP` goes through `_release_recording`, which ignores a release while latched -- a
second line behind the hook, which never reports that release in the first place.

**The hint is drawn by the OSD, as keycaps, and the geometry rule still holds.**
`osd.KeyHint` -- keys, a caption, `active` -- is drawn at the right of the live line:
`[Space] lock` in an outlined grey while you hold, `[Esc] [F1] stop` filled with the accent
colour once latched (`app.latch_hints`). A latched recording is exactly the one that is
easy to forget is still running, so the way out is the loudest thing on the line short of
a red banner. `show_live` takes `hint_templates` and the window is sized for the widest of
them once, the same way the label and the value are; `set_live_hint` swaps the hint
mid-run with no message and no re-measure, so the line does not move when it changes. The
frame tuple was left at four elements on purpose -- forty tests unpack it, and the hint
changes once per recording rather than ten times a second. The paint runs on the hook's
thread like the rest of the frame: a cached pen per state, the stock null brush, a cached
small font, and a handful of `DrawTextW` measurements.

**What was not built.** There is no length limit on a latched recording, and nothing on the
tray says it is latched. The paste still goes to the window that had focus when F1 went
down, however long ago that was. Pasting in pieces as you speak, Win+H style, was
discussed and deferred: it breaks F2's select-back and Apply, which assume one paste.

**Verified by tests only.** The key sequences are driven through the real `_callback` with
a real `KBDLLHOOKSTRUCT` (`tests/test_hotkeys.py`): latch, stop by Esc, stop by F1 with
its auto-repeat, stop by Esc with F1 still held, the latch handed back by `unlatch()`, and
Space/Esc passing through when not dictating. The app's handlers and the hint templates
are in `tests/test_app.py`. **Not verified: anything on screen**, because that needs a real
F1 on the owner's machine. Specifically unverified: how the keycaps look and whether they
fit the reserved slot at 125%/150%, and whether a real held Space's auto-repeat arrives the
way the test feeds it.

### The Run key silently stopped starting it, so autostart is the logon task now (2026-09-23)

Reported from ordinary use: the machine rebooted and the app did not come up; the owner
started it by hand with `ptt restart`. The Run key entry was present, correct and pointing
at this checkout.

**Explorer never launched it, and that is proven rather than inferred.**
`Microsoft-Windows-Shell-Core/Operational` logs one 9707 per startup command Explorer
executes. At the logon in question it enumerated `HKCU\...\Run` at 13:14:21 and ran every
other entry in turn -- OneDrive, Opera, Discord, AntilatencyFactoryLauncher,
AdobeCollabSync, openvpn-gui, Steam, msedge -- finishing at 13:15:01. **PushToTalk is the
first value in that key and got no event at all**, so "Explorer stops at the first entry
that fails" is disproved by the eight that ran after it. The app's own log is empty between
the boot at 13:10:36 and the manual start at 13:15:26, which places the failure before
Python: `cli._run` calls `setup_logging()` *ahead of* importing `app`, so even a failed
import would have been recorded (that is the 2026-09-07 fix, and here it earns its keep by
ruling a whole class of cause out in one line).

**The same journal also says autostart had been working -- for the wrong copy.**
`pythonw.exe" -m pushtotalk run` appears **7 times**, on every logon from 2026-09-02 to
2026-09-21 11:53:16, with no `--hide-console`: that is the *old* `C:\Software\Whisper`
install and the old value verbatim. Repointing the key at this checkout on 2026-09-21
therefore had its first logon test two days later, and failed it. A regression from that
change, not a long-standing fault -- and it stayed invisible because the instance started
by hand on the 21st ran continuously for two days, which the four-hourly update-check lines
in the log show without a gap.

**What was ruled out, each by a measurement rather than by reasoning:**

| | |
|---|---|
| disabled in Task Manager's Startup tab | `Explorer\StartupApproved\Run` empty, last written 2025-09-29 |
| wrong value type | `REG_SZ`, same as every entry that ran |
| target missing | present; the only *other* two entries with no 9707 were two Opera GX ones whose executables are genuinely gone, which is what made "missing file means no event" the working model |
| D: not mounted yet | `Microsoft-Windows-Ntfs` 98 reports `Volume D: is healthy` at **13:10:39**, 3 min 42 s before the enumeration |
| Fast Startup / hybrid resume | `Kernel-Boot` 27, boot type `0x0` -- a cold boot |
| AppLocker or SRP | no policy event since 2025 |
| Defender ASR / SmartScreen | no 1121/1122; no `Zone.Identifier` stream on the interpreter |
| the package not importable from another cwd | installed editable (`_editable_impl_pushtotalk.pth`), `import pushtotalk` from `C:\Windows` succeeds |

**Why Explorer declined that one entry is not determined, and is recorded as not
determined.** There is no error anywhere -- no 9707, no failure event, nothing in
Application or System. What the skipped entry differs in from the one that ran seven times
is the drive (C: -> D:), the path, and the added `--hide-console`. Running the command by
hand does not settle it either, because the mechanism under suspicion is Explorer's, not
the command's -- and a second instance puts a modal "PushToTalk is already running" box on
screen, which is not something to do to somebody's desktop to learn nothing.

**So the owner's call was to stop relying on that mechanism: the elevated logon task**
(`ptt autostart on --elevated`, `service.autostart_task_enable`). The argument is
diagnosability as much as function -- Task Scheduler keeps its own launch history with a
result code per run, so the *next* failure leaves evidence where this one left none. It
also happens to fix hooking over elevated windows, which the Run key never could.

**The Run key was removed rather than left as a belt**, and that is a correctness point,
not tidiness: with both mechanisms armed, two processes race at logon and whichever loses
`claim_single_instance()` shows `MessageBoxW("PushToTalk is already running.")` -- a modal
dialog on the desktop at every sign-in. `ptt autostart off` removes *both*, so the Run key
was dropped through `service.autostart_disable()` on its own and `ptt autostart status` now
reads `Run key: disabled / logon task: enabled`.

**One consequence, and the project already knew about it**: the instance now runs at high
integrity, so a non-elevated console cannot post window messages to it -- UIPI blocks
`WM_CLOSE` while letting harmless messages through, which is why `service.reachable()`
compares integrity levels instead of probing. `ptt status` says so in words
(`controllable from here: no -- it runs at a higher integrity level ...`). `ptt stop`,
`ptt restart` and the tray's own Restart line still work from an elevated prompt or from
the tray.

**That advice string was stale, and this is the situation that reaches it.** It told the
reader to `quit it with Ctrl+Alt+Q`, a chord deleted on 2026-08-20 when Settings/Review/
Quit became tray-click only (`HOTKEY_QUIT` is gone from `config.py` and `settings.py`
entirely; only a historical note in `settings.py`'s docstring survives). It now names the
tray menu, where Restart and Quit actually are.

**Verified without waiting for a reboot**, which is as far as this can be taken today: the
task was created through the project's own command, its XML checked (at logon, as the
owner's user, `HighestAvailable`, action
`"D:\Git\ptt-whisper\.venv\Scripts\pythonw.exe" -m pushtotalk run --hide-console`), the running
instance stopped, and the task run by `schtasks /run`. The app came back in 3 s -- hook
installed, GigaAM preloaded in 1.67 s, `running build` matching the checkout -- and
`ptt status` reported the integrity-level refusal correctly. **Not verified: an actual
logon**, which is the one thing that failed and the one thing only the next reboot can
answer.

### The logon task starts it before the tray exists, so a refused tray icon is "not yet" (2026-10-12)

The next reboot answered, and the answer was a new failure. The logon task *did* launch the
app -- at 12:34:59, ten seconds after the boot -- and `pushtotalk.log` has the traceback:
`OSError: [WinError -2147467259] Shell_NotifyIcon(NIM_ADD) failed`, raised from
`Tray.__init__` and therefore out of `App.run()`. E_FAIL from `NIM_ADD` is what Explorer
answers when its notification area is not up yet. The Run key never met this, because
Explorer launches its entries itself, after the taskbar exists. The task has no such
ordering, so moving autostart onto it (the section above) is what made this reachable.

**A failed `NIM_ADD` no longer raises.** `Tray` logs a warning and retries the add on a
`SetTimer` (`_RETRY_MS`, 2 s), and it also re-adds on Explorer's registered
`TaskbarCreated` broadcast. That broadcast is the documented signal, and it fixes a second,
older gap for free: an Explorer restart used to leave the app running with no icon at all.
`_try_add` re-sends the *current* `NOTIFYICONDATAW`, so a status set while the icon was
missing is what shows up, not the "starting" tooltip from the constructor.

**`TaskbarCreated` has to be let through UIPI explicitly** (`ChangeWindowMessageFilterEx`,
`MSGFLT_ALLOW`). The task runs the app at high integrity, and a broadcast from a
medium-integrity Explorer is otherwise dropped silently, which is the same mechanism
`service.reachable()` already deals with. The timer is the fallback in case the filter
call fails anyway.

`_taskbar_created` is set to 0 *before* `CreateWindowExW`, because the window procedure
already runs during window creation. Reading an attribute that did not exist yet would log
"tray wndproc failed" on every startup.

**Verified:** five tests in `tests/test_tray.py` (refused add does not raise, the timer adds
and stops, the latest tooltip is carried, `TaskbarCreated` re-adds, the filter is applied),
and a normal restart of the running instance. **Not verified: an actual logon**, again. The
next boot should log `tray icon could not be added yet` followed by `tray icon added`, or
nothing at all if Explorer happens to win the race.

### Under CPU load the hook was late, so Windows now backs it up (2026-12-30)

Reported from ordinary use: in about every second dictation the text did not appear and had
to be pasted by hand, sometimes it went "into previous dictations", F1 opened Help, and all
of it was worse under CPU load.

**The log could not say, and that was the first finding.** All 1441 deliveries on file ended
`OK`, because `SendInput` reports only that keys were sent. `paste.deliver` now logs the
window class and title it pasted into, and where focus was if that differs.

**Ruled out: another program holding the clipboard.** 40 rewrites of the owner's own
clipboard text, 20 of them under 48 busy processes, with a reader that gave up after 5
tries 5 ms apart: it always got in, and nothing changed the clipboard afterwards.

**Reproduced: the hook misses its 300 ms.** A process shaped like the app (main thread
pumping a Python window procedure, both engines really decoding on other threads), pinged
from outside, 24 logical CPUs:

| | worst answer while decoding | over 300 ms |
|---|---|---|
| idle machine | 4.7 ms | 0 |
| 48 busy processes | **2061 ms** | 6 |
| 48 busy processes, `RAISE_PRIORITY` | 247 ms | 0 |

Load alone does nothing (0.1 ms at 72 busy processes with no threads of ours running); it
takes a thread of ours, which on a full machine can be descheduled while holding the GIL.
A late callback means the key goes to the focused window: F1 opens Help.

**The link from there to the missing text is an inference, not a measurement.** The other
key the hook has to swallow is the Esc that ends a latched recording, and half of all
dictations are latched (721 of 1441). In the chat apps being dictated into, a stray Esc can
take focus out of the input or open an earlier message for editing, which fits both "not
pasted" and "into previous dictations". Nobody has caught one doing it.

What changed:

* **`RAISE_PRIORITY`**: the process is above-normal and the hook's thread time-critical.
* **`RegisterHotKey` under the hook** (`HookListener._catch`): the system matches registered
  hotkeys after the low-level hooks and needs nothing from this process to do it, so a key
  the hook let through stops there. F1 for as long as the hook is installed; **Esc only
  while latched**, since it is everybody else's key otherwise. `WM_HOTKEY` is also the first
  evidence there has ever been of a late hook (`keyboard hook was late for key ...`), and if
  the hook never saw the key at all it is reinstalled and the press acted on. Space is left
  out: a dead hook could leave it registered, and nobody could type a space.
* **The paste target is read in the hook callback**, not on the worker thread afterwards.
* **The clipboard is read back just before Ctrl+V** and written once more if somebody
  replaced it; if it is replaced again, nothing is pasted.

This also covers the startup window of BACKLOG item 32 for a bare F1. F1 with a modifier
held is not caught by the net, only by the hook.

**Not verified: a real key.** That Windows stops a leaked F1 at the registered hotkey rests
on its documented order, and needs a real F1 under load on the owner's machine.

### The hallucination blocklist is a backstop
large-v3 emits subtitle-credit phrases over trailing near-silence. No VAD method or
threshold affected it (silero v4/v5, auditok, webrtc, thresholds, tail trimming); the
initial prompt suppressed it in every repeat run, and `vad_filter` stops most of it being
generated at all. `HALLUCINATIONS` stays as defence in depth.

## Two things that will bite

**The hook callback must stay fast — and "fast" includes *being able to start*.** Windows
silently removes a low-level keyboard hook whose callback exceeds `LowLevelHooksTimeout`
(300 ms default), and the hotkey then just stops working with no error anywhere.
`hotkeys.py` classifies and queues; everything slow happens on the worker thread. Keep it
that way.

**The second half of that rule was learned the hard way on 2026-09-14 and is not about
this file at all: the callback is Python, so it cannot run until it gets the GIL.** Any
thread in this process that holds the GIL past 300 ms silences the hook just as
effectively as a slow callback would, and moving work off the hook's thread does not help
one bit -- `gigaam.Engine.load()` is on a thread of its own and still froze the hook for
905 ms, which put about twenty F1 auto-repeats into whatever was being dictated into. So
before putting any C extension's call on *any* thread while the hook is live, measure what
it does to the GIL, not just what it does to the CPU: the probe is a loop measuring the
largest gap between its own iterations, and CTranslate2 passing it (54 ms over a 2.9 s
load) is not evidence that the next library will. See "One model-lifetime policy per
engine" above and BACKLOG item 32.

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
uv run pytest -m "not integration"   # the default: 1827 tests, ~21 s, nothing on screen
uv run pytest                        # 1867 tests, ~50 s -- ASK FIRST, see below
uv run python tools/selftest.py      # injects a real press of F1 -- ASK FIRST
ptt doctor                           # environment, GPU, model, microphone
```

**Anything that takes the screen or the keyboard needs the owner's go-ahead first, every
time.** That means the `integration`-marked tests (the full `uv run pytest` runs them),
`tools/selftest.py`, and opening any of the app's own windows to look at something. They
are not slow or risky — they are *disruptive*: windows pop up in front of whatever is
being worked on, synthetic keystrokes land in whichever window has focus at that
instant, and the machine cannot be typed on until the run ends. This is the owner's
working machine and it is normally in use.

So: make the change, run `-m "not integration"`, and then **ask** — naming what will
happen on screen — before running anything in the first group. If the answer is no, say
plainly which verification is therefore outstanding instead of running it anyway. It was
written down here on 2026-09-10 after a session that ran the full suite three times
without asking, over the owner's work.

The paste tests build their own window with an edit control and inject real keystrokes, so
focus handling and Ctrl+V are covered rather than assumed. The hook ignores only input
carrying its own signature in `dwExtraInfo`, which is what makes `selftest.py` possible.
Clipboard and paste tests **skip on a locked workstation** — a real skip, not a silent
pass. A sandboxed agent session may be denied `SendInput`/`OpenClipboard` outright (GLE 5),
in which case those tests cannot pass there at all and the honest report is that they were
not run.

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
- **A suspend destroys the running instance's CUDA context, and nothing detects it in
  advance.** Confirmed 2026-09-09, from ordinary use, on a machine that sleeps nightly:
  the first dictation after a resume dies with `CUDA failed with error unknown error` and
  no load in that process can ever succeed again. It is now *named* rather than reported
  as a library error (`asr.CudaContextLost`), the audio survives it (`logs/failed_captures/`
  + `ptt recover`) and the tray asks for the restart that fixes it — see the decision
  above. What is still not solved, deliberately: it is only discovered when a dictation
  meets it. A `WM_POWERBROADCAST`/`PBT_APMRESUMESUSPEND` hook would let the app unload
  pre-emptively on resume and reload clean on the next dictation, which under the default
  `"cached"` policy would make the whole failure invisible; it is not built, has not been
  measured, and would need testing across sleep, hibernate and modern standby before it
  could be trusted — BACKLOG item 30 has the design, the three reasons it did not ship on
  that reasoning alone, and how to tell whether it is worth the measurement. Restarting
  after a resume avoids it entirely in the meantime.
- **The review window's process survives a crash of PushToTalk.** It is ended by
### A Remote Desktop window gets 300 ms before Ctrl+V (2026-12-30)

The log line added just above paid off the same day: all 25 pastes after the restart went
into one window, `TscShellContainerClass`, i.e. `mstsc.exe`. Its clipboard lives on the
remote machine and is synchronised after ours is written, while `deliver` sent Ctrl+V
within milliseconds. A keystroke that wins that race pastes the old remote clipboard, which
is the *previous dictation*. This explains the report better than the leaked Esc above.

So `paste.deliver` waits `REMOTE_CLIPBOARD_DELAY` between the write and Ctrl+V when the
target's class is in `REMOTE_WINDOW_CLASSES`, again after a rewrite, and takes focus back if
it moved during the wait. Other windows are not slowed.

**The race is inferred and 300 ms is a guess.** Neither was measured: the remote clipboard
cannot be seen from here. If a dictation still goes missing there, raise the number first:
it is `remote_clipboard_delay` in settings.json and the chooser's "Pasting" tab, read before
every such paste, so no restart. It is capped at 5 s because the wait holds the worker.
F2's select-back reads the clipboard in the other direction and is not covered.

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
