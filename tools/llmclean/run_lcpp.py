"""Sweep one llama-server model over the dictation corpus, greedy, one utterance per call.

    uv run python tools/llmclean/run_lcpp.py --prompt v2 \
        --corpus <work>/results/corpus.jsonl --out <work>/results/res_<slug>_v2.jsonl \
        --label "<model> <quant>"

Three choices in here are load-bearing and were each arrived at the hard way -- see
BACKLOG item 19's llama.cpp section:

* The chat markup is rendered by the **server's** `/apply-template`, not by this file.
  Gemma, GigaChat and YandexGPT do not use ChatML, and hand-writing a template per family
  is how a model quietly loses a few points for the wrong reason. Falls back to folding
  the system message into the user turn (templates with no system role), then to
  hand-built ChatML. Every model tested reported `server_system`; GigaChat3 is the one
  that needs `--template giga` (below).
* Generation goes to `/completion` with a raw prompt string, not `/chat/completions`, so
  the text the model sees is exactly what was rendered. `cache_prompt` prefills the
  constant system prefix once per process rather than once per utterance -- verified: the
  server reports 22-195 newly prefilled tokens per request, never the whole prefix again.
* On HTTP 500 it retries the same request streaming. llama-server applies an output parser
  even to `/completion` and rejects a degenerate answer with
  "does not match the expected Content-only format"; streaming is the only way past it,
  and the record that triggers it is a real bad decode, not a server bug.

A server process is what CLAUDE.md's stack rules forbid in the shipped application. This
is a measurement; libllama behaves the same in-process, and `llama-cpp-python` had no
CPython 3.13 Windows CUDA wheel at any of the cu124/cu126/cu128 indexes as of 2026-08-25.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from common import (CHATML_PREFIX, NOTHINK_SUFFIX, PROMPTS, USER_BODY, added_words,
                    chatml, is_subsequence, norm_words)

STOPS = ["<|im_end|>", "<|endoftext|>", "<end_of_turn>", "<|end_of_text|>",
         "<|eot_id|>", "</s>"]

# GigaChat3's own Jinja template does not parse in llama.cpp's minja ("Unexpected token:
# - of type 24"), and the server refuses to start -- `--no-jinja` alone is not enough, it
# still initialises templates and exits. Run it with `--no-jinja --chat-template chatml`
# (a parseable dummy that is never used, because generation is a raw /completion) and pass
# `--template giga` here. The format below was read out of the GGUF's own
# tokenizer.chat_template with the `gguf` python package.
GIGA_ROLE_SEP = "<|role_sep|>\n"
GIGA_MSG_SEP = "<|message_sep|>\n\n"


def post(url: str, payload: dict, timeout: float = 900.0) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return json.loads(fh.read().decode("utf-8"))


def wait_ready(base: str, timeout: float = 600.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/health", timeout=5) as fh:
                if json.loads(fh.read().decode())["status"] == "ok":
                    return
        except Exception:
            time.sleep(2)
    raise SystemExit("llama-server did not become ready")


class Renderer:
    """Turns (system, transcript) into a prompt string, using what the server supports."""

    def __init__(self, base: str, prompt_key: str, forced: str = "auto") -> None:
        self.base = base
        self.key = prompt_key
        self.mode = self._probe() if forced == "auto" else forced
        print(f"  template mode: {self.mode}", flush=True)

    def _apply(self, messages: list[dict]) -> str:
        return post(self.base + "/apply-template", {"messages": messages})["prompt"]

    def _probe(self) -> str:
        for mode in ("server_system", "server_folded"):
            try:
                self._render(mode, "probe system", "probe text")
                return mode
            except Exception:
                continue
        return "chatml"

    def _body(self, text: str) -> str:
        return USER_BODY[self.key].format(text=text)

    def _render(self, mode: str, system: str, text: str) -> str:
        if mode == "server_system":
            return self._apply([{"role": "system", "content": system},
                                {"role": "user", "content": self._body(text)}])
        if mode == "server_folded":
            return self._apply([{"role": "user",
                                 "content": system + "\n\n" + self._body(text)}])
        if mode == "giga":
            return ("system" + GIGA_ROLE_SEP + system + GIGA_MSG_SEP
                    + "user" + GIGA_ROLE_SEP + self._body(text) + GIGA_MSG_SEP
                    + "assistant" + GIGA_ROLE_SEP)
        return chatml(self.key, text)

    def __call__(self, system: str, text: str) -> str:
        return self._render(self.mode, system, text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8080")
    ap.add_argument("--prompt", default="v2", choices=sorted(PROMPTS))
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--model-name", default="")
    ap.add_argument("--no-think", action="store_true",
                    help="hybrid-thinking Qwen3 models reason first without this")
    ap.add_argument("--template", default="auto",
                    choices=["auto", "chatml", "giga", "server_system", "server_folded"])
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    wait_ready(args.base)
    render = Renderer(args.base, args.prompt, args.template)
    system = PROMPTS[args.prompt]
    suffix = NOTHINK_SUFFIX if args.no_think else ""

    rows = [json.loads(l) for l in
            Path(args.corpus).read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.limit:
        rows = rows[: args.limit]

    def n_tokens(text: str) -> int:
        return len(post(args.base + "/tokenize", {"content": text})["tokens"])

    def run_one(text: str, stream: bool = False):
        full = render(system, text) + suffix
        budget = int(n_tokens(text) * 1.9) + 64
        body = {"prompt": full, "n_predict": budget, "temperature": 0.0, "top_k": 1,
                "cache_prompt": True, "stop": STOPS}
        t = time.perf_counter()
        if not stream:
            r = post(args.base + "/completion", body)
            ms = (time.perf_counter() - t) * 1000
            tim = r.get("timings", {})
            return (r["content"].strip(), ms, tim.get("prompt_n", 0),
                    tim.get("predicted_n", 0), tim.get("prompt_ms", 0.0),
                    tim.get("predicted_ms", 0.0))
        body["stream"] = True
        req = urllib.request.Request(
            args.base + "/completion", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        chunks, tim = [], {}
        with urllib.request.urlopen(req, timeout=900) as fh:
            for raw in fh:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data: "):
                    continue
                d = json.loads(line[6:])
                chunks.append(d.get("content", ""))
                if d.get("stop"):
                    tim = d.get("timings") or {}
        ms = (time.perf_counter() - t) * 1000
        txt = "".join(chunks)
        return (txt.strip(), ms, tim.get("prompt_n", 0),
                tim.get("predicted_n", 0) or len(txt) // 4,
                tim.get("prompt_ms", 0.0), tim.get("predicted_ms", 0.0) or ms)

    for _ in range(3):            # kernel autotune + the static-prefix KV build
        run_one("Проверка связи, раз, два, три.")

    results, streamed = [], 0
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for i, r in enumerate(rows, 1):
            try:
                got = run_one(r["text"])
            except urllib.error.HTTPError:
                try:
                    got = run_one(r["text"], stream=True)
                    streamed += 1
                except Exception as exc:
                    print(f"  !! {r['stem']}: {type(exc).__name__}: {exc}", flush=True)
                    continue
            except (urllib.error.URLError, TimeoutError, KeyError) as exc:
                print(f"  !! {r['stem']}: {type(exc).__name__}: {exc}", flush=True)
                continue
            text, ms, in_tok, out_tok, p_ms, d_ms = got
            src_w, out_w = norm_words(r["text"]), norm_words(text)
            results.append({
                "label": args.label, "model": args.model_name or args.label,
                "prompt": args.prompt, "stem": r["stem"],
                "chars_in": r["chars"], "chars_out": len(text),
                "words_in": len(src_w), "words_out": len(out_w),
                "in_tokens": in_tok, "out_tokens": out_tok,
                "ms": round(ms, 1), "prompt_ms": round(p_ms, 1),
                "decode_ms": round(d_ms, 1),
                "tok_per_s": round(out_tok / (d_ms / 1000), 1) if d_ms else None,
                "subsequence_ok": is_subsequence(out_w, src_w),
                "added_words": added_words(out_w, src_w)[:12],
                "unpunct_in": r["unpunct"],
                "input": r["text"], "output": text,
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
    print(f"[{args.label}] n={len(results)} streamed_fallback={streamed}")
    print(f"  latency ms: median {statistics.median(ms):.0f} "
          f"p90 {ms[int(.9 * len(ms))]:.0f} max {ms[-1]:.0f}")
    print(f"  decode tok/s: median {statistics.median(tps):.1f}  "
          f"gen tokens {sum(x['out_tokens'] for x in results)}")
    print(f"  prefill ms: median {statistics.median(x['prompt_ms'] for x in results):.0f}")
    print(f"  subsequence ok: {sum(x['subsequence_ok'] for x in results)}/{len(results)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
