from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from typing import Any


_active_topic: str = ""
_active_sources: list[dict[str, Any]] = []
_sources_lock = asyncio.Lock()


def set_active_sources(topic_slug: str, sources: list[dict[str, Any]]) -> None:
    global _active_topic, _active_sources
    _active_topic = topic_slug
    _active_sources = list(sources)


def clear_active_sources() -> None:
    global _active_topic, _active_sources
    _active_topic = ""
    _active_sources = []


def _terms(query: str) -> set[str]:
    lowered = query.lower()
    latin = re.findall(r"[a-z0-9][a-z0-9.+-]{1,}", lowered)
    chinese_runs = re.findall(r"[\u4e00-\u9fff]{2,}", lowered)
    bigrams: list[str] = []
    for run in chinese_runs:
        bigrams.extend(run[index : index + 2] for index in range(max(1, len(run) - 1)))
    return set(latin + bigrams)


def score_source(query: str, source: dict[str, Any]) -> float:
    terms = _terms(query)
    if not terms:
        return 0.0
    title = str(source.get("title") or "").lower()
    text = str(source.get("text") or "").lower()
    score = 0.0
    for term in terms:
        if term in title:
            score += 4.0
        score += min(text.count(term), 6) * 0.5
    return score


def rank_sources(query: str, sources: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    ranked = sorted(sources, key=lambda item: score_source(query, item), reverse=True)
    scored = [item for item in ranked if score_source(query, item) > 0] or ranked
    selected: list[dict[str, Any]] = []
    seen_domains: set[str] = set()
    for source in scored:
        domain = str(source.get("domain") or "")
        if domain and domain in seen_domains:
            continue
        selected.append(source)
        seen_domains.add(domain)
        if len(selected) >= limit:
            break
    for source in scored:
        if len(selected) >= limit:
            break
        if source not in selected:
            selected.append(source)
    return selected


def to_custom_retriever_payload(
    query: str,
    sources: list[dict[str, Any]],
    *,
    limit: int = 8,
    max_chars: int = 12000,
) -> list[dict[str, str]]:
    payload: list[dict[str, str]] = []
    for source in rank_sources(query, sources, limit=limit):
        text = str(source.get("text") or "").strip()
        if not text:
            continue
        if len(text) > max_chars:
            text = text[:max_chars]
        payload.append(
            {
                "url": str(source.get("url") or ""),
                "raw_content": f"标题：{source.get('title', '')}\n来源：{source.get('domain', '')}\n发布时间：{source.get('published_at') or '未知'}\n\n{text}",
            }
        )
    return payload


def active_sources(topic_slug: str | None = None) -> list[dict[str, Any]]:
    if topic_slug and topic_slug != _active_topic:
        return []
    return list(_active_sources)


@asynccontextmanager
async def use_sources(topic_slug: str, sources: list[dict[str, Any]]):
    async with _sources_lock:
        set_active_sources(topic_slug, sources)
        try:
            yield
        finally:
            clear_active_sources()
