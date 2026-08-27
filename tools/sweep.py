"""Decode the whole archive under several settings, appending every result.

BACKLOG items 14, 16, 17 and 18 are one running investigation into decode degeneration,
and every one of them ran aground on the same two things: a result whose settings had to
be reconstructed after the fact, and a conclusion drawn from a single decode that did not
survive being repeated. This exists to end both. Every result is written next to the
recording it came from, with the settings that produced it, and the same recording is
decoded again under the same settings as many times as there is time for.

Run it, go to bed, stop it whenever:

    uv run python tools/sweep.py                 # 7 presets, up to 8 repeats
    uv run python tools/sweep.py --repeats 2
    uv run python tools/sweep.py --limit 5       # smoke test on the 5 shortest files
    uv run python tools/sweep.py --dry-run       # what it would do, and for how long

**Nothing is buffered.** Each decode is appended to `dataset/<stem>.json` the moment it
finishes, so killing the process loses at most the one decode that was in flight -- not
the pass it was in, and certainly not the passes before it. Ctrl+C finishes the decode it
is on, writes it, and exits. Re-running skips whatever is already recorded, so an
interrupted sweep is resumed by starting it again with the same arguments.

The loop order is **repeat -> preset -> file**, deliberately. Stopping after six hours
then leaves complete passes over the whole archive at a lower repeat depth, which is an
answerable question; the other order would leave eight repeats of the first few files and
nothing at all for the rest, which is not.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pushtotalk import archive, asr, presets, text  # noqa: E402
from pushtotalk import config as cfg  # noqa: E402

log = logging.getLogger("sweep")


# The arms themselves live in `pushtotalk/presets.py`, not here: `ptt review`'s "Run"
# button offers the same named sets against a single recording, and two definitions of
# `pad600` would make the two sets of results incomparable. Re-exported under the names
# this module has always used so the rest of it (and its tests) read unchanged.
PRESETS = presets.PRESETS
preset_overrides = presets.preset_overrides


def recordings(data_dir: Path, limit: int | None = None) -> list[Path]:
    """Every archived recording, shortest first.

    Shortest first so a `--limit` smoke test is quick and so an interrupted full pass has
    got through the most *files* it could, rather than sinking its time into the 589 s
    one. Within a pass the order does not otherwise matter -- nothing here depends on
    what was decoded before it.
    """
    paths = sorted(data_dir.glob("ptt_*.mp3"), key=lambda p: p.stat().st_size)
    return paths[:limit] if limit else paths


def already_done(data_dir: Path, stem: str) -> set[tuple[str, int]]:
    """The (preset, repeat) pairs already recorded for `stem` **by a sweep**.

    This is the whole resume mechanism: what is on disk is the state, so there is no
    progress file to get out of step with it, and a sweep interrupted by a power cut
    resumes as cleanly as one stopped with Ctrl+C.

    `source == "sweep"` is what keeps it that way now that the review window can also run
    a named preset against one recording (`pushtotalk/review.py`): a hand-run experiment
    must not make a sweep believe it has already covered that arm.
    """
    record = archive.read_record(data_dir, stem)
    if not record:
        return set()
    done = set()
    for decode in archive.iter_decodes(record):
        if decode.get("source") != "sweep":
            continue
        preset, repeat = decode.get("preset"), decode.get("repeat")
        if preset is not None and repeat is not None:
            done.add((preset, int(repeat)))
    return done


class _Stopper:
    """Ctrl+C asks for a stop; it does not take one.

    A SIGINT mid-decode would abandon a result that has already cost its full GPU time,
    and on a long file that is minutes thrown away for nothing. So the handler only sets
    a flag, the decode finishes, its result is written, and the loop exits at the next
    boundary. A second Ctrl+C restores the default handler, so an impatient owner can
    still kill it outright -- at the cost of that one decode.
    """

    def __init__(self) -> None:
        self.asked = False
        signal.signal(signal.SIGINT, self._on_sigint)

    def _on_sigint(self, _signum, _frame) -> None:
        if self.asked:
            log.warning("second Ctrl+C -- exiting now, losing the decode in flight")
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            raise KeyboardInterrupt
        self.asked = True
        log.warning("Ctrl+C -- finishing the current decode, then stopping. "
                    "Everything already written is safe; re-run to resume.")


def _plan(data_dir: Path, files: list[Path], presets: list[str],
          repeats: int) -> tuple[int, int]:
    """(decodes to run, decodes already recorded) across the whole requested sweep."""
    todo = done = 0
    for path in files:
        have = already_done(data_dir, path.stem)
        for repeat in range(1, repeats + 1):
            for preset in presets:
                if (preset, repeat) in have:
                    done += 1
                else:
                    todo += 1
    return todo, done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repeats", type=int, default=8,
                        help="how many times to decode each file under each preset "
                             "(default 8; stop early whenever, nothing is lost)")
    parser.add_argument("--presets", default=",".join(PRESETS),
                        help=f"comma-separated subset of: {', '.join(PRESETS)}")
    parser.add_argument("--limit", type=int, default=None,
                        help="only the N shortest recordings, for a smoke test")
    parser.add_argument("--dry-run", action="store_true",
                        help="report the plan and the estimate, decode nothing")
    parser.add_argument("--data-dir", default=cfg.DATA_DIR)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(Path(cfg.LOG_DIR) / "sweep.log", encoding="utf-8")],
    )
    sys.stdout.reconfigure(encoding="utf-8")

    presets = [p.strip() for p in args.presets.split(",") if p.strip()]
    unknown = set(presets) - set(PRESETS)
    if unknown:
        parser.error(f"unknown preset(s): {', '.join(sorted(unknown))}")

    data_dir = Path(args.data_dir)
    files = recordings(data_dir, args.limit)
    if not files:
        log.error("no ptt_*.mp3 in %s", data_dir)
        return 1

    todo, done = _plan(data_dir, files, presets, args.repeats)
    audio_s = sum(len(archive.decode_mp3(p, cfg.SAMPLE_RATE)) / cfg.SAMPLE_RATE
                  for p in files) if args.dry_run else None
    log.info("%d recordings x %d presets x %d repeats = %d decodes "
             "(%d already recorded, %d to run)",
             len(files), len(presets), args.repeats, todo + done, done, todo)
    if args.dry_run:
        # 0.115 measured on this GPU, 2026-08-24, float16 sequential on a 288 s file.
        for rtf in (0.10, 0.115, 0.15):
            hours = audio_s * len(presets) * args.repeats * rtf / 3600
            log.info("  at rtf %.3f: %.1f h for the full sweep", rtf, hours)
        log.info("dry run -- nothing decoded")
        return 0

    log.info("loading the model (this is the only slow start-up cost)")
    engine = asr.Engine()
    engine.load()
    log.info("model ready: compute_type=%s", engine.compute_type)

    stopper = _Stopper()
    ran = 0
    started = time.monotonic()
    for repeat in range(1, args.repeats + 1):
        for preset in presets:
            # audio_source forced to "raw" regardless of the preset: every file here is
            # already `archive.decode_mp3(path, ...)` below, i.e. already once-lossy, so
            # taking the new "mp3" default (config.py's AUDIO_SOURCE, BACKLOG item 21)
            # would silently apply a second, redundant mp3 pass on top of already-degraded
            # audio -- wasteful, and there is no "raw" left to protect by that point
            # anyway. "raw" here just means "decode exactly the bytes I'm handing you".
            overrides = {**preset_overrides(preset), "audio_source": "raw"}
            # Resolved once per preset, not per file: it is the same for all of them,
            # and it is what gets written next to every result.
            effective = engine.effective_options(overrides)
            for path in files:
                if stopper.asked:
                    break
                if (preset, repeat) in already_done(data_dir, path.stem):
                    continue
                try:
                    audio = archive.decode_mp3(path, cfg.SAMPLE_RATE)
                    duration_s = len(audio) / cfg.SAMPLE_RATE
                    begin = time.perf_counter()
                    segments = engine.transcribe(audio, overrides=overrides)
                    asr_ms = (time.perf_counter() - begin) * 1000
                except Exception:
                    # One bad file must not end an overnight run. It stays unrecorded,
                    # so a later re-run retries it rather than skipping it forever.
                    log.exception("decode failed: %s [%s r%d]", path.stem, preset, repeat)
                    continue

                # Exactly app.py's own split, so a sweep result and a live one mean the
                # same thing in the same field: `text` is what would have been pasted
                # (hallucination blocklist applied), `raw_text` only when the filter
                # actually dropped something. Recording the unfiltered text as `text`
                # would have made every cross-comparison with a live entry misleading,
                # and dropping the raw would have hidden exactly the degeneration this
                # sweep is hunting.
                clean = text.clean(segments)
                raw = text.join_segments(segments, drop_hallucinations=False)
                archive.append_decode(data_dir, path.stem, {
                    "at": _now(),
                    "source": "sweep",
                    "preset": preset,
                    "repeat": repeat,
                    "text": clean,
                    "raw_text": raw if raw != clean else None,
                    "asr_ms": round(asr_ms, 1),
                    "settings": effective,
                    # Always the archived mp3 -- decode_mp3(entry.mp3, ...) is this
                    # sweep's only input (see the audio_source override above), same as
                    # the review window's default. Recorded explicitly rather than left
                    # absent so the two front ends stay directly comparable in the runs
                    # table -- see archive.VALID_CAPTURE_SOURCES / review.py's
                    # capture_source_text.
                    "capture_source": "archived_mp3",
                }, duration_s=duration_s)
                ran += 1
                elapsed = time.monotonic() - started
                log.info("[r%d %-13s] %-28s %6.0f ms  (%d/%d, %.0f%% , %.1f h elapsed)",
                         repeat, preset, path.stem, asr_ms, ran, todo,
                         100 * ran / max(todo, 1), elapsed / 3600)
            if stopper.asked:
                break
        if stopper.asked:
            break

    log.info("stopped after %d decodes in %.2f h -- all of them are on disk. "
             "Re-run with the same arguments to continue.",
             ran, (time.monotonic() - started) / 3600)
    return 0


def _now() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="microseconds")


if __name__ == "__main__":
    raise SystemExit(main())
