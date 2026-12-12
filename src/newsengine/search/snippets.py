"""Query-dependent snippets: the passage of an article that best matches the query."""

import re

from newsengine.search.terms import search_terms
from newsengine.search.text import light_stem, tokenize

_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
# Extraction leaves a space where a link ended: "the vaccine , Ervebo ." -> "vaccine, Ervebo."
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?)])")
ELLIPSIS = "…"


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - len(ELLIPSIS)]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:") + ELLIPSIS


def _windows(sentences: list[str], max_chars: int) -> list[tuple[int, int]]:
    """For each start sentence, the longest run [start, end) of whole sentences within
    `max_chars` (always at least the start sentence)."""
    windows = []
    for start in range(len(sentences)):
        end, length = start + 1, len(sentences[start])
        while end < len(sentences) and length + 1 + len(sentences[end]) <= max_chars:
            length += 1 + len(sentences[end])
            end += 1
        windows.append((start, end))
    return windows


def best_snippet(text: str, query: str, max_chars: int = 400) -> str:
    """Pick the window of consecutive sentences covering the most query terms.

    Ties go to the earlier window (news puts the key facts first). With no matching
    term at all, the lead of the article is returned. Never longer than `max_chars`.
    """
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", " ".join(text.split()))
    if not text:
        return ""
    # Topic terms only ("latest" or "today" should not decide which passage is shown),
    # with every word of every form ("US" also highlights "American").
    forms = search_terms(query).forms()
    terms = {light_stem(t) for form in forms for t in tokenize(form)}
    sentences = _SENTENCE_END_RE.split(text)
    # Tokenize each sentence once; windows reuse the per-sentence matches.
    matches = [[s for s in map(light_stem, tokenize(sent)) if s in terms] for sent in sentences]

    best_start, best_end, best_key = 0, 1, (0, 0)
    for start, end in _windows(sentences, max_chars):
        window = [m for sentence_matches in matches[start:end] for m in sentence_matches]
        key = (len(set(window)), len(window))
        if key > best_key:
            best_start, best_end, best_key = start, end, key

    best_text = " ".join(sentences[best_start:best_end])
    snippet = _truncate(best_text, max_chars - (len(ELLIPSIS) + 1 if best_start else 0))
    return f"{ELLIPSIS} {snippet}" if best_start else snippet
