"""The hallucination filter, checked against the recordings that motivated it."""

from __future__ import annotations

from pathlib import Path

import pytest

from pushtotalk import config as cfg, text

DATASET = Path(cfg.DATA_DIR)


@pytest.mark.parametrize(
    "segment",
    [
        "Субтитры создавал DimaTorzok",
        "Редактор субтитров А.Синецкая",
        "Продолжение следует...",
        "Спасибо за просмотр!",
        "Подписывайтесь на канал",
        "Субтитры",
        "  Аминь.",
        "Ура!",
        # What 2.5 s of silence actually produced before VAD was switched on.
        "Subtitles by the Amara.org community",
    ],
)
def test_known_hallucinations_are_dropped(segment: str) -> None:
    assert text.is_hallucination(segment)


@pytest.mark.parametrize(
    "segment",
    [
        "Смотри, у нас в проекте используется некий фреймворк.",
        "Спасибо, я записал эту мысль.",          # "спасибо" alone must survive
        "Это захват хендла окна, куда надо вставить текст.",
        "Корректировка не нужна.",                # near "Корректор", must survive
    ],
)
def test_real_speech_survives(segment: str) -> None:
    assert not text.is_hallucination(segment)


def test_join_collapses_segments_to_one_line() -> None:
    segments = [" Первый сегмент. ", "", "Второй сегмент."]
    assert text.clean(segments) == "Первый сегмент. Второй сегмент."


def test_join_keeps_hallucinations_when_asked() -> None:
    segments = ["Настоящий текст.", "Продолжение следует..."]
    assert text.clean(segments) == "Настоящий текст."
    assert text.join_segments(segments, drop_hallucinations=False) == (
        "Настоящий текст. Продолжение следует..."
    )


def test_empty_input() -> None:
    assert text.clean([]) == ""
    assert text.clean(["", "   "]) == ""


def _archived_decodes():
    """Every decode in every archived record, as (stem, decode).

    Reads the JSON rather than the old `<stem>.txt`/`<stem>.raw.txt` sidecars, which no
    longer exist -- an archived recording is exactly two files now, the mp3 and the
    record (see CLAUDE.md's "Archiving" decision). The value of these two tests went *up*
    with the change rather than down: the record holds every decode ever run against a
    recording, so a sweep of 1300 decodes is 1300 chances to catch a blocklist pattern
    that has grown too broad, where the sidecar gave one per recording.
    """
    from pushtotalk import archive

    for path in sorted(DATASET.glob("ptt_*.json")):
        record = archive.read_record(DATASET, path.stem)
        if not record:
            continue
        for decode in archive.iter_decodes(record):
            yield path.stem, decode


@pytest.mark.skipif(not DATASET.is_dir(), reason="no archived recordings")
def test_archived_transcripts_are_stable() -> None:
    """Re-filtering an archived transcript must not change it.

    Every `text` in the archive was written *after* filtering, so any change here means a
    pattern became too broad and is now eating real speech.
    """
    checked = 0
    for stem, decode in _archived_decodes():
        stored = (decode.get("text") or "").strip()
        if not stored:
            continue
        assert text.clean([stored]) == stored, (
            f"{stem} [{decode.get('preset') or decode.get('source')}] "
            f"would now be filtered out")
        checked += 1
    assert checked, "no archived transcripts found to check"


@pytest.mark.skipif(not DATASET.is_dir(), reason="no archived recordings")
def test_raw_archives_still_get_filtered() -> None:
    """Where a decode carries `raw_text`, the filter must still remove something from it.

    That field is only written when filtering changed the result, so each one is a
    recorded instance of the bug the patterns exist for. Not asserted to be non-empty
    overall: a fresh clone has no `dataset/` at all, and a dataset where nothing ever
    tripped the blocklist is a legitimate state rather than a broken test.
    """
    for stem, decode in _archived_decodes():
        raw = decode.get("raw_text")
        if not raw:
            continue
        segments = raw.splitlines()
        filtered = text.clean(segments)
        unfiltered = text.join_segments(segments, drop_hallucinations=False)
        assert filtered != unfiltered, (
            f"{stem} [{decode.get('preset') or decode.get('source')}] "
            f"is no longer being filtered")
