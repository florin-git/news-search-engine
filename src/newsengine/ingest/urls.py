"""URL normalization. The canonical URL is an article's identity, so it drives dedup."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query parameters that only track where a click came from. They never change the page.
TRACKING_PARAMS = frozenset(
    {
        "cmpid",
        "dclid",
        "fbclid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "msclkid",
        "ocid",
        "ref",
        "referrer",
        "smid",
        "smtyp",
        "traffic_source",
    }
)
TRACKING_PREFIXES = ("utm_", "at_", "ns_", "pk_", "mtm_")
DEFAULT_PORTS = {"http": 80, "https": 443}


def _is_tracking(param: str) -> bool:
    name = param.lower()
    return name in TRACKING_PARAMS or name.startswith(TRACKING_PREFIXES)


def canonicalize_url(url: str) -> str:
    """Return a normalized form of `url` for deduplication.

    Lowercases scheme and host, drops default ports, fragments and tracking parameters,
    and sorts the remaining query parameters. The scheme is kept as is (rewriting http to
    https could break links to sites without TLS).

    Raises ValueError for anything that is not an absolute http(s) URL.
    """
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS or not parts.hostname:
        raise ValueError(f"not an absolute http(s) URL: {url!r}")

    netloc = parts.hostname.lower()
    if parts.port is not None and parts.port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{parts.port}"

    params = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _is_tracking(k)
    ]
    query = urlencode(sorted(params))
    return urlunsplit((scheme, netloc, parts.path or "/", query, ""))


def source_of(url: str) -> str:
    """Publisher domain of a URL, without a leading `www.` (e.g. `bbc.co.uk`)."""
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")
