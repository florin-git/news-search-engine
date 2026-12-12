"""Time intent of a query, from simple word rules.

- recent: the user wants the newest coverage ("latest", "breaking", "today", ...);
- evergreen: background or explanations, where age matters little ("what is", "history of");
- neutral: everything else (most news queries: a mild preference for fresh articles).

Some recent cues also give an explicit window ("today" = last 24 h, "this week" = 7 days).
Rules are transparent and cheap; a learned classifier needs query logs we do not have.
"""

from dataclasses import dataclass
from typing import Literal

from newsengine.search.text import query_terms, tokenize

Level = Literal["recent", "neutral", "evergreen"]

# cue (one to three words) -> window in hours, or None for "recent, no hard window"
RECENT_CUES: dict[str, float | None] = {
    "latest": None,
    "recent": None,
    "recently": None,
    "breaking": None,
    "live": None,
    "update": None,
    "updates": None,
    "now": None,
    "currently": None,
    "today": 24.0,
    "tonight": 24.0,
    "last night": 24.0,
    "this morning": 24.0,
    "yesterday": 48.0,
    "past 24 hours": 24.0,
    "last 24 hours": 24.0,
    "this week": 168.0,
    "past week": 168.0,
    "last week": 168.0,
}
EVERGREEN_CUES = frozenset(
    {
        "what is",
        "what are",
        "how does",
        "how do",
        "how to",
        "history of",
        "explained",
        "explainer",
        "definition",
        "meaning of",
    }
)


@dataclass(frozen=True, slots=True)
class TimeIntent:
    level: Level
    window_h: float | None = None  # hard limit on article age, if the query states one
    cues: tuple[str, ...] = ()  # the words that decided it (for debugging and the API)


def detect_time_intent(text: str) -> TimeIntent:
    """Classify a query. Recent cues win over evergreen ones ("latest: what is X")."""
    tokens = tokenize(text)
    grams = [*tokens, *_ngrams(tokens, 2), *_ngrams(tokens, 3)]
    recent = [g for g in grams if g in RECENT_CUES]
    if recent:
        windows = [w for w in (RECENT_CUES[g] for g in recent) if w is not None]
        return TimeIntent("recent", max(windows) if windows else None, tuple(recent))
    evergreen = [g for g in grams if g in EVERGREEN_CUES]
    if evergreen:
        return TimeIntent("evergreen", cues=tuple(evergreen))
    return TimeIntent("neutral")


def topic_terms(text: str) -> list[str]:
    """Query terms without recent-time cues: "latest" says *when*, not *what*, and as a
    search word it matches any article that happens to contain it.
    Cues are kept if nothing else is left ("latest", "today")."""
    intent = detect_time_intent(text)
    cues = intent.cues if intent.level == "recent" else ()
    cue_tokens = {token for cue in cues for token in cue.split()}
    terms = query_terms(text)
    return [t for t in terms if t not in cue_tokens] or terms


def _ngrams(tokens: list[str], n: int) -> list[str]:
    return [" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)]
