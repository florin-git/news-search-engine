from datetime import UTC, datetime, timedelta, timezone

import pytest

from newsengine.models import FetchStatus, to_utc
from tests.factories import make_article


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        make_article(published_at=datetime(2026, 12, 10, 12, 0))


def test_published_at_is_converted_to_utc() -> None:
    paris = timezone(timedelta(hours=1))
    article = make_article(published_at=datetime(2026, 12, 10, 13, 0, tzinfo=paris))
    assert article.published_at == datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    assert article.published_at.tzinfo is UTC


def test_to_utc_keeps_the_same_instant() -> None:
    tokyo = timezone(timedelta(hours=9))
    value = datetime(2026, 1, 1, 9, 0, tzinfo=tokyo)
    assert to_utc(value) == value


@pytest.mark.parametrize("field", ["url", "title"])
def test_required_text_fields_must_not_be_empty(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        make_article(**{field: " " if field == "title" else ""})


def test_defaults() -> None:
    article = make_article()
    assert article.fetch_status is FetchStatus.PENDING
    assert article.body == ""
    assert article.id is None


def test_text_prefers_body_over_description() -> None:
    assert make_article(body="Full text.").text == "Full text."
    assert make_article(body="").text == "Heavy rain caused floods along the coast."
