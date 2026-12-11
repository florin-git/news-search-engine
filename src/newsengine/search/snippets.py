"""Query-dependent snippets: the passage of an article that best matches the query."""

import re

from newsengine.search.text import query_terms, tokenize

_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
_SUFFIXES = ("ing", "ed", "es", "s")
ELLIPSIS = "…"


def _stem(token: str) -> str:
    """Very light stemming so "floods" matches "flood" and "rising" matches "rise"."""
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return token


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - len(ELLIPSIS)]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:") + ELLIPSIS


def _windows(sentences: list[str], max_chars: int) -> list[tuple[int, str]]:
    """For each start sentence, the longest run of whole sentences within `max_chars`."""
    windows = []
    for start in range(len(sentences)):
        parts = [sentences[start]]
        length = len(sentences[start])
        for sentence in sentences[start + 1 :]:
            if length + 1 + len(sentence) > max_chars:
                break
            parts.append(sentence)
            length += 1 + len(sentence)
        windows.append((start, " ".join(parts)))
    return windows


def best_snippet(text: str, query: str, max_chars: int = 400) -> str:
    """Pick the window of consecutive sentences covering the most query terms.

    Ties go to the earlier window (news puts the key facts first). With no matching
    term at all, the lead of the article is returned. Never longer than `max_chars`.
    """
    text = " ".join(text.split())
    if not text:
        return ""
    terms = {_stem(t) for t in query_terms(query)}
    sentences = _SENTENCE_END_RE.split(text)

    best_start, best_text, best_key = 0, sentences[0], (0, 0)
    for start, window in _windows(sentences, max_chars):
        stems = [_stem(t) for t in tokenize(window)]
        key = (len(terms.intersection(stems)), sum(s in terms for s in stems))
        if key > best_key:
            best_start, best_text, best_key = start, window, key

    snippet = _truncate(best_text, max_chars - (len(ELLIPSIS) + 1 if best_start else 0))
    return f"{ELLIPSIS} {snippet}" if best_start else snippet
