"""Small text helpers shared by retrieval and snippets."""

import re

_WORD_RE = re.compile(r"\w+", re.UNICODE)

# Common English function words. Dropped from queries when other words remain,
# so "the floods in the north" searches for "floods north".
_STOPWORDS_TEXT = """
    a about after all also an and any are as at be been before but by can could did do
    does for from had has have he her his how i if in into is it its just me more most
    my no not of on or our out over she so some than that the their them then there
    these they this to up us was we were what when where which who why will with would
    you your
"""
STOPWORDS = frozenset(_STOPWORDS_TEXT.split())


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens (letters, digits, underscore). Punctuation is dropped."""
    return _WORD_RE.findall(text.lower())


def query_terms(text: str) -> list[str]:
    """Distinct query tokens in order, without stopwords unless nothing else is left."""
    tokens = list(dict.fromkeys(tokenize(text)))
    content = [t for t in tokens if t not in STOPWORDS]
    return content or tokens


_SUFFIXES = ("ing", "ed", "es", "s")


def light_stem(token: str) -> str:
    """Very light stemming so "floods" matches "flood" and "rising" matches "ris"."""
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return token
