# Session state, 2026-08-24/25 — handoff

Everything below is on disk. **537 tests pass, 0 skipped.** Nothing is committed.

This file is working material for a handoff, not a permanent part of the repo — the
durable knowledge has been written into `CLAUDE.md` (decisions) and `BACKLOG.md`
(items 2, 12, 13, 18, 20). Delete this once it has been read.

---

## What was built

| | where | state |
|---|---|---|
| Live recording line: elapsed counter, level meter, silence warning | `osd.py`, `recorder.py`, `app.py` | done — BACKLOG 2, 12, 13 |
| Microphone-glyph fill replacing the rectangle bar | `osd.py`, `winapi.py` | done — BACKLOG 13 second pass |
| Tray tooltip counting the recording | `app.py`, `tray.py` | done — BACKLOG 2 |
| Per-call ASR overrides + `Engine.effective_options()` | `asr.py` | done |
| One JSON per recording, replacing the sidecar pile | `archive.py`, `review.py`, `cli.py`, `app.py` | done — BACKLOG 18a |
| `tools/sweep.py` — decode the archive under many settings | new | done, one repeat run |
| `tools/sweep_report.py` — compare arms against baseline | new | done |

`ptt migrate-archive` is the new CLI subcommand. `dataset/` is now **exactly 169 mp3 +
169 json**, nothing else.

---

## The one result that matters most

The first sweep (1304 decodes, 0 failures, ~1.1 h) **unsettled the leading candidate**.
`speech_pad_ms=600` — item 18's "more consistent candidate", on 2–3 files — fixes 6
flagged recordings out of 163 but *breaks 4*, and loses more than half the punctuation
density on 11. It is not better than baseline.

Full table and the rest of the findings are in **BACKLOG item 20**. The short version:
`prompt` (a non-empty `initial_prompt`) fixes the most and also caused the single worst
failure in the run; `batched` reproduced item 10's speed-vs-punctuation trade closely;
`temp0` and `mono` are near no-ops.

**It is one repeat.** That is exactly the evidential weight of the claims that collapsed
today. The next step is `--repeats 8`, not more presets.

---

## Decisions I took without asking

1. **The legacy sidecars are deleted.** You asked for exactly two files per recording, so
   215 files (`.txt`, `.meta.json`, and the `.fixed`/`.rating` variants) are gone. Before
   deleting, a verification pass proved the JSON is a complete superset: every `.txt`
   byte-equal to its migrated decode, every `.fixed.txt` to `correction`, every
   `.rating.txt` to `rating`, every `.meta.json`'s timing present — 0 problems across 169
   recordings. Two backups are in the session scratchpad
   (`dataset-backup-pre-sweep`, `dataset-backup-pre-delete`, 553 files / 16.4 MB).

2. **The sidecar *readers* were kept.** `entry_text` and friends still fall back to the
   old files. An instance running pre-change code keeps writing the old format until
   restarted — which happened during this session, twice — and those stems need to be
   readable until the next `ptt migrate-archive`. Dead code once no such instance exists.

3. **The sweep writes into the real archive**, not a detached results file. That is what
   you asked for, and it is what lets a recording carry its own decode history.

4. **Presets change one factor at a time**, and every preset states every knob explicitly
   rather than inheriting `settings.json` — which holds `speech_pad_ms: 500`, so an
   inheriting "baseline" would silently have been the pad500 arm.

5. **An eighth preset I added on my own initiative: `prompt`.** `HOTWORDS` is `""` in
   `config.py`, so CLAUDE.md's *"`initial_prompt` built from `HOTWORDS` — the single most
   valuable setting"* describes a mechanism that is currently switched off. This may be
   the largest gap between this machine and what the docs describe. **The real question
   is whether `HOTWORDS` should be populated at all** — bigger than any knob in the sweep,
   and not mine to answer since the vocabulary is yours.

6. **The mic glyph replaces the bar only while recording.** The transcribe line keeps its
   rectangle. The recording window is 66 px tall at 96 dpi instead of 50.

---

## Where I was wrong, and corrected

- I claimed a `.mp3`/`.txt` mismatch in the dataset. **There was none** — my count
  subtracted sidecars from a `.txt` glob.
- I justified skipping the tray tooltip on the grounds that `Shell_NotifyIcon` would not
  fit the hook thread's 300 ms budget. **Measured, 1.1 ms — 0.4% of it.** The reason that
  actually holds is the unbounded tail of a synchronous IPC to explorer.exe. Built, on its
  own thread.
- I read a Japanese hallucination as `pad600` degrading a file. **Baseline on the same
  file produces French** — it is a recording with no intelligible speech.
- I originally specified that `SilenceTracker` must not let "no block arrived" start a
  silence run. That left a stream delivering *nothing at all* as the one input that never
  warned. Corrected: a `None` can start a run, never clear one.

---

## Known gaps, ranked

1. **`archive.looks_unpunctuated` cannot see the worst failure mode.** The `prompt`
   degeneration is well-punctuated English. Anything gating on that heuristic misses this
   class. The check that caught it (longest run of one repeated word) lives only in
   `tools/sweep_report.py` and should be promoted.
2. **Blocklist gap**: `Bye bye.`, `Have a great day.`, `please leave a comment` are not in
   `HALLUCINATIONS`.
3. **`sweep_report.py`'s foreign-script metric** does not show baseline's own foreign
   characters, which is what made me misread the Japanese case.
4. **Sweep results compare arm-to-arm, never to the archived text** — the sweep decodes
   lossy mp3, and CLAUDE.md already calls that a real confound. Demonstrated: a recording
   archived as "Вадик, а ты на машине?" now decodes to a subtitle hallucination in all
   eight arms.
5. **`"review"` as a decode source has no producer.** Re-running a decode in `ptt review`
   still does not append to the record — one `append_decode` call.
6. **`--max-minutes` for the sweep does not exist.** I started adding it, you said it was
   not needed, and it never reached the file.

---

## Before anything else

- **`ptt restart`.** The running instance is on pre-change code: no live level line, no
  tray counter, and it still writes the old sidecar format. It created 6 such recordings
  during this session, which I folded in with `ptt migrate-archive`.
- **Nothing is committed.** 22 modified files plus 4 new ones.
- **`D:` is at 97%** — 18 GB free of 489 GB.
