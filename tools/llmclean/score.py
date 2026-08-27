"""Score cleanup sweeps -- intrinsically, and against a golden reference.

    uv run python tools/llmclean/score.py --golden <work>/results/golden_sonnet_b.jsonl \
        <work>/results/res_*.jsonl

Intrinsic columns need no reference: latency, decode rate, how many filler tokens
actually left, how many run-on records got punctuated, how often the output passes the
loose guard, how often the model answered the dictation instead of cleaning it.

Reference columns are the ones that decide anything. The unit is a **deleted input
token position**, aligned with difflib -- the DRES framing (arXiv:2509.20321). If the
reference removed input positions {3,4,9} and the model removed {3,9,12}: 2 true
positives, 1 false positive, 1 false negative.

WARNING, from BACKLOG item 19: absolute reference numbers are meaningless without saying
*which* reference. The same runs scored F1 26.7 against a minimal-intervention reference
and 40.3 against a paste-ready one, with no model output changing. Always name the file.
"""

from __future__ import annotations

import argparse
import difflib
import json
import statistics
from pathlib import Path

from common import (answered_instead, deleted_positions, fillers_in, norm_words,
                    passes_guard)

from pushtotalk import archive

COLS_BASE = ["n", "tok_s", "med_ms", "p90_ms", "max_ms", "guard", "fillers", "punct",
             "answered", "noop", "delivered"]
COLS_GOLD = ["del_P", "del_R", "del_F1", "similarity", "exact_vs_golden"]


def score_run(rows: list[dict], golden: dict[str, str] | None) -> dict:
    ms = sorted(r["ms"] for r in rows if r.get("ms"))
    tps = [r["tok_per_s"] for r in rows if r.get("tok_per_s")]
    ok = [r for r in rows if passes_guard(r)]
    fi = sum(fillers_in(r["input"]) for r in ok)
    fo = sum(fillers_in(r["output"]) for r in ok)
    unp = [r for r in ok if r.get("unpunct_in")]
    cleared = sum(1 for r in unp if not archive.looks_unpunctuated(r["output"]))

    out: dict = {
        "n": len(rows),
        "med_ms": statistics.median(ms) if ms else None,
        "p90_ms": ms[int(.9 * len(ms))] if ms else None,
        "max_ms": ms[-1] if ms else None,
        "tok_s": statistics.median(tps) if tps else None,
        "guard": f"{len(ok)}/{len(rows)}",
        "fillers": f"{fi - fo}/{fi}",
        "filler_pct": 100 * (fi - fo) / fi if fi else 0.0,
        "punct": f"{cleared}/{len(unp)}",
        "answered": sum(answered_instead(r) for r in rows),
        "noop": sum(1 for r in rows if r["input"].strip() == r["output"].strip()),
        "delivered": sum(1 for r in ok if r["input"].strip() != r["output"].strip()),
    }

    if golden:
        tp = fp = fn = 0
        sims, exact, compared = [], 0, 0
        for r in rows:
            g = golden.get(r["stem"])
            if g is None:
                continue
            compared += 1
            src = norm_words(r["input"])
            ref = deleted_positions(src, norm_words(g))
            got = deleted_positions(src, norm_words(r["output"]))
            tp += len(ref & got)
            fp += len(got - ref)
            fn += len(ref - got)
            sims.append(difflib.SequenceMatcher(
                None, norm_words(g), norm_words(r["output"]), autojunk=False).ratio())
            exact += (" ".join(g.split()) == " ".join(r["output"].split()))
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        out.update({
            "vs_golden_n": compared,
            "del_P": 100 * prec,
            "del_R": 100 * rec,
            "del_F1": 100 * 2 * prec * rec / (prec + rec) if prec + rec else 0.0,
            "similarity": 100 * statistics.mean(sims) if sims else 0.0,
            "exact_vs_golden": exact,
        })
    return out


def load_golden(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            out[d["stem"]] = d["output"]
    return out


def fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.0f}" if abs(v) >= 100 else f"{v:.1f}"
    return str(v)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--golden", default=None,
                    help="golden reference jsonl; omit for intrinsic metrics only")
    ap.add_argument("files", nargs="+")
    args = ap.parse_args()

    golden = None
    if args.golden:
        gp = Path(args.golden)
        if gp.exists():
            golden = load_golden(gp)
            print(f"golden reference: {len(golden)} records from {gp.name}\n")
        else:
            print(f"no golden reference at {gp} -- intrinsic metrics only\n")

    cols = COLS_BASE + (COLS_GOLD if golden else [])
    print("| run | " + " | ".join(cols) + " |")
    print("|" + "---|" * (len(cols) + 1))
    for f in sorted(args.files):
        p = Path(f)
        if p.name.startswith("golden") or p.name == "corpus.jsonl":
            continue
        rows = [json.loads(l) for l in
                p.read_text(encoding="utf-8").splitlines() if l.strip()]
        if not rows:
            continue
        s = score_run(rows, golden)
        print(f"| {p.stem.replace('res_', '')} | "
              + " | ".join(fmt(s.get(c)) for c in cols) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
