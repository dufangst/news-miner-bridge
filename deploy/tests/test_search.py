from __future__ import annotations

from news_bridge.search import domain_allowed, normalize_url


def test_normalize_url_removes_tracking_and_fragment() -> None:
    url = "https://www.reuters.com/markets/gold/?utm_source=x&utm_medium=y#section"
    assert normalize_url(url) == "https://reuters.com/markets/gold"


def test_normalize_url_keeps_non_default_port() -> None:
    assert normalize_url("http://example.com:8080/a/") == "http://example.com:8080/a"


def test_normalize_url_keeps_article_query_but_removes_tracking() -> None:
    assert normalize_url("https://example.com/news?id=123&utm_source=x") == "https://example.com/news?id=123"


def test_domain_allowlist_supports_subdomains() -> None:
    assert domain_allowed("https://finance.yahoo.com/news/x", ["yahoo.com"], [])
    assert domain_allowed("https://hkexnews.hk/listedco/x", ["hkexnews.hk"], [])
    assert not domain_allowed("https://example.com/x", ["reuters.com"], [])
    assert not domain_allowed("https://reuters.com/x", ["reuters.com"], ["reuters.com"])
