"""The word-level diff behind the review window's comparison view.

Pure functions, no Dear PyGui: what changed, where the lines break, and what the one-line
summary says. The colours are review.py's business.
"""

from __future__ import annotations

import pytest

from pushtotalk import textdiff


def kinds(pieces):
    return [kind for kind, _ in pieces]


def rendered(pieces, kind):
    return "".join(text for k, text in pieces if k == kind).strip()


def test_identical_text_is_all_same() -> None:
    pieces = textdiff.word_diff("Привет, мир.", "Привет, мир.")
    assert set(kinds(pieces)) == {textdiff.SAME}
    assert textdiff.summary(pieces).startswith("identical")


def test_a_lost_full_stop_is_one_red_token_not_a_changed_word() -> None:
    """The whole reason punctuation is tokenised separately: the bug this project chases
    is a transcript that loses its punctuation, and it has to read as a few red marks
    rather than as every word having changed."""
    pieces = textdiff.word_diff("Готово. Дальше едем.", "Готово Дальше едем")
    # Both stops, and no leading space on either: a punctuation token never
    # carries one, which is exactly what keeps the words around it unchanged.
    assert rendered(pieces, textdiff.DEL) == ".."
    assert rendered(pieces, textdiff.INS) == ""
    assert "Готово" in rendered(pieces, textdiff.SAME)


def test_a_changed_word_is_a_delete_then_an_insert() -> None:
    pieces = textdiff.word_diff("запусти numpy", "запусти NAMP")
    assert kinds(pieces) == [textdiff.SAME, textdiff.DEL, textdiff.INS]
    assert rendered(pieces, textdiff.DEL) == "numpy"
    assert rendered(pieces, textdiff.INS) == "NAMP"


def test_whitespace_only_changes_are_not_a_diff() -> None:
    """Tokens compare on their text, not on the space in front of them -- a transcript
    that only re-wrapped has not changed."""
    pieces = textdiff.word_diff("one two\nthree", "one   two three")
    assert set(kinds(pieces)) == {textdiff.SAME}


def test_an_empty_base_is_all_insertions() -> None:
    pieces = textdiff.word_diff("", "новый текст")
    assert set(kinds(pieces)) == {textdiff.INS}


def test_summary_counts_both_directions() -> None:
    pieces = textdiff.word_diff("a b c", "a x c d")
    assert textdiff.summary(pieces) == "+2 / -1 of 5 tokens (40% unchanged)"


def test_summary_of_nothing() -> None:
    assert textdiff.summary([]) == "both empty"


def test_wrap_never_exceeds_the_width() -> None:
    pieces = textdiff.word_diff("", " ".join(f"word{i}" for i in range(40)))
    for line in textdiff.wrap(pieces, 30):
        assert sum(len(text) for _, text in line) <= 30


def test_wrap_keeps_every_piece_and_their_order() -> None:
    pieces = textdiff.word_diff("раз два три четыре пять", "раз ДВА три ЧЕТЫРЕ пять")
    flat = [piece for line in textdiff.wrap(pieces, 12) for piece in line]
    assert [kind for kind, _ in flat] == [kind for kind, _ in pieces]
    assert "".join(t for _, t in flat).replace(" ", "") == (
        "".join(t for _, t in pieces).replace(" ", ""))


def test_wrap_strips_the_leading_space_at_a_line_break() -> None:
    lines = textdiff.wrap(textdiff.word_diff("", "aaaa bbbb cccc"), 9)
    assert all(not line[0][1].startswith(" ") for line in lines)


def test_a_piece_longer_than_the_width_gets_its_own_line() -> None:
    lines = textdiff.wrap(textdiff.word_diff("", "short averyverylongtoken short"), 8)
    assert ["averyverylongtoken"] in [[t for _, t in line] for line in lines]


@pytest.mark.parametrize("width", [0, -5])
def test_wrap_survives_a_nonsense_width(width) -> None:
    assert textdiff.wrap(textdiff.word_diff("", "a b c"), width)


# ------------------------------------------------------------------ the split view
def test_the_left_half_keeps_deletions_and_the_right_half_insertions() -> None:
    pieces = textdiff.word_diff("запусти numpy", "запусти NAMP")
    # Each token keeps the leading space it had in its own text; `wrap` strips it at a
    # line break, and nothing else needs to care.
    assert [t for _, t in textdiff.side(pieces, "left")] == ["запусти", " numpy"]
    assert [t for _, t in textdiff.side(pieces, "right")] == ["запусти", " NAMP"]


def test_both_keeps_everything() -> None:
    """What a pane draws when the other one is an editable box: an input widget cannot be
    coloured, so if it were left holding the deletions they would be shown nowhere."""
    pieces = textdiff.word_diff("a b", "a c")
    assert textdiff.side(pieces, "both") == pieces


def test_each_half_carries_no_marks_from_the_other_side() -> None:
    pieces = textdiff.word_diff("раз два", "раз три")
    assert textdiff.INS not in kinds(textdiff.side(pieces, "left"))
    assert textdiff.DEL not in kinds(textdiff.side(pieces, "right"))


def test_the_halves_reconstruct_their_own_text() -> None:
    base, other = "Готово. Дальше едем.", "готово дальше едем"
    pieces = textdiff.word_diff(base, other)
    joined = lambda which: "".join(t for _, t in textdiff.side(pieces, which)).strip()
    assert joined("left").replace(" ", "") == base.replace(" ", "")
    assert joined("right").replace(" ", "") == other.replace(" ", "")


# ------------------------------------------------------------------ soft wrapping
#
# `add_input_text` has no wrap parameter and ImGui's multiline input scrolls sideways
# rather than wrapping, so a transcript with no newlines shows as one endless line. These
# two functions are the workaround; the round trip is what makes it safe to apply on show
# and undo on read.

def test_soft_wrap_breaks_on_words_within_the_width() -> None:
    text = "один два три четыре пять шесть семь восемь"
    wrapped = textdiff.soft_wrap(text, 20)
    assert all(len(line) <= 20 for line in wrapped.split("\n"))
    assert wrapped.split("\n")[0] == "один два три четыре"


def test_soft_wrap_then_unwrap_is_the_original_paragraph() -> None:
    text = ("ну вот значит я хотел сказать что надо сделать кнопку красной "
            "нет синей и еще добавить numpy в проект")
    assert textdiff.unwrap(textdiff.soft_wrap(text, 30)) == text


def test_paragraph_breaks_survive_the_round_trip() -> None:
    """A blank line is a break the author meant; a single newline is one we inserted."""
    text = "первый абзац из нескольких слов\n\nвторой абзац тоже"
    assert textdiff.unwrap(textdiff.soft_wrap(text, 15)) == text


def test_unwrap_collapses_a_hand_typed_single_newline() -> None:
    """Documented cost of the trick: soft and hard single newlines are indistinguishable."""
    assert textdiff.unwrap("одна строка\nвторая строка") == "одна строка вторая строка"


def test_soft_wrap_leaves_a_word_longer_than_the_width_alone() -> None:
    long_word = "непереносимоедлинноесловобезпробелов"
    assert textdiff.soft_wrap(long_word, 20) == long_word


def test_soft_wrap_of_empty_text_is_empty() -> None:
    assert textdiff.soft_wrap("", 40) == ""
    assert textdiff.unwrap("") == ""


def test_soft_wrap_refuses_a_silly_width_instead_of_looping() -> None:
    assert "\n" in textdiff.soft_wrap("один два три четыре пять шесть", 1)
