import pytest

from newsengine.search.terms import ACRONYMS, SearchTerms, search_terms, topic_terms

US = ACRONYMS["US"]


def test_topic_terms_drop_recent_cues_and_fillers() -> None:
    assert topic_terms("latest news on Ukraine") == ["ukraine"]
    assert topic_terms("markets this week") == ["markets"]
    assert topic_terms("what happened today") == ["happened"]
    assert topic_terms("green card situation") == ["green", "card"]
    assert topic_terms("latest") == ["latest"]  # nothing else left: keep it
    assert topic_terms("news") == ["news"]
    assert topic_terms("history of the euro") == ["history", "euro"]  # evergreen cues stay


@pytest.mark.parametrize("written", ["US", "U.S.", "U.S", "u.s.", "USA", "(US)", "US,"])
def test_us_in_capitals_or_with_dots_is_one_term_with_its_forms(written: str) -> None:
    assert search_terms(f"{written} election") == SearchTerms(terms=(("election",), US))


def test_lowercase_us_is_the_pronoun() -> None:
    assert search_terms("tell us about elections").terms == (("tell",), ("elections",))


def test_other_acronyms_and_hyphens() -> None:
    assert search_terms("EU-China trade").terms == (
        ("china",),
        ("trade",),
        ("eu", "european union"),
    )
    assert ("uk", "u k", "united kingdom", "britain", "british") in search_terms("UK").terms
    assert search_terms("the UN").terms == (ACRONYMS["UN"],)  # no stopword fallback


def test_phrases_are_adjacent_topic_words() -> None:
    assert search_terms("green card situation in the US").phrases == ("green card",)
    assert search_terms("tariffs on China").phrases == ()  # a stopword in between
    assert search_terms("green card US visa").phrases == ("green card",)  # acronym breaks it
    assert search_terms("rain rain").phrases == ()


def test_forms_list_every_alternative() -> None:
    assert search_terms("US jobs").forms() == ["jobs", *US]
    assert search_terms("").terms == ()
