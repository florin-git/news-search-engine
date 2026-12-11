"""Main-text extraction from article HTML."""

import warnings

with warnings.catch_warnings():
    # trafilatura's own downloader probes for optional SOCKS support at import time.
    # We fetch pages with httpx, so that warning is irrelevant here.
    warnings.simplefilter("ignore")
    import trafilatura


def extract_main_text(html: str, url: str | None = None) -> str:
    """Return the article's main text (no menus, ads or comments), or "" if none is found."""
    if not html.strip():
        return ""
    text = trafilatura.extract(
        html,
        url=url,
        include_comments=False,
        include_tables=False,
        favor_precision=True,
        deduplicate=True,
    )
    return text.strip() if text else ""
