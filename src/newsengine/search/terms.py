"""What a query asks for, as search terms.

Three rules on top of tokenizing:
- Time cues ("latest", "today") and filler words ("news", "situation") say *when* or
  nothing at all, not *what*: they are not search terms (kept if nothing else is left).
- Country and organization acronyms written in capitals ("US", "U.S.", "UK", "EU", "UN")
  are one term with several forms: "US" matches "U.S.", "United States", "American"...
  Lowercase "us" stays a stopword: it is far more often the pronoun.
- Adjacent query words also form a phrase ("green card"), so articles containing the
  phrase rank above articles that merely contain both words.
"""

import re
from dataclasses import dataclass
from itertools import pairwise

from newsengine.search.text import STOPWORDS, query_terms, tokenize
from newsengine.search.time_intent import detect_time_intent

# Words that rarely tell what a news query is about. "news" is in almost every
# "<topic> news" query and would otherwise have to appear in the article.
FILLER_WORDS = frozenset({"news", "situation", "info", "information", "article", "articles"})

# Acronym (capitals, dots removed) -> its forms, as FTS phrases. Any one form counts.
# "u s" is how the index tokenizes "U.S.". "us" also matches the pronoun: accepted, since
# outlets that write "US" without dots are otherwise missed.
ACRONYMS: dict[str, tuple[str, ...]] = {
    "US": ("us", "u s", "usa", "united states", "america", "american"),
    "USA": ("us", "u s", "usa", "united states", "america", "american"),
    "UK": ("uk", "u k", "united kingdom", "britain", "british"),
    "EU": ("eu", "european union"),
    "UN": ("un", "united nations"),
}
_SPLIT_RE = re.compile(r"[\s/\-]+")
_EDGE_PUNCTUATION = ",;:!?()[]\"'"


@dataclass(frozen=True, slots=True)
class SearchTerms:
    """Terms of a query. Each term is a tuple of alternative forms (FTS phrases); an
    article contains the term if it contains any form. `phrases` only boost ranking."""

    terms: tuple[tuple[str, ...], ...]
    phrases: tuple[str, ...] = ()

    def forms(self) -> list[str]:
        """Every form of every term, in order."""
        return [form for term in self.terms for form in term]


def topic_terms(text: str) -> list[str]:
    """Query words without stopwords, recent-time cues and filler words.

    "latest" says *when*, not *what*, and as a search word it matches any article that
    happens to contain it. Cues and fillers are kept if nothing else is left ("news").
    """
    intent = detect_time_intent(text)
    cues = intent.cues if intent.level == "recent" else ()
    dropped = {token for cue in cues for token in cue.split()} | FILLER_WORDS
    terms = query_terms(text)
    return [t for t in terms if t not in dropped] or terms


def search_terms(text: str) -> SearchTerms:
    """Parse a query into terms (acronyms expanded) and phrases to boost."""
    acronyms, words = _split_acronyms(text)
    plain = topic_terms(" ".join(words)) if _has_content(words) or not acronyms else []
    terms = [(word,) for word in plain] + [ACRONYMS[a] for a in dict.fromkeys(acronyms)]
    return SearchTerms(terms=tuple(terms), phrases=tuple(_phrases(text, set(plain))))


def _acronym(raw: str) -> str | None:
    """The ACRONYMS key a raw query word stands for, if any. It must be written in capitals
    ("US", "U.S.") or with dots ("u.s."), so the pronoun "us" is never one."""
    core = raw.strip(_EDGE_PUNCTUATION)
    key = core.replace(".", "").upper()
    return key if key in ACRONYMS and (core.isupper() or "." in core) else None


def _split_acronyms(text: str) -> tuple[list[str], list[str]]:
    """(acronyms found, the other raw words)."""
    acronyms, words = [], []
    for raw in _raw_words(text):
        key = _acronym(raw)
        if key is None:
            words.append(raw)
        else:
            acronyms.append(key)
    return acronyms, words


def _raw_words(text: str) -> list[str]:
    """Words as typed, split on spaces, hyphens and slashes ("EU-China" -> "EU", "China")."""
    return [w for w in _SPLIT_RE.split(text) if w]


def _has_content(words: list[str]) -> bool:
    return any(t not in STOPWORDS for t in tokenize(" ".join(words)))


def _phrases(text: str, plain: set[str]) -> list[str]:
    """Pairs of topic words adjacent in the query (no stopword or acronym between)."""
    # An acronym becomes "", which breaks adjacency: "green card US visa" has no "card visa".
    tokens = [tok for raw in _raw_words(text) for tok in ([""] if _acronym(raw) else tokenize(raw))]
    pairs = [f"{a} {b}" for a, b in pairwise(tokens) if a in plain and b in plain and a != b]
    return list(dict.fromkeys(pairs))
