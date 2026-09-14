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


# ------------------------------------------------------------------ mark

def test_mark_flags_the_tokens_inside_a_span() -> None:
    text = "мне не интересны такие помолчания сейчас"
    start = text.index("помолчания")
    pieces = textdiff.mark(text, [(start, start + len("помолчания"))])
    assert [chunk.strip() for kind, chunk in pieces if kind == textdiff.MARK] == [
        "помолчания"]
    assert all(kind in (textdiff.SAME, textdiff.MARK) for kind, _ in pieces)


def test_mark_keeps_the_whole_text() -> None:
    """It is a view of the source, not a filter on it: a token dropped here is a word
    missing from what the owner is reading."""
    text = "Раз, два. Три!"
    assert "".join(chunk for _kind, chunk in textdiff.mark(text, [(0, 3)])) == text


def test_a_span_ending_mid_word_marks_the_whole_word() -> None:
    """Half a highlighted word reads as a rendering bug, and the model's quotes routinely
    stop short of a word ending."""
    text = "такие помолчания сейчас"
    start = text.index("помолчания")
    pieces = textdiff.mark(text, [(start, start + 4)])
    assert [chunk.strip() for kind, chunk in pieces if kind == textdiff.MARK] == [
        "помолчания"]


def test_overlapping_and_unordered_spans_are_merged() -> None:
    """The spans come from a model quoting the same sentence more than once."""
    text = "один два три четыре"
    pieces = textdiff.mark(text, [(9, 12), (0, 8), (4, 11)])
    assert [chunk.strip() for kind, chunk in pieces if kind == textdiff.MARK] == [
        "один", "два", "три"]


def test_mark_with_no_spans_marks_nothing() -> None:
    pieces = textdiff.mark("один два", [])
    assert all(kind == textdiff.SAME for kind, _ in pieces)


def test_mark_survives_leading_whitespace_in_the_source() -> None:
    """`tokenize` strips before it counts, so an offset taken against the unstripped text
    would slide the highlight by however much whitespace was in front of it."""
    text = "\n  такие помолчания"
    start = text.index("помолчания")
    pieces = textdiff.mark(text, [(start, start + len("помолчания"))])
    assert [chunk.strip() for kind, chunk in pieces if kind == textdiff.MARK] == [
        "помолчания"]


def test_marked_pieces_go_through_wrap_unchanged() -> None:
    """MARK shares the pipeline with the diff kinds precisely so the painting code does
    not need to know which produced what it is drawing."""
    pieces = textdiff.mark("один два три четыре пять", [(0, 4)])
    lines = textdiff.wrap(pieces, 10)
    assert lines and all(kind in (textdiff.SAME, textdiff.MARK)
                         for line in lines for kind, _ in line)


# ------------------------------------------------------------------ edit_counts
#
# What the review window shows next to the Winner: how much the owner changed after
# taking one of the answers on file. Counted in words, with a substitution counted once,
# and with punctuation tallied apart -- the expected numbers are written as literals so
# that a change to the counting is a failing test rather than a silent drift in a line
# somebody reads every day.

_MINUS = "−"  # U+2212 MINUS SIGN, what edit_counts_text prints for a removal.


def test_identical_text_is_no_edits_at_all() -> None:
    counts = textdiff.edit_counts("Привет, мир.", "Привет, мир.")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (0, 0, 0, 0)
    assert counts.total == 0
    assert not counts.any and not counts
    assert textdiff.edit_counts_text(counts) == "no edits"


def test_one_inserted_word() -> None:
    counts = textdiff.edit_counts("раз два", "раз новый два")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (1, 0, 0, 0)
    assert counts.any and bool(counts)


def test_one_deleted_word() -> None:
    counts = textdiff.edit_counts("раз новый два", "раз два")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (0, 1, 0, 0)


def test_a_substituted_word_is_one_change_not_a_removal_plus_an_addition() -> None:
    """The distinction the owner asked for by name: replacing a word is one edit. The
    coloured diff still renders it as a DEL followed by an INS -- that is what a reader
    wants to see -- but counting it as two would say this recording was edited twice as
    much as it was."""
    counts = textdiff.edit_counts("запусти numpy", "запусти NAMP")
    assert (counts.added, counts.removed, counts.changed) == (0, 0, 1)
    assert textdiff.edit_counts_text(counts) == "~1 word"


def test_an_uneven_replace_pairs_what_it_can_and_the_surplus_is_added() -> None:
    """Two words becoming three: two of them are changes and the third is an addition."""
    counts = textdiff.edit_counts("альфа бета", "гамма дельта эпсилон")
    assert (counts.added, counts.removed, counts.changed) == (1, 0, 2)


