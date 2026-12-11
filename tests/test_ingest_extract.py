from newsengine.config import Settings
from newsengine.ingest.extract import extract_main_text
from tests.factories import fixture_bytes


def test_extracts_article_paragraphs_without_boilerplate() -> None:
    html = fixture_bytes("pages/article.html").decode()
    text = extract_main_text(html, "https://news.example.com/world/floods")

    assert "forcing thousands of residents to leave their homes" in text
    assert "requested emergency funding" in text
    assert len(text) >= Settings().min_body_chars
    for boilerplate in ("Subscribe now", "Cookie settings", "Ten recipes for winter"):
        assert boilerplate not in text


def test_empty_html_gives_empty_string() -> None:
    assert extract_main_text("") == ""
    assert extract_main_text("   ") == ""


def test_page_without_article_stays_below_the_body_threshold() -> None:
    # trafilatura may return scraps (e.g. "Home"); the collector's min_body_chars
    # threshold is what turns such pages into FAILED fetches.
    text = extract_main_text("<html><body><nav>Home</nav><footer>(c)</footer></body></html>")
    assert len(text) < Settings().min_body_chars
