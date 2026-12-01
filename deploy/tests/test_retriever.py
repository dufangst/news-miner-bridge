from __future__ import annotations

from news_bridge.retriever_api import to_custom_retriever_payload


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
