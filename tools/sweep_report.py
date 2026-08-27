"""Compare sweep arms against `baseline`, per file and in aggregate.

Reads only what `tools/sweep.py` wrote into `dataset/*.json` -- it never decodes, so it is
safe to run while a sweep is still going and reports on whatever is complete so far.

Every comparison is **arm versus baseline on the same recording**, never against the
archived live transcript: the sweep decodes the archived lossy `.mp3`, and CLAUDE.md is
explicit that the mp3 round-trip moves borderline decodes on its own. Arms see identical
audio; the live text did not.

    uv run python tools/sweep_report.py
    uv run python tools/sweep_report.py --repeat 1 --verbose
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pushtotalk import archive  # noqa: E402
from pushtotalk import config as cfg  # noqa: E402

_SENTENCE_PUNCT = ".!?…"
# Scripts that have no business in a Russian dictation with English technical terms.
# BACKLOG item 17's symptom was German "ß", Spanish "niño", Korean Hangul and a
# hallucinated English sentence appearing inside one degenerate stretch.
_EXPECTED_SCRIPTS = ("CYRILLIC", "LATIN", "COMMON", "INHERITED")


def punct_density(text: str) -> float:
    """Sentence-ending marks per 100 characters.

    The metric BACKLOG item 10 used to catch batching losing punctuation, kept identical
    so tonight's numbers are comparable with that entry's.
    """
    if not text:
        return 0.0
    return 100.0 * sum(text.count(c) for c in _SENTENCE_PUNCT) / len(text)


def foreign_chars(text: str) -> set[str]:
    """Letters from a script that should not appear at all. Cheap, and it is what item
    17's language-leakage symptom actually looks like in the text."""
    out = set()
    for ch in text:
        if not ch.isalpha():
            continue
        try:
            name = unicodedata.name(ch)
        except ValueError:
            continue
        if not any(name.startswith(s) for s in _EXPECTED_SCRIPTS):
            out.add(ch)
    return out


def longest_repeat(text: str) -> int:
    """The longest run of one repeated word -- item 16 saw "Подчинение" x13."""
    words = re.findall(r"\w+", text.lower())
    best = run = 1
    for a, b in zip(words, words[1:]):
        run = run + 1 if a == b else 1
        best = max(best, run)
    return best if words else 0


def collect(data_dir: Path, repeat: int) -> dict[str, dict[str, dict]]:
    """{stem: {preset: decode}} for sweep decodes of the requested repeat."""
    out: dict[str, dict[str, dict]] = defaultdict(dict)
    for path in sorted(data_dir.glob("ptt_*.json")):
        record = archive.read_record(data_dir, path.stem)
        if not record:
            continue
        for decode in archive.iter_decodes(record):
            if decode.get("source") == "sweep" and decode.get("repeat") == repeat:
                out[path.stem][decode["preset"]] = decode
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data-dir", default=cfg.DATA_DIR)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--verbose", action="store_true",
                        help="list the individual files behind each headline number")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    by_stem = collect(Path(args.data_dir), args.repeat)
    if not by_stem:
        print("no sweep decodes recorded yet")
        return 1

    arms = sorted({p for presets in by_stem.values() for p in presets})
    complete = [a for a in arms
                if sum(1 for s in by_stem if a in by_stem[s]) == len(by_stem)]
    print(f"repeat {args.repeat}: {len(by_stem)} recordings, {len(arms)} arms seen, "
          f"{len(complete)} complete ({', '.join(complete)})")
    incomplete = [a for a in arms if a not in complete]
    if incomplete:
        for a in incomplete:
            n = sum(1 for s in by_stem if a in by_stem[s])
            print(f"  still running: {a} at {n}/{len(by_stem)} -- excluded from totals")
    print()

    if "baseline" not in complete:
        print("baseline is not complete yet; nothing to compare against")
        return 1

    rows = []
    for arm in complete:
        n = same = 0
        d_chars = d_punct = 0.0
        lost_punct = worse_flag = better_flag = 0
        empties = halluc = foreign = repeats = 0
        ms = 0.0
        detail: list[str] = []
        for stem, presets in by_stem.items():
            base, this = presets["baseline"], presets[arm]
            bt, tt = base["text"], this["text"]
            n += 1
            ms += this.get("asr_ms") or 0.0
            if bt == tt:
                same += 1
            d_chars += len(tt) - len(bt)
            bp, tp = punct_density(bt), punct_density(tt)
            d_punct += tp - bp
            # Item 10's own threshold: more than half the punctuation density gone.
            if bp > 0 and tp < bp / 2:
                lost_punct += 1
                detail.append(f"punct {bp:.2f}->{tp:.2f} {stem}")
            if not tt and bt:
                empties += 1
                detail.append(f"emptied {stem}")
            if this.get("raw_text"):
                halluc += 1
            new_foreign = foreign_chars(tt) - foreign_chars(bt)
            if new_foreign:
                foreign += 1
                detail.append(f"foreign {''.join(sorted(new_foreign))!r} {stem}")
            if longest_repeat(tt) > max(longest_repeat(bt), 3):
                repeats += 1
                detail.append(f"repeat x{longest_repeat(tt)} {stem}")
            b_flag = archive.looks_unpunctuated(bt) if bt else False
            t_flag = archive.looks_unpunctuated(tt) if tt else False
            if t_flag and not b_flag:
                worse_flag += 1
                detail.append(f"now-unpunctuated {stem}")
            if b_flag and not t_flag:
                better_flag += 1
                detail.append(f"FIXED-unpunctuated {stem}")
        rows.append((arm, n, same, d_chars / n, d_punct / n, lost_punct,
                     worse_flag, better_flag, empties, halluc, foreign, repeats,
                     ms / 1000, detail))

    print(f"{'arm':<13} {'=base':>6} {'Δchars':>8} {'Δpunct':>7} {'lost>½':>7} "
          f"{'flag+':>6} {'flag−':>6} {'empty':>6} {'halluc':>7} {'foreign':>8} "
          f"{'rep':>4} {'decode s':>9}")
    for (arm, n, same, dc, dp, lost, worse, better, empt, hal, forn, rep,
         secs, _d) in rows:
        pct = f"{same}/{n}"
        print(f"{arm:<13} {pct:>6} {dc:>+8.0f} {dp:>+7.3f} {lost:>7} "
              f"{worse:>6} {better:>6} {empt:>6} {hal:>7} {forn:>8} {rep:>4} {secs:>9.0f}")

    print("\n=base   transcripts byte-identical to baseline"
          "\nΔchars  mean length change per file"
          "\nΔpunct  mean change in sentence marks per 100 chars"
          "\nlost>½  files losing more than half their punctuation density (item 10)"
          "\nflag+   files newly matching the run-on/lower-case heuristic; flag− fixed ones"
          "\nhalluc  decodes where the blocklist dropped something (raw_text present)"
          "\nforeign letters from an unexpected script that baseline did not have (item 17)"
          "\nrep     a word repeated more than baseline's longest run (item 16)")

    if args.verbose:
        for arm, *_rest, detail in [(r[0], *r[1:]) for r in rows]:
            if detail:
                print(f"\n--- {arm}")
                for line in detail:
                    print(f"    {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
