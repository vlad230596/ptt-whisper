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

# The model is held in VRAM for the life of the process, so the 6-11 s per-utterance
# engine start-up of the subprocess era is gone. What remains is a one-off cost the
# first time CUDA kernels are selected: measured 2.3 s warm file cache, 8.9 s cold.
# This runs one throwaway transcription of 0.3 s of silence at startup to pay it before
# the first real dictation. Hotkeys are live while it runs.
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

# How long the review window's render loop sleeps between frames while it is hidden.
# Hidden rendering costs no measurable CPU (0% of a core over 2 s at 10 Hz, measured
# 2026-08-28 -- a hidden swap chain presents to nothing), but it is also pointless: the
# only reason to keep pumping at all is so the window answers Windows and picks up a
# queued show command promptly. 100 ms is imperceptible on the show path and keeps the
# process out of "not responding" territory.
REVIEW_HIDDEN_TICK_MS = 100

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
# 0.01 rms (-40 dBFS) measured against the whole archive, as the loudest 100 ms window a
# recording has produced so far (BACKLOG item 12 has the sweep and the rejected
# alternatives):
#   * the quietest real dictation long enough to warn at all peaks at -28.3 dBFS,
#     11.7 dB above this;
#   * the one real dead-input capture on file peaks at -43.1 dBFS, 3.1 dB below it;
#   * 1 of 249 archived dictations would have shown a spurious warning, for 9.9 s of a
#     75 s recording, and it self-cleared -- and that recording is from the same evening
#     as a genuinely half-dead microphone, so it may not be spurious at all.
# Anywhere from -44 to -34 dBFS gives that same single false positive, so this sits at
# the end of the plateau that keeps the most headroom on the side with 249 samples
# rather than the side with one.
MIN_SPEECH_RMS = 0.01

# How long the red "nothing heard" banner stays up after a recording that decoded to
# nothing at all. Five times the 1.8 s the grey line it replaces used: this is the end of
# an utterance that has just been thrown away, so the cost of it going unread is the whole
# next utterance being dictated into the same dead input -- which is exactly what happened
# on 2026-08-29, three takes running. An ordinary status line is 1.2-1.8 s and a failure
# 5 s ("No audio captured ..."), which is the neighbourhood this belongs in.
NOTHING_HEARD_MS = 9000

# ------------------------------- PASTING ------------------------------------
# The text belongs to the window that was focused when dictation started, not to
# whatever is focused a couple of seconds later. The target window is remembered on
# key-down and re-activated before pasting.
# RESTORE_FOCUS then hands focus back to the window you moved on to, so dictating does
# not drag you out of what you are now doing.
RESTORE_FOCUS = True
FOCUS_SETTLE = 150  # ms for the target window to actually take focus
PASTE_DELAY = 120  # ms to let the target window consume Ctrl+V

# There is deliberately no CLIP_RESTORE setting any more. Putting the old clipboard back
# on a timer raced with the target's own clipboard read and, under load, pasted the
# previous contents instead of the dictation -- reproduced at a 900 ms stall and fixed by
# not restoring at all. The dictation keeps the clipboard; see pushtotalk/paste.py.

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
