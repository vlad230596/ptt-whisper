"""Every tunable lives here. Edit and restart -- nothing else reads the registry or
a dotfile.

Measurements quoted in the comments were taken on this machine (RTX 5080, large-v3,
float16) and carried over from the AutoHotkey implementation this replaces. Where the
Python rewrite changed the meaning of a value, the comment says so explicitly.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# ------------------------------- AUDIO INPUT --------------------------------
# There is deliberately no MIC default here any more. A device name baked into this
# file belongs to whichever machine wrote it -- exactly the friction settings.json (via
# the chooser, Ctrl+Alt+M / `ptt mic`) exists to remove, and a fresh clone with no
# choice made yet should wait for one instead of silently recording from a device that
# happens to share a name with the previous machine's. `settings.effective_mic()`
# returns None for "not configured", which every caller has to handle; `ptt doctor` and
# `ptt setup` report that as a warning, not a failure. `ptt devices` lists every input
# device.
#
# To pin a default from config.py anyway (e.g. a headless machine with no chooser),
# add `MIC = "..."` back here -- settings.json still wins over it, same as before.

# Preferred host API, tried in order. WASAPI is the lowest-latency path to a shared-mode
# capture device; DirectSound and MME are kept as fallbacks for odd drivers.
HOST_API_ORDER = ("Windows WASAPI", "Windows DirectSound", "MME")

SAMPLE_RATE = 16000  # what Whisper wants; the device is resampled to it if needed

# ------------------------------- MIC CHOOSER --------------------------------
# The level meter in the chooser window (Ctrl+Alt+M). Speech on this machine sits
# around -25 dBFS, a silent room around -60, so the bar starts being useful there.
METER_FLOOR_DB = -60.0
METER_PEAK_HOLD_MS = 1200  # how long the peak marker stays before it falls back
METER_CLIP_DB = -1.0  # at or above this the bar turns red: the input is too hot
MIC_WINDOW_SIZE = (860, 640)  # px at 96 dpi, scaled up on a high-dpi display

# ------------------------------- PATHS --------------------------------------
# Derived from the project root rather than hard-coded, so a copy of this directory
# runs unchanged wherever it is put -- which is what deploy/Setup.ps1 relies on.
# Point MODEL_DIR somewhere else to try another model (large-v2, distil-large-v3);
# it is passed straight to WhisperModel, so a bare name like "large-v3" also works and
# downloads into the Hugging Face cache instead.
#
# Overridable per machine, like MIC used to be documented here: `model_dir` in
# settings.json (chooser -> "ASR (this machine)") wins over this default. Unlike the
# microphone, this needs a restart to take effect -- the model is constructed once at
# startup and there is no reload path, so the running process keeps whatever it loaded.
# `ptt setup` only ever fetches the model into *this* default location; an override
# pointing somewhere else is a "you put it there" escape hatch, not something setup
# manages.
MODEL_DIR = str(_ROOT / "models" / "faster-whisper-large-v3")
LOG_DIR = str(_ROOT / "logs")

# The only file the app writes settings *to*. Everything in it overrides the matching
# name here; it exists so that choosing a microphone (or the ASR settings below) from a
# list does not mean editing Python. Delete it and the defaults in this file are back.
SETTINGS_FILE = str(_ROOT / "settings.json")

# Every successful utterance is archived as an <stamp>.mp3 + <stamp>.txt pair, so the
# recordings can be replayed later to tune recognition. ~4 KB of audio per second.
# A third file, <stamp>.raw.txt, appears only when the hallucination filter actually
# dropped something -- that is the material for refining HALLUCINATIONS below.
KEEP_AUDIO = True
DATA_DIR = str(_ROOT / "dataset")

# A ring of the exact float32 samples handed to `Engine.transcribe()`, most recent
# `RAW_CAPTURE_KEEP` recordings only -- a debug aid, not a dataset entry, so it lives
# under logs/, not dataset/: archive.list_entries()/`ptt review` glob DATA_DIR for
# `ptt_*` stems, and a stray non-dictation file there would need filtering or could
# confuse that tooling. One file per recording, `<stem>.raw.wav`, keyed by the same stem
# as the eventual dataset/<stem>.json, so a raw capture can be matched back to its
# permanent, independently mp3-encoded counterpart.
#
# CHANGED 2026-08-25 from a single always-overwritten file to this N-deep ring -- see
# CLAUDE.md's "audio_source / raw_capture_keep" decision and BACKLOG item 21. The
# original single-file version existed to tell apart two competing hypotheses behind
# decode bugs that would not reproduce from the archived .mp3: the mp3 round-trip is
# lossy (float32 -> int16 -> libmp3lame -> float32), or the GPU decode itself is
# nondeterministic near a knife-edge. Repeated, controlled evidence (BACKLOG item 21)
# now favours the first hypothesis strongly enough that the owner made mp3 round-tripping
# the new default for what the model actually decodes (see AUDIO_SOURCE below) -- and a
# single overwritten file could never accumulate the matched raw/mp3 pairs needed to keep
# checking that. `RAW_CAPTURE_KEEP = 2` here is the conservative default for a machine
# that does not care about this investigation ("one, two, three" -- the owner's own
# framing for how little this should cost by default); the owner's own machine overrides
# it to something large in settings.json to accumulate real data. 0 means "write nothing
# at all" -- free of disk cost for anyone who wants out entirely.
RAW_CAPTURE_KEEP = 2
RAW_CAPTURE_DIR = str(Path(LOG_DIR) / "raw_captures")

# A second ring, in the same shape and written by the same `archive.write_raw_capture()`
# -- but only for a dictation whose transcription *failed*, and kept deeper. Added
# 2026-09-09 after a real loss: the owner dictated 57 seconds, the model failed to load
# (a CUDA context invalidated by the machine's overnight sleep -- see asr.CudaContextLost)
# and the audio was gone. The write above happened *after* `_ensure_model()` in
# `app.py`'s `_transcribe()`, so nothing reached the disk at all: no mp3, no json, no raw
# capture. There was nothing to recover from and nothing to re-decode.
#
# Two separate things had to change for that not to happen twice. The write above moved
# ahead of the model load, where it belongs -- it is a copy of bytes already in memory
# and depends on the model for nothing. And a failed dictation now *also* lands here,
# because the ring above cannot be relied on to still hold it: at its default depth of 2,
# retrying the dictation twice -- which is exactly what somebody does when it fails --
# prunes the lost recording away. A directory of its own, and a `keep` of its own, is the
# only thing that makes "your words are still on disk" true when it is said.
#
# 5 rather than 2 because these are the recordings whose text nobody has: a successful
# dictation's audio is also in dataset/<stem>.mp3 forever, a failed one's is here or
# nowhere. Five is a burst of retries plus room to notice; at ~4 KB per second of audio a
# deep ring of long dictations is still single-digit megabytes. `ptt recover` decodes the
# newest of them (or a named stem) and puts the text on the clipboard.
FAILED_CAPTURE_KEEP = 5
FAILED_CAPTURE_DIR = str(Path(LOG_DIR) / "failed_captures")

# Where another engine's transcripts of these same recordings can be dropped so the
# review window's two panes can diff them against ours -- one `<source>.jsonl` per
# engine, one line per recording. See pushtotalk/external.py for the format and for why
# this is a folder beside the archive rather than extra decodes inside it. Under logs/
# for the same two reasons RAW_CAPTURE_DIR is: `archive.list_entries()` globs DATA_DIR
# for `ptt_*` stems and must not meet anything else, and logs/ is gitignored, which is
# where transcripts of the owner's own voice belong. Nothing is written here by the app;
# an absent directory simply means no external source, which is the normal state.
EXTERNAL_DIR = str(Path(LOG_DIR) / "external")

# ------------------------------- ENGINES ------------------------------------
# Which recognisers a dictation is fed to, and which one's text is actually pasted.
# See pushtotalk/engines.py for the vocabulary (engine / engine set / paste engine) and
# GIGAAM.md for the 530-recording measurement that made a second engine worth having.
#
# The default is one engine and it is Whisper, deliberately: every machine already runs
# that, the GigaAM weights are a separate 204 MB download that a fresh clone does not
# have, and an engine set that named a model which is not installed would turn a missing
# file into a failed dictation. Adding the second one is a per-machine choice, made in
# the chooser's "Engines" tab or by hand in settings.json:
#
#     "asr_engines": ["whisper", "gigaam-v3"], "paste_engine": "whisper"
#
# The engines in the set run *concurrently* -- one on the app's worker thread, the rest
# on threads of their own -- which is the whole reason this exists: measured on this
# archive, a median 18.5 s dictation costs Whisper ~2.0 s on the GPU and GigaAM ~0.45 s
# on the CPU, so the second engine finishes about 1.5 s before the one already being
# waited for and costs nothing in wall-clock terms. Two engines on the *same* device
# would not overlap and would simply add up; `engines.devices()` is what says so.
ASR_ENGINES: tuple[str, ...] = ("whisper",)

# Whose transcript reaches the caret. A field of its own rather than "the first engine in
# the list", because running a second recogniser to look at its answer later is a much
# smaller decision than handing it the caret, and one key that meant both would make the
# small decision carry the big one. Must be a member of ASR_ENGINES; settings.py refuses
# a combination where it is not, rather than silently pasting something else.
PASTE_ENGINE = "whisper"

# ------------------------------- GIGAAM -------------------------------------
# GigaAM v3 (Sber), ONNX int8, CPU-only. Everything measured is in GIGAAM.md; the port
# is pushtotalk/gigaam.py. Under models/ beside the Whisper weights and gitignored for
# the same reason: 309 MB on disk that a clone must not carry.
GIGAAM_DIR = str(_ROOT / "models" / "gigaam-v3")

# The published release asset -- 204 MB archived. A pinned direct URL rather than the
# GitHub releases API on purpose: the API is 60 requests/hour **per IP**, and this
# machine's allowance is already spent by other traffic behind the same NAT (see
# updater.py's "a new version means commits on origin/main" for the measurement that
# found that out the hard way). A direct asset URL has no such limit. Verified 200 on
# 2026-09-13; if the project ever retags, this 404s and the installer says so in words
# rather than pretending the model is broken.
GIGAAM_URL = ("https://github.com/moznoazachem/giga-pisar-cli/releases/download/"
              "v1.0/gigaam-v3-onnx-int8.tar.gz")

# Generous: 204 MB over a slow link. This is a once-per-machine, user-initiated
# download with a progress bar in front of it, so the only thing the timeout has to do
# is stop a dead connection hanging a worker thread forever.
GIGAAM_DOWNLOAD_TIMEOUT_SEC = 600.0

# onnxruntime's `intra_op_num_threads`. 0 means "decide from the machine" --
# `min(8, cpu_count)`, which is the reference implementation's own formula and what the
# whole benchmark ran on (8 of this machine's 24 cores). Worth lowering on a machine
# with few cores: the decode happens while the low-level keyboard hook is still
# installed, and Windows silently removes a hook whose callback overruns 300 ms. Nothing
# has measured that contention yet -- GIGAAM.md lists it as an open question -- which is
# why this is a setting and not a constant.
GIGAAM_THREADS = 0

# How long the GigaAM model stays in memory -- the same three values MODEL_POLICY takes
# below, read by the same watchdog, but a setting of its own because the two models cost
# completely different things and because reloading *this* one is not free the way
# reloading Whisper's is.
#
# **"always" is the default, and unlike MODEL_POLICY's "cached" that is a correctness
# call rather than a preference.** onnxruntime builds the encoder session inside a
# pybind call that holds the GIL throughout: measured here, `gigaam.Engine.load()` holds
# it in one **905 ms** block (834-1164 ms across optimisation levels, and all of it the
# encoder -- the decoder and joint sessions are 3-5 ms each). The keyboard hook callback
# is Python and cannot run without the GIL, so for that second Windows times it out --
# LowLevelHooksTimeout, 300 ms, unset on this machine i.e. the default -- and hands the
# keystroke to the focused window instead. Since the load starts at *key-down*
# (app.py's `_begin_model_load`), what leaks through is the **auto-repeat** of the
# dictation key, which the hook otherwise swallows: with KeyboardDelay=1 (~500 ms) and
# KeyboardSpeed=31 (~32 ms apart), around twenty F1 key-downs land in whatever is being
# dictated into. On this machine F1 is Help, and it opened -- reported from ordinary use
# on 2026-09-14 as "two dictations out of three".
#
# Whisper does not do this: CTranslate2 releases the GIL (54 ms was the worst gap over a
# 2.9 s load, measured the same way). That is the whole reason MODEL_POLICY can afford to
# be lazy by default and this one cannot.
#
# So the default keeps the model resident and pays that second once, at startup, where
# nobody is holding a key. "cached"/"per_dictation" still work and are still the right
# answer for a machine that wants the ~500 MB back; what they cost is a burst of leaked
# auto-repeats on the first dictation after each unload. The real fix -- a hook that does
# not need the GIL at all -- is BACKLOG item 31.
GIGAAM_POLICY = "always"

# Idle minutes before GIGAAM_POLICY = "cached" drops the GigaAM model. Same meaning as
# MODEL_IDLE_MIN and read by the same watchdog tick; a separate value because what it
# trades is different -- ~500 MB of ordinary RAM against a reload that freezes the
# keyboard hook for a second, rather than 3.1 GB of VRAM against 2.5 s of waiting. It has
# no effect at all under the "always" default above.
GIGAAM_IDLE_MIN = 60

# ------------------------------- RECOGNITION --------------------------------
# Default for this machine's config -- but "float16 always" is a fact about the
# reference GPU (RTX 5080, Blackwell/sm_120), not about every GPU: cuBLAS 12.x has no
# IMMA kernel for sm_120, so int8 there hard-fails with CUBLAS_STATUS_NOT_SUPPORTED.
# A machine with real int8 support (Turing/sm_75 and later architectures with DP4A) can
# override this per machine in settings.json's "compute_type" key -- see settings.py and
# CLAUDE.md ("float16 is mandatory, int8 is broken") for the mechanism. Changing it needs
# a restart: the model is built once at startup and there is no reload path, so
# batch_above_sec/batch_size/hotwords below are the ones that apply live instead.
#
# The sm_120 gap above is specifically the int8 IMMA path; CTranslate2's own tracker
# (OpenNMT/CTranslate2#1865, fixed by PR #1937, landed in v4.6.2) documents the same
# failure and its fix for Blackwell -- this project pins ct2 4.8.1, i.e. already past
# that fix, and int8 *still* fails here (see CLAUDE.md for the re-verify item). On a
# GTX 1650 Ti, `int8_float16` decoded byte-identical text to `float16` at 4.2-4.8x the
# speed and roughly half the VRAM -- a real win worth taking on hardware where it works,
# which is exactly the machine this override exists for. Do not change the default for
# the reference hardware on the strength of a different GPU's numbers.
COMPUTE_TYPE = "float16"
LANGUAGE = "ru"
DEVICE = "cuda"  # explicit, so a CPU fallback fails loudly instead of silently

# How long the **Whisper** model stays in VRAM -- since 2026-09-14 this pair governs
# that model alone, and every other engine in the set has a pair of its own (GIGAAM_POLICY
# above). They were one setting for a day, which meant GigaAM inherited a policy chosen
# for a 3.1 GB VRAM model on the strength of what *that* costs to reload; see
# GIGAAM_POLICY for what reloading the other one costs instead.
#
# Added 2026-09-07 on the owner's ask: they want
# PushToTalk in autostart on every machine, and on the machines where dictation is used
# twice a day, holding ~3.1 GB of VRAM from login to logout is the reason it is not
# there. Three values, and app.py reads this (and MODEL_IDLE_MIN below) fresh, so
# changing either applies without a restart -- except that "always"'s startup preload
# has already happened or not by then:
#
#   "always"        load at startup and keep it -- what this project did from the Python
#                   rewrite until now, and still the right answer for a machine that
#                   dictates all day.
#   "cached"        load on the first dictation that needs it, unload after
#                   MODEL_IDLE_MIN idle minutes, load again next time.
#   "per_dictation" load for each dictation and unload as soon as the text is pasted.
#                   The lowest idle footprint and the highest per-utterance cost.
#
# What each one costs, measured on the reference RTX 5080 (float16, large-v3, warm file
# cache -- see Engine.unload()'s docstring and CLAUDE.md's "The model does not have to
# stay in VRAM"): the model is 3.1 GB of VRAM, a load is 2.4-2.7 s, an unload is 0.04 s
# and gives 3104 of those 3239 MiB straight back. So "per_dictation" adds ~2.5 s to
# every dictation before decoding starts, and leaves ~8 MiB behind per load/decode/
# unload round (BACKLOG item 25) -- which is why "cached" and not "per_dictation" is the
# default: it pays the 2.5 s once per burst of work rather than once per sentence.
MODEL_POLICY = "cached"

# Idle minutes before "cached" drops the model. Unlike most values in this file this one
# is a *preference, not a measurement*: nothing was timed to arrive at 60. It is the
# owner's answer to "how long a gap between two dictations still counts as the same
# session", and the cost of getting it wrong in either direction is small and symmetric
# -- too short and an occasional dictation pays 2.5 s it need not have, too long and the
# VRAM is held for a few extra minutes. It was 15 for a day, and the owner raised it to
# an hour after using it: dictations really are that sparse ("редкие диктовки могут
# быть"), and a gap of half an hour is still the same working session. Change it freely;
# settings.json's `model_idle_min` overrides it per machine and applies live (app.py
# re-reads it on every watchdog tick).
MODEL_IDLE_MIN = 60

# How often the idle watchdog looks (app.py's _IdleUnloader). Coarse on purpose: what it
# is measuring is a matter of *tens of minutes*, so a finer tick would only buy a
# settings.json read
# every few seconds. It runs on a daemon thread of its own -- never on the keyboard
# hook's thread, which has a 300 ms ceiling over it.
MODEL_IDLE_TICK_SEC = 30

# The model is held in VRAM (for how long, see MODEL_POLICY above), so the 6-11 s
# per-utterance engine start-up of the subprocess era is gone. What remains is a one-off
# cost the first time CUDA kernels are selected: measured 2.3 s warm file cache, 8.9 s
# cold. This runs one throwaway transcription of 0.3 s of silence at startup to pay it
# before the first real dictation. Hotkeys are live while it runs.
#
# Only the *startup* preload warms up. A lazy load under "cached"/"per_dictation"
# deliberately does not, because there someone is already waiting for their own words:
# measured on a fresh process, load + warm-up + decode of a 36.7 s clip was
# 2.74 + 0.50 + 2.61 s against 2.72 + 2.73 s for load + decode with no warm-up -- the
# warm-up does not save the first decode anything, it only moves the cost in front of it.
WARMUP = True

# Project vocabulary. Add terms here and both `hotwords` and the initial prompt below
# pick them up; this is the only list to maintain.
# Case matters: the initial prompt teaches the model how to spell these, so write each
# term exactly as you want it inserted (e.g. "CPU" instead of "cpu" if preferred).
#
# EMPTIED 2026-08-20 for a full-dataset before/after regression run (see BACKLOG item 6:
# the CER-sweep tool that would normally do this is not built yet, so this was done as a
# one-off decode of every archived dataset/*.mp3 with no hotwords/prompt at all, compared
# against the archived .txt). Restore the previous list here if the comparison does not
# justify going without it: "numpy pandas React git commit StandaloneTrackingSocket
# RemoteTracking ImGui nRF52840 cpu".
HOTWORDS = ""

# The same terms, comma-separated, fed as initial_prompt. Measured effect on the test
# utterance (with the list above non-empty): exact-case hits went 7/8 -> 8/8
# ("RemoteTracking" was being lowercased by hotwords alone), sentence punctuation is
# restored, and the trailing-silence hallucination below stopped occurring entirely.
#
# This is only the default: a settings.json `hotwords` override (the review window,
# `ptt review`) needs the *prompt* recomputed from the overriding hotwords too, or the
# override would change what is spelled out to the model without changing how it is
# taught to spell it -- asr.py reads settings.effective_hotwords() and calls
# settings.initial_prompt_for() on it, fresh, every transcription. The formula below is
# the same one-line expression as settings.initial_prompt_for(); it is duplicated rather
# than imported from settings.py because settings.py already imports config.py, and the
# reverse would be a circular import. Guarded for no terms at all: with an empty
# HOTWORDS, `", ".join(HOTWORDS.split())` is "", and the un-guarded formula used to still
# hand the model "Термины проекта: ." -- a real prompt with no actual content, not the
# same as no prompt at all -- which would have made this "empty dictionary" test not
# actually a no-prompt test.
INITIAL_PROMPT = (
    "Термины проекта: " + ", ".join(HOTWORDS.split()) + "." if HOTWORDS.split() else ""
)

# large-v3 emits "subtitle credit" phrases over trailing near-silence -- an artefact of
# its subtitle training data. The initial prompt above suppressed it in every repeat
# run, but no VAD or threshold setting affected it at all, so this stays as a backstop:
# whole segments matching these patterns are dropped.
# Patterns are case-insensitive regex, matched against one transcript segment.
HALLUCINATIONS = (
    r"Субтитры (создавал|создал|сделал|подготовил)",
    r"Редактор субтитров",
    r"Корректор",
    r"Продолжение следует",
    r"Спасибо за (просмотр|внимание)",
    r"Подписывайтесь на канал",
    r"ПОДПИШИСЬ",
    r"Тайминг и перевод",
    r"^\s*(Субтитры|Sous-titres|Sottotitoli)\b",
    r"^\s*(Аминь|Ура)[.!]*\s*$",
    # The English-language members of the same family. VAD (see asr.py) stops these
    # from being generated in the first place; kept as a backstop because they are what
    # silence produced before it was switched on.
    r"Subtitles by",
    r"Amara\.org",
)

# Which strategy transcribe() uses, chosen explicitly rather than only inferred from
# BATCH_ABOVE_SEC -- a huge threshold to force "no batching" is a magic-number hack, not
# a real setting, which is exactly what the owner ran into reproducing a second machine's
# forced-sequential mode here. Three values: "adaptive" batches above BATCH_ABOVE_SEC
# seconds and decodes sequentially below; "sequential" always uses the plain model
# (batch_above_sec/batch_size irrelevant); "batched" always uses the batched pipeline
# (batch_above_sec irrelevant, batch_size still applies). Overridable per machine via
# settings.json (chooser -> "Model" tab), read fresh on every transcription -- see
# settings.effective_batch_mode().
#
# Default is "sequential", not "adaptive". The single-clip measurement that originally
# motivated batching (35.4 s, RTX 5080, float16: 2.06 s sequential -> 1.54 s batched,
# "slightly better sentence punctuation") did not hold up against real usage -- see
# BACKLOG item 10. Decoding every dataset recording over BATCH_ABOVE_SEC twice (44 clips,
# GTX 1650 Ti, int8_float16) measured an average speedup of only 1.06x, and batching lost
# more than half its punctuation density (against the same audio decoded sequentially) on
# 8 of the 44 -- including the utterance that root-caused the unpunctuated-run-on bug in
# CLAUDE.md's "Known limitations": BatchedInferencePipeline's VAD
# (min_silence_duration_ms=2000) folds a long, pause-free utterance into one giant chunk
# with no internal resegmentation, which is where sequential decoding's own sentence-level
# punctuation and casing normally comes from. "sequential" is the safe default until a
# machine re-runs the same 44-file comparison against its own dataset and finds batching a
# real win there -- BACKLOG item 10 has the re-verify steps. The RTX 5080 has not been
# re-measured this way; its original number was a single clip, not a corpus.
BATCH_MODE = "sequential"

# Batched inference splits the audio across VAD chunks and decodes them in parallel.
# Re-measured in-process on a 35.4 s utterance: 2.06 s sequential -> 1.54 s batched. On
# short clips there is only one VAD chunk and nothing to parallelise, hence the length
# threshold -- only consulted when BATCH_MODE is "adaptive" (see above and BACKLOG item 10
# for why "adaptive" is no longer the default).
#
# Overridable per machine via settings.json (chooser -> "Model" tab), and unlike
# COMPUTE_TYPE/MODEL_DIR above, this pair is read fresh on every transcription --
# asr.py calls settings.effective_batch_above_sec()/effective_batch_size() per call, so
# a change here applies to the very next dictation, no restart.
BATCH_ABOVE_SEC = 15
BATCH_SIZE = 8

# How much silence either side of a VAD-detected speech chunk is kept, in milliseconds --
# faster-whisper's own Python API default, unchanged here. This session's investigation
# (BACKLOG item 16) found `speech_pad_ms=500` fixed a run-on/unpunctuated-lowercase
# decoding bug on one of this owner's long recordings, with `600` overcorrecting (many
# spurious "..." from over-splitting on brief pauses) -- but that is a single-run result,
# not yet checked for repeat-decode determinism the way the other "Known limitations"
# entries in CLAUDE.md were, so the project default stays at faster-whisper's own 400
# until that validation happens. Overridable per machine via settings.json (chooser ->
# "Model" tab) in the meantime, same shape and same live-reread-per-call behaviour as
# BATCH_ABOVE_SEC/BATCH_SIZE above -- see settings.effective_speech_pad_ms().
SPEECH_PAD_MS = 400

# What Engine.transcribe() actually feeds the model: "mp3" round-trips the incoming
# float32 samples through the exact same lossy encode+decode dataset/<stem>.mp3 itself
# gets (see archive.mp3_roundtrip) before decoding; "raw" hands the model the untouched
# capture, today's original behaviour.
#
# Default is "mp3" -- a deliberate, owner-made call, not a cautious "off until proven"
# default the way speech_pad_ms=500 above still is. BACKLOG item 21's repeated, controlled
# evidence (most recently 5/5 vs 5/5 repeat decodes of ptt_20260825_153105_2, both
# directions fully deterministic, zero temperature fallbacks either way) found the raw
# float32 capture consistently *more* prone to Whisper's decode-degeneration bug
# (run-on/unpunctuated text, ALL-CAPS tails, foreign-script leakage) than the same audio
# after an mp3 round-trip -- plausibly the lossy encode's psychoacoustic/quantisation step
# acting as an implicit noise filter, though that mechanism is not proven, only the
# effect. Overridable per machine via settings.json (chooser -> "Model" tab), read fresh
# on every transcription like batch_mode/speech_pad_ms above -- see
# settings.effective_audio_source().
#
# `archive.store()` never sees this value: the permanent dataset/<stem>.mp3 is always
# encoded from the true, untouched raw samples app.py captured, independently of whatever
# Engine.transcribe() did to its own copy for decoding -- see CLAUDE.md for why a second,
# needless mp3 generation on top of the first must never happen.
#
# tools/sweep.py and the review window's Run button both force "raw" explicitly rather
# than taking this default: their own input is already `archive.decode_mp3()` of the
# permanent archive, i.e. already once-lossy, so taking "mp3" there would silently apply a
# second, redundant round-trip on top of already-degraded audio.
AUDIO_SOURCE = "mp3"

# ------------------------------- REVIEW IPC ----------------------------------
# The review window (`ptt review`) can borrow the *already-loaded* model from a running
# PushToTalk instance instead of loading its own second copy of large-v3 into VRAM --
# see reviewipc.py and CLAUDE.md's "review window" section. Loopback-only (127.0.0.1),
# never 0.0.0.0, so this never reaches another machine and never triggers a Windows
# Firewall inbound-connection prompt (those are for traffic that could come from outside
# the box; a listener bound to 127.0.0.1 provably cannot receive any). Try-then-fall-back
# on both sides: a missing/unreachable server is a normal, expected state (review.py's
# own "no dependency on a running background instance" invariant), not an error.
REVIEW_IPC_HOST = "127.0.0.1"
REVIEW_IPC_PORT = 51873  # arbitrary high port, unregistered with IANA
REVIEW_IPC_TIMEOUT_SEC = 120.0  # connect + one full decode; generous, decoding is slow

# The second, opposite-direction channel on the same loopback-only terms: app.py -> the
# review process, so F2 and the tray item can raise (or hide) a window that is already
# built instead of paying for a new process every time -- see reviewipc.serve_commands
# and review.py's own "the window is hidden, not closed" section. A different port from
# REVIEW_IPC_PORT because the two servers live in *different processes*, and because a
# refused connection here is exactly how app.py learns there is no review process to talk
# to yet. The timeout is short on purpose: nothing behind it decodes anything, it only
# sets a flag the render loop picks up on its next frame, so a slow answer means the
# process is wedged and spawning a fresh one is the better move.
REVIEW_UI_PORT = 51874
REVIEW_UI_TIMEOUT_SEC = 2.0
# How long a *connection* to either of those ports may take, as opposed to how long the
# answer may take. Split from the timeouts above because they are two different
# questions and only one of them is slow: a live loopback listener accepts in **0-4 ms**
# (measured), while a connect to a port nobody is listening on takes **~2.01 s** on this
# machine before it is refused -- see `winapi.mutex_exists` for what is doing that. The
# presence check is what stops that cost being paid at all; this bounds the one gap it
# cannot close, the couple of seconds between a review process starting (mutex claimed)
# and its command server being bound.
REVIEW_CONNECT_TIMEOUT_SEC = 0.5
# Claimed by the review process for its whole life, asked by anything that needs to know
# whether one is running. In config.py rather than review.py because app.py is the main
# asker and deliberately never imports review.py (see CLAUDE.md on the one-DPG-context
# rule), exactly like the two ports above. "Local\" scopes it to this logon session,
# the same convention app.py's own single-instance mutex uses.
REVIEW_MUTEX_NAME = "Local\\PushToTalk.ReviewWindow"

# How many recordings the review window reads before it builds its window; everything
# older is read on a thread afterwards and appended to the table as it arrives (see
# review.py's `_first_load`). Measured on 557 recordings: reading all of them is 223 ms
# with a warm file cache and grows with an archive that only ever grows, for a table
# whose first screenful is the only part anybody looks at when F2 opens it. 60 is about
# three screenfuls at this window's size -- enough that the list looks complete while it
# fills in, and ~25 ms to read. 0 means "read everything up front", the behaviour before
# this existed.
REVIEW_FIRST_PAGE = 60
# How many records that thread reads between yields. Not pacing: `json.loads` holds the
# GIL, so without a yield the window being filled in stutters while it is filled in.
REVIEW_BACKFILL_BATCH = 25

# ---------------------------------------------------------------------------
# The experimental post-ASR cleanup layer (review window -> Cleanup tab).
# Nothing here touches dictation. See LOCAL_LLM.md for what was measured.
# ---------------------------------------------------------------------------

# GGUF files to choose from in the Cleanup tab's dropdown. Alongside the Whisper model
# and gitignored for the same reason: these are gigabytes fetched from Hugging Face, not
# something that travels with the source.
LLM_MODELS_DIR = str(_ROOT / "models" / "llm")

# Where llama-server.exe lives. Unzip a llama.cpp Windows CUDA release plus its matching
# cudart archive here -- and pick the CUDA build by the *driver*, not by what looks
# newest: a 560.x driver tops out at CUDA 12.6, so the cuda-12.4 asset is right and
# cuda-13.3 would need 580+. Overridable per machine via `llamacpp_dir` in settings.json,
# because a machine that already has the binaries elsewhere should not need a second copy.
LLAMACPP_DIR = str(_ROOT / "llamacpp")

LLM_HOST = "127.0.0.1"  # loopback only, same reasoning as REVIEW_IPC_HOST above

# Context for the cleanup server. The longest archived dictation is 5232 characters, which
# is ~1200 tokens on a Russian-efficient vocabulary and ~1600 on a stock one; 8192 leaves
# room for the prompt, the answer and a margin without paying for a huge KV cache.
LLM_CTX = 8192

# Loading a 4B Q4 took 5-12 s in measurement, an 8B rather more, and a cold file cache
# more again. Generous on purpose: the alternative to waiting is a spurious failure on the
# first open of the tab.
LLM_START_TIMEOUT_SEC = 180.0

# One cleanup. Median measured 554 ms for a 4B Q4 and the worst archived record took 19.7
# s; a slow model on a long record can be minutes, and this only ever bounds a hang.
LLM_REQUEST_TIMEOUT_SEC = 300.0

# The flagging pass reads the transcript in pieces of about this many characters, split on
# sentence boundaries. Not a token-budget number -- 2162 characters fit in LLM_CTX with
# room to spare -- but a *recall* one, and the single measurement that decides whether the
# feature works at all. Swept on ptt_20260908_000738_1 (2162 chars, Qwen3-4B-2507-Q4_K_M,
# greedy, 3 repeats each), counting how often the two artifacts the owner named were
# found: 400 chars 3/3, and 700 / 1000 / 1400 / whole-text all 0/3, every one of them
# missing the same one ("в отеле" where "второе" was said). A whole-text pass sees the
# whole recording and skims it; a short piece is read closely. The cost is precision -- 24
# findings against 10 for the whole-text pass on the same recording -- and time, 16 s
# against 4.3 s. Recall is the right side to buy on: this pass exists to catch the eye,
# and a miss is invisible where a false positive is one glance.
LLM_FLAG_CHUNK_CHARS = 400

# How long the review window's render loop sleeps between frames while it is hidden.
# Hidden rendering costs no measurable CPU (0% of a core over 2 s at 10 Hz, measured
# 2026-08-28 -- a hidden swap chain presents to nothing), but it is also pointless: the
# only reason to keep pumping at all is so the window answers Windows and picks up a
# queued show command promptly. 100 ms is imperceptible on the show path and keeps the
# process out of "not responding" territory.
REVIEW_HIDDEN_TICK_MS = 100

# ------------------------------- UPDATE CHECK -------------------------------
# What "a newer version exists" means here is **commits on origin/main**, not releases:
# this repository has no tags and no releases at all, the owner pushes straight to main,
# and the GitHub API path below is only the fallback for an install with no `.git` (an
# unpacked release zip). See updater.py and CLAUDE.md's update decision.
#
# The normal path talks to the network through `git fetch`, not through this program:
# no API rate limit (the unauthenticated one is 60/h per IP and was already spent on
# this machine's shared NAT before the feature existed), no urllib, and it works on a
# private repository or behind a proxy where the API would not. `git fetch` *is* still a
# network operation and a write into `.git`, so it keeps the same cadence and the same
# never-raises contract as the API call it replaced.
UPDATE_REPO = "vlad230596/ptt-whisper"

# The human page, for the one case where this program cannot update itself: an install
# with no `.git`. The tray action opens it in a browser instead of pretending to know
# how to replace an unpacked zip in place (the owner's own call -- "если .git нет —
# просто открывает страницу релиза").
UPDATE_RELEASES_PAGE = "https://github.com/{repo}/releases"

# `release.yml` publishes a `git archive` of every `v*` tag as a GitHub release; this is
# the endpoint that names the newest one. **Only reached when there is no `.git`.** It
# excludes drafts and pre-releases, and it answers 404 -- not an empty object -- for a
# repository that has none at all, which is what this repository is today, so "unknown"
# is the honest and expected answer from it.
UPDATE_API = "https://api.github.com/repos/{repo}/releases/latest"

UPDATE_CHECK = True

# The owner's call, not a measurement: four hours. It gates the `git fetch`, which is
# what makes the cadence matter at all -- the *comparison* is local and free, so a
# restart or a tray click can re-read how far behind this checkout is without touching
# the network. On the no-`.git` API fallback the same interval also keeps this well clear
# of GitHub's 60-requests-per-hour-per-IP allowance, which is worth knowing about but is
# no longer the reason the number exists.
UPDATE_CHECK_HOURS = 4.0

# Short on purpose. Nothing waits for this -- it runs on a daemon thread and its answer
# is a tray badge -- so a connection that is going to be slow may as well be abandoned
# and retried in four hours. Only the no-`.git` API fallback uses it.
UPDATE_CHECK_TIMEOUT_SEC = 6.0

# The two git timeouts, explicit because a git subprocess that never returns would hang
# the watchdog thread that started it (and, on the apply path, would hang it with the app
# already stopped). Measured on this checkout: `git status --porcelain=v2 --branch` is
# 42-45 ms over three runs and a `git fetch --dry-run` against origin was 783 ms, so both
# numbers are one to two orders of magnitude of headroom rather than a tight fit.
#
# Reading the state is local and cannot legitimately be slow; fetching crosses the
# network and can be, on a hotel wifi or a VPN coming up.
UPDATE_GIT_TIMEOUT_SEC = 10.0
UPDATE_FETCH_TIMEOUT_SEC = 30.0

# How long after startup the first check happens. Not a measurement of contention (an
# HTTP GET does not compete with a CUDA load for anything but the GIL) -- it is there so
# that the seconds in which the hook is being installed, the model is being mapped and
# the tray icon is appearing belong entirely to those, and a machine that starts offline
# has a moment to find its network before being asked.
UPDATE_FIRST_CHECK_SEC = 15.0

# How often the watchdog wakes to ask "is a check due yet". Coarse, because the thing
# being measured is hours: the same reasoning as MODEL_IDLE_TICK_SEC, whose 30 s tick
# watches for fifteen minutes. A tick costs one settings.json read and one stat of the
# state file.
UPDATE_CHECK_TICK_SEC = 600.0

# Bookkeeping, not a setting -- when we last fetched and which upstream commit (or, on
# the API fallback, which tag) has already had its banner. It lives beside the log rather
# than in settings.json on purpose: settings.json holds preferences a person chose, and
# rewriting it every four hours to record a timestamp would blur that. Deleting this file
# costs one extra `git fetch`. Note what is deliberately *not* in it on the git path: the
# behind/ahead counts, which are read out of the local repository every time instead --
# see updater.cached_status.
UPDATE_STATE_FILE = str(Path(LOG_DIR) / "update_state.json")

# How long the "a new version is out" OSD line stays up. Between an ordinary status line
# (1.2-1.8 s) and NOTHING_HEARD_MS (9 s): it is news worth reading, shown once per
# version, but nothing was lost and nothing is waiting on it.
UPDATE_BANNER_MS = 6000

# How long a *refusal* stays up. Longer than the banner and shown as an alert, because it
# is the answer to a click the person just made and the common one on the owner's own
# machine (a dirty tree). It has to be readable, or the Update item reads as doing
# nothing at all -- see App._show_update.
UPDATE_REFUSED_MS = 9000

# The transcript of `ptt update --apply`: every line git and uv printed, with timestamps.
# A file of its own rather than pushtotalk.log, for a reason that is mechanical and not
# tidiness: the update runs in a *second* process while the app that owns
# pushtotalk.log's RotatingFileHandler is still running, and two processes on one
# rotating file means a rename that fails when the other holds the handle. It is also
# the one file worth handing over whole when an update goes wrong. Plain append, no
# rotation: a few KB per update, a few updates a month.
UPDATE_LOG_FILE = str(Path(LOG_DIR) / "update.log")

# The review window's own log, for the same mechanical reason update.log is a file of its
# own: the review window is a *second*, long-lived process running beside the app that
# owns pushtotalk.log's RotatingFileHandler, and two processes rotating one file means a
# rename that fails when the other holds the handle. Until 2026-09-10 `ptt review` called
# `setup_logging()` nowhere at all, so every line review.py logs -- the resolved
# overrides, the capture source, which engine path a Run took, all of it added
# specifically to end a settings confusion -- was discarded, and a review-window bug
# reported from ordinary use had not left a single line anywhere. Same rotation as the
# main log: a long review session with a sweep in it is not small.
REVIEW_LOG_FILE = str(Path(LOG_DIR) / "review.log")

# How long `ptt update --apply --pause` leaves its console up after a *success*, so
# "done -- PushToTalk restarted" can be read before the window closes. A failure does not
# use this: it waits for Enter instead, because a failure nobody saw is the thing that
# console exists to prevent (see cli._update).
UPDATE_CONSOLE_LINGER_SEC = 6.0

# ------------------------------- HOTKEYS ------------------------------------
# Held to dictate. Suppressed while the app runs, so it never reaches the focused app.
# CHANGED from "F8": the owner moved Settings/Review/Quit off global chords entirely (tray
# click only, see below), which freed F2 for a second hotkey and made room to reconsider
# F8 too. F1 has exactly the same shape of caveat F8 had -- it is "Help" in a lot of software,
# and is swallowed globally while this runs -- a tradeoff made deliberately, not an
# oversight. Change it in this file or in the chooser's "Hotkeys" tab if it collides with
# something you use.
HOTKEY_REC = "F1"

# Shows the review window, and hides it again if it is already in front -- the repair
# bench for a dictation that came out wrong, one key away from the dictation that produced
# it. CHANGED 2026-08-28: this key used to be HOTKEY_MARK, a three-button rating popup over
# the last dictation; rating moved into the review window itself, where the recording can
# actually be listened to and re-decoded before being judged. The window is kept alive and
# hidden rather than closed (see review.py), so this is a show/hide, not a launch. Not a
# chord: a bare key, same as HOTKEY_REC, because it is meant to be reachable with the other
# hand still on the mouse mid-correction.
HOTKEY_REVIEW = "F2"

# There is deliberately no chord for Settings or Quit. Both are still one click away in the
# tray menu -- that never depended on a hotkey -- but the owner found extra global chords
# for occasional actions not worth the risk of colliding with something else on the
# machine. If a chord for one of them is wanted back, add it the same way HOTKEY_REVIEW is
# declared here and wire it into app.py's `commands` dict -- nothing in hotkeys.py assumes
# there are exactly two.

# The hands-free latch (2026-10-12): pressed while HOTKEY_REC is held, the recording keeps
# going after HOTKEY_REC comes up, and ends at HOTKEY_LATCH_STOP -- or at HOTKEY_REC
# pressed again. For the rare long dictation that is uncomfortable to hold a key through.
# Both are bare keys and are swallowed *only* in those states -- Space only while
# HOTKEY_REC is held, Esc only while a latched recording is running -- so neither costs
# anything anywhere else. The recording line shows the latch key as a keycap while you
# hold, and the stop keys, highlighted, once latched. "" disables the latch.
HOTKEY_LATCH = "Space"
HOTKEY_LATCH_STOP = "Esc"

MIN_REC_MS = 350  # ignore accidental taps shorter than this

# Keep recording this long after the key is released.
# CHANGED MEANING vs the AutoHotkey version: that one needed 400 ms because hard-killing
# ffmpeg discarded ~0.46 s of in-flight audio (3.0 s held + 0.4 s tail measured 3.16 s
# captured). Capture is now in-process and loses nothing, so this is purely a grace
# period for speech that trails the key release -- 200 ms reproduces the old effective
# behaviour. Lower it to 0 if you always release the key late; raise it if last words
# get clipped.
TAIL_MS = 200

# Root-mean-square below which the capture is treated as "no audio at all", i.e. a
# muted or dead device rather than a quiet room. A silent room on this mic measures
# 0.00086, so this only catches a truly dead input; quiet-but-real audio is left to
# the recogniser's own silence handling.
MIN_RMS = 0.0002

# How long the running level has to stay continuously under MIN_RMS *during* a recording
# before the OSD says so. The end-of-recording MIN_RMS check in app.py's `_finish` stays
# the authoritative one -- this only surfaces the same fact early enough to act on, and
# never cancels a recording by itself: "quiet speech" and "dead mic" are only told apart
# at the MIN_RMS boundary, and a false auto-cancel would lose a real dictation, which is
# worse than a spurious warning. 5 s is the owner's own number: long enough that a breath
# or a pause before speaking does not trip it, short enough to beat losing the utterance.
SILENCE_WARNING_MS = 5000

# The other half of that warning, and a different question: not "has the input gone
# quiet" but "has it ever been as loud as somebody talking into a microphone". A dead
# input is not always a silent one -- the case that forced this (2026-08-31) was a
# Bluetooth speaker's microphone endpoint delivering a flat 59 Hz mains floor at
# -48 dBFS, i.e. rms 0.004: twenty times MIN_RMS, so the sliding window above cleared on
# every tick and twelve seconds of dictation drew no warning at all.
#
# 0.002 rms (-54 dBFS), compared against the loudest 100 ms *window RMS* the recording
# has produced so far. **This was 0.01 until 2026-09-07 and that value was wrong by a
# unit**: the "11.7 dB of headroom" it claimed came from comparing a *peak* figure for
# real speech (-28.3 dBFS) against an *RMS* figure for the dead capture (-43.1 dBFS),
# while the tracker only ever compares RMS. Re-measured on the same quantity the code
# uses, over the 384 archived dictations long enough to warn:
#   * by window PEAK, 0 of 384 fall under 0.01 -- which is why the old calibration
#     looked safe;
#   * by window RMS, 85 of 384 do, and 137 of 384 have no window over it in their first
#     five seconds, i.e. **one real dictation in three raised the warning**. Reported
#     from ordinary use on two consecutive dictations that both transcribed perfectly,
#     at -41.0 and -39.9 dBFS.
# At 0.002 the count is 0 of 384 on the permanent archive, and 5 of the 123 exact raw
# captures still warn -- every one of which produced no transcript at all, so they are
# what the warning is for. Headroom: the quietest real archived dictation is -49.2 dBFS,
# 4.8 dB above this; the two reported dictations sit 12.9 and 14.1 dB above it.
#
# What this no longer catches, stated rather than hidden: the 2026-08-31 mains-hum
# endpoint below, whose loudest window RMS was -43.1 dBFS, now clears the threshold. It
# was never separable by this metric -- at 0.007, where it would be caught, 13% of the
# real archive false-positives. A level-only rule cannot tell that input from quiet
# speech; a spectral one could (that capture had nine times as much energy below 300 Hz
# as in the whole speech band) and is not built. BACKLOG item 12 has the sweep, the
# rejected alternatives and this correction.
MIN_SPEECH_RMS = 0.002

# How long the red "nothing heard" banner stays up after a recording that decoded to
# nothing at all. Five times the 1.8 s the grey line it replaces used: this is the end of
# an utterance that has just been thrown away, so the cost of it going unread is the whole
# next utterance being dictated into the same dead input -- which is exactly what happened
# on 2026-08-29, three takes running. An ordinary status line is 1.2-1.8 s and a failure
# 5 s ("No audio captured ..."), which is the neighbourhood this belongs in.
NOTHING_HEARD_MS = 9000

# How long a red banner about a dictation that could not be transcribed at all stays up
# -- the model failed to load, or the decode raised. Longer than NOTHING_HEARD_MS (9 s)
# for two reasons: the message is longer, since it has to name both what went wrong and
# where the audio was kept, and unlike "nothing heard" it asks for an *action* (restart
# PushToTalk, or run `ptt recover`). A banner asking to be acted on has to outlive the
# glance that notices it.
TRANSCRIBE_FAILED_MS = 15000

# ------------------------------- PRIORITY -----------------------------------
# Run above ordinary CPU load, with the keyboard hook's thread above the rest of the app.
#
# The hook callback is Python and needs the GIL. On a saturated machine a thread of ours
# can be descheduled while holding it, and the callback then misses Windows' 300 ms
# LowLevelHooksTimeout: the key goes to the focused window instead. Measured 2026-12-30 on
# 24 logical CPUs with 48 busy processes, both engines decoding, pinging a Python window
# procedure on the pumping thread:
#
#   normal priority   worst 2061 ms, 6 pings over 300 ms
#   raised            worst  247 ms, none over 300 ms
#
# It also halved the decode itself under that load.
RAISE_PRIORITY = True

# ------------------------------- PASTING ------------------------------------
# The text belongs to the window that was focused when dictation started, not to
# whatever is focused a couple of seconds later. The target window is remembered on
# key-down and re-activated before pasting.
# RESTORE_FOCUS then hands focus back to the window you moved on to, so dictating does
# not drag you out of what you are now doing.
RESTORE_FOCUS = True
FOCUS_SETTLE = 150  # ms for the target window to actually take focus
PASTE_DELAY = 120  # ms to let the target window consume Ctrl+V
# A Remote Desktop window has a clipboard of its own on the far side, and Windows brings
# it up to date some time after ours is written. A Ctrl+V that gets there first pastes
# what was on it before: the previous dictation, or nothing. So those windows, told apart
# by window class, get this long between the write and the keystroke.
#
# 300 ms is a starting guess, not a measurement: the far side cannot be seen from here.
# Raise it if a dictation still goes missing in a remote session; 0 turns it off. This is
# the default: settings.json's `remote_clipboard_delay` (Settings -> "Pasting") overrides it.
REMOTE_CLIPBOARD_DELAY = 300
REMOTE_WINDOW_CLASSES = ("TscShellContainerClass",)  # mstsc.exe

# There is deliberately no CLIP_RESTORE setting any more. Putting the old clipboard back
# on a timer raced with the target's own clipboard read and, under load, pasted the
# previous contents instead of the dictation -- reproduced at a 900 ms stall and fixed by
# not restoring at all. The dictation keeps the clipboard; see pushtotalk/paste.py.

# ---- F2: re-select the last paste so the review window can replace it ----
# Pressing F2 after a bad paste selects the text that was just pasted, in the window it
# went into (Shift+Left x len(text), see paste.select_back), verifies it byte for byte
# with a synthetic Ctrl+C, and hands the review window an "armed" target its Apply button
# can paste over. See CLAUDE.md's "F2 arms the last paste" decision.
#
# **The ceiling above which F2 does not even try, and it is a latency limit, not a
# correctness one.** Selecting N characters costs 2N+2 injected events, and the price per
# event is not the SendInput call -- it is the low-level keyboard hook chain, which every
# injected event walks synchronously, and which this very program is a member of. Timed
# end to end (select back, Ctrl+C, read the clipboard, compare) against a real EDIT
# control on this machine with one hook installed:
#
#   40 chars    85 ms      300 chars   853 ms      900 chars   2577 ms
#   159 chars  428 ms      500 chars  1385 ms     1200 chars   3499 ms
#
# i.e. ~2.8 ms per character, linear, verified byte-identical at every size. The archive's
# own dictations are 159 characters at the median and 837 at the p90, so 500 keeps the
# added delay in front of the review window (which itself takes 100-150 ms to appear) at
# 1.4 s worst case while still covering 82% of them -- 331 of 402. Past this, F2 shows the
# window with nothing armed and says so, which is the honest answer: a four-second wait
# for a selection is worse than no selection.
SELECT_BACK_MAX_CHARS = 500

# How long to wait for the synthetic Ctrl+C to land, before and per character.
# `paste.copy_selection` watches GetClipboardSequenceNumber and returns the moment it
# moves, so this is only ever spent in full when the answer really is "nothing was
# selected" -- the caret was not in a text field at all. It has to scale with the count
# because the copy is queued *behind* the 2N arrow keys and the target processes them at
# its own pace: measured 58 ms to land at 40 characters, 342 ms at 159 and 1134 ms at 500
# (~2.3 ms/char), so 3 ms/char plus a 0.25 s floor is ~1.5x headroom over what was
# observed, without turning a dead F2 into a four-second stall.
SELECT_BACK_COPY_TIMEOUT_SEC = 0.25
SELECT_BACK_COPY_PER_CHAR_SEC = 0.003

# How long the review window's Apply button waits for the running instance to activate
# the target, re-verify the selection and paste over it. Only ever bounds a hang: the
# measured round trip is a second or so at the top of the range above, and Apply runs on
# the review window's render thread, so a real stall would freeze that window until this
# expires.
REVIEW_APPLY_TIMEOUT_SEC = 15.0

# There is deliberately no rating-popup setting any more. F2's three-button popup
# (MARK_COPY_DELAY_MS, MARK_POPUP_TIMEOUT_MS, pushtotalk/rating.py) was removed on
# 2026-08-28 when F2 became "open the review window": rating a dictation you cannot replay
# or re-decode is a guess, and the review window can do both. The ratings themselves are
# unchanged and still live in `<stem>.json` -- see archive.write_rating.

# ------------------------------- MEDIA ------------------------------------
# Pause whatever is playing while you dictate, then resume it. Uses the Windows media
# session API (SMTC), the same channel the hardware media keys talk to, so it targets
# the actual player rather than blindly broadcasting a play/pause keystroke.
PAUSE_MEDIA = True

# Which players to touch, matched as case-insensitive substrings of the session's
# AppUserModelId. Empty tuple = every session that is currently playing.
# Known ids on this machine: "ru.yandex.desktop.music" (Яндекс.Музыка).
# `ptt devices` also prints the live session list.
PAUSE_MEDIA_APPS: tuple[str, ...] = ()

# ------------------------------- APPEARANCE ---------------------------------
# Tray icons, regenerated by `uv run python tools/make_icon.py`. The recording icon is
# the same microphone in red, so a glance at the tray tells you whether it is listening.
# A missing file falls back to the stock Windows application icon.
ICON_IDLE = str(_ROOT / "assets" / "pushtotalk.ico")
ICON_RECORDING = str(_ROOT / "assets" / "pushtotalk-rec.ico")
# The same microphone with a green badge, shown while an update is waiting -- the tray is
# the only always-visible sign this app is alive, so the news has to be legible there
# without opening a menu. A missing file falls back to ICON_IDLE rather than to the stock
# Windows icon: losing the badge is a missing hint, losing the microphone would look like
# a different program (see tray.Tray._load_icon).
ICON_UPDATE = str(_ROOT / "assets" / "pushtotalk-update.ico")

# ------------------------------- STATUS OSD ---------------------------------
# "cursor" puts the status near the mouse pointer (what the old ToolTip did);
# "bottom-right" pins it to the corner of the monitor the pointer is on.
OSD_POSITION = "cursor"
OSD_FONT = "Segoe UI"
OSD_FONT_PT = 11
OSD_MAX_WIDTH = 520  # px at 96 dpi, before word wrapping kicks in
OSD_ALPHA = 235  # 0..255
OSD_BG = (0x20, 0x20, 0x20)  # R, G, B
OSD_FG = (0xF0, 0xF0, 0xF0)
# The alert banner: the *whole* window goes red, not just the text. Salmon text on the
# ordinary dark background was what "no sound" and every error line used to be, and it
# was measured against the thing that matters -- being noticed out of the corner of the
# eye while you are talking at a microphone and looking somewhere else. It lost: the
# owner dictated three takes into a device that recognised nothing, watched the OSD the
# whole time, and read the line as an ordinary status. A background change is the only
# part of a 40 px tooltip big enough to catch peripheral vision. Text goes near-white
# for contrast, because the salmon this replaced is close to unreadable on it.
OSD_BG_ALERT = (0x8B, 0x1A, 0x1A)
OSD_FG_ON_ALERT = (0xFF, 0xF2, 0xF0)
OSD_PROGRESS_BG = (0x40, 0x40, 0x40)  # the bar's empty track
OSD_PROGRESS_FG = (0x4F, 0xC3, 0xF7)  # the filled portion
# The recording line's keycap hint (see HOTKEY_LATCH): an outlined key in a dim grey while
# it only offers something, filled with OSD_PROGRESS_FG once it is the way out.
OSD_HINT_FG = (0xA8, 0xA8, 0xA8)
OSD_HINT_ON_ACTIVE = (0x10, 0x10, 0x10)

# The face for the digits of the live recording counter only. OSD_FONT (Segoe UI) is not
# monospace and its digits are not tabular, so "1" and "4" are different widths and the
# counter visibly shuffles sideways as it ticks even inside a fixed-width window. Consolas
# rather than Cascadia Mono: it has shipped with Windows since Vista, Cascadia only comes
# with Windows Terminal. A missing face falls back to GDI's default, which is ugly but not
# a failure.
OSD_FONT_MONO = "Consolas"

# How often the OSD repaints while recording (elapsed counter + level bar). 100 ms is
# smooth to the eye and costs one FillRect plus two DrawTextW calls per tick; the tick
# runs on the hook's own message-pump thread, so it must stay in that neighbourhood --
# see CLAUDE.md's "The hook callback must stay fast".
REC_TICK_MS = 100

# How often the tray tooltip re-states the elapsed recording time. A tenth of the OSD's
# rate, and on a different thread, because the two updates cost different things: the OSD
# tick is 1.6 us of arithmetic on the keyboard hook's own thread, while a tooltip update
# is a synchronous IPC to explorer.exe -- 1.1 ms median, 1.7 ms max measured here on an
# idle machine, and with no ceiling at all when explorer is busy or restarting. A tooltip
# is read by hovering over it, so a second's granularity is all it can convey anyway.
TRAY_TICK_MS = 1000

# How often the "Transcribing ..." line refreshes while decoding runs. Not measured --
# just fast enough that the line is visibly still alive on a GPU slow enough for decoding
# to take seconds, so a long dictation does not look indistinguishable from a hang.
TRANSCRIBE_TICK_MS = 300

# How many of this session's most recent per-utterance realtime factors
# (asr_ms/1000 / duration_after_vad) the OSD progress bar's self-calibration keeps, taking
# their *median* as the estimate -- see CLAUDE.md's "self-calibrating RTF estimate" entry.
# Backtested against all 386 dataset/*.mp3 files replayed in chronological order (BACKLOG
# item 15): the previous single-scalar EMA (alpha 0.5) was 53% mean absolute error with a
# systematic +31% bias, driven by a handful of files whose sequential decode ran several
# times slower than their length predicted (a temperature-fallback-shaped slowdown) -- an
# EMA never forgets an outlier, it only fades it by half each subsequent file. A median of
# the last N samples shrugs off a single wild sample as long as it stays a minority of the
# window: 27.9% MAE, +1.7% bias at N=10, essentially flat across N=8..20, so 10 was picked
# for being round rather than for being the peak of a shallow optimum. Below 8 the window
# is small enough that one outlier is a larger fraction of it and the median degrades
# smoothly back toward single-sample noise; that trade was measured, not guarded against.
RTF_HISTORY_LEN = 10
