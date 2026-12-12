from newsengine.search.snippets import ELLIPSIS, best_snippet

ARTICLE = (
    "The government announced a new budget on Monday. "
    "Spending on schools will rise by five percent. "
    "Heavy floods last month damaged roads in the north. "
    "Repairs to flooded roads will cost two billion. "
    "The opposition criticised the plan."
)


def test_picks_the_passage_with_most_query_terms() -> None:
    snippet = best_snippet(ARTICLE, "flood roads repair", max_chars=110)
    assert snippet.startswith(ELLIPSIS)
    assert "Heavy floods last month damaged roads" in snippet
    assert "Repairs to flooded roads" in snippet
    assert len(snippet) <= 110


def test_no_match_returns_the_lead() -> None:
    snippet = best_snippet(ARTICLE, "football", max_chars=120)
    assert snippet.startswith("The government announced a new budget")


def test_ties_prefer_the_earlier_passage() -> None:
    text = "Budget news first. Unrelated middle. Budget news again."
    assert best_snippet(text, "budget", max_chars=20) == "Budget news first."


def test_long_sentence_is_cut_at_a_word_boundary() -> None:
    text = "word " * 200
    snippet = best_snippet(text, "word", max_chars=50)
    assert len(snippet) <= 50
    assert snippet.endswith(ELLIPSIS)
    assert not snippet.removesuffix(ELLIPSIS).endswith(" ")


def test_whitespace_is_collapsed_and_empty_text_is_empty() -> None:
    assert best_snippet("  Line one.\n\n  Line   two. ", "two") == "Line one. Line two."
    assert best_snippet("", "anything") == ""


def test_space_before_punctuation_is_removed() -> None:
    text = "The first vaccine , Ervebo , was approved . It works ( mostly ) ."
    expected = "The first vaccine, Ervebo, was approved. It works ( mostly)."
    assert best_snippet(text, "vaccine") == expected


def test_time_cues_do_not_choose_the_passage() -> None:
    text = "The latest gadgets were shown. Floods hit the coast."
    assert best_snippet(text, "latest floods", max_chars=30) == "… Floods hit the coast."
