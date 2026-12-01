from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable


def build_evidence_bundle(
    *,
    topic_slug: str,
    topic_name: str,
    articles: Iterable[Any],
    generated_at: str,
    window_hours: int,
) -> dict[str, Any]:
    sources = []
    for article in articles:
        sources.append(
            {
                "source_id": article.source_id,
                "url": article.url,
                "title": article.title,
                "domain": article.domain,
                "published_at": article.published_at,
                "fetched_at": article.fetched_at,
                "text": article.text,
            }
        )
    return {
        "topic_slug": topic_slug,
        "topic_name": topic_name,
        "generated_at": generated_at,
        "window_hours": window_hours,
        "sources": sources,
    }


def write_snapshot(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def compact_source_text(text: str, limit: int = 6000) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rsplit(" ", 1)[0] + " …"