def test_an_uneven_replace_the_other_way_round_leaves_a_removal() -> None:
    counts = textdiff.edit_counts("гамма дельта эпсилон", "альфа бета")
    assert (counts.added, counts.removed, counts.changed) == (0, 1, 2)


def test_a_lost_comma_is_a_mark_and_no_word_at_all() -> None:
    """Punctuation is kept apart because losing it is this project's signature failure --
    folding a dropped comma into "changed words" would hide the one thing this line is
    there to surface."""
    counts = textdiff.edit_counts("Потом посмотрим, что покажет",
                                  "Потом посмотрим что покажет")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (0, 0, 0, 1)
    assert textdiff.edit_counts_text(counts) == "1 mark"


def test_a_mark_swapped_for_another_mark_counts_on_both_sides() -> None:
    """Every punctuation token in a non-equal opcode counts, whichever side it is on, so
    a comma becoming a full stop is two marks touched. Written down because it is the one
    place the tally is not symmetric with how the words in the same opcode are paired."""
    counts = textdiff.edit_counts("готово, дальше", "готово. дальше")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (0, 0, 0, 2)


def test_words_and_marks_are_counted_side_by_side() -> None:
    counts = textdiff.edit_counts("готово, дальше едем", "готово дальше поехали")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (0, 0, 1, 1)
    assert textdiff.edit_counts_text(counts) == "~1 word · 1 mark"


def test_a_real_russian_edit() -> None:
    """A measured case, not a constructed one: a term inserted, a conjunction dropped and
    a numeral spelled out. All three kinds at once, one of each."""
    before = ("Давай закоммитим изменения в git и запустим тесты. Потом посмотрим, что "
              "покажет doctor, и если всё зелёное, соберём релиз на 3 машинах.")
    after = ("Давай закоммитим изменения в git и запустим тесты. Потом посмотрим, что "
             "покажет ptt doctor, если всё зелёное, соберём релиз на трёх машинах.")
    counts = textdiff.edit_counts(before, after)
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (1, 1, 1, 0)
    assert counts.total == 3
    assert textdiff.edit_counts_text(counts) == f"+1 {_MINUS}1 ~1 words"


def test_an_empty_before_is_all_additions() -> None:
    counts = textdiff.edit_counts("", "новый текст")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (2, 0, 0, 0)


def test_an_empty_after_is_all_removals() -> None:
    counts = textdiff.edit_counts("новый текст", "")
    assert (counts.added, counts.removed, counts.changed, counts.marks) == (0, 2, 0, 0)


def test_two_empty_texts_are_no_edits() -> None:
    assert textdiff.edit_counts("", "").total == 0


def test_rewrapping_is_not_an_edit() -> None:
    """Same rule `word_diff` follows: tokens compare on their text, not on the space in
    front of them, and the Winner is stored soft-wrapped."""
    assert not textdiff.edit_counts("one two\nthree", "one   two three")


# ------------------------------------------------------------------ edit_counts_text

def test_the_line_omits_a_zero_component() -> None:
    assert textdiff.edit_counts_text(textdiff.EditCounts(added=1)) == "+1 word"
    assert textdiff.edit_counts_text(textdiff.EditCounts(removed=1)) == f"{_MINUS}1 word"
    assert textdiff.edit_counts_text(textdiff.EditCounts(changed=1)) == "~1 word"


def test_the_line_carries_all_three_kinds_in_a_fixed_order() -> None:
    counts = textdiff.EditCounts(added=3, removed=2, changed=4)
    assert textdiff.edit_counts_text(counts) == f"+3 {_MINUS}2 ~4 words"


def test_the_word_is_pluralised_against_the_three_kinds_together() -> None:
    """One added and one removed is two words edited, even though neither count is 2."""
    assert textdiff.edit_counts_text(
        textdiff.EditCounts(added=1, removed=1)) == f"+1 {_MINUS}1 words"


def test_marks_are_appended_after_the_words() -> None:
    counts = textdiff.EditCounts(added=1, marks=2)
    assert textdiff.edit_counts_text(counts) == "+1 word · 2 marks"


def test_marks_alone_stand_on_their_own() -> None:
    assert textdiff.edit_counts_text(textdiff.EditCounts(marks=1)) == "1 mark"
    assert textdiff.edit_counts_text(textdiff.EditCounts(marks=2)) == "2 marks"


def test_nothing_at_all_says_so_in_words() -> None:
    assert textdiff.edit_counts_text(textdiff.EditCounts()) == "no edits"


def test_the_counts_are_frozen() -> None:
    """It is handed to the render thread and read once per frame; a mutable one would be
    a second copy of the same question waiting to disagree with the diff beside it."""
    with pytest.raises(Exception):
        textdiff.EditCounts().added = 5  # type: ignore[misc]
