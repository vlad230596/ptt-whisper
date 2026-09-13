# GigaAM v3 — what a second ASR engine over this archive measured

Everything known about running Sber's GigaAM against this project's own `dataset/`: what
the model is, how it was run, what it costs, where it beats faster-whisper large-v3 and
where it loses.

**Since 2026-09-13 this model is on the dictation path, if a machine asks for it.**
`pushtotalk/gigaam.py` is a port of the reference engine, and `asr_engines` in
settings.json decides whether it runs beside Whisper on every dictation — see *"It runs
live now"* near the bottom of this file, and CLAUDE.md's *"Two recognisers at once"* for
the architecture. It is **off by default**: the default engine set is Whisper alone, so
nothing about a machine that does not opt in has changed. What has not changed either is
where a *benchmark* run's transcripts live — still `logs/external/*.jsonl`, still a pane
in the review window, still deliberately not decodes in the archive (CLAUDE.md,
*"Another engine's transcripts are a pane, not decodes"*).

Everything below the measurements keeps the standing [LOCAL_LLM.md](LOCAL_LLM.md) has: the
measurements behind every number, and an explicit line between what was measured and what
is still a hypothesis.

The raw run — per-recording texts, timings, the join against our own decodes, and the
scripts — is in `logs/benchmarks/gigaam-v3/`, which is gitignored, because it holds
transcripts of the owner's voice for the same reason `dataset/` is.

---

## Where this came from

