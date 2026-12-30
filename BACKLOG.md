# Improvement list

Ideas worth doing, with enough notes to start without re-deriving the problem. Nothing
here is in progress. The numbers are for cross-referencing between items, not priority —
items refer to each other by number, so they are never renumbered.

---

## 1. Adaptive spacing on paste

**What:** when the caret sits on a line that already has text, insert a leading space
before the dictated text. On an empty line (or right after a space), insert nothing.
Today [`paste.deliver()`](pushtotalk/paste.py) always pastes the text verbatim, so
dictating onto the end of a half-written line runs the words together.

**The hard part** is finding out what is to the left of the caret without disturbing it.
Options, best first:

- **UI Automation.** `IUIAutomation` → `GetFocusedElement` → `TextPattern` →
  the caret range, expanded to `TextUnit_Line`, gives the line's text; look at what
  precedes the caret. Non-destructive and works in anything that implements
  `TextPattern` (Word, browsers, most native edit controls, VS Code). Reachable from
  ctypes but COM-heavy — this is the one place where pulling in `comtypes` may be worth
  it, since hand-rolling IUIAutomation vtables is a lot of boilerplate.
- **Shift+Home, read the selection, restore.** Works everywhere but is destructive: the
  selection has to be collapsed again afterwards, and a mis-step eats a line of the
  user's text. Only acceptable as a fallback, and probably not even then.
- **Heuristic, no inspection at all.** Always prepend a space unless the pasted text
  starts with punctuation, and let the editor's own behaviour sort it out. Wrong on empty
  lines, which is exactly the case this item is about. Mentioned only to be dismissed.

**Design notes:**

- Make it a config switch (`ADAPTIVE_SPACING = True`) with a documented fallback when
  the target exposes no `TextPattern`: currently that should mean "paste as today".
- The decision has to be made *after* the target window is re-activated and *before*
  `send_ctrl_v()`, because the focused element is only meaningful once focus is back.
- Same question applies at the end of the text, not just the start — worth deciding
  whether a trailing space is ever wanted (probably not; the next dictation adds its own
  leading one).
- Testable in the existing harness: [`tests/test_paste.py`](tests/test_paste.py) already
  builds a real window with an `EDIT` control, so a case can pre-fill the control with
  `"уже есть текст"`, put the caret at the end, and assert the result has exactly one
  space at the join.

---

## 2. Live elapsed-seconds counter while recording -- done, 2026-08-24

**What:** the OSD currently shows a static `REC ...` for the whole recording. Show how
long has been spoken so far — `REC 4.2s` — updating as it goes.

**Where:** [`app.py`](pushtotalk/app.py) sets the status once in `_start_recording()`.
The worker thread is idle during a recording (it is blocked on the action queue), so the
tick can come from either side; the cleaner one is the OSD's own thread, which already
owns a `SetTimer` for auto-hide.

**Design notes:**

- Prefer a repeating Win32 timer inside [`osd.py`](pushtotalk/osd.py) over a
  `threading.Timer` loop in `app.py`: the OSD window is on the message-pump thread
  already, so a timer there needs no cross-thread marshalling and stops cleanly when the
  window hides. Something like `show_live(lambda: f"REC {elapsed():.1f}s", interval=100)`,
  cancelled by the next ordinary `show()`.
- **Fixed-width slot, monospace digits — decided.** Do not re-measure the window on
  every tick: the width changes when the text goes from `9.9s` to `10.1s`, and a window
  that jitters next to the pointer is worse than no counter. Measure once against the
  widest template the format can produce (`REC 00:00.0`), keep that width for the whole
  recording, and draw the number in a monospace face so the digits do not shuffle
  sideways within the fixed slot either.
  - Format: `REC 00:00.0` — minutes always present, one decimal. A dictation is rarely
    over a minute, but a counter that changes shape at 60 s is exactly the jitter this
    note is about.
  - The face for the number needs to be separate from `OSD_FONT`: Segoe UI is not
    monospace, and its digits are not tabular. Either add `OSD_FONT_MONO` (Cascadia Mono
    / Consolas) and draw the label and the number as two `DrawTextW` calls, or keep one
    font and rely on a fixed slot alone — the two-font version is what actually stops
    the digits moving.
- 100 ms is smooth enough and cheap; the repaint is one `FillRect` plus one `DrawTextW`.
- Worth carrying the same idea into the tray tooltip (`PushToTalk — recording 4.2s`),
  which is a one-line addition once the tick exists.
- While here: `MIN_REC_MS` (350 ms) silently discards taps shorter than that. A counter
  that shows `00:00.2` and then reports "Too short — cancelled" is honest, so no change
  is needed — just do not be surprised by it.

**Done as specified, together with items 12 and 13 -- they are one line on screen, not
three features.** `osd.StatusWindow.show_live(provider, *, label_template, value_template,
interval_ms)` drives the recording line from a repeating `SetTimer` on the OSD's own
message-pump thread, exactly as this item argued; `app.App._rec_frame` is the provider and
`app.format_elapsed` the `MM:SS.s` formatter, truncating rather than rounding so 59.98 s
reads `00:59.9` and never a `00:60.0` that does not exist.

**Two decisions from this item survived contact; one premise did not.** The fixed slot is
real and is what the tests actually pin: the window is measured once against the widest
label and value it can produce, placed once, and thereafter only invalidated -- an
integration test collects `GetWindowRect` on every pump iteration and asserts it stays a
single value while the value's width, the label, the bar and the alert colour all change.
The two-font split is implemented as decided (label in `OSD_FONT`, value in the new
`OSD_FONT_MONO`), but **the premise behind it did not reproduce at this size**: measured
here, every Segoe UI digit is 8 px at 11 pt/96 dpi, the same as Consolas, and the faces
differ only on `.` and `:`, which are constant characters. So the monospace face is not
what stops the digits moving at the current `OSD_FONT_PT` -- the fixed slot is. It was kept
anyway because it is right at other sizes and DPIs and for any face with proportional
digits, but nobody should cite it as a measured fix. A second, real cost of the split: the
two faces have different line heights (20 px against 18 px), so `DT_VCENTER` leaves their
baselines a pixel or two apart. Fixed for the whole run, so nothing moves, but if that ever
looks wrong the fix is `GetTextMetrics` and explicit baseline placement, not a nudge.

**The tray tooltip counter is built too -- and the first reason given for skipping it
did not survive being measured.** It was initially left out on the grounds that a
`Shell_NotifyIcon` call every 100 ms on the keyboard hook's thread would not fit that
thread's 300 ms `LowLevelHooksTimeout`. Then it was actually timed: `NIM_MODIFY` is a
**1.1 ms median, 1.3 ms p95, 1.7 ms max** over 200 calls on an idle machine here. That is
~700x the 1.6 us frame it would have joined, which is why it does not belong on a 100 ms
tick -- but it is 0.4% of the 300 ms budget, so "it does not fit" was simply wrong.

The reason that does hold is about the tail, not the median: `Shell_NotifyIcon` is a
synchronous IPC to explorer.exe, and nothing bounds how long it takes when explorer is
busy, hung, or restarting. On any other thread that costs a late tooltip; on the hook's
thread it silently unhooks the keyboard and the dictation key stops working with nothing
in any log to say why. So the tooltip ticks at `cfg.TRAY_TICK_MS` (1000) from
`app._TrayTicker`, a daemon thread of its own -- the same `threading.Event`-as-sleep shape
`_ProgressTicker` already uses. `Tray.set_status` gained a lock at the same time, which is
what makes its "safe from any thread" docstring true rather than true-so-far: two threads
can now reach it, and one `NOTIFYICONDATAW` is filled in and handed to the shell there.

It shows the same `format_elapsed` string the OSD line does, not this item's literal
`recording 4.2s` example: two places showing one number in two formats is worse than a
tooltip that reads `00:04.2`, and `4.2s` has no answer for a recording past a minute.
The ticker is stopped and **joined** in `_finish_recording` before the idle tooltip is
written -- signalling alone would let a tick in flight land afterwards and freeze a
finished recording's time on screen.

`MIN_REC_MS` behaves exactly as predicted above: the counter shows `00:00.2` and then
"Too short -- cancelled". Left alone, as this item asked.

---

## 3. Show the status at the caret, not only at the mouse pointer

**What:** `REC` currently appears wherever the mouse happens to be
(`OSD_POSITION = "cursor"` in [config.py](pushtotalk/config.py)), which is often nowhere
near where you are looking. Put it next to the text insertion point in the target window
— where the words are about to land.

**How to find the caret in another process:**

- **`GetGUIThreadInfo`** on the target window's thread returns `rcCaret` plus
  `hwndCaret`; convert with `ClientToScreen` on `hwndCaret`. Cheap, pure ctypes, no COM.
  Works in native edit controls, Notepad++, Win32 apps generally.
- **It returns nothing useful in Chromium, Electron and VS Code**, which draw their own
  caret and never create a Win32 one. For those, the caret rectangle comes from UI
  Automation: the degenerate caret range's `GetBoundingRectangles()`. This is the same
  plumbing item 1 needs, so the two should be built together — one UIA helper module
  serving both "what is left of the caret" and "where is the caret on screen".
- Fallback chain, in order: UIA rectangle → `GetGUIThreadInfo` → centre-bottom of the
  target window → mouse pointer (today's behaviour).

**Design notes:**

- Make it a third value of the existing setting: `OSD_POSITION = "caret"`, keeping
  `"cursor"` and `"bottom-right"` working.
- The target window handle is already captured at key-down and sits in
  `App._target_hwnd`, so the position can be resolved at the same moment `REC` is first
  shown. Resolve it **once** at the start of the recording and keep it: chasing a moving
  caret during a recording is pointless (the caret is not moving — you are talking) and
  would make the live counter from item 2 flicker between positions.
- Offset it below-right of the caret rectangle so it never covers the line being typed
  into, and clamp to the monitor work area as `_place()` already does.
- Nothing should break when the target window is gone or the caret cannot be found;
  falling back silently to the pointer is the correct behaviour, not an error.

---

## 4. Refuse to record when there is nowhere to paste

**What:** check *before* recording that the target really has a live text input — an
editable field with keyboard focus. Today the check happens far too late: the target
window is only tested for existence after transcription, so it is entirely possible to
dictate for a minute into a window with no caret in it and be told at the end that the
text went to the clipboard instead. The failure should arrive in the first 200 ms, not
after the sentence.

**How to decide, before the recording starts:**

- UI Automation on the focused element: `IsEnabled`, not `IsReadOnly`, and it supports
  `TextPattern` or is one of the editable control types. That is the same UIA helper
  items 1 and 3 need — three features now want it, which settles the question of whether
  it is worth pulling in.
- Cheaper Win32 pre-filter, useful as a fast path and as a fallback:
  `GetGUIThreadInfo(target_thread).hwndCaret` being non-zero means there is a real caret;
  `GetFocus` (after `AttachThreadInput`) gives the focused control, and its class name
  rules a lot in or out.
- Whatever the mechanism, it must be **fast and fail-open**: if the answer cannot be
  determined in a few milliseconds, record anyway. A false refusal is much worse than the
  problem being solved — losing a thought because the tool got clever is unacceptable,
  while an occasional paste-to-clipboard is merely annoying.

**Design notes:**

- Config switch `REQUIRE_INPUT_FIELD` with three states rather than a bool:
  `"off"` (today), `"warn"` (record, but say so in the OSD up front), `"refuse"` (do not
  start, beep/flash instead). Default to `"warn"` — it tells you immediately without ever
  costing you a dictation.
- The refusal message must say *which* window was rejected, or it is impossible to debug.
- Interacts with item 3: if the caret cannot be located for positioning, that is already
  strong evidence there is no input field, so the two checks share their answer.

---

## 5. A pinned control panel — next version

**What:** the direction all of the above is pointing. Instead of a transient status
tooltip and a `config.py` you edit and restart, a small always-available window that is
both the status display and the control surface:

- **Settings, changed live:** pin the recognition language instead of relying on
  `multilingual`; pick which hotword list is active, per project, rather than maintaining
  the one global `HOTWORDS` string; toggle media pausing, adaptive spacing.
- **Key bindings, rebound without editing Python — partly done.** `HOTKEY_REC` used to be
  `"F8"`, a bad default that only survived because it was convenient on the machine this
  was written on — F8 is swallowed globally, so debugger step-over and VS Code's "Go to
  Next Problem" die while the app runs. **2026-08-20 update:** moved to `"F1"` (same
  tradeoff, different key), and the scope narrowed on purpose rather than growing: Settings,
  Review dataset and Quit dropped their chords entirely (tray-click only — clicking always
  worked regardless of a hotkey, so nothing about *reaching* them changed), leaving only
  `hotkey_rec` and one more (F2) as global chords at all — `hotkey_mark` then, renamed to
  `hotkey_review` on 2026-08-28 when F2 became "show or hide the review window". The
  "Hotkeys" tab shrank to match: two fields, viewable, editable and validated
  (`settings.set_hotkeys`, via `hotkeys.parse_chord`, with a check that the two resulting
  chords do not collide) — still view-and-restart only, saving writes `settings.json` and
  the window says so, but the running hook does not pick it up until PushToTalk restarts.
  What is still missing, and still open: **re-registering the hook live**, and telling the
  owner when a chosen chord is already claimed by something else *outside* this app (a
  global hotkey some other program owns). `hotkeys.py` already parses chords from strings
  and rejects intra-app collisions, so the parsing and same-app-conflict sides are done;
  live teardown/reinstall of `WH_KEYBOARD_LL` and cross-application conflict detection are
  the remaining work.
- **Performance metrics — partly done.** Per-utterance record/inference times were already
  logged; as of 2026-08-20 they are also archived (`archive.store`'s `duration_s`/`asr_ms`
  → `<stem>.meta.json`) and shown as columns in `ptt review`, alongside a rating. What
  remains open is a *view* over the log/metrics beyond that one table — a live dashboard,
  trends over time — not the raw numbers, which now exist on disk per utterance.
