from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class Article:
    url: str
    title: str
    text: str
    description: str = ""

    def as_source(self) -> dict[str, str]:
        return {"title": self.title, "url": self.url, "description": self.description}


class CrawlError(RuntimeError):
    pass


def _markdown_text(markdown: Any) -> str:
    if isinstance(markdown, str):
        return markdown
    if isinstance(markdown, dict):
        for key in ("fit_markdown", "raw_markdown", "markdown_with_citations"):
            value = markdown.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def clean_text(raw: str, max_chars: int = 12000) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", raw)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:max_chars]


async def crawl_url(
    client: httpx.AsyncClient,
    base_url: str,
    url: str,
    token: str = "",
    timeout_seconds: int = 90,
) -> Article:
    payload = {
        "urls": [url],
        "browser_config": {"type": "BrowserConfig", "params": {"headless": True}},
        "crawler_config": {
            "type": "CrawlerRunConfig",
            "params": {
                "cache_mode": "bypass",
                "word_count_threshold": 40,
                "excluded_tags": ["nav", "footer", "aside", "script", "style"],
            },
        },
    }
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = await client.post(
            f"{base_url}/crawl",
            json=payload,
            headers=headers,
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
    except httpx.HTTPError as exc:
        raise CrawlError(f"Crawl4AI 抓取失败: {url}: {exc}") from exc
    except ValueError as exc:
        raise CrawlError(f"Crawl4AI 返回非 JSON: {url}") from exc

    results = body.get("results") or []
    if not results:
        raise CrawlError(f"Crawl4AI 无结果: {url}: {body.get('detail') or body}")
    result = results[0]
    if not result.get("success", True):
        raise CrawlError(f"页面抓取失败: {url}: {result.get('error_message')}")

    markdown = _markdown_text(result.get("markdown"))
    text = clean_text(markdown or result.get("cleaned_html") or result.get("html") or "")
    metadata = result.get("metadata") or {}
    title = (metadata.get("title") or result.get("title") or url).strip()
    description = (metadata.get("description") or "").strip()
    return Article(url=result.get("url") or url, title=title, text=text, description=description)


async def crawl_many(
    client: httpx.AsyncClient,
    base_url: str,
    urls: list[str],
    token: str = "",
    timeout_seconds: int = 90,
    limit: int = 8,
) -> list[Article]:
    articles: list[Article] = []
    for url in urls:
        if len(articles) >= limit:
            break
        try:
            article = await crawl_url(client, base_url, url, token, timeout_seconds)
        except CrawlError:
            continue
        if len(article.text) < 120:
            continue
        articles.append(article)
    return articles
