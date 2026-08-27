"""Build the benchmark corpus from this machine's own dataset/ archive.

    uv run python tools/llmclean/make_corpus.py --out <work>/results/corpus.jsonl

One JSON object per successful dictation: the archived transcript plus the length and
timing facts the sweepers and the scorer need. Reads through `archive`, so it works with
both the current one-JSON-per-recording schema and the legacy sidecars.

The output is transcripts of the machine owner's voice. Keep it in the work directory
outside the repo -- `dataset/` is gitignored for this reason and so is anything derived
from it.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

from pushtotalk import archive, config as cfg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--data-dir", default=None,
                    help="defaults to the project's DATA_DIR")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else Path(cfg.DATA_DIR)
    rows = []
    for entry in archive.list_entries(data_dir):
        text = (archive.entry_text(entry) or "").strip()
        if not text:
            continue
        meta = archive.read_meta(entry) or {}
        rows.append({
            "stem": entry.stem,
            "text": text,
            "chars": len(text),
            "words": len(text.split()),
            "duration_s": meta.get("duration_s"),
            "asr_ms": meta.get("asr_ms"),
            "unpunct": archive.looks_unpunctuated(text),
        })
    rows.sort(key=lambda r: r["stem"])

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                   encoding="utf-8")

    print(f"wrote {out} -- {len(rows)} records")
    for key in ("chars", "words"):
        d = sorted(r[key] for r in rows)
        print(f"  {key}: median {statistics.median(d):.0f} mean {statistics.mean(d):.0f} "
              f"p90 {d[int(.9 * len(d))]} max {d[-1]} total {sum(d)}")
    print(f"  flagged unpunctuated: {sum(r['unpunct'] for r in rows)}")
    print("\nFor reference, the 2026-08-25 run on the RTX 4060 Ti machine had 171 records,")
    print("51 016 chars, 7 986 words, 20 flagged. A different machine's dataset/ will")
    print("differ, so its absolute numbers are not comparable with BACKLOG item 19's --")
    print("only the ranking between models measured on the same corpus is.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