- **History — done as of 2026-08-28, except the dataset half.** The last dictations with
  their audio, replayable: `ptt review` already did the browsing and correcting. 2026-08-20
  added F2 as a rating popup over the last dictation; **2026-08-28 replaced that with the
  thing this bullet actually asked for** — F2 shows the review window itself, already on
  the newest dictation, and hides it again. The window is built once per PushToTalk run and
  hidden rather than closed, so it behaves like the "always-available pinned window" this
  said was still open: ~100–150 ms to appear against the ~2.5 s a fresh process costs, with
  rating, correcting, replaying and re-decoding all on the one screen (CLAUDE.md, "F2 shows
  the review window"). Still open from this bullet: turning the archive into an actual
  fine-tuning dataset (item 6's regression-run half).

**Notes for whoever starts this:**

- This is where the current architecture stops being enough, and that is fine — it is
  also where the choice of Python pays off. The modules are already separated along the
  right seams (`config`, `asr`, `text`, `archive`), so the panel is a consumer of them,
  not a rewrite of them.
- The one real structural change needed first: `config.py` is module-level constants read
  at import time, which cannot express "changed live" or "per project". That wants a
  settings object with a file behind it (`settings.json` next to the venv) and a reload
  path — worth doing as its own step *before* any UI, because every item above depends on
  it and it touches every module.
- Hotword sets per project also want a notion of "current project", which is most likely
  derived from the target window (process name, or the folder open in the editor). That
  detection is the same window/process plumbing items 1 and 3 introduce.
- GUI toolkit is an open question: a Win32 panel in the existing ctypes style keeps the
  zero-dependency property but is a lot of hand-written layout for something this
  interactive. This is the point at which a real toolkit (Qt, or a webview) earns its
  place. Deliberately not decided here.

---

## 6. Corrections in the archive, and regression tests built on them

**Update — the interactive half is done, and grew past what this item asked for.** `ptt
review` (a standalone window, `pushtotalk/review.py`) and `ptt fix` (`pushtotalk/cli.py`)
both exist: browsing, searching, replaying, correcting/confirming a verdict, all through
the scheme described below — which now lives in the record's `correction` field rather
than in a `.fixed.txt` (`archive.list_entries`/`archive.verdict` classify,
`archive.confirm_correct`/`archive.write_correction` write).

On 2026-08-25 the window became a **repair bench**, on the owner's framing that the mode
is wanted "не столько для review, сколько для исправления кривого текста": all eleven
`asr.OVERRIDABLE` options plus the named presets from `pushtotalk/presets.py` are editable
on the spot, **Run** decodes the selected recording under them and appends the result, and
any two attempts are diffed word by word (`pushtotalk/textdiff.py` — red removed, green
added, grey common, punctuation as its own token). Run is idempotent-friendly by design:
pressing it twice unchanged records a second attempt, which is the cheapest possible answer
to "was that the setting or the GPU?". See CLAUDE.md's "The review window is a repair
bench" for the reasoning.

**Update, 2026-09-07 — making a reference is now one click, because most references are
not typed.** The owner's reframing (*"зачастую это просто сделано на других параметрах"*):
the text that belongs in `correction` is usually one of the decodes already on file, not a
hand-edited transcript. Right-clicking a decode row in the review window offers **Make this
the reference** (one click) and **Convert to reference and edit** (loads it into the
editable box and saves nothing), the runs table gained a **Ref** column marking whichever
decode's text is what is saved, and the editable box gained a three-state indicator plus
**Revert to saved**. Nothing changed about the scheme below: `write_correction` and
`confirm_correct` are still the only two ways a verdict is recorded, and the branch between
them is what keeps "confirmed" and "corrected" meaning what they mean. This matters to
*this* item specifically because the confirmed-correct corpus the regression run needs only
grows as fast as recording a verdict is cheap. See CLAUDE.md's "The reference is usually a
decode, not a typed correction".

**Update, 2026-09-14 — the reference became the winner, and the record now says which
answer it was.** Two recognisers running on every dictation made "the correction" the
wrong shape for what was actually happening: the text worth keeping is usually one of
several answers already on file, taken as-is or with a word changed. So the review window
shows every answer for a recording in one list (the engine that pasted, every engine that
ran beside it, every Run made there, any benchmark transcript) and one right-click keeps
one as the **winner**. Nothing below changes for *this* item: the winner is still the
record's `correction`, still written only through `confirm_correct`/`write_correction`
(now behind `archive.set_winner`), and `verdict`'s three states still classify the corpus
a regression run would read. What is new for it is provenance — `winner_from` (item 28)
names the decode or companion the kept text came from, which is the fact a corpus-wide
"which settings already get this right" count would need and could not have had.

**What is still open is the automated regression run** described under "The regression run"
further down: a CER sweep across every recorded correction, run as a deliberate check
before and after a change to `HOTWORDS`, the prompt, VAD or the model, rather than
something clicked through by hand one recording at a time. That part has not been built —
though the archive it would read is now much richer than when this was written, since every
recording carries every decode ever run against it together with the settings that
produced it.

**What:** every utterance is already kept as `dataset\ptt_<stamp>.mp3` + `.txt` (plus
`.raw.txt` when the hallucination filter changed something). What is missing is a
*verdict*: was that transcription actually right? Add one more file next to the pair —
`<stamp>.fixed.txt`, the text as it should have been — and its presence becomes the label:

| Files present | Means |
| --- | --- |
| `.mp3` + `.txt` | not reviewed |
| ...plus `.fixed.txt` identical to `.txt` | confirmed correct |
| ...plus `.fixed.txt` differing | a recorded failure, with the ground truth attached |

**Why the good ones matter as much as the bad ones.** A pile of failures tells you what is
broken; it cannot tell you whether a fix broke something else. Every change this project is
likely to make next — a term added to `HOTWORDS`, a different `initial_prompt`, a VAD
threshold, `condition_on_previous_text`, another model — is global and affects every
utterance. Without a corpus of *confirmed-correct* transcriptions to decode again, such
changes are evaluated the way they are today: on the next thing said out loud, once. That
is how a term list quietly starts eating something that used to work.

**Entering the correction.** The natural home is the history view in item 5, but it must
not wait for it — a correction only ever gets made in the ten seconds after the wrong
paste, not in a review session later:

```
ptt fix           # open the last dictation's .txt in the editor; saving writes .fixed.txt
ptt fix <stamp>   # a specific one
ptt fix --ok      # mark the last one correct as it stands (copies .txt to .fixed.txt)
```

**Update, 2026-09-07 — F2 now closes the other half of the loop, the one this item does
not ask for but the owner does:** it re-selects the text it pasted (verifying it character
for character) and the review window's per-pane `Apply -> window` button pastes a repaired
version back over it, in the document the dictation went into. That changes nothing about
the verdict scheme below: Apply writes no correction, and `write_correction`/
`confirm_correct` are still the only two ways one is recorded. It does make the
"corrections in the archive" habit cheaper to keep, since fixing the document and saving
the reference are now two clicks in the same window instead of a fix in one place and a
retype in another. See CLAUDE.md's "F2 arms the last paste".

`--ok` is the one that would be used dozens of times a day, and it is what makes the
confirmed-correct corpus grow at all — **done as of 2026-08-20**, not as a hotkey on `--ok`
itself but as the new F2 flow (`rating.py`/`archive.write_rating`/`App._mark_last`):
press F2, click Идеально/Нормально/Плохо, and if you had selected a correction first it is
saved too. That covers the "ten seconds after a bad paste" case this paragraph is about
without a console at all. It is a parallel mechanism to `.fixed.txt`, not a replacement —
F2 writes a *rating* (`<stamp>.rating.txt`, one of ideal/normal/bad) alongside a
correction when one was captured, `ptt fix`/`ptt review` still own `.fixed.txt` itself,
and `write_correction` is the one function both paths call so a `.fixed.txt` is never
produced two different ways. Resist any bulk "mark everything unreviewed as correct": an
unreviewed pile labelled correct is worse than an unlabelled one, because it looks like
evidence.

**The regression run.** For every pair that has a `.fixed.txt`, decode the `.mp3` with the
current settings and compare against the correction:

- Report **character error rate**, not equality. An exact match on 500 characters of
  Russian is not a realistic bar, and a CER threshold is what separates "worded slightly
  differently" from "regressed".
- Report **two** numbers: CER as-is, and CER after stripping case and punctuation. The gap
  between them isolates formatting errors from recognition errors — which is exactly the
  shape of the unpunctuated-lower-case bug in README's known limitations, and would turn it
  from an anecdote into something with a number attached.
- Per-file output, not only an aggregate. A change that fixes three utterances and breaks
  one is the normal case, and a mean hides it.
- Mark it `dataset` (or `slow`) and keep it out of the default run: it loads the model and
  decodes N files, whereas the point of `uv run pytest` finishing in 11 seconds is that it
  gets run constantly. `uv run pytest -m dataset` is then a deliberate act before and after
  a change.

**Design notes:**

- `dataset/` is gitignored and always will be — it is the owner's voice — so this suite can
  never run in CI. It is a local quality gate, and must skip cleanly when the directory is
  absent, exactly as [`tests/test_text.py`](tests/test_text.py) already does for its two
  dataset-driven cases. Those two are the precedent for this whole item and should end up
  sharing its loader.
- Normalise whitespace the way the paste does (one line, stripped) before comparing, but do
  **not** normalise case or punctuation away — see the two-number point above.
- Storage is not a constraint: mp3 costs ~3.2 KB per second of audio, so a year of heavy
  daily use is a few hundred megabytes.
- The same corrected corpus is what fine-tuning would need later (item 5's ambition), but
  the regression suite is the part that pays for itself immediately, and it pays using
  recordings that already exist.

---

## 7. A release you can run without installing anything

**Where it stands:** `.github/workflows/release.yml` publishes a source zip on every `v*`
tag, and `Install.cmd` makes it a double-click. That removes git, Python and uv from the
prerequisites, but the machine still downloads ~5 GB on first run and still needs the
install to succeed. A true "download one file and it works" build is a different thing, and
the numbers are why it has not been done.

**The size problem, measured on this machine** (`.venv\Lib\site-packages`, 2,239 MB total):

| Part | Size |
| --- | --- |
| `nvidia\cudnn` | 1,071 MB |
| `nvidia\cublas` | 736 MB |
| `nvidia\cuda_nvrtc` | 178 MB |
| `ctranslate2`, `onnxruntime`, `numpy`, the rest | ~250 MB |
| the model, separately in `models\` | 2,880 MB |

A bundle that runs offline is therefore ~5.1 GB uncompressed. **GitHub caps a release asset
at 2 GB**, so that artifact cannot be published as one file at all — and the model half is
already a public download from Hugging Face, which is why `ptt setup` fetches it rather than
this project redistributing someone else's weights.

**Which leaves one honest option to evaluate:** a PyInstaller (or `uv`-based) bundle with
the code, CPython and the CUDA DLLs but *without* the model, published as an asset, with the
model still fetched on first run. Raw that is ~2.2 GB; zip compresses DLLs well, so it
plausibly lands near 1.1–1.4 GB — under the cap, but not by much, and unverified. Pruning is
the real lever: `cudnn` ships precompiled engines for every architecture, and this project
targets exactly one GPU generation at a time.

**What makes it real work rather than a build flag:**

- Hidden imports and data files for `ctranslate2`, `av`, `dearpygui` (its built-in font),
  `onnxruntime` (the Silero VAD model) and the `winrt` extension modules — each is a
  separate discovery, and each failure appears only at run time, on someone else's machine.
- `cudalibs.preload()` resolves the CUDA DLLs by absolute path *inside site-packages*
  (see CLAUDE.md for why the bare `LoadLibrary` cannot find them). A frozen layout moves
  those files, so that path logic has to learn about `sys._MEIPASS`, and getting it wrong
  reproduces exactly the bug that function exists to prevent.
- Antivirus and SmartScreen treat an unsigned one-file exe that installs a global keyboard
  hook roughly as you would expect. Code signing is a real cost with a real certificate.
- The end result would still not be testable in CI: no GPU on a runner means the bundle can
  be built there but never proven to decode.

**So the sequencing is:** keep the source zip as the supported path; do the bundle only if
someone other than the owner actually needs it, and start by measuring a pruned `cudnn`,
because if that does not get comfortably under the cap the rest is wasted effort.

---

## 8. The start of the phrase gets cut off — the recording window needs a lead-in, per machine

**Reported 2026-08-13**, from ordinary use on a second machine (RTX 4060 Ti, a different
microphone): the first word, or the first part of it, is regularly missing from the
transcription. Not seen on the machine this was developed on, which is the whole point —
whatever the number turns out to be, it is not going to be the same number everywhere, and
the owner's request is exactly that: **a recording-window policy that is per machine, not a
constant compiled into `config.py`.**

**The mechanism is not a mystery, and it is on the front edge.** There is `TAIL_MS` for
speech that trails the key release and nothing at all for speech that precedes the first
captured sample — because until now there was assumed to be none.
[`Recorder.start()`](pushtotalk/recorder.py) resolves the device, negotiates the rate,
*constructs* `sd.InputStream` and only then calls `.start()`, all of it after the key went
down. Everything before the first callback is silence that was never recorded: device open,
format negotiation, the WASAPI period, and on a device that needs resampling, more. A person
who starts speaking as they press — which is the natural way to use push-to-talk — loses
exactly that much.

**Measure before choosing a fix.** The cost is invisible today because nothing times it:

- Timestamp the key-down in `app.py` and the first block in `Recorder._callback`, and log
  the delta. That single number, per machine and per device, is the whole problem statement,
  and it belongs in the log next to the existing `recording on [n] ...` line.
- Split it: time `sd.InputStream(...)` construction separately from `.start()` separately
  from the first callback. They have different fixes, and only one of them is avoidable
  without keeping the device open.
- Do it on both machines. If the fast one measures 30 ms and the slow one 400 ms, that
  settles both the mechanism and the per-machine argument.

**Options, in increasing order of what they cost you:**

1. **Pre-arm the stream.** Build the `InputStream` once — after the microphone is chosen or
   at startup — and only `start()`/`stop()` it per utterance. Removes device open and format
   negotiation from the critical path; does not remove the first-period latency. The device
   is then held open by this process for its whole life, which shows in Windows' microphone
   indicator and can block another application that wants it exclusively. Also breaks the
   current "the microphone is re-resolved every dictation" behaviour that makes `ptt mic`
   take effect without a restart — that has to keep working.
2. **A ring buffer of the last N ms, always running.** The real fix: keep capturing
   continuously into a circular buffer (say 500 ms, ~32 KB at 16 kHz float32) and, on
   key-down, prepend its contents to the utterance. Recovers audio from *before* the key,
   which is the only thing that helps someone who speaks slightly early. Costs a permanently
   open microphone and a permanently running callback, and it means audio the user never
   asked to record exists in memory — never written to disk unless a dictation starts, and
   that constraint has to be explicit in the code and in the README, or it is a surprise in
   a tool whose whole selling point is that nothing leaves the machine.
3. **`latency="low"` on the stream.** One argument, worth including in the measurement
   because it is free to try, but it changes the period size rather than the open cost —
   expect it to help least.

**Design notes:**

- Whatever lands, the setting is `LEAD_MS` next to `TAIL_MS`, with the same style of comment:
  the measurement that produced the value, on which machine. Its natural home is the
  per-machine settings file from item 5, not `config.py` — this is the second setting after
  the microphone that is provably machine-specific, which strengthens that item considerably.
- Do not "fix" this by inflating `MIN_REC_MS` or `TAIL_MS`. They are the other end of the
  utterance and touching them changes nothing at the front.
- The regression corpus in item 6 would show this directly: a truncated first word is a
  recognition error with a known cause, and re-decoding an affected `.mp3` proves whether the
  audio was lost at capture (the recording itself starts mid-word — nothing downstream can
  recover it) or merely mis-decoded. **Check that first on the reported cases**: it is one
  listen, and it separates this item from item 3's punctuation bug conclusively.

---

## 9. Re-check int8 on the RTX 5080 now that CTranslate2 auto-disables it

**Why this is worth revisiting:** the "float16 is mandatory" rule in CLAUDE.md was written
around `CUBLAS_STATUS_NOT_SUPPORTED` crashing outright. The upstream fix
([OpenNMT/CTranslate2#1865](https://github.com/OpenNMT/CTranslate2/issues/1865),
[PR #1937](https://github.com/OpenNMT/CTranslate2/pull/1937)) landed in CTranslate2
**v4.6.2** — older than the **4.8.1** this project already pins — and makes CTranslate2
itself detect sm_120 and refuse int8 before it ever reaches the broken cuBLAS call. That
was confirmed on a second machine (GTX 1650 Ti, Turing) where int8 is not broken at all and
is a measured 4.2×-4.8× win (see the CLAUDE.md decision) — it has **not** been re-tried on
the RTX 5080 since the pinned version changed.

**What to check:**

- Set `compute_type` (via `settings.json`, the same override the Turing machine uses — see
  `settings.effective_compute_type()`) to `"int8"` or `"int8_float16"` on the RTX 5080 and
  see what actually happens now: a clean automatic fallback to float16 (in which case
  `int8` becomes a safe default everywhere and the machine-specific override could
  disappear), the same old crash (in which case the pinned 4.8.1 does not actually carry the
  fix the way the changelog suggests, which would itself be worth a note), or a fallback
  that is silent in a way that hides which compute type is really running (in which case
  `ptt doctor`/`ptt devices` need to report the *effective* type CTranslate2 chose, not just
  the one requested).
- If the fallback is clean, it's still worth comparing decode time against `float16`
  explicitly on the 5080 — CLAUDE.md's own numbers (17x real-time) were measured before this
  question existed, so there's no baseline yet for "int8-that-fell-back-to-float16" vs.
  "float16 requested directly": they should be identical, but that is an assumption, not
  something measured.
- Do this deliberately (not as a background surprise): flipping `COMPUTE_TYPE`'s *effective*
  default away from a hard-set `"float16"` on the reference machine is exactly the kind of
  change CLAUDE.md's hard-constraints section says is "not up for silent revision."

---

## 10. Batching's speed win doesn't hold up against real usage — merged as `BATCH_MODE`'s new default

**Why this is here:** CLAUDE.md's "Adaptive batching above 15 s" decision rests on one test
clip (35.4 s, RTX 5080, float16): 2.06 s sequential → 1.54 s batched, a clear 25% win, plus
"slightly better sentence punctuation." Investigating the unpunctuated-run-on bug (see
CLAUDE.md's "Known limitations") found the opposite of that second claim — batching can lose
punctuation, not improve it — which made the first claim worth re-checking against more than
one clip.

**What was measured (2026-08-17, this machine: GTX 1650 Ti, `int8_float16`):** every dataset
recording over `BATCH_ABOVE_SEC` (44 of them, 1450.6 s of audio total) decoded twice — once
through `WhisperModel.transcribe` (sequential), once through `BatchedInferencePipeline`
(batched, `BATCH_SIZE=8`), both with production options (`hotwords`, `initial_prompt`,
`vad_filter=True`).

| | Sequential | Batched |
| --- | --- | --- |
| Total decode time | 1024.06 s | 964.40 s |
| Realtime factor | 1.4x | 1.5x |
| **Overall speedup** | — | **1.06x** |

A 6% average win, not 25% — and it isn't a uniform 6%: per-file speedup ranged from 0.85x
(batched *slower*) to 2.00x, with no obvious predictor from duration alone. The 35.4 s
reference clip's 25% number was one sample from that same spread, not the typical case.

**Punctuation cost, measured the same way:** comparing punctuation-marks-per-letter between
the two transcripts of each file, **8 of 44 utterances (18%)** had batched-mode punctuation
density less than half of sequential's — the same failure this item exists because of, not
limited to the one utterance that surfaced it (`ptt_20260817_181701_22.mp3`, in CLAUDE.md).
Text differed between modes on 43 of 44 files overall (most differences minor — a comma
here, a case there — the 8-file figure above is the one that isolates the severe cases).

**Reading it:** on this machine, batching buys ~6% average speed for an 18% chance that a
long dictation comes back with its punctuation and casing broken. That trade doesn't look
worth it here. What's *not* measured is whether the RTX 5080 (the reference machine
CLAUDE.md's original numbers came from, on `float16` rather than `int8_float16`) shows a
larger speed gain that would change the calculus — the punctuation cost is a property of VAD
chunking and shouldn't depend on the GPU, but the speedup side of the trade might. Re-run
this same comparison there before changing the *default* project-wide; the script used is
`decode_audio()` + `Engine._model.transcribe()` vs `Engine._batched.transcribe()` over
`dataset/*.mp3`, filtered to `duration > BATCH_ABOVE_SEC` — cheap enough to hand-run against
any machine's own `dataset/` before deciding.

**Acted on, 2026-08-19 (merge):** rather than deleting the batched path outright, this
project's existing three-way `BATCH_MODE` setting (see config.py and
`settings.effective_batch_mode()`) absorbed this finding directly -- `BATCH_MODE`'s
project-wide default changed from `"adaptive"` to `"sequential"`, on the strength of the
44-file measurement above, rather than adding a separate `BATCHING_ENABLED` bool next to it.
`"sequential"` is a strict subset of what a `batching=False` bool would have meant; the
three-way setting also still offers `"batched"` (always batch, matching what a hypothetical
`batching=True` would have meant) and keeps `"adaptive"` available as a per-machine opt-in
via `settings.json`'s `batch_mode` key for a machine that re-runs this same comparison
against its own `dataset/` and finds a real win -- `ptt doctor` / `ptt devices` report which
mode is in force and where it came from, same as `compute_type`. This is deliberately the
same shape as the RTX-5080-vs-Turing split for `compute_type` above: if the RTX 5080
measurement shows batching is worth it *there*, `settings.json` on that machine is where
that goes, without touching the shared default that the rest of this item's evidence argues
against.

**Full per-file data**, sequential vs. batched, every `dataset/*.mp3` over `BATCH_ABOVE_SEC`
(15 s) on this machine at the time of measurement:

| file | dur (s) | seq (s) | batch (s) | speedup | seq punct % | batch punct % | text identical |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| ptt_20260816_190728_2 | 20.9 | 16.11 | 15.16 | 1.06 | 4.3 | 3.2 | ✗ |
| ptt_20260816_191051_4 | 75.5 | 64.29 | 53.35 | 1.21 | 3.5 | 3.2 | ✗ |
| ptt_20260816_191418_6 | 40.1 | 27.80 | 26.03 | 1.07 | 0.0 | 0.9 | ✗ |
| ptt_20260816_191510_7 | 17.9 | 14.65 | 13.87 | 1.06 | 4.7 | 2.3 | ✗ |
| ptt_20260816_192115_9 | 46.6 | 40.66 | 38.19 | 1.06 | 1.8 | 2.2 | ✗ |
| ptt_20260816_212349_2 | 16.4 | 11.16 | 12.38 | 0.90 | 5.1 | 3.7 | ✗ |
| ptt_20260816_214426_3 | 21.5 | 14.70 | 13.01 | 1.13 | 4.8 | 3.3 | ✗ |
| ptt_20260816_214809_5 | 32.9 | 22.63 | 19.92 | 1.14 | 0.0 | 0.8 | ✗ |
| ptt_20260816_214938_6 | 31.0 | 29.11 | 14.56 | 2.00 | 4.9 | 0.0 | ✗ |
| ptt_20260816_215359_7 | 53.9 | 40.90 | 40.03 | 1.02 | 4.0 | 4.0 | ✗ |
| ptt_20260816_215432_8 | 15.2 | 8.79 | 8.66 | 1.01 | 3.4 | 0.0 | ✗ |
| ptt_20260816_220839_9 | 33.9 | 22.47 | 21.67 | 1.04 | 4.8 | 0.5 | ✗ |
| ptt_20260816_221103_10 | 31.9 | 25.85 | 26.19 | 0.99 | 5.3 | 6.0 | ✗ |
| ptt_20260816_222404_11 | 19.7 | 12.86 | 13.63 | 0.94 | 3.9 | 3.8 | ✗ |
| ptt_20260816_224209_14 | 61.3 | 48.20 | 46.99 | 1.03 | 6.8 | 6.1 | ✗ |
| ptt_20260816_224305_15 | 28.5 | 14.25 | 13.76 | 1.04 | 3.0 | 2.6 | ✗ |
| ptt_20260816_224445_16 | 49.0 | 38.40 | 37.73 | 1.02 | 3.3 | 3.5 | ✗ |
| ptt_20260816_224518_17 | 23.1 | 12.93 | 12.19 | 1.06 | 5.3 | 5.3 | ✗ |
| ptt_20260816_225329_19 | 28.9 | 13.40 | 13.30 | 1.01 | 4.4 | 5.5 | ✗ |
| ptt_20260816_225703_21 | 48.2 | 30.44 | 31.84 | 0.96 | 5.4 | 6.2 | ✗ |
| ptt_20260816_230704_2 | 16.2 | 8.51 | 9.21 | 0.92 | 6.3 | 0.0 | ✗ |
| ptt_20260816_230920_3 | 47.8 | 24.37 | 28.71 | 0.85 | 0.0 | 4.1 | ✗ |
| ptt_20260816_231641_1 | 48.1 | 35.10 | 27.78 | 1.26 | 5.4 | 6.0 | ✗ |
| ptt_20260816_231826_2 | 18.7 | 9.74 | 10.39 | 0.94 | 2.9 | 2.8 | ✗ |
| ptt_20260816_231932_3 | 21.0 | 13.37 | 14.37 | 0.93 | 3.7 | 3.7 | ✗ |
| ptt_20260816_234226_1 | 40.5 | 29.68 | 28.27 | 1.05 | 5.4 | 3.5 | ✗ |
| ptt_20260816_235409_2 | 36.0 | 20.98 | 20.81 | 1.01 | 3.1 | 2.8 | ✗ |
| ptt_20260817_140957_1 | 37.8 | 27.14 | 25.06 | 1.08 | 6.1 | 6.1 | ✓ |
| ptt_20260817_141200_2 | 21.8 | 12.08 | 12.34 | 0.98 | 2.9 | 2.9 | ✗ |
| ptt_20260817_141601_3 | 34.8 | 29.23 | 26.96 | 1.08 | 5.5 | 1.2 | ✗ |
| ptt_20260817_142114_4 | 15.6 | 11.53 | 11.43 | 1.01 | 5.3 | 5.3 | ✗ |
| ptt_20260817_142609_6 | 33.4 | 24.53 | 26.16 | 0.94 | 3.1 | 3.1 | ✗ |
| ptt_20260817_144338_7 | 23.9 | 13.20 | 13.27 | 0.99 | 2.8 | 2.8 | ✗ |
| ptt_20260817_151144_8 | 21.6 | 11.83 | 12.37 | 0.96 | 5.2 | 4.6 | ✗ |
| ptt_20260817_151244_9 | 31.0 | 24.46 | 18.86 | 1.30 | 3.7 | 3.4 | ✗ |
| ptt_20260817_153358_10 | 47.8 | 34.87 | 37.72 | 0.92 | 4.2 | 4.0 | ✗ |
| ptt_20260817_163227_12 | 24.4 | 16.11 | 15.69 | 1.03 | 5.7 | 5.7 | ✗ |
| ptt_20260817_164222_15 | 33.9 | 25.72 | 24.39 | 1.05 | 3.1 | 3.1 | ✗ |
| ptt_20260817_170459_17 | 45.6 | 27.01 | 21.36 | 1.26 | 2.0 | 1.8 | ✗ |
| ptt_20260817_172047_19 | 33.2 | 26.26 | 27.51 | 0.95 | 4.7 | 4.4 | ✗ |
| ptt_20260817_173301_20 | 33.8 | 24.15 | 21.71 | 1.11 | 4.1 | 4.0 | ✗ |
| ptt_20260817_181701_22 | 38.4 | 29.23 | 26.65 | 1.10 | 4.7 | 1.4 | ✗ |
| ptt_20260817_181843_23 | 30.8 | 24.88 | 19.93 | 1.25 | 4.1 | 4.4 | ✗ |
| ptt_20260817_183315_24 | 18.3 | 10.50 | 10.97 | 0.96 | 1.6 | 0.0 | ✗ |

`ptt_20260817_181701_22` is the utterance in CLAUDE.md's "Known limitations" entry.
"punct %" is punctuation marks per 100 letters in that file's transcript — a rough proxy,
not a quality score; the 8 rows where the batched column is under half the sequential one
are the severe cases (`_191510_7`, `_214938_6`, `_215432_8`, `_220839_9`, `_230704_2`,
`_141601_3`, `_181701_22`, `_183315_24`).

**Re-measured, 2026-08-20 (this machine: RTX 5080, `float16`) — the RTX 5080 does *not*
confirm the same picture; the speedup is real here.** Same method, same production options
(`hotwords`/`initial_prompt` from `settings.effective_hotwords()`, `vad_filter=True`,
`language="ru"`), every `dataset/*.mp3` over `BATCH_ABOVE_SEC` decoded twice — once through
`Engine._model.transcribe` (bypassing `Engine.transcribe()`'s dispatch for manual control),
once through `Engine._batched.transcribe` (`batch_size=8`). 107 files, 3584.8 s of audio.

| | Sequential | Batched |
| --- | --- | --- |
| Total decode time | 178.39 s | 104.16 s |
| Realtime factor | 20.1x | 34.4x |
| **Overall speedup** | — | **1.71x** |

That total-time ratio is inflated by 4 outlier files where the sequential decode ran far
slower than its own realtime factor would predict (`_144631_50`: 4.90 s seq for 131.3 s
audio is normal, but `_182823_5`: **13.41 s** seq for 53.3 s audio, `_130506_55`: **12.04 s**
for 97.6 s, `_140625_38`: **12.36 s** for 119.5 s — 3-7x slower than every neighbouring file
of similar length, batched decoding those same three in 0.97-1.68 s). That shape — sequential
decode taking far longer than the audio length predicts — looks like the same kind of decode
pathology as the run-on-degeneration bug in CLAUDE.md's "Known limitations" (temperature
fallback re-decoding a window repeatedly), just costing wall-clock time here instead of
producing visibly bad text; it was not diagnosed further (no `_Diagnostics` instrumentation
runs on this direct `_model.transcribe()` call, so nothing beyond the timing was captured).
Excluding those 4: **103 files, overall speedup 1.37x** (mean per-file speedup 1.32x; the
unfiltered mean per-file speedup, which weights every file equally regardless of length, is
1.58x; the median per-file speedup, least affected by the outliers, is **1.18x**). Whichever
number is used, the reference machine's original single-clip 25% win (2.06 s → 1.54 s) sits
inside the range this corpus actually produced — unlike the GTX 1650 Ti's 6%.

**Punctuation cost, same method:** **9 of 107 (8.4%)** lost more than half their punctuation
density when batched — a lower rate than the Turing card's 18%, but not zero, and the
mechanism (VAD folding a long pause-free utterance into one chunk with no internal
resegmentation) is the same one documented above, so there is no reason to expect it to stay
this low on a different corpus. Text differed between the two pipelines on **92 of 107
(86%)** of files, similar to the Turing card's 43/44 — batching changes the output on nearly
every long utterance, severely on a real but smaller fraction of them.

**Reconciling the two machines:** the GTX 1650 Ti's finding was not an artefact of that GPU
— the punctuation-loss mechanism is present on both, at a broadly similar rate (8-18%
depending on machine and corpus). What *is* different is the speed side of the trade: 1.06x
there, 1.2x-1.7x here depending on how the outliers are handled, all comfortably above "not
worth it." So the RTX 5080 does not settle the question by confirming the Turing card's
"6% isn't worth the risk" reading — on this machine batching buys a real, double-digit-percent
speedup for the same order-of-magnitude chance of a long dictation losing its punctuation.
Whether that trade is worth taking is a judgement call this item deliberately leaves to the
owner rather than making itself (see the task framing above) — it is exactly the kind of
per-machine preference `settings.json`'s `batch_mode` exists for, without touching the
project-wide `sequential` default that the Turing measurement above still justifies as the
safe out-of-the-box choice. `config.py`'s `BATCH_MODE` comment ("The RTX 5080 has not been
re-measured this way") is now stale and should be refreshed the next time that file is
touched for a related reason — not done here, since this pass is measurement only, no
product code changes.

**Full per-file data**, sequential vs. batched, every `dataset/*.mp3` over `BATCH_ABOVE_SEC`
(15 s) on this machine (RTX 5080, `float16`) at the time of measurement:

| file | dur (s) | seq (s) | batch (s) | speedup | seq punct % | batch punct % | text identical |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| ptt_20260729_155006_4 | 27.5 | 1.00 | 0.85 | 1.17 | 4.6 | 0.0 | ✗ |
| ptt_20260729_155117_5 | 24.0 | 1.18 | 1.05 | 1.12 | 3.6 | 3.9 | ✗ |
| ptt_20260729_161806_2 | 35.4 | 1.91 | 1.46 | 1.31 | 3.0 | 2.9 | ✗ |
| ptt_20260729_174950_16 | 130.7 | 3.88 | 1.31 | 2.96 | 3.6 | 3.7 | ✗ |
| ptt_20260729_185744_12 | 21.8 | 0.93 | 0.73 | 1.27 | 4.1 | 0.0 | ✗ |
| ptt_20260729_185823_13 | 18.8 | 1.21 | 1.03 | 1.18 | 4.7 | 4.7 | ✗ |
| ptt_20260729_191609_23 | 29.5 | 1.14 | 0.99 | 1.15 | 2.7 | 2.7 | ✓ |
| ptt_20260729_191710_24 | 27.2 | 1.25 | 1.13 | 1.10 | 3.3 | 3.6 | ✗ |
| ptt_20260729_192007_25 | 29.5 | 1.32 | 1.18 | 1.12 | 2.9 | 2.9 | ✓ |
| ptt_20260730_130404_4 | 38.6 | 2.02 | 1.36 | 1.48 | 3.4 | 3.5 | ✗ |
| ptt_20260730_130446_5 | 20.3 | 0.93 | 0.78 | 1.19 | 3.3 | 3.3 | ✓ |
| ptt_20260730_130828_6 | 72.7 | 3.78 | 1.62 | 2.33 | 3.9 | 4.0 | ✗ |
| ptt_20260730_132721_8 | 46.2 | 1.85 | 1.20 | 1.54 | 3.3 | 2.3 | ✗ |
| ptt_20260730_141800_11 | 19.2 | 1.08 | 0.97 | 1.11 | 3.6 | 3.6 | ✓ |
| ptt_20260730_145820_12 | 15.9 | 0.79 | 0.71 | 1.10 | 3.5 | 3.5 | ✗ |
| ptt_20260730_152332_14 | 15.0 | 0.61 | 0.55 | 1.12 | 4.6 | 4.6 | ✓ |
| ptt_20260730_154636_17 | 29.7 | 1.37 | 1.30 | 1.05 | 2.9 | 4.4 | ✗ |
| ptt_20260730_160849_22 | 17.5 | 0.85 | 0.79 | 1.08 | 2.4 | 3.1 | ✗ |
| ptt_20260730_163959_25 | 54.5 | 2.24 | 1.23 | 1.83 | 4.0 | 4.2 | ✗ |
| ptt_20260731_121224_28 | 23.9 | 1.06 | 0.96 | 1.11 | 2.8 | 2.8 | ✗ |
| ptt_20260731_125943_30 | 17.2 | 0.72 | 0.64 | 1.12 | 1.8 | 1.8 | ✓ |
| ptt_20260731_130032_31 | 25.7 | 1.11 | 0.97 | 1.15 | 2.8 | 2.8 | ✗ |
| ptt_20260731_130126_32 | 35.1 | 1.55 | 1.01 | 1.52 | 3.3 | 4.1 | ✗ |
| ptt_20260731_132743_35 | 21.0 | 1.04 | 0.71 | 1.48 | 6.6 | 6.6 | ✗ |
| ptt_20260731_132821_36 | 21.0 | 0.98 | 0.93 | 1.04 | 4.8 | 4.7 | ✗ |
| ptt_20260731_133317_38 | 15.5 | 0.69 | 0.63 | 1.10 | 3.4 | 0.0 | ✗ |
| ptt_20260731_134537_42 | 96.4 | 4.33 | 1.51 | 2.87 | 3.7 | 3.5 | ✗ |
| ptt_20260731_142531_48 | 32.4 | 1.28 | 0.88 | 1.46 | 3.7 | 3.7 | ✗ |
| ptt_20260731_144221_49 | 45.6 | 1.86 | 1.00 | 1.86 | 2.6 | 3.2 | ✗ |
| ptt_20260731_144631_50 | 131.3 | 4.90 | 1.28 | 3.82 | 5.7 | 2.1 | ✗ |
| ptt_20260731_145109_51 | 61.4 | 2.40 | 1.16 | 2.08 | 3.4 | 4.1 | ✗ |
| ptt_20260731_145620_52 | 17.6 | 0.54 | 0.49 | 1.08 | 7.0 | 7.0 | ✓ |
| ptt_20260731_151959_57 | 27.2 | 1.02 | 0.91 | 1.12 | 3.5 | 3.5 | ✗ |
| ptt_20260731_153329_59 | 31.1 | 1.45 | 1.14 | 1.27 | 2.5 | 2.7 | ✗ |
| ptt_20260731_160044_60 | 20.7 | 0.88 | 0.79 | 1.12 | 3.6 | 3.6 | ✓ |
| ptt_20260731_162612_64 | 19.1 | 0.93 | 0.79 | 1.18 | 3.2 | 3.2 | ✓ |
| ptt_20260803_102433_67 | 31.9 | 1.52 | 1.20 | 1.27 | 3.6 | 0.5 | ✗ |
| ptt_20260803_102521_68 | 23.7 | 1.11 | 0.97 | 1.14 | 3.4 | 3.7 | ✗ |
| ptt_20260803_103349_70 | 31.7 | 1.31 | 1.01 | 1.29 | 2.7 | 2.6 | ✗ |
| ptt_20260803_104431_71 | 45.9 | 1.62 | 0.78 | 2.07 | 2.4 | 1.4 | ✗ |
| ptt_20260803_104606_72 | 42.2 | 1.81 | 1.30 | 1.39 | 4.5 | 3.6 | ✗ |
| ptt_20260803_104646_73 | 23.9 | 0.76 | 0.60 | 1.28 | 5.6 | 0.0 | ✗ |
| ptt_20260803_104857_74 | 20.0 | 0.62 | 0.52 | 1.21 | 4.7 | 4.7 | ✓ |
| ptt_20260803_105026_75 | 17.9 | 0.50 | 0.45 | 1.11 | 1.7 | 1.7 | ✓ |
| ptt_20260803_122810_85 | 26.5 | 1.05 | 0.98 | 1.07 | 2.9 | 2.9 | ✗ |
| ptt_20260803_164724_94 | 16.3 | 0.99 | 0.89 | 1.12 | 3.9 | 2.7 | ✗ |
| ptt_20260803_171811_96 | 83.4 | 3.85 | 1.47 | 2.62 | 3.3 | 2.9 | ✗ |
| ptt_20260803_182315_3 | 31.2 | 1.45 | 1.13 | 1.28 | 2.8 | 3.2 | ✗ |
| ptt_20260803_182351_4 | 28.7 | 1.42 | 1.40 | 1.01 | 2.8 | 3.3 | ✗ |
| ptt_20260803_182823_5 | 53.3 | 13.41 | 0.97 | 13.90 | 2.1 | 0.8 | ✗ |
| ptt_20260803_184309_11 | 21.4 | 0.72 | 0.57 | 1.26 | 4.3 | 3.3 | ✗ |
| ptt_20260803_184902_16 | 22.9 | 0.96 | 0.86 | 1.12 | 4.2 | 4.7 | ✗ |
| ptt_20260803_195626_25 | 23.8 | 1.01 | 1.03 | 0.99 | 1.0 | 3.7 | ✗ |
| ptt_20260803_202129_29 | 29.1 | 1.03 | 0.87 | 1.18 | 3.8 | 3.8 | ✗ |
| ptt_20260803_202623_33 | 44.2 | 2.00 | 1.19 | 1.69 | 3.4 | 4.3 | ✗ |
| ptt_20260804_154138_40 | 19.8 | 0.87 | 0.75 | 1.17 | 5.2 | 5.3 | ✗ |
| ptt_20260805_094714_43 | 21.7 | 0.84 | 0.77 | 1.10 | 3.7 | 3.7 | ✗ |
| ptt_20260805_094858_45 | 19.5 | 0.81 | 0.73 | 1.10 | 4.0 | 4.0 | ✗ |
| ptt_20260805_103449_46 | 63.7 | 2.85 | 1.20 | 2.37 | 3.9 | 3.2 | ✗ |
| ptt_20260805_130119_53 | 20.4 | 0.79 | 0.76 | 1.04 | 4.2 | 4.3 | ✗ |
| ptt_20260805_130506_55 | 97.6 | 12.04 | 1.68 | 7.18 | 2.8 | 3.9 | ✗ |
| ptt_20260805_131740_60 | 16.7 | 0.84 | 0.83 | 1.02 | 4.6 | 4.6 | ✗ |
| ptt_20260805_133255_64 | 24.1 | 1.10 | 1.02 | 1.08 | 4.0 | 4.0 | ✗ |
| ptt_20260805_145542_71 | 39.0 | 2.13 | 1.39 | 1.53 | 6.5 | 6.0 | ✗ |
| ptt_20260805_145820_72 | 92.4 | 3.70 | 1.55 | 2.38 | 3.8 | 2.7 | ✗ |
| ptt_20260805_145933_73 | 32.2 | 1.23 | 1.14 | 1.07 | 4.1 | 4.4 | ✗ |
| ptt_20260805_150119_74 | 29.2 | 1.30 | 1.22 | 1.06 | 3.9 | 4.8 | ✗ |
| ptt_20260805_155655_78 | 31.8 | 1.14 | 0.97 | 1.18 | 3.6 | 4.4 | ✗ |
| ptt_20260805_160635_79 | 27.0 | 1.12 | 0.94 | 1.19 | 5.0 | 4.7 | ✗ |
| ptt_20260805_165643_94 | 25.8 | 1.05 | 0.94 | 1.12 | 2.8 | 3.2 | ✗ |
| ptt_20260805_170624_96 | 48.5 | 2.39 | 1.25 | 1.91 | 5.1 | 4.6 | ✗ |
| ptt_20260805_175115_102 | 21.6 | 1.01 | 0.88 | 1.15 | 3.2 | 3.2 | ✓ |
| ptt_20260805_182234_105 | 18.1 | 0.59 | 0.53 | 1.12 | 3.3 | 3.3 | ✓ |
| ptt_20260805_182734_108 | 18.1 | 0.81 | 0.75 | 1.08 | 3.7 | 3.3 | ✗ |
| ptt_20260805_190313_110 | 18.3 | 0.99 | 0.86 | 1.14 | 2.6 | 2.3 | ✗ |
| ptt_20260810_132327_1 | 68.6 | 2.87 | 1.31 | 2.19 | 4.1 | 4.3 | ✗ |
| ptt_20260810_134055_2 | 27.4 | 1.46 | 1.30 | 1.12 | 4.0 | 3.5 | ✗ |
| ptt_20260810_182950_6 | 25.6 | 0.96 | 0.88 | 1.10 | 3.5 | 3.2 | ✗ |
| ptt_20260810_183157_7 | 29.1 | 1.42 | 1.25 | 1.13 | 4.2 | 4.2 | ✗ |
| ptt_20260810_183943_8 | 22.9 | 1.01 | 0.91 | 1.11 | 4.4 | 4.3 | ✗ |
| ptt_20260810_190704_11 | 18.8 | 0.46 | 0.40 | 1.15 | 2.9 | 2.8 | ✗ |
| ptt_20260810_191111_13 | 32.3 | 1.60 | 1.24 | 1.29 | 3.1 | 3.7 | ✗ |
| ptt_20260810_191237_14 | 16.4 | 0.58 | 0.57 | 1.02 | 4.0 | 4.6 | ✗ |
| ptt_20260810_191857_15 | 38.2 | 1.62 | 1.18 | 1.38 | 3.4 | 3.8 | ✗ |
| ptt_20260810_201816_23 | 18.6 | 0.88 | 0.67 | 1.31 | 5.7 | 0.5 | ✗ |
| ptt_20260810_202517_26 | 17.4 | 0.87 | 0.74 | 1.18 | 2.3 | 2.3 | ✗ |
| ptt_20260810_210405_31 | 23.4 | 1.13 | 1.02 | 1.11 | 3.1 | 2.8 | ✗ |
| ptt_20260811_140406_37 | 26.4 | 1.13 | 1.05 | 1.08 | 4.1 | 5.5 | ✗ |
| ptt_20260811_140625_38 | 119.5 | 12.36 | 1.53 | 8.09 | 4.2 | 5.0 | ✗ |
| ptt_20260811_140857_39 | 34.7 | 1.32 | 0.99 | 1.34 | 4.5 | 3.3 | ✗ |
| ptt_20260811_144439_44 | 23.1 | 0.77 | 0.64 | 1.20 | 5.9 | 5.8 | ✗ |
| ptt_20260811_150737_50 | 47.5 | 1.20 | 0.90 | 1.32 | 5.4 | 5.7 | ✗ |
| ptt_20260811_150850_51 | 15.9 | 0.32 | 0.25 | 1.30 | 6.4 | 4.4 | ✗ |
| ptt_20260811_152807_56 | 18.9 | 0.91 | 0.76 | 1.21 | 3.7 | 3.8 | ✗ |
| ptt_20260811_155611_64 | 37.0 | 1.84 | 1.54 | 1.20 | 3.5 | 4.1 | ✗ |
| ptt_20260811_165252_71 | 41.7 | 1.98 | 1.25 | 1.58 | 5.3 | 4.0 | ✗ |
| ptt_20260812_104609_76 | 44.8 | 1.90 | 1.37 | 1.39 | 4.2 | 5.5 | ✗ |
| ptt_20260812_105130_77 | 27.2 | 1.18 | 1.08 | 1.10 | 3.6 | 3.3 | ✗ |
| ptt_20260812_105219_78 | 31.7 | 1.05 | 0.86 | 1.22 | 2.8 | 2.8 | ✗ |
| ptt_20260812_113133_83 | 15.4 | 0.64 | 0.51 | 1.26 | 9.5 | 9.6 | ✗ |
| ptt_20260812_113312_84 | 24.2 | 1.14 | 0.96 | 1.20 | 3.2 | 0.3 | ✗ |
| ptt_20260812_120831_85 | 21.6 | 0.78 | 0.82 | 0.94 | 4.1 | 4.6 | ✗ |
| ptt_20260812_121806_87 | 21.2 | 0.78 | 0.70 | 1.13 | 3.3 | 3.2 | ✗ |
| ptt_20260812_124302_89 | 20.7 | 1.03 | 0.93 | 1.11 | 4.3 | 4.3 | ✗ |
| ptt_20260812_135727_101 | 17.4 | 0.71 | 0.65 | 1.10 | 6.7 | 6.7 | ✗ |
| ptt_20260812_143316_103 | 20.1 | 0.88 | 0.81 | 1.09 | 5.0 | 5.0 | ✓ |
| ptt_20260812_150636_117 | 17.8 | 0.82 | 0.75 | 1.09 | 0.0 | 0.0 | ✓ |

Severe punctuation loss (batched under half of sequential density): `_155006_4`,
`_185744_12`, `_133317_38`, `_144631_50`, `_102433_67`, `_104646_73`, `_182823_5`,
`_201816_23`, `_113312_84`.

**If the RTX 5080 confirms the same picture:** it did not, per the measurement above — this
paragraph is kept for the record of what the fallback plan would have been. If a future
corpus *does* come back matching the Turing card (near-1x speedup), the simplest fix is
still to stop batching entirely (drop the `BatchedInferencePipeline` branch in `asr.py`, or
set `BATCH_ABOVE_SEC` past any real dictation length) rather than try to tune
`VadOptions.min_silence_duration_ms` inside the batched path — that was tried against the
reference utterance and turned out fragile (the same threshold value produced a different,
still-broken segmentation depending on how it was passed), so it isn't a safe dial.

---

## 11. Queue overlapping dictations instead of dropping the key press

**Where it stands today:** [`app.py`](pushtotalk/app.py)'s `_enqueue()` drops a `PTT_DOWN`
outright while `_busy` is set — i.e. for the whole tail of one utterance: VAD grace period,
transcription, archiving, paste. The OSD says "Still finishing the previous dictation ..."
and that recording never happened; whatever was said during it is gone. This was a deliberate
choice (see the docstring on `_enqueue`) to avoid a worse bug — queuing the key press so it
silently starts recording *after* the previous one finishes, seconds after the words were
actually spoken — but the fix it chose was "refuse the second press," not "make the second
press free."

**What it should do instead:** a spoken thought that runs long enough to want two breaths
should be splittable into two (or more) key presses, each captured immediately, each queued
for transcription, and each pasted in order once its turn comes — without the second press
ever being rejected or having to wait for the first press's decode to finish. Concretely:

- Pressing the hotkey starts a *new* recording immediately, regardless of whether an earlier
  recording is still being transcribed. The only thing that should block a new recording is
  another recording literally in progress (mic already open) — never "the GPU is busy."
- Each finished recording (audio + its own captured `_target_hwnd`, the same per-utterance
  target capture that already exists) is pushed onto a FIFO queue rather than transcribed
  inline.
- A single consumer drains the queue one item at a time — decode, then paste — so utterances
  land in the order they were *spoken*, not the order their decode happened to finish in
  (irrelevant today since there is one GPU and one model instance to serialize on anyway, but
  worth stating as the invariant the design must preserve).
- Nothing about "record now, decode later" changes single-GPU serialization of the actual
  inference — only the *recording* stops being gated on the *previous decode*.

**What has to change to get there — this is the hard part, not the queue itself:**

- The single `_busy` boolean has to split into two independent states: "is the mic capturing
  right now" (still exclusive — one Recorder, one stream) and "is there a backlog of
  unfinished transcriptions" (no longer exclusive with recording). `_start_recording` should
  only check the first.
- `self._target_hwnd` is a single field today because there was only ever one utterance in
  flight; with a queue, the paste target has to travel with each queued item instead of living
  on `self`, or utterance 2's paste target overwrites utterance 1's before utterance 1 gets to
  use it.
- **Media pause/resume needs reference counting, not edge-triggering.** Today pause fires once
  per `_start_recording`, resume once per `_finish`. With two overlapping utterances, a naive
  port would resume the paused music between utterance 1 finishing and utterance 2 still being
  transcribed — audible flicker. Pause on the first recording to start while the queue is
  otherwise empty; resume only when both the queue is drained and no recording is active.
- **The OSD/tray need a queued-depth state**, not just "recording / transcribing": what shows
  while recording #2 is captured but #1 is still decoding, and what shows while #1's paste
  happens and #2 is still recording. "Transcribing ... (1 queued)" is the minimum; item 5's
  panel is the natural long-term home for a real queue view.
- **Errors must not wedge the queue.** `_worker`'s existing catch-and-log-and-continue around
  each action is the right shape to extend to the transcribe/paste step — one bad item should
  not stop the rest of the queue from draining.
- **Archive ordering** (`_next_seq`, the stamp used for `dataset/*.mp3`) already increments
  per utterance regardless of when transcription happens, so this should fall out for free —
  worth double-checking once the queue exists rather than assuming.
- No cap on queue depth is needed: it is bounded by how many times a human can press a key
  before the GPU catches up, which in practice is very small.

---

## 12. Warn early that nothing is actually being captured, instead of only after decoding -- done, 2026-08-24; reopened 2026-08-29 (a red banner) and 2026-08-31 (the input that is quiet but not silent)

**The incident this is from:** dictating for 30 s-1 min into what turned out to be a dead
input — a mic muted or disconnected as a side effect of troubleshooting something else
(unplugged, wrong device left selected, physically muted) — with no way to know until the
whole recording had been spoken, captured, and sent to the model, only to get back "no
audio captured." The waste is entirely avoidable: whether the input is live is knowable
within a second or two, not only at the end.

**What exists already and is directly reusable:**

- `recorder.rms()` and the `MIN_RMS = 0.0002` threshold in
  [config.py](pushtotalk/config.py) already draw exactly this line — a silent room on the
  reference machine measures `0.00086` (a real, if quiet, room), so `MIN_RMS` is tuned to
  catch a truly dead device, not just a quiet speaker. Today it is only checked once, in
  `App._finish()`, *after* the whole recording is over.
- `recorder.LevelMonitor` already does incremental, low-cost level tracking for the
  microphone chooser's meter: it accumulates `sum_squares`/`count`/`peak` in the capture
  callback and hands back a windowed RMS on `read()`, resetting for the next window. That
  is the right shape for a periodic check *during* a live `Recorder` capture too — cheap
  per callback, no re-concatenating a growing minute-long buffer on every tick the way a
  naive "call `rms()` on everything captured so far" would be.
- The live-elapsed-counter idea in item 2 already establishes where a repeating tick during
  recording should live (an OSD-owned `SetTimer`, not a `threading.Timer` in `app.py`) —
  this wants the same kind of tick, so the two are worth building together if either one
  gets picked up first.

**What it should do:** while recording is in progress, sample the running level every
second or so; if it stays under `MIN_RMS` continuously for some short window (5 s is what
was asked for — long enough that a normal breath or a thoughtful pause before speaking
doesn't false-positive, short enough that it's still much cheaper than losing the whole
utterance), surface it in the OSD next to the `REC` status — something like
`REC ... — no sound detected, check the mic` — without stopping or discarding the
recording. The person holding the key decides what to do with that information; the
program must never auto-cancel a recording on this signal alone, because "quiet speech
that is nonetheless real audio" and "dead mic" are only reliably told apart at the
`MIN_RMS` boundary that already exists, and a false auto-cancel would lose a real dictation
outright, which is a worse failure than a spurious warning.

**Design notes:**

- This is a level check, not VAD/speech detection — "are there any fluctuations at all"
  is right, matching what the user asked for; it should not try to guess whether *speech*
  is present, only whether the input is alive. `vad_filter`/hallucination filtering already
  own the harder "was there meaningful speech" question post-decode, and this item
  shouldn't duplicate that.
- Reset the continuous-silence timer whenever the level crosses back above `MIN_RMS`, so a
  brief dead patch followed by real speech doesn't leave a stale warning on screen — the
  same warning should also need to clear itself once sound resumes.
- The end-of-recording check in `_finish()` (`level < cfg.MIN_RMS` → "No audio captured")
  stays as the authoritative final word regardless — this item is purely about surfacing
  the same fact earlier, not replacing that check.
- Worth deciding whether the 5 s threshold is a new `config.py` constant
  (`SILENCE_WARNING_MS`, alongside the comment-with-measurement convention every other
  constant in that file already follows) or reuses `MIN_REC_MS`/`TAIL_MS`'s neighborhood —
  it is a genuinely different knob from either, so a new one is more likely right.

**Done, and the new constant is what this item guessed it would be:**
`cfg.SILENCE_WARNING_MS = 5000`, its own knob, not a reuse of `MIN_REC_MS`/`TAIL_MS`.
`recorder.SilenceTracker(threshold, window_ms)` is the whole mechanism -- no clock of its
own, `now` passed in by the caller's tick, so the five-second window is walked in tests
without sleeping through it. The level it consumes comes from `Recorder.read_level()`, the
windowed `sum_squares`/`count`/`peak` read this item asked for, now factored into a
`_LevelAccumulator` shared with `LevelMonitor` rather than written twice. Measured cost in
the PortAudio callback: 5.2 us per 160-sample block (10 ms at 16 kHz), 9.6 us at 4410.

Everything this item insisted on is intact: it reports and never cancels, `_finish`'s
end-of-recording `MIN_RMS` check is untouched and still authoritative, the run clears the
moment the level crosses back above `MIN_RMS` so the warning cannot sit there stale, and it
is a level check rather than any attempt at speech detection.

**One thing this item did not anticipate, found while wiring it up and then fixed.**
`read_level()` distinguishes "no capture block arrived at all" (`None`) from "blocks
arrived and were digital silence" (`(0.0, 0.0)`) -- a distinction item 13 needs, to avoid
drawing a bar before there is anything to draw. The first version of `SilenceTracker`
refused to let a `None` start a silence run, on the reasoning that an absence of
measurement is not a measurement of absence. That reasoning is right for a single missed
window and wrong for a persistent one: it left a stream that opens and then delivers
*nothing at all* -- the most complete form of "nothing is being captured" there is -- as
the one case that never warned, while a muted device (which does deliver blocks, of zeros)
did. Now a `None` can *start* a run but can never *clear* one. The asymmetry is what makes
both cases come out right: any above-threshold sample clears whatever run a `None` started,
so the tick every recording opens with -- the stream really does deliver nothing for its
first ~40 ms, measured on WASAPI -- can never reach the end of the window on a live
microphone, while a stream that never delivers reaches it in five seconds.

**Reopened 2026-08-29, by the same owner, from the same kind of session: "если мы долгое
время видим, что ничего не записывается, то надо показать красный баннер, что ничего мы не
услышали. Я вот сейчас несколько минут потратил просто так."** What was built above was on
screen and did not help, for two separate reasons, both fixed:

* **It was not loud enough to be seen.** The warning changed the label to
  `REC -- no sound` and the *text colour* to a salmon (`OSD_FG_ERROR`) on the usual
  charcoal background. That loses the only contest that matters for this widget: being
  noticed out of the corner of the eye by someone who is talking at a microphone and
  looking at something else entirely. An alerting line now repaints the **whole window**
  in `cfg.OSD_BG_ALERT` -- a red banner -- with `cfg.OSD_FG_ON_ALERT` text on it
  (`OSD_FG_ERROR` is gone; salmon on that red is close to unreadable). `error=True` on an
  ordinary `show()` line paints the same way, because "this is not the normal course of
  things" is one signal and having two visual grammars for it would weaken both. Pinned by
  four integration tests that read the window's own corner pixels -- corners are the one
  part of the client rect no glyph, bar or reserved column can reach, so they are about
  the fill and nothing else.
* **The case that actually happened never reached this warning at all, and still does
  not.** `logs/pushtotalk.log` for 2026-08-29 23:31:48-23:32:02 has three takes (9.1 s,
  1.8 s, 1.7 s) where `faster_whisper` reports `VAD filter removed` the *entire* duration
  and the app answered "Silence -- nothing recognised". So the input was live enough to
  clear `MIN_RMS` -- the surviving raw capture of the third take measures rms 0.0029
  against a 0.0002 threshold, in bursts, with 53% of its 100 ms windows at exactly 0.0 --
  and neither `SilenceTracker` (which needs five *continuous* seconds under the threshold,
  and those bursts keep breaking the run) nor `_finish`'s end-of-recording check had
  anything to say. This item's own design notes are emphatic that it must stay a level
  check and not become a speech detector, and that is still right, so the fix is at the
  other end: `App._transcribe`'s empty-transcript branch, which had been a grey 1.8 s
  `"Silence -- nothing recognised"`, is now a red banner naming the microphone and how
  many seconds were just thrown away, up for `cfg.NOTHING_HEARD_MS` (9 s). That is the
  line the owner read three times without registering it.

**Reopened again the next morning, 2026-08-31, and this time the live warning was fixed
rather than argued away.** The paragraph that used to stand here said the live case needed
the speech detection this item rules out, and left it. That was too quick. The owner asked
for it to be measured instead, and it measures.

**The input this could not see.** `logs/raw_captures/ptt_20260831_100154_1.raw.wav`, 12.6 s,
the first real dead-input capture on file: after 1.0 s of true zeros while the stream
opened, a **flat** floor at rms 0.004 (-48 dBFS), peak 0.044, spectral peak at **59 Hz**
with nine times as much energy below 300 Hz as in the whole 300-3400 Hz speech band. Mains
hum, and no voice at any point -- `faster_whisper` removed 100% of it. rms 0.004 is
**20x `MIN_RMS`**, so the sliding window cleared on every single tick: the longest
continuous sub-threshold run in the whole recording was 1.0 s against the 5.0 s the warning
needs. A dead input is not always a silent one, and this item had only ever considered the
silent kind.

**Four sliding-window candidates were backtested first, and all four failed.** Corpus: all
248 `dataset/` recordings (decoded from the archived mp3 and streamed as 100 ms rms
windows, exactly what `Recorder.read_level()` hands the tick), plus the raw capture of a
real dictation, against the one real dead capture and seven synthetic dead inputs
(digital silence; 59 Hz hum at -60/-48/-36 dBFS; hiss at -48/-40 dBFS; the intermittent
zero-and-burst shape seen on 2026-08-29). Scored on the most warning-like five-second
window each recording produced:

| candidate | quietest real speech | the real dead capture | verdict |
|---|---|---|---|
| loudest 100 ms in the window | -47.0 dBFS | -45.2 dBFS | overlaps |
| max-to-min spread | 2.9 dB | 5.1 dB | overlaps |
| 90th-to-10th-percentile spread | 1.6 dB | 2.3 dB | overlaps |
| peak over median | 1.1 dB | 2.6 dB | overlaps |

Every one of them puts a real dictation on the wrong side of the dead capture, and they all
fail for the same reason: **during a pause in a real dictation the input *is* just the noise
floor**, so there is nothing inside those five seconds to tell apart. The spread-based ones
additionally never fire at all on the intermittent shape (152 dB of "spread" between a zero
window and a burst). This is the measured version of what this item said in prose in
2026-08-24, and it is worth keeping precisely because it is negative: a sliding-window
level rule cannot do this, at any threshold.

**Changing the question makes it separable.** Not "what do the last five seconds look
like" but "**has this input, at any point since the recording began, been as loud as a
microphone with somebody talking into it**" -- latching, not sliding. A pause proves
nothing, but the speech before it already did, so the pause cannot raise a warning. Scored
as seconds of warning actually on screen (a recording shorter than `SILENCE_WARNING_MS`
cannot show one at all -- the first pass of this scoring got that wrong and counted three
2-4 s dictations as failures):

| threshold | real dictations that would warn | total false-warning time | dead inputs caught |
|---|---|---|---|
| -48 dBFS | 0 / 249 | 0.0 s | 2 / 8 |
| -44 dBFS | 1 / 249 (0.4%) | 6.2 s | 6 / 8 |
| **-40 dBFS** | **1 / 249 (0.4%)** | **9.9 s** | **6 / 8** |
| -36 dBFS | 1 / 249 (0.4%) | 9.9 s | 7 / 8 |
| -34 dBFS | 1 / 249 (0.4%) | 10.2 s | 8 / 8 |
| -30 dBFS | 2 / 249 (0.8%) | 12.2 s | 8 / 8 |

The gap it lands in: the quietest archived dictation *long enough to warn at all* peaks at
**-28.3 dBFS**, the real dead capture peaks at **-43.1 dBFS**, and nothing lies between
them.

> **Superseded 2026-09-07 -- those two numbers are different quantities and the threshold
> derived from them was wrong.** -28.3 dBFS is a *peak* level, -43.1 dBFS is a *window
> RMS*, and the tracker only compares window RMS. Re-measured on 384 archived dictations:
> 0 of 384 fall under 0.01 by window peak, but **137 of 384 (35.7%) raised the warning**
> by window RMS. `MIN_SPEECH_RMS` is **0.002** now (0 of 384 false positives; the 5 raw
> captures that still warn all produced no transcript). The mains-hum case is no longer
> covered -- no RMS threshold separates it from quiet speech, and the sample itself is no
> longer on disk. A spectral rule (that capture had 9x more energy below 300 Hz than in
> the speech band) is the open work, and needs a fresh capture of the failure first. Full
> numbers in CLAUDE.md's "A dead input is not always a silent one"; regression tests in
> `tests/test_recorder_level.py`.

`cfg.MIN_SPEECH_RMS = 0.01` (-40 dBFS, 50x `MIN_RMS`) sits 11.7 dB below the first
and 3.1 dB above the second. -34 catches one more synthetic, and the false-positive count
is identical from -44 to -34, so the choice inside that plateau is only about which side to
keep headroom on: the speech side has 249 samples and the dead side has one, so the
threshold sits at the end that protects the side that was actually measured. The two dead
inputs still missed at -40 are the synthetic hum at -36 dBFS and the synthetic hiss at
-40 dBFS, both built deliberately at or above the threshold -- they sit in real speech's
own range and no level rule that must not fire on real speech can reach them.

Two checks on the corpus itself, since it is archived mp3 rather than raw float32: the one
recording that exists in both forms shifts this metric by **-0.40 dB** through the mp3
round-trip, negligible against an 11.7 dB margin. And the single false positive
(`ptt_20260829_235436_1`, 9.9 s of warning in a 75 s dictation) is from the same evening as
a microphone that was demonstrably half-dead -- its first loud sample does not arrive until
14.9 s -- so it may not be a false positive at all. It is counted as one anyway.

**What shipped.** `recorder.QuietInputTracker`, a sibling of `SilenceTracker` rather than a
replacement, and `App._rec_frame` ORs the two (updating both every tick -- each verdict is a
function of every sample it has seen, so short-circuiting one would leave a hole in its
history). They answer different questions and neither subsumes the other: an input that
**dies halfway through** an utterance has already cleared the latch, and only the sliding
below-`MIN_RMS` rule can still notice it. The log line says which of the two fired.
Everything this item insisted on still holds -- it reports, never cancels, `_finish`'s
`MIN_RMS` check is untouched, and the warning clears itself the moment a loud enough sample
arrives, which is exactly what makes a threshold this close to speech affordable: being
wrong costs a banner that goes away, not a dictation.

---

## 13. A live level meter in the `REC` OSD instead of the plain `REC ...` text -- done in full, 2026-08-24 (rectangle bar, then the icon-shaped fill)

**What:** while recording, show the microphone's actual level moving in real time — a
filling bar, à la the meter Windows' own volume mixer draws, rather than a static
`REC ...` string. Two birds: it is a nicer thing to glance at than plain text, and it
*is* item 12's silence warning without needing a sentence — a bar that visibly isn't
moving tells you the mic is dead faster and more plainly than any words would.

**The pieces for this already exist, on both sides:**

- [`osd.py`](pushtotalk/osd.py)'s `StatusWindow.show()` already takes a `progress: float`
  and paints a filled bar under the text (`_track_brush`/`_fill_brush`, drawn in
  `_on_paint`) — built for the transcribe-percentage bar, but the widget itself has no
  idea what the fraction *means*. `REC` and `Transcribing` never overlap, so the same bar
  can serve double duty: a live level while recording, a decode fraction while
  transcribing — no new paint code needed for a first, rectangular version.
- [`micui.py`](pushtotalk/micui.py)'s microphone-chooser meter has already solved the
  "level to bar" mapping this wants to copy, not reinvent: `recorder.dbfs()` for a
  floor-clamped dB value, `(level_db - floor) / -floor` to normalize it to 0..1, and
  `cfg.METER_CLIP_DB` to flag when the input is clipping. Match that curve instead of
  inventing a second one — a linear RMS-to-bar mapping (no dB) would make ordinary speech
  barely move the needle, which is the opposite of legible.
- The cheap incremental level read this needs from a live `Recorder` capture is the exact
  same thing item 12 needs — `recorder.LevelMonitor`'s windowed
  `sum_squares`/`count`/`peak` accumulated in the capture callback, read and reset on a
  timer, rather than re-running `rms()` over the whole growing buffer every tick. Build
  that plumbing once and both items use it.
- The tick that drives the repaint is the same mechanism item 2 already proposes for a
  live elapsed-seconds counter: an OSD-owned `SetTimer`, ~100 ms, not a `threading.Timer`
  in `app.py`. If item 2 lands first, this is "feed the same timer a level instead of a
  clock"; if this lands first, item 2 is the reverse.

**Design notes:**

- A real icon-shaped fill (the actual little-microphone-glyph-filling-from-the-bottom look
  Windows uses) is meaningfully more paint work than the rectangle bar already in
  `osd.py` — GDI has no cheap vector fill-clip primitive, so that would mean either a
  bitmap mask or stacking small shapes to fake the icon outline. Worth doing only as a
  second pass, once the plain rectangle bar is confirmed to feel good — item 2's own
  `_ESTIMATE_CAP`/monospace-digit notes are a reminder of how many small legibility details
  a bar like this accumulates once you actually look at it moving.
- Item 12's continuous-silence timer is not wasted once the bar exists — it is still the
  right way to decide when to change the bar's *color* (e.g. the same red clip-highlight
  micui uses, repurposed as a "nothing for 5 s" cue) rather than only relying on the user
  to notice a flat bar on their own. The text warning in item 12 becomes a fallback for
  that same signal, not the primary one.
- Before any level sample has arrived (the first ~100 ms of a recording), there is nothing
  to draw a fraction for — same situation `_ProgressTicker` already handles for
  transcription, and the same fix applies: show plain `REC ...` text for that first tick,
  then switch to the bar once real data exists, rather than drawing a fake empty bar.
- Keep the label minimal while the bar is up (`REC`, not a full sentence) — the whole
  point is to stop fighting the bar for space in a small tooltip window.

**The rectangle-bar version is done; every prediction in this item held.** The existing
`progress` bar did serve double duty with no new paint code, `micui`'s dB curve was copied
rather than reinvented (`app.level_fraction` is `recorder.dbfs()` with `cfg.METER_FLOOR_DB`
then `(db - floor) / -floor`, clamped -- the same arithmetic `micui._tick` does), and the
`LevelMonitor`-shaped incremental read was built once and used by both this and item 12.
Pixel-level verification rather than "no exception": sampling the OSD's own DC on a real
144-dpi window showed the bar row uniformly background with `progress=None`, and 121 px of
fill in a 242 px inner width at `progress=0.5`.

Three details this item called out, all as it said:

- No bar until a real level sample exists. That opening window is not hypothetical -- a
  real WASAPI capture delivered nothing for its first ~40 ms.
- The label stays `REC` while the bar is up, and grows only to `REC -- no sound` under
  item 12's signal. That longer string is what the window is measured against, so the box
  is a little wider than `REC` needs during normal recording -- the deliberate price of
  never resizing mid-recording.
- Item 12's tracker drives the alert, as predicted, though it changes the colour and the
  label rather than only the bar's colour. It was the text colour alone (`OSD_FG_ERROR`,
  a salmon; 561 of 714 text pixels measured red-dominant) until 2026-08-29, when item 12
  was reopened because that was not enough to be noticed and the whole window became a red
  banner instead -- see item 12's own closing note.

**One decision this item did not foresee.** `read_level()` can return `None` mid-recording
(a window in which no block arrived) after samples have already been seen. The bar **holds
its last fraction** there rather than disappearing: flipping it off and back on for one
missed window is exactly the flicker the frozen geometry exists to prevent, and "no
measurement" honestly reads as "unchanged". Note that the *warning* deliberately does not
follow the same rule -- see item 12's closing note on the asymmetry.

**Still open: the icon-shaped fill.** This item is explicit that the
little-microphone-glyph-filling-from-the-bottom look is a second pass, needing a bitmap
mask or stacked shapes because GDI has no cheap vector fill-clip. Not attempted.

**Built the same day, once the owner confirmed the rectangle bar felt right -- and this
item's stated reason for deferring it turned out to be wrong.** "GDI has no cheap vector
fill-clip primitive" is not so: regions are exactly that primitive. The glyph is four
regions (`CreateRoundRectRgn` capsule, an elliptic ring intersected with a band for the
bracket, two rects for stem and foot) unioned with `RGN_OR`, selected with
`ExtSelectClipRgn(RGN_AND)` so a partial repaint stays partial, then two `FillRect`s --
track over the whole box, fill over the bottom N%. No bitmap mask, no stacked shapes.

Measured rather than asserted: the clip discards 69% of the glyph's bounding box (165 of
240 px stay background), the fill covers rows 10-19 exactly at `progress=0.5`, and
replacing the `ExtSelectClipRgn` call with `pass` fails four tests. Regions are cached per
DPI like the fonts, which matters more than it sounds -- `GetGuiResources` is dead flat at
9 GDI objects over 1000 repaints, while deleting the cache leaks exactly one handle per
tick (9 -> 409 over 400 repaints). Cost on the hook thread: 23 us per paint against the
rectangle's 8.3, i.e. 0.008% of the 300 ms `LowLevelHooksTimeout`.

The window is 66 px tall at 96 dpi instead of 50, reserved unconditionally from the first
tick so nothing moves when the first level sample lands. One honest gap: the glyph was
verified on a real window only at 96 dpi, which is what this machine reports; 120/144/192
are covered by arithmetic tests and an offscreen render, not by a physical display.

**Superseded on 2026-08-29 in one respect: the glyph is on the line, not under it.** The
owner asked for the microphone on the same row as the counter, so a live line is now
`[mic] REC 00:04.2` in one row -- `live_size` reserves the glyph's *column* rather than a
strip beneath the text, `live_text_left` is where the text starts, and `glyph_top` centres
the glyph on the row. Nothing about the glyph itself changed: same four regions, same
clip, same per-DPI cache, same fill-from-the-bottom. The window is 40 px tall at 96 dpi
instead of 66, and wider by the glyph plus one gap. The "reserved whether or not there is
a level to draw" invariant is unchanged, only turned through ninety degrees -- neither the
window nor the text inside it moves when the first sample lands, which is what
`test_live_size_reserves_the_glyph_column_with_no_progress_anywhere_in_sight` now pins.

That gap about the DPIs closed itself, incidentally: the machine reporting 96 dpi was the
*monitor the window happened to be on*, and item 23 established that this machine has a
144-dpi display as well. The glyph has now been rendered and read back pixel by pixel on a
real 144-dpi window -- see the item 23 verification -- not only at 96.

---

## 14. A second, distinct run-on-tail degeneration — ALL-CAPS on the *sequential* path, not reproducible from the archived clip

**Why this is here:** the owner reported `ptt_20260817_230856_13` (`dataset/`, 162.5 s,
23:07 on 2026-08-17) coming back correctly transcribed up through "...и так мы
двигаемся. Но..." and then flipping to a run-on, almost unpunctuated, **ALL-CAPS** tail
for the rest of the utterance (log: `1451 chars | rec 162.5s | asr 75.0s`). This looks
like the run-on-lowercase bug already in CLAUDE.md's "Known limitations", but that entry's
root cause is specific to `BatchedInferencePipeline` skipping resegmentation on a single
huge VAD chunk — and this utterance did **not** go through the batched path.

**Confirmed from code + settings, not assumed:** `settings.json` on this machine has no
`"batching"` key, so `settings.effective_batching()` resolves to `config.py`'s
`BATCHING_ENABLED = False` (set earlier the same day by item 10). `Engine.transcribe()`
only takes the `BatchedInferencePipeline` branch when `self.batching and duration >
BATCH_ABOVE_SEC`; with `self.batching` false, this utterance — despite being 10x over
`BATCH_ABOVE_SEC` — went through plain `WhisperModel.transcribe` (sequential). So the
already-documented batching root cause does not apply here; this is a different failure
reachable from the path that was supposed to be the safe one. (`batching`/`BATCHING_ENABLED`
were later folded into the more general per-machine settings mechanism as `batch_mode`/
`BATCH_MODE` -- see CLAUDE.md and item 10 above; `self.batching` false above reads today as
`self.batch_mode` resolving to something other than `"batched"`, or `"adaptive"` with the
utterance under `BATCH_ABOVE_SEC` -- same effect, new name.)

**What was measured (2026-08-17, this machine, GTX 1650 Ti):** the archived
`dataset/ptt_20260817_230856_13.mp3` decoded through `WhisperModel.transcribe` with the
exact production options (`hotwords`, `initial_prompt` from `HOTWORDS`, `vad_filter=True`,
`compute_type=int8_float16` from `settings.json`, everything else at faster-whisper's
defaults, i.e. `condition_on_previous_text=True` and the built-in `(0.0, 0.2, 0.4, 0.6,
0.8, 1.0)` temperature-fallback schedule):

- **6 repeats, byte-identical every time, no degeneration.** 17 segments, 1625 chars,
  46–52 s each (one outlier at 81 s, same text — a scheduling hiccup, not a different
  decode). Every segment's `temperature` was `0.0` (the fallback schedule never had to
  fall back) and the upper-case letter fraction never exceeded 0.07 outside single
  interjections ("Вот.", "Но...") that are legitimately capitalised. `VAD filter removed
  0.3 s` of the 162.7 s clip — essentially the same "no real pause anywhere" shape as
  production's own log line (`VAD filter removed 00:00.272`).
- The bug **did not reproduce**, on the exact code path, the exact options, and (per
  `settings.json`) the exact compute type production used.

**What that non-reproduction means:** VAD applies before either branch and found almost
no silence in both the buggy run and every local repeat — consistent, not the
differentiator. The sequential path's own ~30 s internal windowing (timestamp tokens,
`condition_on_previous_text`) is exactly the mechanism CLAUDE.md credits with fixing the
batched bug, and it ran here too, so "no resegmentation at all" is not what happened
either. What's left is that the archived clip differs from what production actually fed
the model: `dataset/*.mp3` is encoded by `archive.py` from the same float32 buffer the
live model saw, but **mp3 is lossy** — decoding it back is not byte-identical to the
original PCM. The determinism measured above (6/6 identical) rules out GPU-kernel
nondeterminism as the reason it doesn't reproduce; it does not rule out the mp3 round-trip
having perturbed the samples just enough to avoid whatever knife-edge triggered the
original decode. There is no way to test that directly — the raw pre-encode PCM was never
kept (nothing in this project's design keeps it; see "Archiving" in CLAUDE.md).

**Two levers tried anyway, against the (non-buggy) archived clip, as a check on whether
either is worth reaching for if this recurs:**

| variant | segments | chars | notes |
| --- | ---: | ---: | --- |
| production options (baseline) | 17 | 1625 | clean, correct case throughout |
| `condition_on_previous_text=False` | 21 | 1051 | **35% less content** — the clip fragments into short 1–3 s segments once context stops carrying forward, and the tail degrades into a hallucinated echo of the `HOTWORDS` term list (`"StandaloneTrackingSocket RemoteTracking ImGui nRF52840 cpu"` as if spoken) — the exact echo-the-prompt-back failure `INITIAL_PROMPT` was added to suppress, per CLAUDE.md |
| no `hotwords`/`initial_prompt` | 18 | 1376 | stays correctly cased, but the tail decodes into `"Спасибо за просмотр!"` — the trailing-silence subtitle hallucination the initial prompt and `HALLUCINATIONS` blocklist exist to stop |

Neither lever is a safe general fix on this evidence: turning off context conditioning
traded the (unreproduced) caps bug for a documented, worse failure (prompt-echo
hallucination, and a third of the transcript missing); dropping the prompt reintroduced
the subtitle-credit hallucination the prompt was added to kill. `float16` compute type was
not tested against this clip — a second model instance approached this GPU's 4 GB VRAM
ceiling with the live app already resident and was killed rather than risk destabilising
the machine's own dictation; this remains unverified here and would need either the RTX
5080 or a moment where the live app can be stopped first.

**Best-supported hypothesis, not proven:** this is Whisper's own documented long-context
failure mode — a temperature-fallback on one segment (quality thresholds failed at
temperature 0, so the decode retried at a higher temperature) can leave the model "stuck"
producing degenerate text (unpunctuated, or here upper-case) for the remainder of the
audio once `condition_on_previous_text` feeds that segment's text forward, because there
is no later point where the context resets. This is reported independently of this
project: [SYSTRAN/faster-whisper#1130](https://github.com/SYSTRAN/faster-whisper/issues/1130)
("some English is output as all uppercase" — unresolved, no fix merged) and
[openai/whisper#194](https://github.com/openai/whisper/discussions/194) (long audio
"stuck in a no-punctuation mode" partway through, a maintainer attributing it to the
temperature-fallback prompt-reset rule and the model then "deciding to go without
punctuation from there" with no recovery). Both are the same shape as this utterance: long
audio, no clean recovery point, one bad segment poisoning everything after it — plausible,
not confirmed, because the production run's own per-segment `temperature`/`avg_logprob`
were never logged and the exact input that triggered it cannot be replayed.

**Relationship to the batched/lowercase bug in CLAUDE.md:** same broad shape (very long,
pause-free speech losing casing/punctuation control for its tail) but a **different
mechanism** — that one is "no resegmentation happens at all" (batched VAD chunking, fixed
by not batching); this one happens on the very path that was supposed to be safe from it,
and best evidence points at Whisper's own temperature-fallback context-collapse rather
than anything specific to this project's chunking. Kept as a separate item rather than
folded into that bullet for that reason — CLAUDE.md's bullet now cross-references this one
instead of restating it.

**Diagnostics added, 2026-08-17, so the next occurrence doesn't need a repro session:**
`asr.py`'s `Engine.transcribe()` now logs which pipeline actually ran
(`pipeline=sequential` / `pipeline=batched`) plus one summary line per real utterance —
segment count, the worst `avg_logprob`/`no_speech_prob`/`compression_ratio` seen, and how
many segments needed a temperature fallback. If any segment looks like this bug (an
all-caps segment, or a long segment with almost no punctuation — both known shapes, see
`asr.py`'s `_Diagnostics`) it also logs the full per-segment breakdown at `WARNING`, so the
evidence needed to confirm or rule out the temperature-fallback hypothesis is captured
automatically instead of depending on the dataset clip still reproducing it later.

**Next step if it recurs:** read the new per-segment log line for that utterance first —
if `temperature_fallbacks > 0` on or just before the point where the transcript degrades,
that confirms the hypothesis above and the fix to look at is upstream (there is no
supported "reset context after a bad segment" option in faster-whisper today per #1130).
If `temperature_fallbacks` is 0 throughout, the hypothesis is wrong and this needs
reopening from scratch with real per-segment evidence for the first time.

---

## 15. The OSD progress bar's self-calibrating RTF estimate is noisy, not converging to a tight number — fixed, see below

**Why this is here:** `app.py`'s `_ProgressTicker` shows a live "Transcribing ... N%" bar
before any real per-segment progress exists, using `elapsed / (speech_seconds *
self._asr_rtf)`, where `self._asr_rtf` is a running exponential moving average
(`sample_rtf if None else 0.5*prev + 0.5*sample`) of `(asr_ms/1000)/speech_seconds` from
every previous dictation this session. Never measured against real decode times before.

**Measured, 2026-08-20 (this machine: RTX 5080, `float16`):** every one of the 386
`dataset/*.mp3` files, replayed in chronological order (oldest stamp first — matching
session order), decoded sequentially with production options, simulating exactly what
`_ProgressTicker`/`App._asr_rtf` would have done live: before each file, note the
running `rtf`; decode it and record the real `duration_after_vad` and real decode time;
compute what the ticker would have predicted (`duration_after_vad * rtf_before * 1000`)
and the error against the real decode time; update `rtf` with the file's own real numbers,
same formula as `app.py`.

| | |
| --- | --- |
| Files with no prior `rtf` at all (bare elapsed-time text, no bar possible) | 1 of 386 — only the very first dictation of the session, as expected |
| Mean absolute error, all 385 predicted files | **53.1%** (mean signed **+31.1%**) |
| Mean absolute error, steady-state (excluding the first 8, n=377) | **53.4%** (mean signed **+31.1%**) |
| Steady-state, first half vs. second half of the remaining sequence | 69.5% → 37.3% |

**Reading it:** the estimate does not converge to anything tight. Excluding the first 8
files (the usual "let the average settle" adjustment) barely moves the number at all —
53.1% → 53.4%, i.e. *slightly worse*, not better — so "not enough history yet" is not what
is limiting accuracy here. Splitting the steady-state remainder in half does show real
improvement over the session (69.5% mean abs error in the first half, 37.3% in the second),
so more history is not worthless, but even by the second half of a 386-utterance session
the typical prediction is still off by more than a third. The likely reason: per-utterance
realtime factor is itself noisy from file to file (a run of short utterances with little
silence decodes at a different effective rtf than a longer one with more VAD-trimmed
pauses), and a single EWA of one scalar can only track the *level* of that quantity, not
its file-to-file scatter — more history narrows where the average sits, it does not shrink
the spread around it.

**Bias:** consistently positive (+31.1% signed, both overall and steady-state) — the
estimate systematically predicts a *longer* decode than actually happens. In terms of what
the owner sees: the bar under-reports progress for most of the decode (its implied total is
too large) and then jumps to done sooner than the bar's own trajectory suggested, rather
than the reverse (a bar that reads "done" and then keeps running). This is a real, mild
UX texture worth knowing about, not a correctness bug — `_ESTIMATE_CAP` (0.99) already
means the bar never claims 100% before the real per-segment fraction confirms it.

**Data for a follow-up:** every file's `duration_after_vad`, `actual_ms`, `rtf_before`,
`predicted_ms`, `error_pct`, `rtf_after` was saved to `rtf_benchmark.json` (in the
scratchpad directory that produced this measurement — not committed, ask for a fresh run
if the file is gone) so a different estimator (a windowed average instead of an EWA, a
median instead of a mean, bucketing by utterance length) can be backtested against the same
385 real decode times without re-running any GPU decoding.

**Resolved, 2026-08-20, using exactly that saved data.** First, the bias: the same 386-file
replay's per-file RTF (`actual_ms/1000 / duration_after_vad`) shows the outlier shape this
item predicted — most files sit around 0.05–0.06, a handful sit at 0.10–0.26 (the three
`_182823_5`/`_130506_55`/`_140625_38` files already named in item 10's outlier list, decode
running several times slower than length alone predicts, same temperature-fallback shape as
the "Known limitations" degeneration bugs), and one very short utterance
(`ptt_20260803_122732_84`, 1.8 s of speech, 6.0 s of decode) spikes to rtf **3.36** — over
60x the typical value. That one sample alone drags the EWA from 0.050 to **1.71** in a
single update (`rtf_after` in the saved JSON), which the EWA then only halves away each
subsequent file — a direct, visible mechanism for the measured +31% systematic
over-prediction, not merely a plausible story.

Backtested against the same 386-file sequence, in increasing order of complexity: a
different EWA alpha (swept 0.2–0.9) only trades reactivity for lag and never drops mean
absolute error below ~47%; EWA with the sample clipped to a multiple of the running
estimate before blending (directly targeting the outlier mechanism above) does better but
tops out around 32% MAE / +8% bias at the best multiplier tried; a trimmed mean of the last
8–30 samples lands around 29–31% MAE with a residual +4–10% bias depending on window and
trim. A plain **median of the last N per-file samples**, no outlier detection at all,
beat all of them: **27.9% MAE, +1.7% bias** at N=10 (essentially flat for N=8..20, so 10 was
picked for being round, not for sitting at a measured peak) — because an outlier that stays
a minority of the window simply does not move a median much, by construction. Duration-
bucketed calibration (short vs. long utterances) was not attempted: the plain median already
closed the gap the outliers created, so the extra machinery had nothing left to justify it.
Also notable: the median's worst single-file error across the whole replay was 159%, against
the EWA's worst of >4000% (the file right after the 3.36-rtf spike) — the tail improved as
much as the mean did.

**What changed:** `App._asr_rtf` (a single running scalar) became `App._asr_rtf_history`, a
`collections.deque(maxlen=cfg.RTF_HISTORY_LEN)` of per-utterance samples, and
`App._current_asr_rtf()` returns `statistics.median()` of it (or `None` before the first
dictation, same as before — the "no bar with no data yet" behaviour is unchanged).
`cfg.RTF_HISTORY_LEN = 10`. See CLAUDE.md's decision entry for the final numbers and
`tests/test_app.py`'s "OSD RTF calibration" section for the regression tests, including a
small baked-in fixture shaped like the real outlier that asserts the new logic recovers
where a naive EWA would still be visibly off.

---

## 16. A third run-on-lowercase instance, on the sequential path this time — `speech_pad_ms` is a promising, unconfirmed lever

**Why this is here:** `dataset/ptt_20260824_120803_6.mp3` (589.0 s, RTX 5080, `float16`,
sequential path — `batch_mode` resolving to something other than `"batched"`/
`"adaptive"`-over-threshold on this machine) produced a transcript with a run-on,
unpunctuated, all-lower-case stretch covering roughly the opening third to half of the
text, plus a separate 13x-repeated-word glitch ("Подчинение" x13) elsewhere in the same
decode. This is neither of the two shapes already in CLAUDE.md's "Known limitations": not
the batched-VAD-single-chunk bug (this file went through the sequential path), and a
different shape from item 14's ALL-CAPS sequential-path bug (lower-case here, not upper,
and the repeated-word glitch has no counterpart in item 14's writeup). A sequential re-decode
with the same production options (VAD on, default `vad_parameters`) came back clean of the
13x-repeat glitch and was saved as `dataset/ptt_20260824_120803_6.fixed.txt` via
`archive.write_correction()` — but that correction *itself* still had the unpunctuated-
opening problem, just with a different extent.

**The same non-reproduction pattern item 14 already established, a third time.** Two
decodes of the identical archived `.mp3`, same session, same production options, gave
different boundaries for how much of the opening stayed unpunctuated — 20%, 30%, and 48%
of the transcript were each observed at different points depending on exact decode
parameters, not a single reproducible cutoff. Item 14 found the same thing on a different
machine, for a different (ALL-CAPS) failure shape, and attributed it there to the
mp3 round-trip (`float32 → int16 → libmp3lame → float32`) being lossy enough to move a
knife-edge decode onto the other side of whatever threshold triggers the degeneration. That
explanation is consistent with what was seen here too — nothing here contradicts it — but
it was not independently re-derived this session; this item is additional evidence for the
same open problem, not a re-proof of the mechanism.

**What was measured:** a 285 s slice (the recording's opening, trimmed to the region where
the degeneration was worst) was re-decoded 7 ways through the real
`pushtotalk.asr.Engine`/`WhisperModel`, production `hotwords`/`initial_prompt` from
`settings.effective_hotwords()`/`initial_prompt_for()`, `vad_filter=True`:

| variant | punct / 100 chars | temperature fallbacks |
| --- | ---: | ---: |
| baseline (production defaults) | 0.46 | 7 |
| peak-normalized audio | 0.33 | 6 |
| +300 ms padding at the start of the clip | 0.25 | 7 |
| -150 ms trimmed from the start of the clip | 0.30 | 3 |
| `vad_parameters={"min_silence_duration_ms": 500}` | 2.53 | 5 |
| `vad_parameters={"speech_pad_ms": 600}` (default 400) | **6.70** | **0** |
| `condition_on_previous_text=False` | 1.53 | 0 |

**Reading it:** loudness normalization and start-of-clip time-shifting (padding or
trimming a few hundred ms) made essentially no difference — all four of those rows sit in
the same broken 0.25–0.46 punct-density range the baseline does, which rules out "quiet
audio" and "frame/VAD misalignment at the very start of the clip" as the cause.
`min_silence_duration_ms=500` (the lever item 10's batching-bug entry already tried and
called fragile there) moved the needle some (2.53) but nowhere near a fully punctuated
transcript. `condition_on_previous_text=False` zeroed the temperature fallbacks and roughly
tripled punct density over baseline (1.53) — a real improvement, but far short of clean,
so conditioning-collapse alone does not explain the whole effect either, consistent with
item 14's finding that turning conditioning off is not a safe general fix (it traded one
failure for a different one there). **`speech_pad_ms=600` was the only variant that came
back fully punctuated and correctly cased with zero temperature fallbacks** (6.70 punct/100,
against baseline's 0.46) — a lever not tried by either of the two existing "Known
limitations" entries, and one that had not occurred to either investigation before now.
That it worked while `min_silence_duration_ms` (a different VAD parameter) only partially
worked points at VAD chunk *boundaries* specifically — how much audio padding is kept
around a detected speech region — rather than at silence duration thresholds or at
context-conditioning collapse on their own.

**Explicitly not yet confirmed, and not ready for a `config.py`/`settings.json` change:**

- Each of the 7 variants above was run **once**. There is no repeat-decode check for
  determinism the way item 14's investigation ran 6 repeats before drawing any conclusion —
  and this item's own opening paragraph shows the underlying bug's boundary is *not* stable
  between decodes of the same archived audio, which is exactly the situation where a
  single favorable run is the weakest kind of evidence.
- The 285 s slice is not the full 589 s recording, so "fixed the opening" was checked
  directly but "stays clean for the rest of a long recording" was not checked by this
  measurement (see the next paragraph for where that check actually happened).
- Proper validation, before `speech_pad_ms` is considered for anything beyond a one-off
  `.fixed.txt` correction, needs the same rigor item 14 used: 5-6 repeat decodes each of
  baseline and `speech_pad_ms=600` on this same clip, checking whether either one is
  byte-identical across its own repeats and whether `speech_pad_ms=600` reliably beats
  baseline every time or only found a lucky decode once.

**Applied narrowly, not generally:** the full 589 s file was re-decoded once with
`vad_parameters={"speech_pad_ms": 600}` (VAD otherwise at its defaults) through the same
`Engine`/`WhisperModel` path, and it came back fully punctuated and correctly cased for the
whole recording, zero temperature fallbacks, no repetition glitch (max consecutive
repeated-word run of 2, an ordinary emphatic repeat — "рос, рос, рос" — not the earlier
13x glitch). That transcript replaced the previous `dataset/ptt_20260824_120803_6.fixed.txt`
via `archive.write_correction()` — the same function `ptt review`/`ptt fix` use — as the
best-available correction for *this one recording*. That is item 6's per-recording
`.fixed.txt` mechanism doing exactly what it is for; it is **not** a `settings.json` or
`config.py` change, and should not be read as one. Given the single-run caveat above, even
this one file's clean result should be read as "the best take obtained so far," not as
proof the setting would hold up on a repeat decode of the same audio.

**Update, same day — `speech_pad_ms=600` overcorrects; `500` is the better candidate.**
`600` fixed the opening/repetition bug on the full 589 s file, but a closer read of that
same decode found a second cost that had not been checked for when `600` was first tried:
it also drove the ellipsis count from baseline's roughly-natural rate up to something that
reads like an artifact, not speech. A third full-file decode at `speech_pad_ms=500` was run
to see whether a smaller nudge could get the same fix without that cost:

| variant | punct / 100 chars | "..." count (full file) | temp. fallbacks | opening/repetition bug |
| --- | ---: | ---: | ---: | --- |
| 400 (default, archived baseline) | 2.73 | 9 | — | present |
| 500 | 4.44 | 11 | 0 | absent |
| 600 | 8.99 | **104** | 0 | absent |

`600`'s 104 ellipses against baseline's 9 is an order of magnitude more sentence breaks of
that specific shape than the speaker's actual speech pattern produces — read in context,
these land on the speaker's brief natural pauses, which `speech_pad_ms=600`'s wider VAD
padding is evidently turning into spurious trailing-off markers rather than genuine
self-corrections. This is a real cost that the original single-run "came back fully
punctuated and correctly cased" framing above did not surface, because full punctuation
density was the only thing checked at the time. `500` fixes the same underlying bug — same
qualitative checks as before: no run-on unpunctuated stretch, no 13x repetition glitch, 0
temperature fallbacks — while landing at 11 ellipses, close to baseline's 9, and a read of
those 11 in context finds them consistent with genuine trailing-off/self-correction, not
artifacts of the padding.

This does not clear the "explicitly not yet confirmed" list above — it is now **two**
independent single-run measurements (`600` and `500`) that each fix the bug on this
recording rather than one, which is more evidence than before but still not item-14's
5-6-repeat determinism check, and the boundary-instability problem this item opened with
(the same archived audio decoding to different unpunctuated-fraction results depending on
exact parameters) has not been re-examined for either `500` or `600` specifically. What
this update changes is the ranking between the two candidates: if/when that repeat-decode
validation happens, `500` is the one worth validating first, not `600` — it reaches the
same fix at a much smaller, more baseline-like side effect.

`dataset/ptt_20260824_120803_6.fixed.txt` was updated again, from the `600` decode to this
`500` decode, via the same `archive.write_correction()` call as before. It remains item 6's
per-recording workaround mechanism, not a `settings.json`/`config.py` change — that
distinction from the paragraph above still holds, only the specific correction text
changed.

**Update, 2026-08-24 — the plumbing to try this per machine now exists, the fix itself is
still not confirmed.** `speech_pad_ms` was added as an eighth `settings.json` ASR override
key (`config.py`'s `SPEECH_PAD_MS = 400`, `settings.effective_speech_pad_ms()`/
`settings.set_asr_override(speech_pad_ms=...)`, `asr.py` reading it fresh per call via
`vad_parameters={"speech_pad_ms": ...}`, a numeric field on the chooser's "Model" tab),
exactly the same shape `batch_mode`/`compute_type` already use — see `CLAUDE.md`'s
`settings.json` section for the mechanism itself. The project-wide default in `config.py`
is unchanged at `400` (faster-whisper's own default). This owner can now set `500` from
the Settings window's Model tab without a `config.py` edit or a restart (it is read fresh
per transcription, no different from `batch_mode`), to keep using the better-supported
candidate above on live dictation while the underlying question — whether `500` actually
holds up under the repeat-decode determinism check this item's "explicitly not yet
confirmed" list still calls for — remains open. Adding the setting is not a verdict on the
fix; nothing above about single-run evidence or boundary instability has been re-examined.

---

## 17. `multilingual=True` lets temperature-fallback degeneration leak into foreign scripts — `speech_pad_ms=500` suppressed it on one case, but is not a reliable fix on repeat decode

**Why this is here:** `dataset/ptt_20260824_152550_2.mp3` (288.4 s) archived with a garbled
clause around 117–150 s — the same temperature-fallback degeneration shape as item 14/16
(`temperature=1.0`, `avg_logprob=-3.227` there vs. `-0.09..-0.23` elsewhere,
`temperature_fallbacks=7`) — but with a symptom neither of those items reported: the
degenerate stretch leaked **foreign scripts** into an otherwise all-Russian transcript —
German "ß", Spanish "niño", Korean Hangul, and a full hallucinated English sentence about
an "official application".

**Isolated to `multilingual=True` specifically, not just "a bad decode."** `asr.py` passes
both `language=cfg.LANGUAGE` ("ru", hard-pinned) and `multilingual=True` to
`WhisperModel.transcribe()`. `multilingual=True` makes faster-whisper re-run language
detection periodically rather than trusting the pin for the whole recording, and that
re-detection is exactly what can fire during a low-confidence/temperature-fallback window.
A/B, same exact-bytes `logs/last_captureBug.wav` (the rolling lossless debug capture, not
the archived lossy mp3 — see below), same pinned `language="ru"`, only `multilingual`
changed:

| `multilingual` | 117–150 s region | foreign script |
| --- | --- | --- |
| `True` (production) | degenerate (temperature fallback) | **present** (German/Spanish/Korean + an English hallucinated sentence) |
| `False` | still degenerate (temperature fallback did not go away) | **absent** — stayed 100% Cyrillic nonsense |

So `multilingual=True` is not the cause of the underlying temperature-fallback collapse —
that happened either way — but it is what lets the collapse manifest as script-leakage
instead of staying Russian-only garbage.

**`speech_pad_ms=500` (item 16's unconfirmed candidate) suppressed both symptoms together
on one decode of this clip** (temperature 0.0/0.6 instead of 1.0 in the 117–150 s window,
`avg_logprob` recovered to -0.25/-0.33, coherent content — "на C Sharp" instead of
nonsense) — `multilingual` was left at `True` for that run. That is a single decode, and it
does not separate "fixes the trigger" from "fixes the symptom": since the leakage only
happens *during* a fallback, removing the fallback removes the opportunity for it to leak,
without saying anything about whether `multilingual=True` itself is the right setting.

**Repeat-decode check, done for this item specifically (item 16 flagged this as missing
for its own `speech_pad_ms` candidate — this is that check, on this stamp):** the exact
`logs/last_captureBug.wav` bytes, same production `Engine`/`WhisperModel.transcribe()`
options, `multilingual=True` unchanged, `vad_parameters={"speech_pad_ms": 500}`, decoded
**8 times** in one process (model loaded once):

| clean (no foreign script, no temp ≥1.0 in 105–155 s) | count |
| --- | ---: |
| yes | 4 / 8 |
| no, degenerate but no foreign leak | 2 / 8 |
| no, degenerate **with** foreign leak | 2 / 8 |

**Not a reliable fix — roughly a coin flip on this clip**, not the single clean run this
item's evidence section above (and the session that produced it) might read as. This is
consistent with faster-whisper's temperature-fallback schedule using real sampling once
`temperature > 0` (no seed is exposed through `WhisperModel.transcribe()`'s API), so a
decode that falls back at all is expected to vary run to run — `speech_pad_ms=500` shifts
the odds of *needing* the fallback in the first place, it does not make the outcome
deterministic once one is triggered. `dataset/ptt_20260824_152550_2.fixed.txt` was saved
from one of the confirmed-clean repeats (via `archive.write_correction()`, same mechanism
as items 6/14/16) as the best-available correction for this one recording — not as
evidence that `speech_pad_ms=500` is safe to rely on.

**A third data point for the mp3-round-trip pattern (items 14/16) — now known to run
*either* direction.** The archived `dataset/ptt_20260824_152550_2.mp3` decodes **clean**,
no degeneration at all — the opposite of what the exact-bytes `logs/last_captureBug.wav`
showed for the same recording. Items 14 and 16 both found the lossy mp3 round-trip
(`float32 → int16 → libmp3lame → float32`) moving a knife-edge decode from *bad* (live) to
*not reproducible* (archived mp3), i.e. the mp3 hid a bug. Here it is the reverse: the mp3
hid a bug that *is* present in the exact live audio. Combined with items 14/16, the pattern
is now: the round-trip changes the outcome unpredictably in either direction, not "usually
erases the bug" — which makes the archived `.mp3` alone an unreliable way to judge whether
a fix actually worked, and is part of why this item's repeat-decode check above was run
against `logs/last_captureBug.wav`, not the archived `.mp3`.

**Recommendation — NOT YET ACTED ON, NOT YET VALIDATED AT SCALE.** This project only ever
wants Russian output, with inline English technical terms as an expected same-language
code-switch (exactly what `HOTWORDS`/`initial_prompt` already teach, not something
`multilingual` mode is needed for). There is no evident reason this app wants
faster-whisper re-detecting language mid-recording at all, so `multilingual=False` (with
`language` still pinned) is worth testing as a project-wide default. But this is a
single-stamp finding, and changing `config.py`'s default needs the same corpus-wide
rigor items 10/14 already used before trusting it — decode a real batch of
`dataset/*.mp3` files both ways and check for regressions, not just confirm this one case
stays fixed. **Do not make this change yet.** The owner's plan is a broader overnight
validation sweep across the dataset (repeat-decode determinism checks, `speech_pad_ms`
variations, and this `multilingual` question together) — that sweep is the right place
for this to be decided, not a one-off fix.

---

## 18. Two more repeat-tested `speech_pad_ms` data points, a live `settings.json` value that doesn't hold up, and two follow-on ideas

**Two more files, repeat-tested, both on the unpunctuated-run shape (not the
temperature-fallback/language-leak shape items 14/16/17 cover).** `speech_pad_ms=400`
(the true default) vs `500` (currently live in `settings.json` on this machine, see
below) vs `600`, 5 repeats each where run:

- `dataset/ptt_20260824_152550_2.mp3`'s opening region (0–150 s, the same file item 17
  covers for its *mid-utterance* region — this is a separate part of the same recording):
  `400` reproduced the bug **0/5 clean**; `500` also **0/5 clean**, and one of the five
  repeats additionally introduced fresh foreign-script leakage, the item-17 symptom, in a
  region item 17 did not itself flag; `600` was **5/5 clean**, byte-identical across all
  five, zero temperature fallbacks, correct punctuation and casing from the start. Minor,
  unrelated transcription-quality nits at `600` (dropped "АЦП", "10-пиновый" rendered as
  "десятипеновый") are not a punctuation/casing problem and not counted against it. One
  further single-run (not repeat-tested) decode of the same `600` setting against the
  archived, lossy `.mp3` (rather than the lossless `logs/last_captureBug.wav` used for the
  5 repeats) also came back clean and in agreement — one data point, not a repeat check.
- `dataset/ptt_20260824_163612_7.mp3` (41.0 s, otherwise a confident decode —
  `temperature_fallbacks=0`, `no_speech_prob=0.000`, `min_avg_logprob=-0.427`, no
  repetition or foreign-script garbage — so this is the unpunctuated-run bug in isolation,
  on a short clip, not entangled with item 14/16/17's degeneration): `400` reproduced the
  bug **5/5**, byte-identical to the archived transcript and to each other; `600` was
  **5/5 clean**.

Running tally across every file this session actually repeat-tested for `speech_pad_ms`
(item 16's own file is not re-listed here, see that item for its numbers):

| file | duration | bug shape | 400 clean-fraction | 500 clean-fraction | 600 clean-fraction |
| --- | ---: | --- | ---: | ---: | ---: |
| `ptt_20260824_152550_2` (mid-utterance region, item 17) | 288 s | temp.-fallback + language leakage | not repeat-tested | 4/8 | not repeat-tested |
| `ptt_20260824_152550_2` (opening region, this item) | 288 s | unpunctuated run | 0/5 | 0/5 (+1 fresh leak) | 5/5 |
| `ptt_20260824_163612_7` (this item) | 41 s | unpunctuated run | 0/5 | not tested | 5/5 |

**Reading it, with the same caution items 14/16/17 already insisted on:** `500` — the
value item 16 called "the better candidate" and that is currently live in
`settings.json` on this machine — has now failed repeat-testing on every case it has been
tried against (4/8 on item 17's file, 0/5 here, once with a fresh foreign-script leak of
its own). `600` — the value item 16 walked back for over-producing ellipses on one
full-file, single-run decode — is 5/5 on both cases repeat-tested in this item, and that
single-run ellipsis concern has itself never been repeat-tested, so it is not directly
comparable in rigor to these 5/5 results. Net: `600` is currently the more consistent
candidate of the two across everything repeat-tested so far (2 of 2 unpunctuated-opening
cases fixed 5/5; the one degeneration-region case, item 17's, has not been repeat-tested
at `600` at all). This is still only 2–3 files total, still nowhere near the full-corpus
validation items 10 and 14 used before either of *them* changed a project default — a
stronger signal than item 16/17 had alone, not a settled conclusion, and not something
this entry is recommending be acted on.

**`settings.json` currently holds `"speech_pad_ms": 500`, left over from mid-session
experimentation — confirmed by reading the file's actual content.** Per the finding
above, `500` has not survived repeat-testing on either file it has been tried against
since, and once introduced foreign-script leakage that wasn't there at baseline. The
owner was told this directly and chose, explicitly, not to change it right now, pending
their own planned overnight validation sweep (the one item 17 already describes at its
end). This paragraph is a note for whoever next looks at this machine's live settings —
"the current override is not the best-supported value by this session's own later
evidence" — not an action taken here: **`settings.json` was not touched by this entry.**

**Two follow-on ideas, floated but not built:**

- ~~`archive.store()` writes only `duration_s`/`asr_ms` to `<stem>.meta.json`~~ — **done,
  2026-08-24, and larger than this idea asked for.** The sidecar pile
  (`.txt`/`.raw.txt`/`.fixed.txt`/`.meta.json`/`.rating.txt`) collapsed into one
  `dataset/<stem>.json` per utterance, holding a **list** of decodes — each with its
  text, `raw_text`, `asr_ms` and the settings actually in effect for *that* decode — plus
  the rating and the correction. The settings come from the new
  `Engine.effective_options()`, which is also what `transcribe()` builds its kwargs from,
  so reported and used cannot drift apart. All 160 existing entries were migrated by
  `ptt migrate-archive` (idempotent, legacy files left untouched); their `settings` is
  `null`, visibly, because it is genuinely unknown — guessing it from today's config
  would recreate this very problem. See CLAUDE.md's "Archiving" decision.

  Two things this idea did not anticipate. **Durability had to become a requirement**: an
  overnight sweep appending for hours must never lose a completed pass, so
  `append_decode()` fsyncs and renames per call (~24 ms) and *raises* on failure rather
  than swallowing it the way `store()` does. And **`condition_on_previous_text` and
  `temperature` had never been reachable at all** — `asr.py` never passed them — even
  though items 14/16/17 all name temperature-fallback context collapse as the
  most-implicated mechanism and `condition_on_previous_text` is the channel it propagates
  through. Both are now overridable per call. Measured the same day on
  `ptt_20260824_152550_2`: `condition_on_previous_text=False` changes the transcript
  (3162 vs 3373 chars) and is 17% faster. Whether that is *better* is what the sweep
  below is for.
- **`tools/sweep.py` now exists and answers the "run several presets" half of the next
  idea from the command line rather than from a window** (2026-08-24): 8 presets over the
  whole archive, appending every result into the same records, resumable, interruptible,
  nothing buffered. Presets change one factor at a time from a `baseline` that states
  every knob explicitly — no arm inherits `settings.json`, precisely because this machine's
  `speech_pad_ms: 500` leftover would otherwise have made "baseline" secretly the pad500
  arm. `--dry-run` reports the plan: 160 recordings x 8 presets x 8 repeats = 10,240
  decodes, 8.3-12.5 h at the rtf measured on this GPU. **Its one methodological limit is
  the one this file already knows about**: it decodes the archived lossy `.mp3`, so arms
  are comparable to each other but not to the archived `.txt` — demonstrated during its own
  smoke test, where `ptt_20260819_162829_31` (archived as "Вадик, а ты на машине?") came
  back as a subtitle hallucination in all eight arms.

- Extend `ptt review` (`pushtotalk/review.py`) rather than building a separate window.
  The owner floated a UI for trying different decode parameters against an archived
  recording and diff-viewing the result, ideally running several presets at once.
  `ptt review` already has the core mechanism this needs (see `CLAUDE.md`'s "review
  window" decision: edit `HOTWORDS`, re-transcribe the same recording, compare against
  the archived text) — the natural extension is (a) exposing more knobs than just
  `hotwords`, starting with `speech_pad_ms` given this session's findings, and (b) a
  batch mode that runs a fixed list of presets against one recording and shows a
  diff-style comparison instead of one re-transcribe at a time. Not built.

---

## 19. A second local model as a post-ASR cleanup layer (fillers, false starts, abandoned thoughts)

**Moved out.** The desk research, four measurement passes, ten models, the golden-reference
methodology and every negative result now live in [LOCAL_LLM.md](LOCAL_LLM.md); the harness
is [`tools/llmclean/`](tools/llmclean/README.md). This entry stays for the item number,
which other entries cross-reference.

Where it stands, in four lines: llama.cpp with a Q4_K_M GGUF, not CTranslate2 (which works
in-process with no new dependency but is 4x slower); prompt v2 of the six in
`tools/llmclean/common.py`; `Qwen3-4B-Instruct-2507` at 554 ms median or
`YandexGPT5-Lite-8B` at 612 ms for slightly better edits. Not good enough to paste
unattended — best deletion precision measured is 42.2% — so it would ship as a suggestion
the owner confirms, if it ships. Not built.


---

## 20. The settings sweep: 8 presets over the whole archive, and the finding that the decodes are deterministic

**Run 2026-08-25, `tools/sweep.py --repeats 1`**: 1304 decodes, 0 failures, ~1.1 h wall
clock on the reference RTX 5080 (float16). Every result is in `dataset/<stem>.json` with
the settings that produced it, so none of the numbers below have to be trusted on
description -- re-derive them with `tools/sweep_report.py`.

Each arm differs from `baseline` in exactly one knob, and `baseline` states every knob
explicitly rather than inheriting `settings.json` (which held `speech_pad_ms: 500`, so an
inheriting "baseline" would silently have been the pad500 arm).

| arm | =base | dPunct | lost>1/2 | flag+ | flag- | decode s |
|---|---:|---:|---:|---:|---:|---:|
| baseline | 163/163 | — | 0 | 0 | 0 | 627 |
| prompt | 65/163 | **+0.265** | 4 | **0** | **7** | 539 |
| pad600 | 82/163 | -0.008 | **11** | 4 | 6 | 529 |
| pad500 | 93/163 | -0.040 | 8 | 4 | 6 | 483 |
| batched | 52/163 | +0.130 | **12** | 5 | 3 | **280** |
| no_condition | 131/163 | -0.094 | 8 | 0 | 1 | 452 |
| mono | 156/163 | -0.183 | 2 | 1 | 0 | 565 |
| temp0 | 159/163 | -0.002 | 0 | 0 | 0 | 525 |

`=base` is byte-identical transcripts; `dPunct` the mean change in sentence marks per 100
characters; `lost>1/2` files losing more than half their punctuation density (item 10's own
threshold, kept identical so the numbers are comparable); `flag+`/`flag-` files newly
matching / no longer matching `archive.looks_unpunctuated`.

**What this run says:**

- **`pad600` does not hold up.** Item 18 called it "the more consistent candidate" on 2-3
  files. Over 163 it fixes 6 flagged files but **breaks 4**, and loses more than half the
  punctuation density on 11 -- second worst after batching. `pad500` is the same shape
  (fixes 6, breaks 4, 8 files). Neither is better than `baseline`. Item 18 was explicit
  that it was not a settled conclusion; this is what unsettling it looks like.
- **`prompt` fixes the most and caused the single worst failure.** It is the only arm with
  a clearly positive punctuation delta, it fixed 7 flagged files and broke none, and
  `pad600`'s 6 fixes are a strict subset of its 7. But on `ptt_20260819_193118_51` (92 s)
  it degenerated into an English YouTube outro ending in "Bye bye." x30 where baseline
  ended cleanly in Russian. Both facts are one run of one arm; neither is a conclusion.
- **`batched` reproduces item 10 closely, on a bigger sample.** 2.24x faster by total
  decode time, and 12/163 = 7.4% of files lost more than half their punctuation against
  that item's own 8.4%. Independent replication of the trade, not a new finding.
- **`temp0` and `mono` are near no-ops** (159/163 and 156/163 identical). `temp0` differs
  only where a temperature fallback actually fired, which makes those 4 files the
  interesting ones. `mono` tripped the blocklist on 4 decodes against baseline's 1.
- **`no_condition` is 28% faster and buys nothing on punctuation** -- 8 files lost more
  than half, 1 flag fixed, none broken. It is a real lever (it changes 32 transcripts) but
  not obviously a good one.

**Two things this run taught about the measuring, not about the settings:**

- **`archive.looks_unpunctuated` is blind to the worst failure mode here.** The `prompt`
  degeneration is *well-punctuated* -- it is just English. Nothing that gates on that
  heuristic will ever see this class. What caught it was a "longest run of one repeated
  word" check, which is not in the codebase; it lives in `tools/sweep_report.py`.
- **A "foreign script appeared" metric is misleading without baseline's own output beside
  it.** `ptt_20260824_152718_3` (24 s) looked like pad600 introducing Japanese; baseline on
  the same file produces French. It is a recording with no intelligible speech where every
  arm hallucinates in a different language. `sweep_report.py` reports the delta but not
  baseline's own foreign characters, and should.

**A blocklist gap, concretely.** `Bye bye.`, `Have a great day.` and `please leave a
comment` are not in `HALLUCINATIONS`, so that entire English tail survived filtering. The
raw material is in the record.

**Answered 2026-08-26 by five complete repeats: the decodes are deterministic, so the
numbers above stand.** The caution this section originally carried -- "this is one repeat,
and item 18's lesson is that single runs do not survive repeat testing" -- turned out to be
the wrong worry. `--repeats 8` was started and stopped after repeats 1-5 finished (7715
sweep decodes, 0 failures, ~24 h). Across all 1418 (recording, arm) pairs with five
complete repeats, **13 differ between repeats: 0.9%**. The 4-repeat and 5-repeat numbers
are identical -- the same 13 pairs, the same 8 recordings -- so the fifth repeat found
nothing the fourth had not.

That reframes what repeat-testing is for here. Variation lives **between settings, not
between runs**, which is also why item 18 kept getting clean 0/5 and 5/5 splits rather than
anything in between: within one setting the result is stable. So the single-repeat table
above is reproducible, and `pad600` really does fix 6 recordings and break 4.

**Where the non-determinism does live is worth more than the rest of the sweep.** All 13
unstable pairs are concentrated in 8 recordings, and 7 of the 8 are long: 589, 145, 116,
115, 92, 87 and 53 seconds (the eighth is a 4 s clip with no intelligible speech, where
every arm hallucinates something different). Length is necessary but not sufficient --
only 6 of the 18 recordings over 60 s are unstable in any arm. Where a pair is unstable it
is *fully* unstable: 3-4 distinct texts out of 4-5 runs, not an occasional wobble. The
spread is large enough to matter -- `prompt` on `ptt_20260819_193118_51` ranges 1023 to
1729 characters, which means the "Bye bye." x30 degeneration recorded above is
**intermittent**, present in some runs of that arm and absent in others.

**So the useful next run is not more repeats of everything.** It is many repeats of the
handful of recordings that actually vary, which is where every degeneration bug in items
14/16/17 lives. 18 recordings over 60 s is 43 minutes of audio; 8 arms x 20 repeats over
just those costs 13-17 h -- the same GPU time as finishing repeats 6-8 over the whole
corpus, for 20 observations per unstable case instead of the 20th byte-identical copy of a
short phrase. `tools/sweep.py` has no `--min-duration` flag yet; that is the one-line gap
between this note and that run.

```
uv run python tools/sweep.py --repeats 8     # repeats 1-5 on disk, 6 partial; resumes
uv run python tools/sweep_report.py --repeat N
```

Worth adding before a long run, in rough order of value: a `--repeat`-aware report that
shows an arm's *consistency* across repeats rather than one repeat's numbers; the
repeated-word and length-growth checks promoted out of `sweep_report.py` into something
`archive.py` exposes, since they catch a class the existing heuristic cannot; and
combination arms (`prompt` + `no_condition` is the interesting one) once the single factors
have been repeat-tested.

---

## 22. Loose ends left by the repair bench (2026-08-25)

Small, concrete, and all of them noticed while building the review window's Run/diff pass
rather than guessed at. None blocks the workflow.

- **`hotwords` has no persistent editor any more.** The old "Re-run with these hotwords"
  button wrote `settings.json`; the new hotwords box is one of eleven per-call override
  fields and deliberately does not save (an experiment must not repoint the live dictation
  a background instance is doing at that moment). The key still exists and is still read
  fresh on every `transcribe()`; it is just set by hand now. A field in the chooser's
  "Model" tab, next to the other five ASR settings, is the obvious home for it — that tab
  is where a *preference* is made, which is exactly the distinction the review window is
  now on the other side of.

- **A whole-archive "apply these settings to everything" is one loop away.** The Run
  button decodes one recording under an arbitrary override set; `tools/sweep.py` decodes
  the whole archive under named presets. What is missing is the third: take whatever is in
  the panel right now and run it over every recording (or every one flagged `!`), so a
  candidate found on one bad dictation can be checked corpus-wide without dropping to the
  console and editing a preset. The pieces all exist.

- **Grouping is currently 6% *larger* on disk, and will stay that way until repeats
  happen.** Schema 2 stores each (preset, settings) pair once, but every decode on file
  today is a unique pair — one attempt per run, so only the nesting overhead is paid
  (1.93 MB → 2.04 MB over 171 records). This is not a problem, it is a note against
  quoting the format as a size win: it becomes one from the second repeat of any arm, and
  `tools/sweep.py --repeats 8` would make it dramatic.

- **The legacy sidecar readers are dead weight now.** `entry_text`, `entry_correction`,
  `read_rating`, `read_meta` and `legacy_record` all still fall back to `.txt`/`.raw.txt`/
  `.fixed.txt`/`.meta.json`/`.rating.txt`, which were deleted from `dataset/` on
  2026-08-25. They were kept because an instance running pre-change code would still write
  them until restarted. Once that is certainly no longer true anywhere, the fallbacks are
  deletable — cheap to regret, cheap to keep, so this is a note rather than a task.

- **Run no longer blocks the window -- done, 2026-08-25.** The decode runs on a worker
  thread and `_poll_run` picks the result up once per rendered frame, which is what let the
  Run button grow a real progress bar. The estimate behind it is the median real-time
  factor of the archive's *own* decodes, so the very first Run of a session already gets a
  percentage rather than waiting to calibrate. What is still single-threaded: the model
  load blocks the worker, not the window, and shows elapsed seconds instead of a
  percentage, because nothing here knows how long a 3 GB load takes.

- **An empty transcript is still recorded as a decode.** `app.py` refuses to archive a
  dictation that decodes to nothing; Run records it, because "these settings produce
  nothing on this recording" is a real and useful result (it happened immediately on
  `ptt_20260819_162829_31`, which is pure hallucination and comes back empty after the
  blocklist). Deliberate, but worth stating so it does not look like a bug.

**Added by the split-view pass (2026-08-25):**

- **A pane cannot show a coloured diff *and* be editable.** `My text (editable)` is a Dear
  PyGui input, which has no per-token colouring, so the pane opposite it draws the whole
  inline diff instead of its own half (`textdiff.side(..., "both")`). It works and nothing
  is hidden, but the editable side is the one place in the window where a change is not
  colour-coded. A read/edit toggle per pane would fix it and is not built. *(Still true
  2026-09-14, about the **Winner** pane -- the editable buffer is the kept answer now and
  `My text (editable)` is gone, but it is the same widget with the same limitation.)*

- **Neither pane scrolls in step with the other.** Two long transcripts side by side wrap
  differently, so line 40 on the left is not line 40 on the right, and each child window
  scrolls on its own. Synchronised scrolling needs the diff laid out on a shared line grid
  (blank filler lines opposite an insertion), which is a different renderer from the one
  that is there.

- **`Save as Reference` saves `_my_text`, never a pane -- resolved a different way,
  2026-09-07.** It did turn out to be the common path, and the owner's framing was sharper
  than this bullet's: the good text is usually a *decode*, so the affordance belongs on the
  decode **row**, not on a pane. Right-click a row -> "Make this the reference" writes it
  in one click; "Convert to reference and edit" loads it into the buffer without writing.
  `Save as Reference` itself is unchanged and still saves `_my_text` -- a reference is
  still something a person decided on, and pointing a *pane* at a decode is still not
  deciding. A `Save this pane as Reference` button was deliberately not added: it would be
  a third way to write one field, and the row menu already covers the case that made it
  tempting.

**Added by the reference pass (2026-09-07):**

- **A decode row is a selectable purely so a popup can hang off it, and left-clicking it
  does nothing.** `dpg.popup(parent=<table_row>)` is refused by Dear PyGui outright (item
  handler registry, `mvClickedHandler` inapplicable -- measured), so the `#` cell had to
  become an `add_selectable(span_columns=True)`. The pane combos are still the one
  selector, so the click clears its own highlight and prints a hint. If the owner finds
  themselves left-clicking rows expecting something, "show this decode in the right pane"
  is the obvious meaning -- but that is a decision about the window's one-selector rule,
  not a tidy-up. *(2026-09-14: still a selectable that answers a left click with a hint,
  but the row now carries the choice two cells to its left -- the A and B columns are
  clickable in their own right, which is what the hint points at, and the spanning
  selectable is gone so it cannot sit over them.)*

- **The right-click menu is not discoverable.** Nothing on screen advertises it except the
  line above the runs table ("right-click a row to make it the reference..."). A small
  button column per row would be discoverable and would cost horizontal space in a table
  that is already eight columns wide; the hint text was the cheaper half. Worth revisiting
  if the owner reports not finding it. *(2026-09-14: still only the hint line, reworded for
  the answers table -- "tick A and B to compare two of them; right-click a row to keep it,
  or to take it and edit it first" -- above a table that is ten columns wide now, so the
  button column got no cheaper.)*

**Added by the Apply pass (2026-09-07):**

- **Apply is per pane; `Save as Reference` still is not -- resolved, 2026-09-14.** The two
  buttons sat within an inch of each other and disagreed about what "this pane" means:
  `Apply -> window` took the pane's own text (the owner's explicit call), `Save as
  Reference` took the editable buffer regardless. Both behaviours were right on their own
  terms -- one changes your document, the other records a decision -- but the asymmetry was
  visible on screen. Softened by the row menu (2026-09-07) and ended by the answers pass:
  there is no free-floating buffer left to save, so there is no central Save either. Each
  pane has **Make winner** beside its **Copy** and **Apply -> window**, all three meaning
  *this pane*, and on the winner's own pane that button means "keep the edits I just made"
  -- the same write with the provenance left where it was.

- **The applied text is not recorded anywhere.** A repair that was good enough to paste
  into the document is exactly the text a `Save as Reference` would want, and Apply
  deliberately does not write it (see CLAUDE.md). "Apply and save as reference" as one
  action is tempting and was left out on purpose: it would make a paste into somebody's
  editor also a verdict about the archive, and those are separate decisions. Worth
  revisiting only if the owner finds themselves doing both every time.

**Added by the answers pass (2026-09-14):**

- **A winner taken from a benchmark file records no origin, and neither does the Cleanup
  tab's rewrite.** `winner_from` (item 28) points at an answer that is *in* the record --
  a decode in `runs`, or an entry in `companions`. A transcript read out of
  `logs/external/<source>.jsonl` is in neither, by the 2026-09-11 decision that another
  engine's benchmark stays a file rather than being backfilled into hundreds of the
  owner's records; so keeping one writes the text and a `null`, the winner's row reads
  "kept, origin not recorded", and the Kept column falls back to marking every row whose
  text matches. The Cleanup tab's "Keep as the winner" is the same `null` for a different
  and more final reason: a language model's rewrite is not one of the answers on file at
  all, and pointing the record at one would claim it was. Closing the first would take
  either a third `kind` naming a source file and a line in it -- which makes the record
  depend on a gitignored file that can be regenerated or deleted under it -- or filing
  benchmark lines as companions on read, which is exactly the backfill that decision
  refused. Worth doing only if keeping benchmark answers becomes common enough that
  counting which source won is a question somebody has.

- **The recordings list cannot tell an engine that ran live from one that was Run here
  afterwards.** The "Ran" column is built from `archive.latest_companions`, which does not
  look at `source`, so a recording re-decoded with GigaAM in the review window gains a dim
  `G` indistinguishable from one where GigaAM ran beside the dictation. The column's
  question is "is there a second answer to look at?", to which this is a correct *yes* --
  but "how many of my dictations actually had two engines on them" is a different
  question and this column would answer it wrongly. The answers table itself is exact
  (a live companion's Role reads `companion`, a Run's reads `re-run`); only the
  one-letter summary conflates them.

---

## 21. IN PROGRESS, started 2026-08-25 -- an explicit audio filter before ASR, to reproduce (without lossy audio) whatever the mp3 round-trip is doing to suppress decode degeneration

**Why this is here, and why now.** Items 14, 16 and 17 each independently found the same
direction on a knife-edge decode: the exact raw audio degenerates (run-on/unpunctuated, or
ALL-CAPS, or foreign-script leakage), and the *lossy* archived `.mp3` of the same recording
(`float32 -> int16 -> libmp3lame -> float32`) decodes clean or does not reproduce the bug.
2026-08-25 added a fourth, deliberately-controlled data point on `ptt_20260825_153105_2`
(18.2 s): 5 repeat decodes from the raw capture (`archive.read_last_capture`, lossless) came
back **byte-identical to each other, every time, and always the bad run-on transcript**; 5
repeat decodes of the same recording from the archived mp3 came back **byte-identical to
each other, every time, and always the good, correctly-punctuated transcript.** Both sets
are recorded in `dataset/ptt_20260825_153105_2.json` under `preset="stability_raw"` /
`preset="stability_mp3"`. No temperature fallback fired in any of the 10 decodes
(`temperature_fallbacks=0` throughout), which weakens items 14/16/17's leading
temperature-fallback-context-collapse hypothesis as *the* mechanism, at least for this
stamp -- something about the raw sample values themselves, not sampling, decided the branch
deterministically both ways.

Four stamps, one consistent direction, is a real pattern, not proof. The owner's read of it
(not yet independently re-derived here): this is unlikely to be "mp3-ness" as such -- more
likely the lossy encode's psychoacoustic/quantisation step is incidentally acting as a noise
filter, and an explicit, lossless noise/denoise filter applied to the raw samples before
`Engine.transcribe()` might reproduce the same stabilising effect without throwing away
audio quality. That is the thing to build and test here, following this project's own
established rule for exactly this kind of claim (items 10/14/16/17/18/20): a single-run or
few-stamp finding does not get to become a default until it survives repeat-decode
determinism checks and a corpus-wide sweep.

**The owner wants this actively investigated now, not queued.** This entry is the working
log for that investigation -- expect it to grow "Update, ..." sections the same way items
10/14/16/17/18/20 did, rather than staying static like the rest of this file.

**Structural constraint that shapes the whole plan: raw audio is not kept historically.**
`dataset/` holds exactly two files per recording, mp3 + json, on purpose (CLAUDE.md's
"Archiving" decision, and item 22's own note above about the format staying that way). The
*only* lossless raw audio that has ever existed past the moment of decode is whatever is
currently sitting in the one rolling `logs/last_capture.wav` (overwritten every dictation --
see CLAUDE.md's "A rolling, lossless, single-file capture" decision) plus the handful of
one-off renamed copies an investigation happened to save in time (`logs/last_captureBug.wav`
from item 17; `logs/last_capture_ptt_20260825_153105_2_raw.wav` from this entry). So:

- A corpus-wide "raw vs mp3" comparison **cannot** be reconstructed retroactively over the
  full archive -- there is no raw audio left for the other ~190 recordings.
- What **can** be mined for free, right now, with no GPU time at all: every record already
  distinguishes `source="live"` (decoded from raw, at the moment of capture) from every other
  decode (`"review"`/`"sweep"`, always decoded from the archived mp3 via
  `archive.decode_mp3`). That is the exact same comparison items 14/16/17/18 kept
  re-deriving one stamp at a time, sitting unmined across every record that happens to carry
  both kinds of decode. **Step 1**, first because it costs nothing: walk `dataset/*.json`,
  for every record with a `source="live"` decode *and* at least one non-live decode, compare
  `archive.looks_unpunctuated()` (and the repeated-word-run check item 20 says lives in
  `tools/sweep_report.py` and should be promoted into something reusable) on the live decode
  against the non-live ones. This turns "4 anecdotal stamps" into a real sample size before
  anything else is built.
- **Step 2, a genuine decision, not a default to slide into:** going forward, should more
  raw audio be kept than the single rolling file, purely so this class of investigation has
  real data instead of one-off manual saves? Options in increasing cost: widen the rolling
  capture to a small ring (last N, not last 1); or persist raw audio permanently alongside
  the mp3 for recordings that get F2-rated "bad" only (the cases actually worth re-examining,
  not the whole archive); or leave it exactly as-is and accept that this class of
  investigation only ever gets to use whatever was rescued in time, as happened here.
  Whichever is chosen, say so explicitly here -- the two-files-only rule was a deliberate
  decision (CLAUDE.md), and quietly growing a third file for some recordings is exactly the
  kind of scope creep that rule exists to prevent.

**Step 3: the filter itself, once step 1's mining says whether this is worth building
at all.** Two candidates, cheapest first:

- **Literal mp3 round-trip as an explicit preprocessing step.** `archive.encode_mp3` +
  `archive.decode_mp3` already exist and are already proven to produce the stabilising
  effect on the one controlled test run so far -- reusing them as a filter (`audio_filter =
  "mp3_roundtrip"`, applied to `audio` right before `Engine.transcribe()`) is close to free
  to prototype and gives a second, deliberately-designed data point on the very same
  mechanism items 14/16/17 and this entry stumbled into by accident. Costs real audio
  fidelity (it *is* lossy), which is exactly what the owner wants to avoid if a real filter
  can get the same effect more cheaply.
- **An actual denoise/noise-gate filter on the raw samples** -- a spectral gate, a simple
  noise gate, or a lowpass -- as the owner's actual hypothesis: not mp3-ness, some kind of
  noise-floor suppression. Nothing in this project's dependency set does this today (PyAV
  covers container/codec work, not DSP); would need either a small hand-rolled filter (numpy
  is already a dependency) or a new one, which is exactly the kind of dependency-discipline
  question item 19 raised for the LLM-cleanup layer and should be answered the same
  deliberate way here, not by reaching for the first package that shows up in a search.

**Design constraints already established elsewhere in this project, which apply here too:**

- One factor at a time, `presets.py`'s own rule (see its module docstring) -- do not
  entangle the filter question with `speech_pad_ms`/`multilingual`/etc., which are still
  themselves unsettled (items 16/17/18/20).
- Repeat-decode determinism before trusting any single result -- item 14's rule, already
  applied once in this entry's own opening finding (5/5 both ways), and required again
  before any filter variant is treated as more than a lucky run.
- A corpus sweep (`tools/sweep.py`'s shape) before any project-wide default changes -- items
  10 and 20's rule. `settings.json` is where a per-machine preference goes once there is
  real evidence (CLAUDE.md's `settings.json` section); a `config.py` default does not move
  on a handful of stamps.
- **The owner's initial ask was for a setting "active by default."** Given items 10/14/16/
  17/18/20 all explicitly warn against defaulting anything on the strength of a few stamps,
  the working plan here is: build it off-by-default first (same shape as `llm_polish` in
  item 19, or `batch_mode`'s `"adaptive"` opt-in), get it repeat-tested and corpus-swept, and
  revisit "on by default" as a decision made *from* that evidence -- which may well end up
  agreeing with the owner's instinct, given how consistent the direction has been so far, but
  should say so explicitly rather than skip the step every other lever in this file went
  through.

**Update, 2026-08-25 -- step 1 run, and it complicates the picture rather than confirming
it.** Two versions of the free, no-GPU mining step 1 asked for, over all 174 records on
disk (`archive.iter_decodes`, flagged with `archive.looks_unpunctuated()` OR a
longest-repeated-word-run >= 6):

- **Naive version -- every non-live decode against the live one, regardless of settings.**
  167 records have both a live and at least one non-live decode. Only **13 confirm** the
  hypothesis (live bad, every non-live decode clean) against **12 counter-examples** (live
  clean, some non-live decode bad) -- close to a coin flip, not the 4/4 the opening finding
  suggested. **This comparison is confounded and its near-parity result should not be
  trusted either way**: almost every non-live decode on this archive comes from
  `tools/sweep.py`'s 8 named presets (item 20), which deliberately vary
  `speech_pad_ms`/`multilingual`/`condition_on_previous_text`/`temperature`/`batch_mode`/
  `initial_prompt` -- so "non-live decode was bad" is very often explained by a
  deliberately-adverse preset (`batched` alone accounts for a measured 7.4% punctuation-loss
  rate per item 20), not by anything about mp3 vs raw.
- **Matched version -- only non-live decodes whose `settings` dict is byte-identical to the
  live decode's (the actual same-run comparison, isolating audio source alone).** Only
  **3 records** on the whole archive qualify (`archive.read_record`/`_run_key`'s own
  identity), because a same-settings mp3-sourced repeat only happens when someone reruns
  `ptt review`'s Run button with the panel untouched (this session's opening finding) or a
  sweep preset happens to exactly match what was live at capture time (rare, since
  `settings.json` drifts over time -- item 18's own `speech_pad_ms: 500` leftover is a
  concrete example of exactly that drift). Of those 3: **1 confirms** (`ptt_20260825_131922_2`,
  live bad / matched mp3-decode clean), **0 counter-examples**, 2 both-clean. Combined with
  today's repeat-tested `ptt_20260825_153105_2` (also confirms, 5/5 both ways), that is
  **2 confirming matched-settings stamps, 0 counter-examples**, out of an admittedly tiny
  n=4.

**Reading it:** the cheap, broad mining does not settle this -- it is answering a different,
confounded question ("does *any* non-live decode look worse", which is mostly a question
about sweep presets). The narrow, apples-to-apples comparison stays consistent with the
hypothesis so far but has almost no statistical power, because genuinely matched
same-settings raw/mp3 pairs barely exist on this archive by construction. **This is itself
the finding that answers step 2's question**: mining the existing archive further will not
produce real evidence here, because the archive was never built to contain matched pairs.
Getting real numbers requires either (a) deliberately generating matched pairs going
forward -- e.g. every live dictation also gets a same-settings mp3-sourced repeat appended
automatically, cheap in GPU time since these are short recordings -- or (b) widening raw
retention per step 2's options above so a real corpus of raw audio accumulates to sweep
later the way `tools/sweep.py` already sweeps mp3s. Neither is decided yet; scripts for both
the naive and matched mining above are in the session scratchpad
(`mine_live_vs_mp3.py`, `mine_live_vs_mp3_matched.py`), not committed -- promote whichever
approach is chosen into something `archive.py`/`tools/` exposes properly rather than
re-deriving this ad hoc again.

**Update, 2026-08-25 -- step 2 decided, and the setting from the original ask got built.**
The owner, having seen the analysis above, made the call explicitly rather than leaving
step 2 open any longer: the raw float32 capture is real evidence enough, right now, to make
the mp3 round-trip the *default* audio the model decodes, not a queued, off-by-default
experiment -- overriding this entry's own working-plan note above ("build it
off-by-default first ... revisit on-by-default as a decision made from evidence"). That
revisit happened; this is its resolution, not a deviation from the project's own rule about
defaults.

Two new `settings.json`-overridable options, both following the project's established
pattern exactly (config.py default, `effective_*()` accessor, `set_*override()`/
`clear_*override()`, read fresh per call, `ptt doctor`/chooser parity where the existing
ASR keys already have it):

- **`audio_source`** (`"mp3"` default, `"raw"` the alternative) -- config.py's
  `AUDIO_SOURCE`, `settings.effective_audio_source()`/`VALID_AUDIO_SOURCES`, one of
  `asr.OVERRIDABLE`. `Engine.transcribe()` round-trips the incoming audio through
  `archive.mp3_roundtrip()` (new: `encode_mp3` + `decode_mp3` back-to-back through a temp
  file, reusing both exactly rather than reimplementing the codec path) before either
  pipeline sees it, when the effective value is `"mp3"`. This directly answers this
  entry's "Step 3" cheapest candidate ("literal mp3 round-trip as an explicit
  preprocessing step") -- built, not merely prototyped, and now the project default rather
  than an opt-in filter. The denoise/noise-gate alternative under Step 3 was not built:
  the mp3 round-trip needed no new dependency and reused fully-tested code, so it stayed
  the cheaper thing to ship first; revisit the DSP alternative only if the mp3 round-trip
  itself turns out not to hold up under wider sweeping.
- **`raw_capture_keep`** (config.py default `2`) -- directly answers this entry's own Step
  2 question ("should more raw audio be kept than the single rolling file"), choosing the
  first of its three listed options (a small ring) over the other two (permanent
  retention for F2-rated-bad recordings only, or leaving it as one file). `logs/
  last_capture.wav` (the single always-overwritten file this entry's "Structural
  constraint" paragraph describes) is gone, replaced by `logs/raw_captures/<stem>.raw.wav`,
  an N-deep ring pruned to the newest `raw_capture_keep` files by the stem's own embedded
  timestamp (`archive.write_raw_capture`/`read_raw_capture`; see CLAUDE.md's "audio_source
  / raw_capture_keep" decision for the full mechanism). `2` is deliberately conservative
  for a machine that does not care about this investigation; the owner's own machine
  overrides it to a large value in `settings.json` to accumulate real data going forward.

**This closes this entry's own step 2 gap outright, going forward.** Every dictation with
`raw_capture_keep > 0` now produces a real matched raw/mp3 pair for free, with no extra
GPU time and no separate mining script: `app.py` writes the untouched capture to the raw
ring (`archive.write_raw_capture`, keyed by `stem`) *and* `archive.store()` independently
mp3-encodes that same untouched capture into the permanent `dataset/<stem>.mp3` -- both
from the same true raw source, both timestamped by the same `stem`, so they can always be
matched back to each other by name. This is exactly the "(a) deliberately generating
matched pairs going forward" option the paragraph above left undecided, minus even the
extra GPU-time cost it worried about: no extra decode is needed to produce the pair, only
the (already-cheap, already-audited-never-to-raise) extra disk write of the raw side. What
this does *not* do by itself is a fresh corpus sweep or repeat-decode determinism check
of the *new* default at scale (this entry's own "design constraints" list, and items
10/14/16/17/18/20's rule) -- the data to run that now accumulates automatically, but
running it is still open work.

`tools/sweep.py` and the review window's Run button both force `audio_source="raw"`
explicitly, since their own input is already `archive.decode_mp3()` of the permanent
archive (i.e. already once-lossy) -- taking the new `"mp3"` default there would silently
apply a second, redundant round-trip on top of already-degraded audio. `presets.py`
deliberately has no `audio_source` preset arm for the same reason: it would always be
overridden right back to `"raw"` by both of its callers, making it a silent no-op.

---

## 23. The recording OSD sometimes appears clipped — only the bottom of the `REC 0:0N.N` line is visible -- fixed, 2026-08-29

Reported by the owner, 2026-08-28, from ordinary use. Now and then the live recording
line (`osd.StatusWindow.show_live`, see CLAUDE.md's "The recording line is one live
widget") comes up **too short**: only the lower part of the `REC` label and its counter
digits is on screen, as if the window had been sized for a shorter line than the one being
drawn. The microphone glyph underneath renders correctly in the same appearance. It is
intermittent — the next recording is usually fine — and the owner's own reading is that it
looks like a height that was decided before the thing was ready to be measured.

**What the glyph being right tells us.** The glyph is anchored to `rect.bottom`
(`_paint_glyph` measures up from the bottom edge), while the text band is
`(pad, pad) .. live_text_bottom(rect.bottom, dpi)` and is drawn `DT_VCENTER`. A window
whose *client height* came out smaller than the layout expects therefore keeps a
correct-looking glyph and loses the top of the text — exactly the reported shape. So the
suspect is the height in `_measure_live`/`live_size`, or the client height the window
actually ended up with, not the painting.

**First hypothesis to test: a DPI mismatch between measuring and painting.** The process
is per-monitor-DPI-aware V2 (`winapi.set_dpi_aware`), the OSD window is created once and
reused for the life of the process, and `_on_live_start` measures with
`W.dpi_for_window(hwnd)` — i.e. the DPI of whichever monitor the window was *last* on —
then `_place()` moves it to the monitor under the cursor and `_on_paint` re-reads
`dpi_for_window` there. On a mixed-DPI setup (or after the window has been shown on the
other monitor once) the size is computed at one scale and the band arithmetic at another;
`live_text_bottom` subtracting a 144-dpi glyph strip out of a 96-dpi height leaves a band
far too short for the text. Nothing in `osd.py` handles `WM_DPICHANGED` either, so a
window Windows itself rescales after `SetWindowPos` is not re-measured.

**The owner confirms this machine has several monitors running *different* scaling
(asked 2026-08-28).** That is the precondition this hypothesis needs, and it also explains
the "sometimes": the OSD window is created once and follows the pointer, so it only goes
wrong when the recording starts on a monitor whose DPI differs from wherever the window
last was. Worth one more observation before writing code — whether the clipped appearances
correlate with dictating on the *other* screen — but the fix to reach for is measuring and
painting at the same DPI: re-measure inside `_place`/after the move, or handle
`WM_DPICHANGED` and re-run `_measure_live`.

**Why the *bottom* of the line is what survives, mechanically.** `_paint_live` draws the
text `DT_SINGLELINE | DT_VCENTER` into `band = (pad, pad) .. live_text_bottom(rect.bottom,
dpi)`. Once the client height is small enough that the band is shorter than the line — or
inverted, `bottom < top`, which it becomes well before the height reaches zero, since the
glyph strip and both pads are subtracted unconditionally — `DT_VCENTER` centres the line
on a band whose midpoint is above the text's own half-height, i.e. it places the text at a
*negative* y. The top of the glyphs is then clipped away by the window edge and what is
left on screen is their lower half: the reported symptom, and a fairly specific one. So
the question is only *why the client height came out short*, and the answer is upstream of
`_on_paint`.

**Not the templates.** `_measure_live` measures `label_template`/`value_template`
(`app.py`'s `_REC_LABEL_SILENT` and `_ELAPSED_TEMPLATE`, the widest label and the widest
value), but those two differ from the live strings in *width* only — every label and value
is one line in the same two faces, so `live_size`'s `max(label_px[1], value_px[1])` is the
same number whatever the provider returns. A template mismatch cannot produce a short
window, only a narrow one, and no truncation was reported horizontally. Rule it out before
spending time there.

**How to reproduce cheaply.** The integration test that already pins this geometry
(`tests/test_osd.py`, the live-mode test built on `_Ticker` and `_window_rect`) collects
`GetWindowRect` on every pump iteration and asserts a single value while the label, the
value's width, the bar and the alert colour all change underneath. Extend it to assert the
*client* height against `live_size` for the same templates, and to run once with the
window's measure-time DPI faked to something other than its paint-time DPI. That turns the
DPI hypothesis into a failing test rather than a screenshot — and if it does not fail, the
next candidate is whatever else can leave `rect.bottom` short: a `SetWindowPos` height that
did not take (a minimum-size or work-area constraint), or a `WM_DPICHANGED` resize Windows
applied after `_on_live_start` had already measured and placed the window.

Small and cosmetic: nothing is lost when it happens, the recording still works, and the
line is readable on the next dictation.

**Fixed, 2026-08-29. The DPI hypothesis above was right, and the mechanism reproduces on
demand on this machine.** `EnumDisplayMonitors` + `GetDpiForMonitor` confirm the
precondition the owner described: two monitors, 3840x2160 at **144 dpi** and 1920x1080 at
**96 dpi**. The bug was then reproduced deliberately rather than waited for -- warp the
cursor to one monitor, show a live line, warp to the other, show it again -- and both
directions came out wrong on the pre-fix code:

| cursor moves | dpi it paints at | client it got | client it needed |
|---|---|---|---|
| 144 -> 96 | 96 | 299x60 | 201x40 |
| 96 -> 144 | 144 | 201x40 | 299x60 |

The second row is the reported symptom. The window was 40 px tall where the 144-dpi layout
needs 60, so the old two-row `live_text_bottom(40, 144)` -- height, minus a 15 px pad,
minus a 39 px glyph strip -- came out at **-14**, a band inverted by 29 px. `DT_VCENTER`
then places a 30 px line at `15 + ((-14 - 15) - 30) / 2 = -14`, i.e. fourteen rows above
the top of the window, and what is left on screen is the bottom half of the digits.
Exactly as the paragraph above predicted, down to which half survives.

**The fix is to ask the monitor the window is going *to*, not the one it is leaving.**
`StatusWindow._target_monitor()` resolves the pointer, its monitor and that monitor's DPI
(new `winapi.dpi_for_monitor`, `GetDpiForMonitor`/`MDT_EFFECTIVE_DPI`, falling back to
`system_dpi()` rather than to a bare 96 -- on a single-monitor 144-dpi machine that guess
is right and 96 would be wrong) **before** anything is measured; `_on_live_start` and
`_on_show` both measure at that DPI and `_place` is handed the point and monitor it
already resolved. Measuring and painting can no longer disagree, by construction.

Second half, belt to that brace: `WM_DPICHANGED` now re-measures a live line and resizes
it, honouring the position Windows suggests. This is the one exception to `show_live`'s
frozen geometry, and the exception proves the rule -- when the scale under a window
changes, *holding* the pixel size is what would change the size on screen.

**Three tests, each verified to fail without its own half of the fix** (`tests/test_osd.py`):
the client size equals `live_size` at the DPI the window is actually painted at; the text
band is never inverted; and faking `dpi_for_monitor` changes the size the window comes out
at, which it could not have done while the measurement came from `dpi_for_window`. The
`WM_DPICHANGED` handler gets a real `SendMessageW` and a pair of tests, one of which pins
that it does nothing outside live mode.

**The recording line also became one row in the same change, at the owner's request** --
microphone, `REC`, counter, left to right, rather than the text with the glyph on a strip
underneath. See item 13's closing note. That is a separate ask, not part of this fix, but
it is not unrelated to it either: the band the old layout computed subtracted the glyph
strip and both pads unconditionally, which is why it could invert at all. A single row
subtracts only the pads, so the same DPI mismatch would now leave the text merely
oversized or undersized rather than off the top of the window -- 10 px of band instead of
-14, measured. The DPI fix is still the one that makes it correct; the layout change is
what makes it fail gently if anything like it ever comes back.
---

## 24. The first F2 takes about five seconds to put the review window on screen — measured, and it is two refused sockets, not the window

Reported by the owner, 2026-08-29, from ordinary use: opening Review the *first* time in a
session feels like about five seconds. Subsequent F2s are instant, which is what the
hidden-and-reused window (CLAUDE.md, "F2 shows the review window") was built for — so this
is specifically the cold path.

**It is not the window.** Measured on this machine, with 243 recordings / 34 MB in
`dataset/`:

| step | cost |
|---|---|
| uv's `pythonw` trampoline + a bare interpreter | 55 ms |
| ...+ `import pushtotalk.cli` | 87 ms |
| `import pushtotalk.review` (numpy, sounddevice) | 0.31 s |
| `archive.list_entries()` over 243 recordings | 0.12 s |
| `import dearpygui` + `create_context()` | 0.01 s |
| **everything above** | **~0.5 s** |

That is in line with the 0.85 s end-to-end this was measured at in August, and the archive
growing from 218 to 243 recordings did not change it meaningfully.

**Where the other four seconds go: a refused loopback connect costs 2.05 s on this
machine.** `socket.create_connection(("127.0.0.1", <closed port>))` was timed against five
different closed ports — 59999, 40001, 12345, 65001, 51999 — and every one took
**2046–2057 ms** before raising `ConnectionRefusedError` (WSAECONNREFUSED, 10061). A port
that *is* listening answers in **0.2–0.3 ms**. So this is not port-specific and not DNS: it
is what a refused TCP connect costs on this box, presumably SYN retransmission before the
RST is surfaced (a firewall or filter driver delaying the RST would look identical from
here). Worth confirming on a second machine before treating the 2 s as universal.

**The cold path pays that twice, in series:**

1. `App._reach_review` (app.py) sends "toggle" to `REVIEW_UI_PORT`. Nothing is listening
   yet, so it blocks until `REVIEW_UI_TIMEOUT_SEC` (2.0 s) — and only then spawns
   `ptt review`.
2. The spawned process calls `_hand_over_to_running_window()` (review.py), which probes
   **the same port again** with the same 2.0 s timeout, to make sure it is not the second
   copy. Still nothing there. Another ~2 s.

2.0 + 2.0 + ~0.5 + the viewport build ≈ **4.7 s**, which is the reported "five seconds",
arrived at from the parts rather than from a stopwatch.

Note that `_hand_over_to_running_window`'s own docstring says it "costs one refused
loopback connection in the normal case (nobody there)" — the reasoning was right, the
assumption that a refused connection is free is what does not hold here.

**Candidate fixes, cheapest first — none attempted:**

- **Do not probe twice for one open.** The app already knows it just failed to reach a
  review process; it could pass that down (an argv flag, e.g. `ptt review --no-handover`)
  so the child skips its own probe. Halves the cost for one line of plumbing, and keeps
  the probe for a `ptt review` typed at a console, which is the case it exists for.
- **Spawn first, probe in parallel.** `_reach_review` could start the process immediately
  and let the send fail in the background, since a second process hands over anyway. Turns
  the two serial waits into one.
- **Make the probe cheap instead of bounded.** A non-blocking `connect` + `select` with a
  ~50 ms deadline answers "is anything listening on loopback" far faster than waiting for
  the stack to give up; a listening socket answers in 0.3 ms, so 50 ms is an enormous
  margin. This is the one that helps every caller, including `try_transcribe`'s own
  "is there an engine to borrow" probe on the first Run.
- **Or sidestep sockets for presence entirely** — the review process already has a window
  with a known class and title, and `find_instance()` in service.py already demonstrates
  that a window lookup is an instant, dependency-free way to answer "is it running". The
  socket would stay for the actual command.

Cosmetic in the sense that nothing is lost, but it is four seconds of the five, it is on
the path of a key the owner presses to look at a dictation that just came out wrong, and
it is entirely avoidable.

**And since 2026-09-07 there is a second thing on that same path.** F2 now re-selects and
verifies the last paste before it says anything to the review process (CLAUDE.md, "F2 arms
the last paste"), which costs 85 ms at 40 characters, ~430 ms at the median dictation and
1.4 s at the `SELECT_BACK_MAX_CHARS` ceiling. It is *in front of* the two refused sockets
above, not instead of them, so the cold first F2 is now the worst case of both. Nothing
here changes the fixes proposed above -- it raises what they are worth, and it adds a
reason of its own to prefer the "make the probe cheap" one: the arm has to finish before
the window can take focus, so the two costs cannot be overlapped.


## 25. `Engine.unload()` gives the model's VRAM back, but ~8 MiB per load/decode/unload round does not come back

Found while measuring `unload()` before building the model-lifetime policy on top of it
(2026-09-07; CLAUDE.md, "The model does not have to stay in VRAM"). The headline result
is good and is why the policy shipped: an unload returns **3104 of 3239 MiB**, costs
**0.04 s**, a reload costs **2.4-2.7 s** with a warm file cache, and four
load/decode/unload rounds in one process decoded the same clip to byte-identical text. So
this is not a leak that makes the feature unsafe. It is a slow one that is worth naming.

**The measurement.** `llmclean.gpu_used_mib()` (nvidia-smi) around real cycles on the
reference RTX 5080, float16, large-v3, decoding `dataset/ptt_20260819_150725_24.mp3`
(36.7 s). The absolute baseline is not zero because the owner's own PushToTalk was running
throughout, holding its own copy; the *slope* is the finding.

Ten `load()` -> `transcribe()` -> `unload()` rounds, residual over the idle baseline after
each unload:

| round | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|
| residual, MiB | +135 | +143 | +151 | +159 | +167 | +175 | +183 | +191 | +199 | +207 |

Exactly +8 MiB per round, and a 30-round run on a shorter clip showed the same slope
(+170 MiB between rounds 10 and 30) with **no plateau**.

**Two controls that locate it.** Neither of the two obvious suspects is responsible:

| what was repeated ten times | residual after each |
|---|---|
| `load()` -> `unload()`, **no decode** | flat at ~+115 MiB (noise only) |
| `transcribe()` on **one resident** model | flat at ~8340-8390 MiB, then a normal unload |

So it is not the construction of the `WhisperModel`, and it is not decoding as such:
something the *first decode after each load* allocates is not reclaimed when that model is
destroyed. A cuBLAS/cuDNN workspace or a CTranslate2 allocator arena cached per handle is
the obvious shape of it, and no attempt was made to confirm which.

**What it costs in practice.** `model_policy = "cached"` (the default) pays this once per
burst of work: a machine with a handful of idle stretches a day leaks tens of MiB a day
against 3.1 GB reclaimed each time, which is a good trade. `"per_dictation"` pays it once
per *sentence*: 100 dictations is ~800 MiB, and a process that runs for days without a
restart would eventually be holding as much residual as the model itself. That asymmetry
is a real argument for the default being `"cached"`, and it is worth saying out loud to
anyone who sets `"per_dictation"` on a long-lived instance.

**Not attempted, in rough order of promise:**

- Ask CTranslate2 to drop its cached device memory, if it can. Checked, and this is a
  dead end at the Python level on the pinned version: `dir(ctranslate2)` on 4.8.1 has no
  allocator, cache or memory function at all, so there is nothing to call from here. That
  leaves the C++-side environment variables, which are documented upstream rather than
  measured here -- `CT2_CUDA_ALLOCATOR` selects the CUDA allocator, and swapping it for
  `cuda_malloc_async` is the cheap experiment: set it, re-run the ten-round table above,
  and the slope either goes away or it does not. An allocator that keeps a pool alive per
  handle is exactly the shape of thing that would produce a flat per-round residual, but
  that is a hypothesis, not a finding.
- Measure whether the residual is a function of clip length or batch size. Both runs above
  used one clip each; if it scales with the audio, it is a workspace, and if it is a flat
  8 MiB regardless, it is a fixed pool.
- If none of that lands: cap it in `app.py`. A counter of rounds since process start plus
  a warning in the log at, say, 200 rounds under `"per_dictation"` costs nothing and turns
  a silent creep into a line someone can act on. Deliberately not built yet -- a warning
  about a number nobody has hit is noise.

**Do not "fix" this by reverting to `always`.** The policy exists because the owner was
keeping the app *out of autostart* on several machines to avoid holding the model; 8 MiB a
round is not a reason to go back to holding 3.1 GB all session.

---

## 26. Install the update, not just notice it -- done for a git checkout (2026-09-07); still open for an install with no `.git`

**Done, and the shape changed on the way.** Both halves landed on 2026-09-07. The
detection half was written first against the GitHub releases API; the owner then made two
decisions that replaced its whole vocabulary, and this item is the record of why.

**Decision 1: "a new version" is a commit on `origin/main`, not a release.** Two
measurements forced it. This repository has **no tags and no releases at all** -- verified
live: `/repos/vlad230596/ptt-whisper` answers 200, `/tags` returns `[]`,
`/releases/latest` answers 404 -- because the owner pushes straight to `main`. And the
unauthenticated API's 60-requests-per-hour allowance is **per IP**, and this machine's was
already spent by unrelated traffic behind the same corporate NAT: `X-RateLimit-Used: 60`
before the feature existed, and the first real call of `latest_release()` came back **HTTP
403 in 228 ms**. So on a git checkout -- the normal case, since the working copy *is* the
checkout on every machine the owner uses -- the check is now `git fetch` plus
`git status --porcelain=v2 --branch`: no API, no rate limit, works on a private repository
or behind a proxy. The API path survives only as the fallback for an install with no
`.git`, where it still answers "unknown" and that is still correct.

**Decision 2: updating is `git pull --ff-only` + `uv sync` + restart**, which is what most
of the design questions this item used to list were about. Answered, as built:

* **What a release is here** -- moot on the git path. Nothing is downloaded, unpacked or
  digested; `git` does the transfer and the integrity checking, and there is no zip to
  verify or `.part` file to leave behind. The whole "fetch a zip, unpack it over the
  working copy" design is gone, along with its destructiveness to a checkout with local
  edits.
* **The working copy is the checkout** -- yes, and that is now the primary path rather
  than one of two. The signal is not `version.describe()`'s `source` but
  `updater.is_git_checkout()`, which asks the filesystem for a `.git` in the project root:
  a release zip unpacked *inside* somebody else's repository would make `git rev-parse`
  answer about **their** repository, and this program would cheerfully offer to pull it.
* **Replacing a running instance** -- the updater runs in a **separate process**, spawned
  by the tray action and outliving the instance it stops, on the **base** interpreter
  (`service.base_python()`, `sys.base_prefix / "python.exe"`) rather than the venv's, so
  `uv sync` is never asked to replace a file its own interpreter holds open. `service.py`
  does the stop and the start; nothing about either was restated.
* **Verification** -- git's own. Not a decision that had to be made after all.
* **Progress and cancellation** -- neither `_ProgressTicker` nor a `Content-Length`
  fraction was needed: the two steps are third-party commands whose own output *is* the
  progress, so the update process shows a real console window and streams every line into
  it (and into `logs/update.log`) as it arrives. Cancellation is closing that window.

**And the refusals turned out to be the substantial part.** `updater.blockers()` reports
every reason in plain words -- no `.git`, git could not read the checkout, detached HEAD,
no upstream, diverged, a dirty tree, `uv` not on `PATH` -- and `apply()` returns without
stopping, pulling or syncing anything if there are any. The dirty-tree refusal is the
common case on the owner's own machine (this item's old text guessed that correctly), and
it is computed **in the app's process** at the cost of one 42 ms `git status` rather than
by spawning a console that then refuses. The tray path additionally refuses while
`_recording` or `_busy` is set. There is a test per reason asserting `stop()` was never
called.

**What is still open, and it is one thing: a real self-update for an install with no
`.git`.** Today the tray line opens the releases page in a browser
(`updater.releases_page()`), which is the owner's own call -- *"если .git нет — просто
открывает страницу релиза"* -- and honest, since such an install has nothing to pull. A
real one would still have to answer most of the questions this item used to list, and they
are all still true of *that* path:

* `release.yml` publishes a `git archive` of the tag plus `Install.cmd` -- source, not a
  bundle, deliberately (see CLAUDE.md's "a release is the source, not a bundle" and item 7:
  the CUDA libraries are 1,985 MB and the model another 2,880 MB against GitHub's 2 GB
  per-asset limit). So "apply" there means: fetch a zip, unpack it over the install, and
  `uv sync`.
* Unpacking over a directory whose files are in use is the problem the git path sidesteps
  entirely by having git do the writing and by running on an interpreter outside the venv.
  A zip path would need the same trick and more: which files may be replaced, what happens
  to a partially-unpacked tree, and what "roll back" would mean.
* A GitHub tag zip is not signed. Whether HTTPS to `api.github.com` is the trust boundary
  or a published digest is worth checking is still a decision rather than a derivation.
  `llmclean.install_model`'s `<name>.part`-then-rename is still the right precedent for
  never leaving a half-download looking like an install.
* The API quota note above still applies: anything that reaches for the API more than once
  per apply -- list assets, then fetch one -- should assume a 403 for reasons that have
  nothing to do with this program. A download itself is not on that quota (it comes from
  `objects.githubusercontent.com`).

**A cheaper answer worth considering before building any of that:** make the install
instructions say `git clone`, and let a zip install be a thing you replace by hand. The
deployed-machine story in `deploy/DEPLOY.md` now recommends the clone for exactly this
reason, so the population of no-`.git` installs may end up empty.

**Two smaller gaps left behind, both stated in CLAUDE.md rather than hidden:**

* **`ptt update --apply` typed into a console cannot see a dictation in flight.** The tray
  path checks `_recording`/`_busy`; the console path has no way to ask the running instance
  and `service.stop()` aborts a recording in progress. Fixing it means an IPC for two
  booleans (`reviewipc.py` is the precedent, and it would be a third channel), which was
  judged not worth it for a deliberate human action.
* **The real end-to-end apply is unverified.** The counting, every verdict and every
  refusal were driven against real git in a throwaway clone, including a real
  `git pull --ff-only` streamed through `_stream` with `uv sync` and `service` faked -- but
  an actual `uv sync` plus an actual stop/start of the owner's instance was not run,
  because doing so would have stopped a live instance and changed a working tree holding
  three tasks' worth of uncommitted work. The first real update is therefore also its own
  first real test; `logs/update.log` is where to look if it goes wrong.

**Not part of this item, and deliberately still not built:** a chooser tab for
`update_check`/`update_check_hours` (they are `settings.json`-only today, like `hotwords`),
an update line in `ptt doctor` (doctor decides whether something is *wrong*, and not
having checked yet is not), and balloon-tip notifications via `Shell_NotifyIcon`, which
would be a new Win32 surface for something the badge and one banner already say.


---

## 27. What F2's repair loop left open (2026-09-07)

The loop itself works and is documented in CLAUDE.md ("F2 arms the last paste, and Apply
pastes the repair back over it"). Three things were left undone deliberately, and one
measurement is worth writing down where the next person will look for it.

**The first F2 of a run opens the window with Apply disabled.** The armed target rides on
the existing show/toggle command, and on a cold start there is no review process listening
to hand it to -- `_reach_review` spawns one instead, and a spawned process starts knowing
nothing. So the selection stands in the target window (correctly, and visibly) but the
review window cannot offer to replace it until the *next* F2. Three ways out, cheapest
first:

- **Let the review process ask.** It already talks to the app for decodes; one more `op`
  on that port ("what is armed?") called once per show would cover this and every other
  case where the window learned nothing -- including a tray-opened window, which
  deliberately carries no payload today.
- **Hand it over at spawn.** `ptt review --armed <json>` is one argv away, but it puts a
  serialised payload in a command line and only fixes the spawn case.
- **Re-send after the spawn.** Wait for the new process's port and repeat the command.
  Needs a "when is it ready" poll on the worker thread, which is the shape of the problem
  BACKLOG item 24 is already about.

**A paste longer than 500 characters is never armed, and the reason is the hook chain.**
Injected keystrokes are dispatched through every low-level keyboard hook in the system,
synchronously, one event at a time -- and PushToTalk is itself one of those hooks. Measured
end to end against a real EDIT control: ~0.5 ms per character to issue the 2N+2 events plus
~2.3 ms per character for the target to process them, i.e. 85 ms at 40 characters, 428 ms
at 159, 1385 ms at 500 and 3499 ms at 1200 (linear, byte-identical verification at every
size). `SELECT_BACK_MAX_CHARS = 500` is where that stops being worth waiting for in front
of a window that otherwise appears in 100-150 ms; it leaves 71 of the 402 archived
dictations (18%) unarmable -- and they are the long ones, which are exactly the ones nobody
wants to retype.

The idea worth measuring next, and the reason it is not in this change: **`PostMessage`
bypasses the hook chain entirely.** Inject one real `Shift` down through `SendInput` (so
the target thread's key state is genuinely shift-held), then post 2N `WM_KEYDOWN`/`WM_KEYUP`
pairs straight to the focused control (`GetGUIThreadInfo(...).hwndFocus` finds it across
processes), then release Shift. That should be ~20x cheaper. It is also a different
mechanism with a different blast radius: anything that reads raw input, or that decides
what a key means somewhere other than in its window procedure, would see nothing at all --
and the failure mode is a *wrong* selection rather than a slow one, which is the outcome
this whole path is built to avoid. It needs testing against a real spread of editors
(Notepad, VS Code, a browser text area, Word, a Qt app) before it could be trusted, and the
verification copy is what would make that testable.

**Apply blocks the review window's render thread for the round trip.** Measured well under
a second, and `REVIEW_APPLY_TIMEOUT_SEC` (15 s) only bounds a hang -- but it is the same
shape of problem the Run button had before it grew a worker thread and a progress bar. If
an Apply ever has to wait behind something slow on the app's worker thread, the window will
appear frozen. The fix is the one Run already demonstrates (a `_Run`-shaped job polled once
per frame), and it was left out because a click that pauses for 300 ms does not need a
second concurrency mechanism.

**Smaller, and only worth knowing if it bites:** a paste into an application whose Ctrl+C
does not touch the clipboard when nothing is selected would be indistinguishable from "the
caret is not in a text field" -- both come back as "nothing was selected", both arm
nothing. That is the safe direction, and the EDIT control this was measured against
behaves the documented way (`tests/test_paste.py` pins it), but a Ctrl+C that *clears* the
clipboard instead of leaving it alone would read as a mismatch rather than as an absence.
No such application has been seen; there is nowhere to look for one except by using it.

---

## 28. The record does not say *which decode* a reference came from -- done, 2026-09-14

Noticed while building the one-click "Make this the reference" flow (2026-09-07), and
deliberately not patched over at the time.

**What is missing.** `dataset/<stem>.json` stores the reference as `correction`, a plain
string. Schema 2's `runs[].attempts[]` each hold their own `text`. When a reference is made
from a decode, the *link* between the two is not recorded anywhere -- only the fact that
the bytes happen to match. The review window's **Ref** column reconstructs the link by
comparing strings, which is why `review.is_reference` marks **every** decode whose text
equals the reference rather than one, and says so in its own docstring.

**Why that is a real gap and not a nitpick.** Two decodes under different settings quite
often produce identical text -- that is the whole point of "press Run twice and see whether
the difference was the setting or the GPU". So "which arm produced the text I kept" is
exactly the question the archive exists to answer and currently cannot. It also means a
reference typed by hand and a reference taken verbatim from a decode are indistinguishable
after the fact, even though they are different kinds of evidence: the first is ground
truth, the second is "this preset already gets it right on this recording", which is what a
corpus-wide preset comparison (item 22's "apply these settings to everything") would want to
count.

**What it would take.** A `correction_from` sibling of `correction`, holding the run index
and attempt index (or the attempt's `at` stamp, which is already unique per attempt and
survives a re-fold), written by `archive.write_correction` when the caller knows -- which
means `write_correction` growing an optional keyword and `review._on_make_reference_clicked`
passing it, while `ptt fix` and the two buttons pass nothing. Absent means "typed, or from
before this existed", the same read-tolerantly convention `rating`/`meta` already use, so
no migration is needed and every existing record stays valid. The Ref column would then
mark the recorded decode when there is one and fall back to the string match when there is
not.

**Why it was not done now.** It is a schema change, and the task that surfaced it was
explicitly scoped to UI affordances over the existing field. The string match is correct
for the thing on screen (it marks what *is* the reference text), just not sufficient for
provenance. Worth doing when something actually wants to count preset wins across the
archive -- until then, this is a note, not a task.

**Resolved, 2026-09-14, by the schema change this item asked for -- with one difference
from the sketch above.** The key is `winner_from` rather than `correction_from`, because
the vocabulary moved with it: the review window has no "reference" any more, it has a list
of **answers** and a **winner** taken from one of them (CLAUDE.md's entry for the same
day). Schema **4**, one top-level key beside `correction`, additive exactly the way
`companions` was:

    "winner_from": null
                 | {"kind": "decode",    "at": "<that decode's own `at`>"}
                 | {"kind": "companion", "engine": "<name>", "at": "<its own `at`>"}

`at` and not an index, for the reason this item guessed at: it is already unique per
attempt, it survives a re-fold into an existing run, and an index would be invalidated by
the next append. The kind exists because a companion is not in `runs` at all -- that
second list did not exist when this was written.

What the sketch got right and what it got wrong. Right: no migration, `null` means "typed,
or from before this existed", the Kept column marks the recorded answer when there is one
and falls back to the string match when there is not (`review.kept_from`, which is where
`is_reference`'s "every matching row" behaviour went). Wrong: it is **not** an optional
keyword the two writers take from their callers by hand. `archive.set_winner` is one front
door over `confirm_correct`/`write_correction` -- still the only two functions that put
text in `correction`, still branching between them on whether the text equals what was
pasted, so `verdict`'s three states keep meaning what they mean -- and it writes the text
and the provenance in one locked update, so a record cannot be left holding one without
the other. `set_correction` clears the key when no origin is given, which is what keeps a
`ptt fix` correction from inheriting the last one.

**What is deliberately still not stored: how far the kept text was edited.** Both texts are
on file, so the counts are a pure function of two strings (`textdiff.edit_counts`, words
added/removed/changed with punctuation tallied apart) and are recomputed on read. A stored
number can drift from the texts it describes; a derived one cannot.

Two origins that still cannot be recorded, both of them honest `null`s rather than gaps in
the writing path -- a benchmark file's transcript and the Cleanup tab's rewrite are not
answers *in* the record, so there is nothing for the record to point at. See item 22's
2026-09-14 bullets.


## 29. The flagging pass points at the right places and at a lot of others (2026-09-08)

The Cleanup tab's second prompt does what it was asked to do -- on the recording the owner
named it finds all four known artifacts, 3 runs out of 3, including the two they called out
by name. What it does *not* have is precision. Full measurement in LOCAL_LLM.md, pass 5;
what is open is here.

**Three things, in the order they would be worth doing.**

**One flag per 80 characters.** 26 findings on a 2162-character dictation, of which maybe
six are real. The 146-character control -- ordinary speech with nothing wrong with it --
still gets 3, all punctuation and word-choice quibbles. This is the direct price of the
permissive prompt and the 400-character pieces, both of which are load-bearing for recall:
every attempt to tighten either lost «в отеле». So the lever is probably not the prompt.

*What to try:* **a second, verifying pass** -- hand the model the whole transcript and its
own candidate list and ask which of them are really mis-hearings. Recall is fixed by then,
so this can only remove; a spurious flag has nothing behind it and should not survive being
asked twice. It is one extra request over a short input, so the cost is a second or two on
top of fifteen, and it fits the existing `_LlmJob` with no new mechanism. Untried.

**«в отеле» comes back as a 160-character clause, three times out of three, with a guess
about «2,5» -- a different part of the same sentence.** The model finds the right sentence
and misidentifies what is wrong inside it. The highlight is therefore a whole clause, which
is much less useful than two words. *What to try:* asking, in the verifying pass above, for
the shortest span that carries the problem -- separating "where" from "how much" may work
where asking for both at once did not. Note that the first attempt at controlling this
(instructing "одно-три слова" in the main prompt) is one of the variants that lost the
artifact entirely.

**The guesses are wrong often enough not to be trusted.** «паузы» for «помолчания» (was:
«по умолчанию»), «отель» for «в отеле» (was: «второе»). They earn their place by improving
*where* the model points, not by being right, and the window says so. Worth re-checking
against a bigger model if one ever fits in the VRAM budget alongside Whisper -- but note
that of the three models tried here, the two larger ones were *worse* at this task, which is
pass 4's finding 1 (size does not buy quality) holding on flagging too.


**Tried and rejected, 2026-09-08: overlapping sentence windows.** Sliding a 3-sentence
window 2 sentences at a time (and 1, and a 4-sentence variant) changed recall not at all --
every arm is already 3/3 -- while raising findings from 26 to 36 (step 2) or 52 (step 1)
and the run from 14.8 s to 20.0/32.5 s. It is the wrong direction for the very problem this
item is about. Worth revisiting only if a real miss turns up that looks boundary-shaped;
note that both known artifacts already sit *on* piece boundaries under the shipped splitter
and are found anyway. LOCAL_LLM.md pass 5 has the table.

**What is deliberately not open.** Wiring this into dictation in any form. The owner's own
framing was two stages with a person between them, and at one flag per 80 characters that
is the only shape that makes sense.

## 30. Notice a resume before a dictation does, instead of after one (2026-09-09)

**What is already fixed, so this item is not about the loss.** A suspend destroys every
CUDA context in every live process. On 2026-09-09 that cost the owner a 57-second
dictation: the machine slept overnight, the app had been running since the evening with
CUDA initialised, and the first F1 after the resume died on `CUDA failed with error
unknown error`. Three defects lined up and all three are fixed -- the audio now survives
any failed transcription (`logs/failed_captures/` + `ptt recover`), a failed key-down load
is a red banner during the recording instead of silence, and the failure is named
(`asr.CudaContextLost`), latched, shown in the tray tooltip and answered by a Restart line
in the menu. CLAUDE.md's "A dictation that fails keeps its audio" has the whole account.

**What is left open is the one thing none of that does: seeing it coming.** The failure is
still only *discovered* when a dictation meets it, so on a machine that sleeps nightly the
first dictation of every morning is at risk -- it costs a banner and a `ptt recover`
instead of the words, which is a far better outcome than before and still not "it just
worked".

**The shape of the fix, and why it is not built yet.** A hidden window that already exists
(the tray window, or the OSD's) can take `WM_POWERBROADCAST` /
`PBT_APMRESUMESUSPEND`, and the handler is one line of intent: `Engine.unload()`. Under
the default `MODEL_POLICY = "cached"` that is *exactly* what the next dictation then
recovers from for free -- it reloads on demand in 2.4-2.7 s, in a process whose context is
being rebuilt from scratch rather than reused. So the whole failure would become invisible
on the default policy, and under `"always"` it would become "the first dictation after a
resume is 2.5 s slower", which is a trade anybody would take.

Three reasons it is not shipped on that reasoning alone:

* **Unmeasured in the case that matters.** It is not established that a fresh
  `WhisperModel` in a process whose *previous* context was destroyed actually succeeds --
  that is the whole question, and it is the one thing the reasoning above assumes. If the
  primary context of such a process stays poisoned, unloading buys nothing and only a
  restart works, which is what ships today. Needs a real suspend/resume to answer, which
  is also why the 2026-09-09 work verified everything *except* the resume itself.
* **Three power states, not one.** Sleep (S3), hibernate (S4) and modern standby behave
  differently, and `PBT_APMRESUMEAUTOMATIC` vs `PBT_APMRESUMESUSPEND` do not fire alike
  across them -- a handler tested against one is not tested.
* **A new Win32 surface on the wrong thread.** The tray window's message loop is the
  keyboard hook's thread, with Windows' 300 ms `LowLevelHooksTimeout` over it, and
  `unload()` is 0.04 s measured -- fine -- but it must go through the action queue like
  `_ACTION_UNLOAD_MODEL` already does rather than run in the wndproc, or it can land
  inside a decode.

**How to know whether it is worth it.** `logs/pushtotalk.log` now records the named
failure, so the frequency answers itself: grep for `CudaContextLost` over a month of
ordinary use. If it is once a week, the banner and `ptt recover` are enough; if it is
every morning, this is worth the measurement.

## 31. What the multi-engine architecture left open (2026-09-13)

The engine set, the paste engine and companions landed in one pass (CLAUDE.md, *"Two
recognisers at once"*; GIGAAM.md, *"It runs live now"*). These are the parts that were
named and deliberately not built.

**a. The merge is still step 3 of a three-step plan, and steps 1 and 2 have not run.**
GIGAAM.md's own ordering: a *mechanical* merge (GigaAM as the base, Whisper's latin-script
tokens and digits substituted in by alignment) scored against the 18 human references
first, an LLM merge on the existing `llama-server` second, and only if one of them beats a
single engine does any of this matter. What this pass bought is the prerequisite: a
two-engine machine now produces a matched pair on **every** dictation, automatically, in
the record, with no extra GPU time. The bound to beat is in GIGAAM.md: an oracle picking
per word gets 4.5 % error against GigaAM's 8.5 % and Whisper's 13.8 %.

**b. The CPU contention with the keyboard hook — measured 2026-09-14, and this paragraph
called the right suspect for the wrong reason. It shipped as a real bug; see item 32.**
The guess here was CPU contention from eight onnxruntime threads. It is not that: the
*decode* is invisible to the hook (0.3 ms worst GIL gap) and `gigaam_threads` turned out
to be beside the point. What costs is the **load**, and what it costs is the **GIL**, not
the CPU — `rt.InferenceSession` on the encoder holds it in one 905 ms block, three times
`LowLevelHooksTimeout`. This paragraph was right that the load is the risky half and right
that `_begin_companion_load` overlapping it with the recording is what makes it reachable.
The mitigation shipped the same day (`gigaam_policy`, defaulting to `"always"`, so the
freeze is paid at startup with no key held); the structural problem is item 32, and the
cross-machine measurement this paragraph asked for is still worth having, since a machine
with fewer cores will have a longer freeze, not a shorter one.

**c. onnxruntime is pinned at 1.28.0 and the benchmark ran on 1.30.0.** The port is
byte-identical to the verbatim reference *in this venv* (checked, 3 of 3 recordings), and
differs from the 2026-09-11 benchmark on all three for that reason alone — a greedy RNN-T
decoder turns an int8 near-tie into a different word. It was left alone deliberately:
faster-whisper's Silero VAD runs on onnxruntime too and `vad_filter=True` is not optional
here, so bumping it to make a bench reproduce, with no measurement of what it does to VAD,
is not a trade this project makes. Worth doing if it is ever bumped for another reason:
re-decode a handful of `dataset/` recordings through the real `Engine.transcribe` before
and after, and check the VAD-only path separately.

**d. The review window cannot Run a companion engine -- done, 2026-09-14.** The repair
bench re-decoded with Whisper only — presets, per-call overrides, repeats, the runs table,
the Ref column, all of it was Whisper's, and a companion appeared as a pane and nothing
more. There is a combo beside the Run button now ("Preset ... **with** ... Run"), and
picking GigaAM decodes the same audio again with the options grid deliberately not
consulted — that engine has no decoding parameters — which the panel says in so many words
rather than leaving to be inferred from a panel that has stopped doing anything. This
paragraph was right that it is not a small change and right about why: the answer is filed
as a **companion** with `source="review"`, not as an attempt in `runs`, because a run's
`settings` block is faster-whisper's options and another engine has none. What made it
affordable in the end is that the whole table became a list of *answers* rather than a
table of decodes, so a companion already had a row shape; several attempts by one engine
are separate rows (`[gigaam-v3]`, `[gigaam-v3 #2]`, …) rather than the newest replacing
the rest. The review process holds its own ~500 MB GigaAM rather than borrowing the app's:
`reviewipc` serves Whisper decodes and nothing else, and a second IPC surface is not worth
inventing for a CPU model that size. The 530 recordings archived before the engine set
existed can now be re-decoded one at a time from the window; doing all of them at once is
still `tools/` work (item 22's "apply these settings to everything").

**e. The chooser's "Engines" tab has never been on screen in a test.** Its pure helpers
(`_engine_save_hint`, `_install_status_text`, `_engine_run_tag`, and since 2026-09-14
`_engine_summary`, `_engine_cost`, `_stripe_text`) have tests; the tab itself and the
install button's progress line during a real 95 s download have only been read, not
watched. This suite deliberately never creates a Dear PyGui context, so that gap is
structural — it is closed by the owner opening the window, not by another test. It grew
rather than shrank on 2026-09-14, when the tab was rebuilt as one card per engine: the
paste-engine combo this paragraph named is gone (each card carries its own "pastes into
your text" marker), and what has never been watched now includes the stripe column's
guessed height (`_CARD_STRIPE_LINES` is a count of glyphs standing in for a laid-out card,
so a card that lays out taller than the guess shows a stripe that stops short), the marker
moving between cards, and GigaAM's fields appearing and disappearing with its checkbox.

**f. No GPU provider for GigaAM, on purpose.** onnxruntime has CUDA and DirectML and this
build ships neither. Beyond the wheel size, putting it on the GPU would give up the reason
it is free: it would then compete with Whisper for the same device, which is exactly what
`engines.Spec.device` and `engines.devices()` exist to warn about.

**g. A second engine has never been run on a machine that is not this one.** Everything
above is one 24-core desktop with an RTX 4060 Ti. The thread default
(`min(8, cpu_count)`) is the reference implementation's, not a measurement of what is
right beside a live dictation on four cores.

## 32. A Python hook callback cannot survive another thread holding the GIL, and one of our own models does (2026-09-14)

Reported from ordinary use, in the owner's words: F1 *"стала часто запускать основное
действие от клавиши F1, то есть открытие справки ... наверное, в двух случаях из трёх"*.
Dictation itself kept working. What had changed was the GigaAM companion (item 31).

**The mechanism, measured rather than reasoned about.** The hook callback
(`hotkeys.HookListener._callback`) is Python, so Windows cannot deliver a key event to it
until it gets the GIL. A background thread that holds the GIL for longer than
`LowLevelHooksTimeout` — unset on this machine, i.e. the 300 ms default — makes the system
give up on the callback and hand the keystroke to the focused window. A probe thread
measuring the largest gap between its own iterations, against each thing a key-down starts:

| what | wall time | worst GIL gap |
|---|---|---|
| `gigaam.Engine.load()` on a thread | 1.21 s | **905 ms** (plus a 138 ms block) |
| `asr.Engine.load()` (CTranslate2) on a thread | 2.91 s | 54 ms |
| `gigaam.Engine.transcribe()` on a thread | 0.09 s | 0.3 ms |
| `gigaam.Engine.unload()` (incl. `gc.collect()`) | 0.03 s | 27.9 ms |
| `recorder.start()` / `media.pause()` (winrt) | 0.02 s | 0.2 / 1.5 ms |

All of the freeze is **one session**, the encoder, inside pybind: 834 ms at
`ORT_ENABLE_ALL`, 1164 ms at `ORT_DISABLE_ALL`, 637 ms reloading a graph already optimised
and saved via `optimized_model_filepath`. The decoder and joint sessions are 3–5 ms each.
So there is no knob inside onnxruntime that brings it under 300 ms, and graph optimisation
is not what costs.

**Why it presents as Help rather than as a dead hotkey.** The load starts at key-*down*,
after the hook has already swallowed that press. What lands inside the freeze is the
**auto-repeat**, which the hook otherwise swallows (`if repeat: return 1`). With
`KeyboardDelay=1` (~500 ms to the first repeat) and `KeyboardSpeed=31` (~32 ms apart), the
0.15–1.2 s freeze window catches the first repeat and roughly twenty more, and every one
of them reaches the focused window as a plain `WM_KEYDOWN` for VK_F1.

**Why it was *every other* dictation rather than once a session.** A second, independent
bug: `_touch_model()` was only ever called by Whisper's load and decode, so the single
idle clock stood still on a machine where Whisper cannot run — the owner's, after a sleep
destroyed its CUDA context — every 30 s watchdog tick read "idle for hours", and GigaAM
was dropped seconds after each dictation and reloaded on the next one. In the log for
00:28–01:01 that is 6 loads across 11 dictations.

**What shipped instead of a fix.** One lifetime policy per engine
(`gigaam_policy`/`gigaam_idle_min`, config.py's GIGAAM_POLICY), defaulting to `"always"`
so the second is paid at startup rather than at key-down, and a per-engine idle clock so a
`"cached"` machine pays it once per burst rather than once per sentence. That narrows the
exposure; it does not remove it. Any GigaAM load at key-down still leaks auto-repeats, and
`"cached"` and `"per_dictation"` remain reachable settings.

**And it narrows it by less than it was written to, because the startup load is not
actually ahead of the hook (measured 2026-09-21).** What shipped, here and in CLAUDE.md,
claimed the ordering was load-bearing: the preload is started *before*
`listener.install()` in line order, the main thread needs the GIL to reach that line, so
the load delays the install by its own duration and nothing is hooked while the freeze
runs. An ordinary `ptt start` disproves it from the log alone — `keyboard hook installed`
at 12:49:38.086 against `gigaam-v3 loaded at startup in 1.59 s` at 12:49:39.677. The
install won by 1.5 s.

Headless timeline, a GIL probe thread against `run()`'s own line order:

| | |
|---|---|
| `Thread.start()` on the loader | 0 ms |
| **the main thread reaches `listener.install()`** | **13 ms** |
| the lazy `import onnxruntime` / `yaml` / `sentencepiece` done | 220 ms |
| `InferenceSession("encoder")` entered | 278 ms |
| the GIL held for 155 ms, then for **603 ms** | 433—1056 ms |
| decoder, joint, tokenizer — `load()` returns | 1068 ms |

The reason is what the table at the top of this item already implies and nobody carried
through: only the C++ session construction blocks. Everything before it is Python-level
— and `load()` *begins* with a lazy `import onnxruntime` — which yields the GIL every
`sys.getswitchinterval()` (5 ms here); the worst gap the probe saw across that whole phase
was 35 ms. So the install is never delayed, and the freeze arrives ~0.27 s after it with
the hook live: **one ~0.8 s exposure window per process start**, rather than none. Under
the logon autostart that window falls inside logon and costs nothing; after a hand-typed
`ptt start`, `ptt restart` or the tray's Restart line it is reachable, and an F1 pressed in
it reaches the focused window exactly as described above. Reported by the owner as an
observation on a fresh `ptt start` log, not as a leaked keystroke — nobody has yet held F1
inside that window on purpose.

**Mostly closed 2026-12-30 by a cheaper option than any below**: `RegisterHotKey` for the
dictation key, underneath the hook. The system matches it after the hooks and without the
GIL, so a leaked auto-repeat stops there. See CLAUDE.md's "Under CPU load the hook was
late". Still open: F1 with a modifier held, and a check with a real key.

**What an actual fix would be, in rough order of cost.**

1. **Take the GIL out of the hook's path.** A tiny C trampoline (or a `ctypes`-buildable
   thunk) installed as the real `HOOKPROC`, deciding swallow/pass from a plain C struct
   this process updates, and only *queueing* the event for Python. That is the only option
   that makes the hook immune to anything any thread does — including a future dependency
   nobody has profiled. It is also a new native artefact in a project whose whole Win32
   surface is `ctypes` against system DLLs, and it needs testing against an injected
   keystroke, which this project can do (`tools/selftest.py`) but not cheaply.
2. **Load the companion in a subprocess** and keep it there, talking over the loopback
   channel `reviewipc` already establishes. No GIL of ours is involved and the decode is
   already comfortably fast enough to afford the round trip. The cost is a second
   long-lived process and a second lifecycle to get right — `App._stop_review_process`
   exists precisely because that is not free.
3. **Suppress the auto-repeat differently.** The hook cannot, because the hook is what is
   frozen. Nothing else sees the events. Recorded here only so it is not re-proposed.
4. **Raise `LowLevelHooksTimeout`.** A per-user registry value under
   `HKCU\Control Panel\Desktop`, needing a sign-out, and it slows down every low-level
   hook on the machine, not ours. This project does not write to the registry outside the
   Run key, and making the whole desktop's input path wait on us is not a trade worth
   making. Rejected, not pending.
5. **`join()` the loader before `with listener`** (or load it on the main thread), which
   is the only thing that would make the shipped reasoning above true. One line, no new
   mechanism, and the argument for paying it is the one `"always"` already rests on: a
   hook that is not installed yet cannot leak anything. The cost is the tray icon and the
   hotkey arriving ~1.1 s later on every start — which is precisely the case `"always"`
   exists to serve, a logon where the hook should be live as early as possible, and it has
   not been measured there. Worth doing only if 1 and 2 are not going to happen: it moves
   the window rather than removing the mechanism, which is how this item got its current
   wording wrong in the first place.

**What to check the next time this is looked at.** Whether a newer onnxruntime releases
the GIL during session initialisation (nothing suggests it is planned); whether the
encoder can be loaded from a pre-serialised `.ort` format faster than the 637 ms measured
here; and what the freeze is on a machine with fewer cores, since item 31b's
cross-machine measurement is still outstanding and this one has headroom to spare.
