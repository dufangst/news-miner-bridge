from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

import httpx


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str = ""
    engine: str = ""
    published: str = ""

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


class SearchError(RuntimeError):
    pass


async def search_web(
    client: httpx.AsyncClient,
    base_url: str,
    query: str,
    limit: int = 12,
    language: str = "zh-CN",
) -> list[SearchHit]:
    """Query a self-hosted SearXNG JSON API and return de-duplicated hits."""
    params = {
        "q": query,
        "format": "json",
        "language": language,
        "safesearch": "0",
        "time_range": "month",
    }
    try:
        response = await client.get(f"{base_url}/search", params=params, timeout=30)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise SearchError(f"SearXNG 检索失败: {exc}") from exc

    payload = response.json()
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in payload.get("results", []):
        url = (item.get("url") or "").strip()
        title = (item.get("title") or "").strip()
        if not url or not title or url in seen:
            continue
        seen.add(url)
        hits.append(
            SearchHit(
                title=title,
                url=url,
                snippet=(item.get("content") or "").strip(),
                engine=str(item.get("engine") or ""),
                published=str(item.get("publishedDate") or ""),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def build_query(topic_query: str, days: int = 7) -> str:
    return f"{topic_query} 最新 新闻 {days}天"
