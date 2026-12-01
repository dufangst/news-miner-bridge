from __future__ import annotations

from news_bridge.verify import render_verified_markdown, verify_report


SOURCES = [
    {
        "source_id": "S01",
        "url": "https://reuters.com/a",
        "title": "Gold rises",
        "domain": "reuters.com",
        "published_at": "2026-11-30T08:00:00+00:00",
        "text": "Gold prices rose 1.2% on Friday. The Fed kept rates unchanged. Analysts said demand remained strong.",
    },
    {
        "source_id": "S02",
        "url": "https://cnbc.com/b",
        "title": "Fed holds rates",
        "domain": "cnbc.com",
        "published_at": "2026-11-30T09:00:00+00:00",
        "text": "The Federal Reserve kept rates unchanged. Gold prices rose 1.2% on Friday according to market data.",
    },
]


def test_verify_accepts_grounded_report() -> None:
    markdown = "金价周五上涨 1.2% [S01]。美联储维持利率不变 [S01][S02]。"
    result = verify_report(markdown, SOURCES)
    assert result["citations"]["missing"] == []
    assert result["numbers"]["matched"] == result["numbers"]["total"] == 1
    assert result["independent_domains"] == 2
    assert result["ok"] is True


def test_verify_flags_fabricated_number_and_citation() -> None:
    markdown = "金价上涨 9.9% [S09]。"
    result = verify_report(markdown, SOURCES)
    assert result["ok"] is False
    assert "S09" in result["citations"]["missing"]
    assert result["numbers"]["matched"] == 0


def test_verify_flags_quote_not_in_source() -> None:
    markdown = '机构表示“金价将涨到一万美元” [S01]。'
    result = verify_report(markdown, SOURCES)
    assert result["quotes"]["matched"] == 0
    assert result["ok"] is False


def test_render_adds_verification_and_missing_dimension_note() -> None:
    markdown = "金价周五上涨 1.2% [S01][S02]。"
    verification = verify_report(
        markdown,
        SOURCES,
        dimensions=[
            {"name": "价格", "keywords": ["gold"]},
            {"name": "央行", "keywords": ["central bank buying"]},
        ],
    )
    rendered = render_verified_markdown(
        markdown,
        SOURCES,
        verification,
        topic_name="黄金",
        generated_at="2026-12-01 08:00 CST",
        min_independent_domains=2,
    )
    assert "自动核验" in rendered
    assert "价格：2 篇相关来源" in rendered
    assert "央行：本期无重要更新" in rendered
    assert "https://reuters.com/a" in rendered
