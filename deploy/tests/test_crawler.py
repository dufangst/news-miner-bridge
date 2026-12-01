from __future__ import annotations

from news_bridge.crawler import CrawlError, parse_crawl_response, parse_published_at, within_window


def test_parse_crawl_response_prefers_fit_markdown() -> None:
    body = {
        "success": True,
        "results": [
            {
                "url": "https://www.reuters.com/markets/gold/",
                "success": True,
                "status_code": 200,
                "markdown": {"fit_markdown": "# Gold rises\n\nGold prices rose 1.2% on Friday. " * 20},
                "metadata": {
                    "title": "Gold rises",
                    "description": "Gold prices rose",
                    "published_time": "2026-11-30T08:00:00Z",
                },
            }
        ],
    }
    article = parse_crawl_response(
        body,
        "https://www.reuters.com/markets/gold/",
        source_id="S01",
        language="en-US",
        max_chars=14000,
        min_chars=40,
    )
    assert article.title == "Gold rises"
    assert "1.2%" in article.text
    assert article.published_at == "2026-11-30T08:00:00+00:00"
    assert article.content_hash


def test_parse_crawl_response_rejects_failed_result() -> None:
    body = {
        "results": [
            {
                "url": "https://example.com",
                "success": False,
                "error_message": "403 forbidden",
            }
        ]
    }
    try:
        parse_crawl_response(
            body,
            "https://example.com",
            source_id="S01",
            language="zh-CN",
            max_chars=14000,
            min_chars=40,
        )
    except CrawlError as exc:
        assert "403" in str(exc)
    else:
        raise AssertionError("expected CrawlError")


def test_parse_published_at_supports_meta_tag() -> None:
    html = '<html><head><meta property="article:published_time" content="2026-11-30T10:30:00+08:00"></head></html>'
    parsed = parse_published_at({}, html)
    assert parsed == "2026-11-30T02:30:00+00:00"


def test_missing_published_time_is_not_rejected() -> None:
    assert within_window(None, 36)
