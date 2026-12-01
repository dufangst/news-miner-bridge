from __future__ import annotations

from news_bridge.retriever_api import rank_sources, to_custom_retriever_payload


def test_custom_retriever_returns_url_and_raw_content() -> None:
    sources = [
        {
            "source_id": "S01",
            "url": "https://reuters.com/gold",
            "title": "Gold prices rise",
            "domain": "reuters.com",
            "published_at": "2026-11-30T08:00:00+00:00",
            "text": "Gold prices rose as the Fed held rates.",
        },
        {
            "source_id": "S02",
            "url": "https://example.com/tech",
            "title": "Chip launch",
            "domain": "example.com",
            "published_at": None,
            "text": "A new chip was launched.",
        },
    ]
    payload = to_custom_retriever_payload("gold Fed rates", sources, limit=1)
    assert len(payload) == 1
    assert payload[0]["url"] == "https://reuters.com/gold"
    assert len(payload[0]["raw_content"]) > 100


def test_rank_sources_prefers_distinct_domains() -> None:
    sources = [
        {
            "source_id": f"S0{index}",
            "url": f"https://hk01.com/{index}",
            "title": "黄金 黄金 黄金",
            "domain": "hk01.com",
            "text": "黄金 黄金 黄金 黄金",
        }
        for index in range(1, 5)
    ]
    sources.append(
        {
            "source_id": "S05",
            "url": "https://reuters.com/gold",
            "title": "Gold market",
            "domain": "reuters.com",
            "text": "Gold 黄金 market update",
        }
    )
    sources.append(
        {
            "source_id": "S06",
            "url": "https://bloomberg.com/gold",
            "title": "Gold outlook",
            "domain": "bloomberg.com",
            "text": "Gold 黄金 outlook",
        }
    )
    ranked = rank_sources("黄金", sources, limit=3)
    domains = [item["domain"] for item in ranked]
    assert domains[0] == "hk01.com"
    assert "reuters.com" in domains
    assert len(set(domains)) == len(domains)