A [Habr article](https://habr.com/ru/articles/1080986/) about **«Гига Писарь»** — a macOS
push-to-talk dictation app, MIT, by `moznoazachem`, claiming a model that needs very
little, runs very fast and gives good Russian. The claim was worth checking against real
dictations rather than against someone else's benchmark.

Two things the article does not make obvious and that matter here:

* **The app is not Sber's.** It is a third-party wrapper. What is Sber's is the model
  inside it — **GigaAM v3**, by the GigaChat team,
  [salute-developers/GigaAM](https://github.com/salute-developers/GigaAM), MIT.
* **The engine is one file**, [`giga_core.py`](https://github.com/moznoazachem/giga-pisar-cli),
  ~300 lines, and the Swift app is a port of it. So there is an exact, readable reference
  implementation to reproduce rather than a binary to trust.

Sber's own published claims for v3: pre-trained on 700K hours, *"30% WER reduction on new
data domains"* against v2, and *"70:30 win in Side-by-Side vs Whisper-large-v3"* for the
end-to-end variants. This document is not a check of those numbers; it is a check of what
happens on this archive.

## The model, and what there is to configure

| | |
|---|---|
| variant | `v3_e2e_rnnt` — "e2e" means the model emits punctuation and case itself, no second pass |
| encoder | Conformer, 16 layers, d_model 768, 16 heads, subsampling 4 (conv1d), rotary attention |
| head | RNN-T — pred_hidden 320, 1 LSTM layer, 1025 tokens (sentencepiece) |
| format | ONNX, **int8** — encoder 319 MB, decoder 4.6 MB, joint 0.7 MB, tokenizer 255 KB |
| download | 204 MB archived, 309 MB on disk |
| runtime | onnxruntime 1.30, **`CPUExecutionProvider` only**, `intra_op_num_threads = min(8, cpu_count)`, `ORT_SEQUENTIAL`, all graph optimisations |
| features | 64 log-mel, 16 kHz, `n_fft`/`win_length` 320 (20 ms), `hop_length` 160 (10 ms), htk mel scale, `mel_norm: null`, **`center: false`** |
| decoding | **greedy** RNN-T, at most 3 symbols per encoder frame |
| long audio | the model takes 25 s; pieces are cut at ≤24 s on the **last pause before the limit** (`silencedetect noise=-35dB:d=0.3`), and joined with a space |
| dependencies | `onnxruntime`, `numpy`, `sentencepiece`, `pyyaml` — ~150 MB, no PyTorch |
| memory | ~500 MB resident, no VRAM at all |
| model load | **1.09–1.11 s** measured here, over two runs |

**There are no decoding parameters.** Greedy RNN-T has no beam, no temperature, no
language model, and the model takes no hotwords and no initial prompt. That is worth
stating plainly because it removes the entire lever this project's best setting sits on —
see CLAUDE.md's *"`initial_prompt` built from `HOTWORDS` — the single most valuable
setting"*. There is nothing here to tune and nothing to teach casing to.

The only numbers that are choices at all are the three chunking constants above, and they
only take effect over 25 s.

## How it was run here, and where that differs from the reference

`giga_core.py` verbatim: same model files, same features, same greedy decode, same
chunking constants. The only substitutions are the three places it shells out to ffmpeg,
which this project deliberately does not have (see the stack table in CLAUDE.md — PyAV for
everything, no `ffmpeg.exe` anywhere):

| reference | here | why it is equivalent |
|---|---|---|
| `ffmpeg -i x -ac 1 -ar 16000` | PyAV decode at 16 kHz mono, then quantised through int16 | ffmpeg's wav default is `pcm_s16le` and `giga_core.read_wav` divides int16 by 32768, so the int16 waist is part of the reference pipeline, not an artefact of ours |
| `ffprobe` duration | `len(wav) / 16000` | the wav is already decoded in memory |
| `ffmpeg silencedetect` | 20 ms moving-RMS below −35 dB held for ≥0.3 s, midpoint of each run | that is what `af_silencedetect` computes (`window=0.02` default); the cut only has to land inside a pause |

None of these touch the model. Our recordings are already 16 kHz mono
(`config.SAMPLE_RATE = 16000`), so there is no resampling step to disagree about either.

**Timing convention.** `infer_ms` covers the silence scan, chunking, features, encoder and
RNN-T decode — the model's whole cost. mp3 decoding is timed separately and excluded,
because the `asr_ms` it is compared against is likewise measured on audio already in
memory.

**The comparison is not hardware-matched, and that favours Whisper.** GigaAM ran on the
CPU because that is the only provider this build ships; `asr_ms` is large-v3 float16 on
the RTX 5080. It won anyway.

The run: **530 recordings, 5.31 h of audio, 0 errors, 8.5 minutes wall clock**, on 8 of
this machine's 24 cores. (Seven more recordings dictated during the session were decoded
afterwards, so the sidecar covers 537; every number below is the 530.)

---

## Speed

| | Whisper large-v3, **GPU** | GigaAM v3 int8, **CPU** |
|---|---|---|
| total decode time | 1335.8 s | **488.8 s** |
| × realtime over the corpus | 14.3× | **39.1×** |
| median RTF | 0.1056 | **0.0243** |
| p90 RTF | 0.1775 | **0.0266** |
| worst RTF | 0.3563 | **0.0290** |
| faster on | 121 files | **409 files** |
| model load | 2.4–2.7 s + 3.1 GB VRAM | **1.11 s**, ~500 MB RAM |

By the Whisper pipeline that produced the live decode (paired files only):

| | n | audio | Whisper | GigaAM |
|---|---|---|---|---|
| `batch_mode: batched` | 328 | 216.6 min | 873.2 s (14.9×) | 331.4 s (39.2×) |
| `batch_mode: sequential` | 37 | 22.6 min | 206.3 s (6.6×) | 35.5 s (38.2×) |

**The spread matters more than the mean for a push-to-talk app.** GigaAM's worst file is
**1.2×** its own median; Whisper's is **3.4×**. GigaAM's RTF is nearly a constant across
5.31 hours of real dictation, which is a different kind of claim from "it is faster on
average" — the tail is where the waiting is.

410 of the 530 records carry an `asr_ms` (the 120 migrated from the old sidecars do not),
so the timing comparison is over those.

## Accuracy against human references

22 recordings have a `correction` on file. **Four of them were recorded by "Mark correct
as-is"**, i.e. the reference *is* the Whisper transcript, and Whisper scores 0.000 on them
by construction. Both cuts:

| | Whisper | GigaAM |
|---|---|---|
| all 22 — mean WER | 0.121 | 0.136 |
| all 22 — median WER | 0.101 | 0.133 |
| all 22 — mean CER | 0.071 | 0.073 |
| **18 real corrections — mean WER** | 0.148 | **0.145** |
| 18 — median WER | 0.132 | 0.135 |
| 18 — mean CER | 0.086 | **0.084** |
| 18 — better / tie / worse | — | 7 / 0 / 11 |

A tie in aggregate. The split by length is not a tie:

| | n | Whisper WER | GigaAM WER |
|---|---|---|---|
| under 60 s | 10 | **0.116** | 0.153 |
| over 60 s | 8 | 0.188 | **0.135** |

18 files is a thin sample and this split is 10 and 8. What makes it worth believing is
that the corpus-wide count below shows the same mechanism on all 530.

## What GigaAM does not do at all: the run-on bug

`archive.looks_unpunctuated` — no sentence punctuation anywhere and no leading capital,
the exact shape of the degeneration in CLAUDE.md's *Known limitations*:

| | files flagged, of 530 |
|---|---|
| Whisper live decode | **66 (12.5 %)** |
| GigaAM | **0** |

And it lines up with the one behavioural signal the archive carries about dissatisfaction.
Of 8,323 recorded attempts, 530 are `live` and 7,715 are `sweep` (systematic, no signal);
**78 are `review`** — decodes the owner re-ran by hand in the repair bench — spread over
**32 recordings**, up to 7 on one. Those 32:

* median duration 31 s against 19 s corpus-wide;
* **22 of 32 (69 %) carry the run-on flag, against 12.5 % corpus-wide.**

So the re-run count is not noise: it tracks this one failure, and it is the failure GigaAM
did not produce once in 5.31 hours. `ptt_20260828_000147_2`, 60 s:

> **Whisper**, 527 chars, 5,680 ms — `давай обсудим психологической точки зрения такой эффект это не связано никак с резюме этим проектом где мы находимся это отключенный разговор зачем я постоянно открываю рабочий чат ...`
>
> **GigaAM**, 564 chars, 1,561 ms — `А-а, давай обсудим с психологической точки зрения такой эффект. Это не связано никак с резюме и тем проектом, где мы находимся, это отвлечённый разговор. А-а зачем я постоянно открываю рабочий чат? ...`

Corpus-wide punctuation density: 14.4 sentence marks per 1000 chars against Whisper's
13.0, and 22.0 commas against 18.2.

## What GigaAM does badly: latin terms, digits, fillers

This is the project's own stated goal — *"English technical terms coming out in latin
script and correct case"* — and it is where GigaAM loses.

| | Whisper | GigaAM |
|---|---|---|
| latin characters, total | 2,329 | 1,313 |
| files containing latin | 192 | 141 |
| distinct latin tokens | 300 | 241 |
| files where only this engine produced latin | 65 | 14 |

Whisper's top tokens are `Chrome:14, API:11, JSON:8, UI:7, mp3:7, VDS:6, pipeline:5,
Android:4, Python:4`. GigaAM's list contains `Jayson` (phonetic), `Extention`
(misspelled), `AP`. Observed substitutions:

| said | Whisper | GigaAM |
|---|---|---|
| SOCKS5 | `SOCKS5` | `сокс-пять` |
| Hedify | `Hedify` | `HD-Fie` |
| Firefox API-шник | `Firefox ... API-шник` | `Firefox Apishник` |
| датасет | `датасете` | `дата-сайте` / `дета-сайт` / `Deta-sat` (three ways in one recording) |
| Т-банк | `Т-банке` | `банке` |

**Numbers come out as words**, which is what GigaAM's "text normalization" turns out to
mean here: `3 прокси` → `три прокси`, `4 категории` → `четыре категории`, `превышают 1000`
→ `превышают тысячу`. 102 files have digits in the Whisper output against 72 in GigaAM's.

**Fillers are transcribed rather than dropped**: 727 hits against Whisper's 343 for the
same marker set (`а-а`, `э-э`, `ну`, `вот`, `как бы`). Total output is 2.1 % longer.

One recording came back empty: `ptt_20260819_162829_31`, 2.2 s, where Whisper produced
«Вадик, а ты на машине?». Whisper produced no empty transcripts on this corpus.

The two engines disagreed on 88 % of files (word-level difference of GigaAM against
Whisper: median 0.143, mean 0.176; 63 of 530 identical after normalisation).

---

## The two engines fail in different places, and that is measurable

Prompted by the owner's own reading of the reports: *"если бы комбинировать модели, причем
... одна у нас считается на CPU, другая на GPU, то есть мы можем параллельно получать два
результата, один из которых даже чуть раньше"*, and then hand both to the local LLM.

Before building anything, the question is whether there is headroom. Each hypothesis was
aligned to the reference separately (`SequenceMatcher` over normalised tokens) and each
reference word asked which engines got it right. 18 recordings with a real correction,
3,088 reference words:

| | share of reference words |
|---|---|
| both engines right | 82.2 % |
| **only Whisper right** | 4.1 % (126 words) |
| **only GigaAM right** | 9.3 % (287 words) |
| neither right | 4.5 % (138 words) |

Deletions + substitutions against the reference:

| | error |
|---|---|
| Whisper alone | 13.8 % |
| GigaAM alone | 8.5 % |
| **an oracle picking per word** | **4.5 %** |

So a perfect merger cuts the error **threefold against Whisper and roughly twofold against
GigaAM**, and 13.4 % of reference words sit in the "exactly one engine knows this" band
that any merge works from. The oracle is not reachable — it knows the answer — but it
bounds what is there.

**Which engine should be the base is the surprising part.** The words each engine recovers
alone are different in kind:

| | words | latin-script | with digits |
|---|---|---|---|
| only Whisper right | 126 | **18.3 %** | 8 |
| only GigaAM right | 287 | 2.8 % | 2 |

Whisper's unique contribution is terms and numbers — `p1, embedded, developer, c sharp,
pipeline, api, postgres, github, review mode, sequential, raw` — and GigaAM's is ordinary
Russian speech that Whisper loses to the run-on degeneration. GigaAM recovers **more than
twice as many** unique words and starts from a lower error, so **GigaAM is the base and
Whisper is the donor of terms and digits**, not the other way round.

**One correction to the premise, from the same measurement.** Whisper swallows *fillers*,
but it does not insert less overall:

| | inserted words not in the reference | of those, filler-ish |
|---|---|---|
| Whisper | 378 (12.2 % of reference length) | 9 % |
| GigaAM | 318 (10.3 %) | **29 %** |

GigaAM's junk is fillers, which are obvious on sight. Whisper's insertions look like
content, which makes them the more dangerous of the two.

## The merge idea, and what it would cost

Not built. What is known:

**GigaAM is free in wall-clock terms.** On a median 18.5 s dictation: Whisper ≈ 2.0 s,
GigaAM ≈ 0.45 s. Run in parallel on two different processors, `max()` is Whisper's 2.0 s —
GigaAM finishes about 1.5 s **before** the engine we already wait for. The owner's "one of
them even slightly earlier" holds with a large margin.

**The LLM pass is the entire added cost.** From LOCAL_LLM.md's own model sweep, the best
operating point (Qwen3-4B-Instruct-2507, 89.9 tok/s) is **554 ms median, 2,227 ms p90** for
a rewrite of comparable length. That puts a merged dictation at roughly **2.6 s median and
4.2 s p90**, against 2.0 s today.

**Why this is a different task from the one LOCAL_LLM.md measured.** That document's
standing verdict — *"this is a bench, not a feature that edits your dictations"*, best
deletion precision 42.2 % — was measured on a model **inventing** a correction from one
transcript. A merge asks it to **choose** between two, and the two disagree precisely where
the audio was hard. That is a materially easier task, and it is **untested**: 42.2 % is
still the only thing known about this model on anything resembling this job.

**The cheapest way to find out**, in order, none of which touches the dictation path:

1. **A mechanical merge** — GigaAM as the base, aligned against Whisper, Whisper's
   latin-script tokens and digits substituted in, fillers stripped. No model at all. If
   that covers a useful part of the 8.5 % → 4.5 % gap, then nothing needs to go on the
   dictation path, which is the best available outcome.
2. **An LLM merge** — both transcripts in one prompt, on the existing `llama-server`,
   scored against the same 18 references and against (1).
3. Only if one of those beats GigaAM alone does any parallel-execution plumbing make sense.

If neither beats a single engine, the idea is closed cheaply.

## It runs live now (2026-09-13)

`pushtotalk/gigaam.py` is the reference engine ported into the package: same model files,
same features, same greedy RNN-T decode, same 24 s chunk limit cut on the last pause, and
the same three ffmpeg substitutions the benchmark already used (PyAV instead of `ffmpeg
-i`, `len(wav) / 16000` instead of `ffprobe`, the numpy moving-RMS instead of
`silencedetect`). The architecture around it — the engine set, the paste engine,
companions, schema 3 — is CLAUDE.md's *"Two recognisers at once"*.

### The port is byte-identical to the reference, and the 2.5 % that is not is onnxruntime

Checked rather than asserted, because "a port of a feature pipeline" is exactly the claim
that is worth not taking on trust: a disagreement in the mel filterbank does not produce
"slightly worse", it produces nonsense.

The first check failed, and usefully. Three archived recordings (25.8 s, 62.5 s and the
253 s one, so both the one-chunk and the multi-chunk path) decoded through the new engine
came back **deterministic, with the same chunk counts and the same lengths as the
benchmark, and ~97.5 % word agreement with it** — near-misses of exactly the shape a
numerics difference gives (`план утверждаю` where the benchmark had `план подтверждаю`),
not the shape a wrong filterbank gives.

So the verbatim upstream `giga_core.py` was run **in this project's own venv**, on the same
three recordings, and compared against both:

| | result |
|---|---|
| our port vs the verbatim reference, same venv | **byte-identical, 3 of 3** |
| the verbatim reference vs the 2026-09-11 benchmark | **different, 3 of 3** |

The port is exact. The difference is the benchmark's environment: it ran in a throwaway
venv with **onnxruntime 1.30.0**, and this project's venv resolves to **1.28.0** (the
newest the lock takes; faster-whisper allows `<2`, so the pin is the lockfile's, not a
constraint). The model files are byte-identical either way — md5-checked against the
benchmark's own copy — so an int8 kernel that reduces in a different order is the whole of
it, and a greedy RNN-T decoder turns a near-tie into a different word.

**It was left at 1.28.0 deliberately.** faster-whisper's Silero VAD runs on onnxruntime
too, and `vad_filter=True` is not optional on the dictation path (CLAUDE.md's own
decision). Bumping a dictation-path dependency to make a bench reproduce, with no
measurement of what it does to VAD, is the trade this project does not make. The
consequence, stated rather than buried: **a live GigaAM transcript and this document's
benchmark transcript of the same recording are not guaranteed identical**, and the
accuracy numbers above were measured on 1.30.0.

### Two more places a live transcript differs from a benchmarked one

* **The audio.** The benchmark decoded `dataset/<stem>.mp3`, one lossy generation old; a
  live dictation is fed the untouched capture. Whisper's own `audio_source="mp3"` default
  exists because that round trip *helped it* (BACKLOG item 21) — but that was a workaround
  for the degeneration bug this model does not have, so there is no reason to pay it here
  and no measurement saying it would help.
* **The int16 waist is kept.** `giga_core.read_wav` divides int16 by 32768 because ffmpeg
  hands it a `pcm_s16le` wav, so the quantisation is part of the reference pipeline rather
  than an artefact of reading files — and it is what the model was fed for all 5.31 hours.
  `gigaam._quantise` puts a live capture through the same waist before the features are
  taken.

Both are why `external.overlay` gives a live companion its own `[gigaam-v3 (live)]` label
when a benchmark file of the same name is on disk, instead of one silently shadowing the
other: on a recording covered by both there really are two different answers from one
engine name.

### What it costs beside a live dictation

The open question this document listed — *"CPU contention is unmeasured. Nothing here ran
during a dictation."* — is now measured for the decode, and still open for the hook.

On the machine this was run on -- a 24-core desktop with an **RTX 4060 Ti**, not the
RTX 5080 -- one `App`, both models resident, three archived recordings, three rounds
each, alternating the engine set:

| recording | whisper only | + gigaam-v3 | delta |
|---|---|---|---|
| 25.8 s | 3.01 s | 3.10 s | **+0.08 s** |
| 62.5 s | 5.88 s | 6.03 s | **+0.15 s** |
| 94.1 s | 26.2–35.0 s | 32.3–36.1 s | *not a measurement — see below* |

The prediction in *"The merge idea"* above holds: on that 62.5 s recording Whisper took
5.7 s on the GPU and GigaAM 1.8 s on the CPU, started at the same moment, so the companion
was finished nearly four seconds before the engine already being waited for. The ~0.1 s
that *is* paid is contention with Whisper's own CPU-side work (VAD, the mp3 round trip),
not waiting.

**The third row must not be quoted as a cost.** That recording hits the
temperature-fallback degeneration bug — its log shows `temperature=1.0` and a run of `≫`
segments — and its *whisper-only* time varied by **9 seconds** across three identical runs.
A delta measured against a number that moves that much says nothing.

**Still unmeasured: the keyboard hook.** The decode happens after key-up, but the load can
overlap the recording, and eight onnxruntime threads share a machine with the hook's 300 ms
`LowLevelHooksTimeout` budget. `gigaam_threads` is a setting precisely because nothing has
measured that.

### What is not built

* **No merge.** The three-step plan above is untouched: this ships parallel execution and
  an archive that keeps both answers, which is step 3's prerequisite and nothing more.
  Every dictation on a two-engine machine now produces a matched pair automatically, which
  is the data steps 1 and 2 need.
* **No GigaAM in the review window's Run button.** The repair bench re-decodes with
  Whisper only; a companion's transcript is a pane, not something Run can produce.
* **No GPU provider for GigaAM.** onnxruntime has CUDA and DirectML; this build ships
  neither, and putting it on the GPU would also give up the whole reason it is free —
  it would then be competing with Whisper for the same device.

## Open questions and known gaps

* **18 references is thin.** Every accuracy and complementarity number above rests on
  3,088 words. The speed numbers and the run-on count rest on all 530 recordings and are
  much better supported. Growing the reference set is the single highest-value thing that
  could be done for any of this.
* **`HOTWORDS` is empty in `config.py` today**, so `INITIAL_PROMPT` is `""` and Whisper
  fought this benchmark with its most valuable setting switched off. The latin-term gap
  above is therefore a *floor* on Whisper's real advantage, not a measurement of it.
* **GPU was never tried for GigaAM.** onnxruntime has CUDA and DirectML providers; this
  build ships neither, and the CPU numbers were already good enough that it was not the
  interesting question. It would matter if the merge idea went anywhere and CPU contention
  during a dictation became real.
* **CPU contention is half measured now.** The *decode* costs +0.08 to +0.15 s beside a
  live Whisper dictation (see "What it costs beside a live dictation" above). What is
  still unmeasured is the keyboard hook: eight onnxruntime threads share a machine with
  its 300 ms `LowLevelHooksTimeout` budget (CLAUDE.md, *"Two things that will bite"*), and
  `gigaam_threads` exists as a setting for exactly that reason.
* **Nothing was measured about a second speaker, a noisy room, or a different microphone.**
  This is one person's voice on one machine.

## Reproducing it

The model is a GitHub release asset of `giga-pisar-cli`
(`gigaam-v3-onnx-int8.tar.gz`, 204 MB). Scripts, the exact `giga_core.py` used, the raw
per-recording JSONL and the joined dataset are in `logs/benchmarks/gigaam-v3/`.

To put a run's output in front of the review window's diff panes, drop it in
`logs/external/<name>.jsonl` — one JSON object per line with `stem`, `text` and optionally
`ms` — and it becomes a `[<name>]` entry in both pane combos. Format and rationale:
`pushtotalk/external.py`.
