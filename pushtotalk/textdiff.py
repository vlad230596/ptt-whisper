r"""Word-level diff of two transcripts, for the review window's comparison view.

`ptt review` exists to answer "did changing that setting help?", and the honest answer
is usually a handful of words out of three hundred. Reading two paragraphs side by side
does not surface that; a coloured diff does.

**Tokens are words *and* punctuation marks, separately** -- `re.findall(r"\w+|[^\w\s]")`
rather than `str.split()`. That is not a detail: the failure this project keeps chasing
(CLAUDE.md, "Known limitations") is a transcript that loses its punctuation and casing,
and with punctuation glued to the preceding word every single sentence would come out as
a delete/insert pair, burying the actual change. Split apart, a lost full stop is one red
token and the words around it stay grey.

Everything here is pure and rendering-agnostic: `word_diff` says what changed, `wrap`
decides where the lines break, and the caller picks the colours and draws them. That is
what lets the whole thing be tested without a Dear PyGui context, the same split
`review.py`'s other helpers already use.
"""

from __future__ import annotations

import difflib
import re

# Kinds a piece can have. "same" is in both texts, "del" only in the base, "ins" only in
# the compared one -- grey/red/green in the window, but the naming here stays about the
# text, not about how it is painted.
SAME, DEL, INS = "same", "del", "ins"

# A fourth kind, produced by `mark` rather than by a diff: this token sits inside a span
# somebody flagged. It shares the pipeline with the diff kinds because everything
# downstream of here -- `wrap`, and the caller that paints one `add_text` per run -- only
# ever asks which colour a run is, and having two of those pipelines would be one too many.
MARK = "mark"

# (leading whitespace, token). The whitespace is captured rather than skipped so the
# rendered diff can tell "word word" from "word, word" -- but it is normalised to a
# single space on the way out, because a diff shown as wrapped coloured runs has nowhere
# to put a newline or a run of spaces anyway.
_TOKEN_RE = re.compile(r"(\s*)(\w+|[^\w\s])", re.UNICODE)


def tokenize(text: str) -> list[tuple[str, str]]:
    """`text` as [(display, key), ...] -- what to draw, and what to compare on.

    They differ only in the leading space, so that a token which merely moved across a
    line break is not reported as a change.
    """
    out: list[tuple[str, str]] = []
    for lead, token in _TOKEN_RE.findall((text or "").strip()):
        out.append((f" {token}" if lead else token, token))
    return out


def word_diff(base: str, other: str) -> list[tuple[str, str]]:
    """[(kind, display), ...] turning `base` into `other`, in reading order.

    A replaced run is emitted as its deletions followed by its insertions, so the old and
    the new wording sit next to each other rather than at opposite ends of the paragraph.
    `autojunk` is off: it discards tokens appearing in more than 1% of a long sequence,
    which for Russian prose means the commas and the common function words -- exactly the
    tokens this diff is meant to be precise about.
    """
    left, right = tokenize(base), tokenize(other)
    matcher = difflib.SequenceMatcher(
        a=[key for _, key in left], b=[key for _, key in right], autojunk=False)
    pieces: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            pieces.extend((SAME, display) for display, _ in right[j1:j2])
            continue
        pieces.extend((DEL, display) for display, _ in left[i1:i2])
        pieces.extend((INS, display) for display, _ in right[j1:j2])
    return pieces


def side(pieces: list[tuple[str, str]], which: str) -> list[tuple[str, str]]:
    """One half of `pieces`, for a side-by-side view.

    "left" is the base as it stands -- what both texts share plus what only the base has;
    "right" is the compared text -- what both share plus what only it has. "both" is the
    whole inline diff, which is what a pane draws when the *other* pane is an editable
    box: an input widget cannot be coloured, so if the deletions were left to it they
    would simply never be shown anywhere.
    """
    if which == "both":
        return list(pieces)
    keep = DEL if which == "left" else INS
    return [(kind, text) for kind, text in pieces if kind in (SAME, keep)]


