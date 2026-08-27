"""Named ASR override sets -- one factor at a time from a stated baseline.

These started life inside `tools/sweep.py`, which is where the measurements behind every
comment below were made. They moved here when the review window (`ptt review`) grew a
"Run" button: picking `pad600` from a combo and re-decoding one recording is the same
question the sweep asks of the whole archive, and asking it with a *different* definition
of `pad600` than the sweep used would make the two sets of results incomparable -- which
is the exact failure BACKLOG item 18 is about. One definition, two callers.

`preset_overrides()` returns something `asr.Engine.transcribe(overrides=...)` accepts
directly, and nothing here is persisted: these are per-call arguments, not a second
settings mechanism (CLAUDE.md, "settings.json is the only file outside config.py the app
writes to").
"""

from __future__ import annotations

from . import asr

# Every preset states every knob it cares about, rather than letting unspecified ones
# fall through to settings.json. That is not tidiness: settings.json on this machine
# currently holds speech_pad_ms=500, so a "baseline" arm that inherited ambient settings
# would silently be the pad500 arm -- exactly the confound BACKLOG item 18 is about.
#
# One factor at a time from `baseline`. With combinations an effect is not attributable
# to anything; combinations are worth running once the single factors have shown which
# ones move the needle at all.
BASELINE = {
    "speech_pad_ms": 400,        # config.py's SPEECH_PAD_MS, not settings.json's 500
    "multilingual": True,        # what asr.py hardcodes today
    "batch_mode": "sequential",  # config.py's BATCH_MODE default (BACKLOG item 10)
    "condition_on_previous_text": True,
    "temperature": asr.LIBRARY_DEFAULTS["temperature"],
}

PRESETS: dict[str, dict] = {
    # The control. Production defaults as config.py states them.
    "baseline": {},
    # BACKLOG items 16/17/18: the value currently live in settings.json, which failed
    # repeat-testing on both files it was tried against.
    "pad500": {"speech_pad_ms": 500},
    # BACKLOG item 18: 5/5 clean on both files repeat-tested there, on 2-3 files total.
    # The best-supported candidate so far and the reason the sweep exists.
    "pad600": {"speech_pad_ms": 600},
    # BACKLOG item 17: multilingual=True is what lets degeneration leak into foreign
    # scripts (German, Spanish, Hangul in an all-Russian transcript).
    "mono": {"multilingual": False},
    # BACKLOG items 14/16/17 all name temperature-fallback context collapse as the
    # most-implicated mechanism, and this is the channel it propagates through. Measured
    # 2026-08-24 on ptt_20260824_152550_2: changes the transcript (3162 vs 3373 chars)
    # and is 17% faster. Whether shorter is *better* is what the sweep is for.
    "no_condition": {"condition_on_previous_text": False},
    # The other half of that mechanism: no fallback at all. On a decode where nothing
    # fell back this is identical to baseline by construction -- which makes the files
    # where it *differs* precisely the interesting ones.
    "temp0": {"temperature": [0.0]},
    # BACKLOG item 10: batching is 1.71x faster overall on this GPU but lost more than
    # half the punctuation density on 8.4% of files. Included so the trade is measured
    # on the same footing as everything else rather than quoted from one 2026-08-20 run.
    "batched": {"batch_mode": "batched"},
    # HOTWORDS is "" on this machine, so CLAUDE.md's "initial_prompt built from HOTWORDS
    # -- the single most valuable setting" describes a mechanism that is currently
    # switched off, and its measured effects (casing, punctuation, hallucination
    # suppression) have never been checked on this corpus with the list empty.
    #
    # Measured before adding this arm, on ptt_20260819_162829_31, 3 repeats each: a
    # prompt does NOT suppress the subtitle hallucination there -- it changes which one
    # appears ("Субтитры сделал DimaTorzok" -> "Продолжение следует..."), deterministically,
    # and the blocklist catches both. So this arm is here because a prompt demonstrably
    # changes the output and the corpus-wide effect is unknown, NOT because it is
    # expected to fix anything. A generic Russian sentence rather than invented project
    # terms: the owner's vocabulary is not mine to guess, and this isolates "any prompt
    # at all" from "these particular words".
    "prompt": {"initial_prompt": (
        "Это техническая диктовка на русском языке. "
        "Предложения записаны с заглавной буквы и со знаками препинания."
    )},
}

# No "audio_source" arm here, on purpose -- BACKLOG item 21's evidence is exactly what
# made "mp3" (round-trip through the same lossy encode dataset/<stem>.mp3 itself gets)
# the new project default (config.py's AUDIO_SOURCE), so it would be the obvious next arm
# to sweep. But both callers of `preset_overrides()` (tools/sweep.py, this module's own
# review.py caller) already decode their input via `archive.decode_mp3()` -- i.e. it is
# already once-lossy -- and both force `audio_source="raw"` as an explicit override on top
# of whatever preset is chosen, for exactly that reason (a second mp3 pass on top of
# already-degraded audio would be wasteful and would not test anything real). A preset arm
# here would therefore always be overridden right back to "raw" the moment either caller
# ran it, making it a silent no-op rather than the deliberate experiment it looks like --
# worse than not having the arm at all. If a future tool wants to sweep mp3-vs-raw
# specifically (a redundant-but-informative double-encode, decoding the archived mp3
# audio a second time through each path), it should call `asr.Engine.transcribe`
# directly with its own overrides rather than through a preset that every existing caller
# would silently defeat.

NAMES: tuple[str, ...] = tuple(PRESETS)


def preset_overrides(name: str) -> dict:
    """The full override set for `name` -- baseline with that preset's one change."""
    return {**BASELINE, **PRESETS[name]}
