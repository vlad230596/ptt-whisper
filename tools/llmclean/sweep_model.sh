#!/usr/bin/env bash
# Sweep one GGUF over the corpus: start llama-server, wait for it, run, stop it.
#
#   PTT_LLM_WORK=/c/ptt-llm bash tools/llmclean/sweep_model.sh <gguf> <label> <slug> [extra server args...]
#
# Env:
#   PTT_LLM_WORK  work directory holding gguf/, llamacpp/ and results/   (required)
#   PTT_REPO      project root, for `uv run --project`   (default: this script's ../..)
#   PROMPTS       space-separated prompt ids to run      (default: v2 -- it won on every
#                                                         model it was compared against)
#   NOTHINK       set to 1 for hybrid-thinking Qwen3 checkpoints
#   TEMPLATE      pass `giga` for GigaChat3, which needs its format rendered client-side
#   DRAFT         a draft GGUF for speculative decoding (no measured effect, see item 19)
#
# GigaChat3 also needs the server flags `--no-jinja --chat-template chatml`, because its
# own template does not parse in minja and the server otherwise refuses to start. Pass
# them as extra args.
set -u

GGUF="$1"; LABEL="$2"; SLUG="$3"; shift 3

: "${PTT_LLM_WORK:?set PTT_LLM_WORK to the work directory (holds gguf/, llamacpp/, results/)}"
REPO="${PTT_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
LC="$PTT_LLM_WORK/llamacpp"
RES="$PTT_LLM_WORK/results"
PROMPTS="${PROMPTS:-v2}"
export PYTHONIOENCODING=utf-8

[ -f "$GGUF" ] || { echo "MISSING $GGUF"; exit 1; }
[ -x "$LC/llama-server.exe" ] || { echo "MISSING $LC/llama-server.exe"; exit 1; }
[ -f "$RES/corpus.jsonl" ] || { echo "MISSING $RES/corpus.jsonl -- run make_corpus.py"; exit 1; }
mkdir -p "$RES"

taskkill //IM llama-server.exe //F >/dev/null 2>&1
sleep 2

DRAFT_ARGS=()
[ -n "${DRAFT:-}" ] && DRAFT_ARGS=(-md "$DRAFT" --spec-draft-n-max 12 -ngld 999)

"$LC/llama-server.exe" -m "$GGUF" -ngl 999 -c 8192 --host 127.0.0.1 --port 8080 \
    --no-webui "${DRAFT_ARGS[@]}" "$@" > "$RES/${SLUG}.serverlog" 2>&1 &
SRV=$!

for _ in $(seq 1 200); do
  curl -s http://127.0.0.1:8080/health 2>/dev/null | grep -q ok && break
  kill -0 $SRV 2>/dev/null || { echo "SERVER DIED:"; tail -20 "$RES/${SLUG}.serverlog"; exit 1; }
  sleep 3
done
curl -s http://127.0.0.1:8080/health 2>/dev/null | grep -q ok \
  || { echo "SERVER TIMEOUT:"; tail -20 "$RES/${SLUG}.serverlog"; exit 1; }

echo "=== $LABEL ready; VRAM: $(nvidia-smi --query-gpu=memory.used --format=csv,noheader)"

EXTRA=""
[ -n "${NOTHINK:-}" ] && EXTRA="$EXTRA --no-think"
[ -n "${TEMPLATE:-}" ] && EXTRA="$EXTRA --template $TEMPLATE"

for p in $PROMPTS; do
  echo "--- $LABEL prompt $p"
  uv run --project "$REPO" python "$REPO/tools/llmclean/run_lcpp.py" \
    --prompt "$p" $EXTRA --corpus "$RES/corpus.jsonl" \
    --out "$RES/res_${SLUG}_${p}.jsonl" --label "$LABEL $p" --model-name "$LABEL" 2>&1 \
    | grep -aE "^\[|latency|tok/s|prefill|subsequence|template mode|!!"
done

taskkill //IM llama-server.exe //F >/dev/null 2>&1
echo "=== $LABEL DONE"