def wrap(pieces: list[tuple[str, str]], width: int) -> list[list[tuple[str, str]]]:
    """`pieces` broken into lines of at most `width` characters.

    Dear PyGui wraps a single `add_text`, but a coloured diff is one `add_text` per run
    and a horizontal group does not wrap at all -- so the line breaks have to be decided
    here, in something testable, rather than discovered on screen. A piece longer than
    `width` on its own gets a line to itself rather than being cut.
    """
    width = max(int(width), 1)
    lines: list[list[tuple[str, str]]] = []
    line: list[tuple[str, str]] = []
    used = 0
    for kind, display in pieces:
        text = display.lstrip() if not line else display
        if line and used + len(text) > width:
            lines.append(line)
            line, used = [], 0
            text = display.lstrip()
        if not text:
            continue
        line.append((kind, text))
        used += len(text)
    if line:
        lines.append(line)
    return lines


def mark(text: str, spans) -> list[tuple[str, str]]:
    """`text` as [(kind, display), ...] with the tokens inside `spans` flagged MARK.

    `spans` are (start, end) character ranges into `text` -- what a flagging pass located
    -- and they may overlap, nest or arrive in any order, because they come from a model
    quoting the same sentence more than once. A token counts as flagged if it overlaps a
    span at all: a span that ends inside a word marks that word rather than half of it,
    since half a highlighted word reads as a rendering bug.

    Same output shape as `word_diff`, so `wrap` and the painting code do not need to know
    which of the two produced what they are drawing.
    """
    raw = text or ""
    stripped = raw.strip()
    shift = raw.find(stripped) if stripped else 0
    ranges = _merge_spans(spans)
    out: list[tuple[str, str]] = []
    for match in _TOKEN_RE.finditer(stripped):
        lead, token = match.group(1), match.group(2)
        start = match.start(2) + shift
        end = start + len(token)
        flagged = any(s < end and start < e for s, e in ranges)
        out.append((MARK if flagged else SAME, f" {token}" if lead else token))
    return out


def _merge_spans(spans) -> list[tuple[int, int]]:
    """Overlapping ranges folded together, in order. Empty and reversed ones are dropped."""
    clean = sorted((int(s), int(e)) for s, e in spans or [] if s is not None
                   and e is not None and int(e) > int(s))
    merged: list[tuple[int, int]] = []
    for start, end in clean:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def soft_wrap(text: str, width: int) -> str:
    """`text` with newlines inserted so it reads as a paragraph in an editable box.

    Dear PyGui's `add_input_text` has no `wrap` parameter -- ImGui's multiline input
    scrolls sideways instead of wrapping, so a dictation with no newlines in it shows as
    one endless line, which is what makes the box unusable rather than merely ugly.
    (CLAUDE.md used to claim an `init_width_or_weight` fix for exactly this; that was a
    hypothesis read off the installed package, and it is wrong -- there is no wrap flag to
    set. Confirmed against `inspect.signature(dpg.add_input_text)`.)

    So the wrapping is done to the string instead. It is *soft*: `unwrap` puts it back,
    treating a single newline as one this function inserted and a blank line as a
    paragraph break the author meant. A single newline typed by hand does not survive the
    round trip, which is the price of a readable box and is fine for transcripts -- they
    arrive as one paragraph.
    """
    width = max(int(width), 20)
    out: list[str] = []
    for paragraph in text.split("\n\n"):
        wrapped: list[str] = []
        line = ""
        for word in paragraph.split():
            if line and len(line) + 1 + len(word) > width:
                wrapped.append(line)
                line = word
            else:
                line = f"{line} {word}" if line else word
        if line:
            wrapped.append(line)
        out.append("\n".join(wrapped))
    return "\n\n".join(out)


def unwrap(text: str) -> str:
    """The inverse of `soft_wrap`: single newlines become spaces, blank lines stay."""
    return "\n\n".join(" ".join(part.split()) for part in text.split("\n\n")).strip()


def summary(pieces: list[tuple[str, str]]) -> str:
    """One line above the diff: how much actually moved.

    Worth having because "identical" is a real and frequent answer -- repeating a decode
    under settings that are already on file is the cheapest way to ask whether a
    difference was the setting or the GPU, and a diff that renders as one solid grey
    paragraph does not say which of the two it is nearly as clearly as the word does.
    """
    if not pieces:
        return "both empty"
    same = sum(1 for kind, _ in pieces if kind == SAME)
    removed = sum(1 for kind, _ in pieces if kind == DEL)
    added = sum(1 for kind, _ in pieces if kind == INS)
    if not removed and not added:
        return f"identical -- {same} tokens"
    total = same + removed + added
    return (f"+{added} / -{removed} of {total} tokens "
            f"({100.0 * same / total:.0f}% unchanged)")
