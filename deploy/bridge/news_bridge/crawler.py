from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any


import httpx
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from .search import SearchHit, domain_of, normalize_url


class CrawlError(RuntimeError):
    pass


@dataclass
class Article:
    source_id: str
    url: str
    normalized_url: str
    domain: str
    title: str
    text: str
    snippet: str = ""
    author: str = ""
    published_at: str | None = None
    fetched_at: str = ""
    language: str = ""
    status: str = "ok"
    status_code: int | None = None
    error: str = ""
    content_hash: str = ""
    raw_markdown: str = ""

    def to_evidence(self, topic_slug: str) -> dict[str, Any]:
        return {
            "topic_slug": topic_slug,
            "source_id": self.source_id,
            "url": self.url,
            "normalized_url": self.normalized_url,
            "domain": self.domain,
            "title": self.title,
            "author": self.author,
            "published_at": self.published_at,
            "fetched_at": self.fetched_at,
            "language": self.language,
            "text": self.text,
            "snippet": self.snippet,
            "content_hash": self.content_hash,
            "status": self.status,
            "status_code": self.status_code,
            "error": self.error,
        }


@dataclass
class CrawlBatch:
    articles: list[Article] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def clean_text(raw: str, max_chars: int = 14000) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", raw)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:max_chars]


def extract_markdown(result: dict[str, Any]) -> str:
    markdown = result.get("markdown")
    if isinstance(markdown, str):
        return markdown
    if isinstance(markdown, dict):
        for key in ("fit_markdown", "raw_markdown", "markdown_with_citations"):
            value = markdown.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def parse_published_at(metadata: dict[str, Any], html: str = "") -> str | None:
    candidates = [
        metadata.get("published_time"),
        metadata.get("article:published_time"),
        metadata.get("datePublished"),
        metadata.get("publishedDate"),
        metadata.get("date"),
    ]
    if html:
        soup = BeautifulSoup(html, "lxml")
        for attrs in (
            {"property": "article:published_time"},
            {"name": "article:published_time"},
            {"itemprop": "datePublished"},
            {"name": "date"},
        ):
            node = soup.find("meta", attrs=attrs)
            if node and node.get("content"):
                candidates.append(node["content"])
        time_node = soup.find("time")
        if time_node:
            candidates.append(time_node.get("datetime") or time_node.get_text(" ", strip=True))

    for value in candidates:
        if not value or not isinstance(value, str):
            continue
        try:
            parsed = date_parser.parse(value, fuzzy=True)
        except (ValueError, OverflowError, TypeError):
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
    return None


def within_window(published_at: str | None, window_hours: int) -> bool:
    if not published_at:
        return True
    try:
        parsed = datetime.fromisoformat(published_at)
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed >= datetime.now(timezone.utc) - timedelta(hours=window_hours)


def content_fingerprint(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _crawl_payload(urls: list[str]) -> dict[str, Any]:
    return {
        "urls": urls,
        "browser_config": {"type": "BrowserConfig", "params": {"headless": True}},
        "crawler_config": {
            "type": "CrawlerRunConfig",
            "params": {
                "cache_mode": "bypass",
                "word_count_threshold": 30,
                "excluded_tags": ["nav", "footer", "aside", "script", "style", "form"],
                "exclude_external_links": True,
            },
        },
    }


def parse_crawl_response(
    body: dict[str, Any],
    requested_url: str,
    *,
    source_id: str,
    language: str,
    max_chars: int,
    min_chars: int,
) -> Article:
    results = body.get("results") or []
    result = next((item for item in results if isinstance(item, dict)), None)
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    final_url = str(result.get("url") or requested_url) if result else requested_url
    normalized = normalize_url(final_url) or normalize_url(requested_url)
    domain = domain_of(final_url) or domain_of(requested_url)
    if result is None:
        raise CrawlError(f"Crawl4AI returned no results for {requested_url}")
    if not result.get("success", True):
        raise CrawlError(f"crawl failed for {requested_url}: {result.get('error_message') or 'unknown error'}")

    markdown = extract_markdown(result)
    html = str(result.get("html") or "")
    text = clean_text(markdown or result.get("cleaned_html") or html, max_chars=max_chars)
    if len(text) < min_chars:
        raise CrawlError(f"article text too short ({len(text)} chars) for {requested_url}")

    metadata = result.get("metadata") or {}
    title = re.sub(r"\s+", " ", str(metadata.get("title") or result.get("title") or requested_url)).strip()
    return Article(
        source_id=source_id,
        url=final_url,
        normalized_url=normalized,
        domain=domain,
        title=title,
        text=text,
        snippet=clean_text(str(metadata.get("description") or ""), max_chars=400),
        author=str(metadata.get("author") or "").strip(),
        published_at=parse_published_at(metadata, html),
        fetched_at=fetched_at,
        language=language,
        status="ok",
        status_code=int(result.get("status_code") or 200),
        content_hash=content_fingerprint(text),
        raw_markdown=markdown[:max_chars],
    )


async def crawl_urls(
    client: httpx.AsyncClient,
    base_url: str,
    token: str,
    hits: list[SearchHit],
    *,
    topic_slug: str,
    language: str,
    max_articles: int,
    window_hours: int,
    max_chars: int = 14000,
    min_chars: int = 400,
    timeout_seconds: int = 180,
    batch_size: int = 3,
) -> CrawlBatch:
    batch = CrawlBatch()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    selected: list[tuple[str, SearchHit]] = []
    seen: set[str] = set()
    for hit in hits:
        normalized = normalize_url(hit.url)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        selected.append((normalized, hit))
        if len(selected) >= max_articles * 2:
            break

    for offset in range(0, len(selected), max(1, batch_size)):
        if len(batch.articles) >= max_articles:
            break
        chunk = selected[offset : offset + max(1, batch_size)]
        urls = [item[0] for item in chunk]
        try:
            response = await client.post(
                f"{base_url}/crawl",
                json=_crawl_payload(urls),
                headers=headers,
                timeout=timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPError as exc:
            batch.errors.append(f"Crawl4AI request failed: {exc}")
            continue
        except ValueError:
            batch.errors.append("Crawl4AI returned non-JSON")
            continue

        results = body.get("results") or []
        by_url = {
            normalize_url(str(item.get("url") or "")): item
            for item in results
            if isinstance(item, dict)
        }
        for index, (normalized, hit) in enumerate(chunk):
            if len(batch.articles) >= max_articles:
                break
            result = by_url.get(normalized)
            if result is None and index < len(results) and isinstance(results[index], dict):
                result = results[index]
            if result is None:
                batch.errors.append(f"missing crawl result: {normalized}")
                continue
            try:
                article = parse_crawl_response(
                    {"results": [result]},
                    normalized,
                    source_id=f"S{len(batch.articles) + 1:02d}",
                    language=language,
                    max_chars=max_chars,
                    min_chars=min_chars,
                )
            except CrawlError as exc:
                batch.errors.append(str(exc))
                continue
            if not within_window(article.published_at, window_hours):
                batch.errors.append(f"out of window: {normalized}")
                continue
            if not article.snippet:
                article.snippet = hit.snippet[:400]
            batch.articles.append(article)

        if len(batch.articles) >= max_articles:
            break
        await asyncio.sleep(0.2)
    return batch
