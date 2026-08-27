"""Sweep a CTranslate2-converted causal LM over the corpus -- kept for the record.

**The measured conclusion is not to use this route.** CTranslate2 4.8.1 does convert and
run Qwen3, including RuadaptQwen3 with its replaced 146k vocabulary, in-process, through
the `cudalibs.preload()` mechanism the ASR engine already relies on and with no new native
dependency -- which was the whole attraction. But it decodes a 4B at ~22 tok/s against
llama.cpp's ~91 on the same card, model, prompt and corpus, at indistinguishable quality.
Four times too slow to justify the elegance. See BACKLOG item 19.

Kept because that comparison is the reason the project is not taking the
no-new-dependency route, and because re-verifying it on new hardware is one command.

    uv run python tools/llmclean/run_ct2.py --model <ct2-dir> --tokenizer <ct2-dir> \
        --compute-type int8_float16 --prompt v2 --corpus <work>/results/corpus.jsonl \
        --out <work>/results/res_ct2_<slug>_v2.jsonl --label "<model> int8"

Conversion (needs transformers + a CPU torch in a throwaway venv, NOT the project venv):
    ct2-transformers-converter --model <hf-dir> --output_dir <ct2-dir> \
        --quantization float16 --copy_files tokenizer.json tokenizer_config.json
A float16 conversion serves both compute types: CT2 quantises on load, so
`--compute-type int8_float16` needs no second conversion.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from common import (CHATML_PREFIX, NOTHINK_SUFFIX, PROMPTS, USER_BODY, added_words,
                    is_subsequence, norm_words)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="CT2 model directory")
    ap.add_argument("--tokenizer", required=True, help="directory holding tokenizer.json")
    ap.add_argument("--compute-type", default="int8_float16")
    ap.add_argument("--prompt", default="v2", choices=sorted(PROMPTS))
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--no-think", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    from pushtotalk import cudalibs
    cudalibs.preload()                      # must happen before ctranslate2 touches CUDA
    import ctranslate2
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(Path(args.tokenizer) / "tokenizer.json"))
    system = PROMPTS[args.prompt]
    prefix_tokens = tok.encode(CHATML_PREFIX.format(system=system)).tokens
    suffix = NOTHINK_SUFFIX if args.no_think else ""

    t0 = time.perf_counter()
    gen = ctranslate2.Generator(args.model, device="cuda", compute_type=args.compute_type)
    print(f"[{args.label}] loaded in {time.perf_counter() - t0:.1f}s "
          f"compute_type={args.compute_type}", flush=True)

    rows = [json.loads(l) for l in
            Path(args.corpus).read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.limit:
        rows = rows[: args.limit]

    def run_one(text: str):
        body = USER_BODY[args.prompt].format(text=text)
        turn = f"<|im_start|>user\n{body}<|im_end|>\n<|im_start|>assistant\n" + suffix
        prompt = tok.encode(turn).tokens
        t = time.perf_counter()
        res = gen.generate_batch(
            [prompt],
            static_prompt=prefix_tokens,      # the system prefix's KV, computed once
            cache_static_prompt=True,
            max_length=int(len(prompt) * 1.9) + 64,
            sampling_topk=1,                  # greedy
            include_prompt_in_result=False,
            end_token=["<|im_end|>", "<|endoftext|>"],
        )[0]
        ms = (time.perf_counter() - t) * 1000
        ids = res.sequences_ids[0]
        return tok.decode(ids, skip_special_tokens=True).strip(), ms, len(prompt), len(ids)

    for _ in range(3):
        run_one("Проверка связи, раз, два, три.")

    results = []
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for i, r in enumerate(rows, 1):
            try:
                text, ms, in_tok, out_tok = run_one(r["text"])
            except Exception as exc:          # one bad utterance must not kill the sweep
                print(f"  !! {r['stem']}: {type(exc).__name__}: {exc}", flush=True)
                continue
            src_w, out_w = norm_words(r["text"]), norm_words(text)
            results.append({
                "label": args.label, "model": args.label, "prompt": args.prompt,
                "stem": r["stem"], "chars_in": r["chars"], "chars_out": len(text),
                "words_in": len(src_w), "words_out": len(out_w),
                "in_tokens": in_tok, "out_tokens": out_tok, "ms": round(ms, 1),
                "tok_per_s": round(out_tok / (ms / 1000), 1) if ms else None,
                "subsequence_ok": is_subsequence(out_w, src_w),
                "added_words": added_words(out_w, src_w)[:12],
                "unpunct_in": r["unpunct"], "input": r["text"], "output": text,
            })
            fh.write(json.dumps(results[-1], ensure_ascii=False) + "\n")
            fh.flush()
            if i % 25 == 0 or i == len(rows):
                print(f"  {i}/{len(rows)} median "
                      f"{statistics.median(x['ms'] for x in results):.0f} ms", flush=True)

    if not results:
        print("no results")
        return 1
    ms = sorted(x["ms"] for x in results)
    tps = [x["tok_per_s"] for x in results if x["tok_per_s"]]
    print(f"[{args.label}] n={len(results)}")
    print(f"  latency ms: median {statistics.median(ms):.0f} "
          f"p90 {ms[int(.9 * len(ms))]:.0f} max {ms[-1]:.0f}")
    print(f"  tok/s: median {statistics.median(tps):.1f}")
    print(f"  subsequence ok: {sum(x['subsequence_ok'] for x in results)}/{len(results)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
