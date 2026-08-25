"""One-off, read-only regression: re-transcribe every dataset/*.mp3 with the now-empty
HOTWORDS/INITIAL_PROMPT and diff against the archived .txt. Writes nothing to dataset/ or
settings.json. Throwaway script -- not part of the shipped package, delete after use.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from pushtotalk.asr import Engine
from pushtotalk import archive, config as cfg, text

OUT_PATH = Path(r"C:\Users\VLAD~1.MOK\AppData\Local\Temp\claude\d--Git-ptt-whisper\e1c20eeb-751d-403c-8fe1-8e4f54e72d8d\scratchpad\regress_results.json")


def main() -> None:
    started = time.monotonic()
    engine = Engine()
    load_took = engine.load()
    print(f"model loaded in {load_took:.1f}s, compute_type={engine.compute_type} "
          f"({engine.compute_type_source}), batch_mode={engine.batch_mode} "
          f"({engine.batch_mode_source})", flush=True)

    entries = archive.list_entries(Path(cfg.DATA_DIR))
    print(f"{len(entries)} entries found", flush=True)

    total = 0
    identical = 0
    changed = []
    errors = []

    for i, entry in enumerate(entries, start=1):
        total += 1
        try:
            audio = archive.decode_mp3(entry.mp3, cfg.SAMPLE_RATE)
            segments = engine.transcribe(audio, vad=True)
            new_text = text.clean(segments).strip()
            # archive.entry_text reads the record first and falls back to the
            # legacy .txt, so this keeps working for recordings archived after
            # the JSON migration, which no longer write a .txt at all.
            old_text = (archive.entry_text(entry) or "").strip()
        except Exception as exc:  # noqa: BLE001 -- one bad file must not kill the run
            errors.append((entry.stem, repr(exc)))
            print(f"[{i}/{len(entries)}] ERROR {entry.stem}: {exc!r}", flush=True)
            continue

        if new_text == old_text:
            identical += 1
        else:
            changed.append({"stem": entry.stem, "old": old_text, "new": new_text})

        if i % 25 == 0 or i == len(entries):
            elapsed = time.monotonic() - started
            print(f"[{i}/{len(entries)}] identical={identical} changed={len(changed)} "
                  f"errors={len(errors)} elapsed={elapsed:.0f}s", flush=True)

    took = time.monotonic() - started
    print(f"\nDONE in {took:.0f}s -- total={total} identical={identical} "
          f"changed={len(changed)} errors={len(errors)}", flush=True)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {
                "total": total,
                "identical": identical,
                "changed": changed,
                "errors": errors,
                "took_s": took,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"results written to {OUT_PATH}", flush=True)


if __name__ == "__main__":
    main()
