import pytest

from newsengine.search.time_intent import TimeIntent, detect_time_intent, topic_terms


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Federal Reserve interest rates", TimeIntent("neutral")),
        ("latest news on Ukraine", TimeIntent("recent", None, ("latest",))),
        ("BREAKING: earthquake", TimeIntent("recent", None, ("breaking",))),
        ("what happened today in Paris", TimeIntent("recent", 24.0, ("today",))),
        ("markets this week", TimeIntent("recent", 168.0, ("this week",))),
        ("storm news past 24 hours", TimeIntent("recent", 24.0, ("past 24 hours",))),
        ("what is a government shutdown", TimeIntent("evergreen", cues=("what is",))),
        ("history of the euro", TimeIntent("evergreen", cues=("history of",))),
    ],
)
def test_detect_time_intent(query: str, expected: TimeIntent) -> None:
    assert detect_time_intent(query) == expected


def test_recent_wins_over_evergreen_and_the_widest_window_is_kept() -> None:
    assert detect_time_intent("latest: what is the plan").level == "recent"
    assert detect_time_intent("today and this week").window_h == 168.0


def test_cues_must_be_whole_words() -> None:
    assert detect_time_intent("Delivery of nowcasting models").level == "neutral"
    assert detect_time_intent("what islands").level == "neutral"


def test_topic_terms_drop_recent_cues() -> None:
    assert topic_terms("latest news on Ukraine") == ["news", "ukraine"]
    assert topic_terms("markets this week") == ["markets"]
    assert topic_terms("what happened today") == ["happened"]
    assert topic_terms("latest") == ["latest"]  # nothing else left: keep it
    assert topic_terms("history of the euro") == ["history", "euro"]  # evergreen cues stay
