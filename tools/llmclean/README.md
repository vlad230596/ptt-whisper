# The second-layer cleanup benchmark — harness

Measurement rig for a local LLM that cleans Whisper's transcript before the paste:
filler words, stutters, false starts, retracted thoughts, plus punctuation restoration.
**Nothing here is wired into the application.**

**All of the knowledge is in [`LOCAL_LLM.md`](../../LOCAL_LLM.md)** — what was measured and
on what, which runtime and prompt won and why, the ten-model table, the golden-reference
methodology, every negative result, the setup steps, and the gotchas that are not derivable
from this code. Read it before running anything; the negative results are the expensive
part. This file is only a map of the directory.

| file | what |
|---|---|
| `common.py` | the six prompts with the finding behind each, and every text metric. Both sweepers and the scorer import from here, so a prompt or a normalisation rule cannot drift between them. |
| `make_corpus.py` | `dataset/` → `corpus.jsonl` |
| `golden_brief_b.md` | the verbatim subagent brief that produces the golden reference |
| `run_lcpp.py` | llama-server sweeper — the one to use |
| `run_ct2.py` | CTranslate2 sweeper, kept only so the 4x-slower finding can be re-checked |
| `score.py` | intrinsic + reference metrics, as a markdown table |
| `sweep_model.sh` | start server → wait → sweep → stop |

Work-directory layout the scripts assume (`$PTT_LLM_WORK`, and keep it on a short path —
see the MAX_PATH trap in `LOCAL_LLM.md`):

```
$PTT_LLM_WORK/
├─ llamacpp/     unzipped llama.cpp release + cudart
├─ gguf/         model files
└─ results/      corpus.jsonl, golden_*.jsonl, res_*.jsonl, *.serverlog
```

Results and references never come into the repo: they contain the owner's dictation
transcripts verbatim, the same reason `dataset/` is gitignored.
