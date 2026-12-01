from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx


TRACKING_PREFIXES = ("utm_", "spm", "fbclid", "gclid", "yclid", "mc_cid", "mc_eid")


class SearchError(RuntimeError):
    pass


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str
    engine: str = ""
    published: str = ""


@dataclass
class SearchOutcome:
    hits: list[SearchHit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    host = parsed.hostname.lower() if parsed.hostname else ""
    if host.startswith("www."):
        host = host[4:]
    port = parsed.port
    if port and not ((parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    else:
        netloc = host
    path = re.sub(r"/+", "/", parsed.path or "/").rstrip("/") or "/"
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith(TRACKING_PREFIXES)
    ]
    query = urlencode(sorted(query_pairs))
    return urlunparse((parsed.scheme, netloc, path, "", query, ""))


def domain_of(url: str) -> str:
    try:
        return (urlparse(normalize_url(url)).hostname or "").lower()
    except ValueError:
        return ""


def domain_allowed(url: str, allow: Iterable[str], deny: Iterable[str]) -> bool:
    host = domain_of(url)
    if not host:
        return False
    allow_list = [item.lower().lstrip(".") for item in allow]
    deny_list = [item.lower().lstrip(".") for item in deny]
    if any(host == item or host.endswith("." + item) for item in deny_list):
        return False
    if not allow_list:
        return True
    return any(host == item or host.endswith("." + item) for item in allow_list)


def _parse_results(payload: object, limit: int) -> list[SearchHit]:
    if not isinstance(payload, dict):
        return []
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return []
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        url = normalize_url(str(item.get("url") or ""))
        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
        if not url or not title or url in seen:
            continue
        seen.add(url)
        hits.append(
            SearchHit(
                title=title,
                url=url,
                snippet=re.sub(r"\s+", " ", str(item.get("content") or "")).strip(),
                engine=str(item.get("engine") or ""),
                published=str(item.get("publishedDate") or item.get("published_date") or ""),
            )
        )
        if len(hits) >= limit:
            break
    return hits


async def search_once(
    client: httpx.AsyncClient,
    base_url: str,
    query: str,
    *,
    language: str = "zh-CN",
    limit: int = 16,
    time_range: str = "day",
) -> list[SearchHit]:
    params = {
        "q": query,
        "format": "json",
        "language": language,
        "safesearch": "0",
        "time_range": time_range,
    }
    try:
        response = await client.get(f"{base_url}/search", params=params, timeout=30)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as exc:
        raise SearchError(f"SearXNG request failed: {exc}") from exc
    except ValueError as exc:
        raise SearchError("SearXNG returned non-JSON (is search.formats json enabled?)") from exc
    return _parse_results(payload, limit)


async def search_topic(
    client: httpx.AsyncClient,
    base_url: str,
    queries: list[str],
    *,
    language: str = "zh-CN",
    limit: int = 16,
    allow_domains: Iterable[str] = (),
    deny_domains: Iterable[str] = (),
    delay_seconds: float = 0.6,
) -> SearchOutcome:
    outcome = SearchOutcome()
    seen: set[str] = set()
    for index, query in enumerate(queries):
        if index and delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        try:
            hits = await search_once(client, base_url, query, language=language, limit=limit)
        except SearchError as exc:
            outcome.errors.append(str(exc))
            continue
        for hit in hits:
            if hit.url in seen or not domain_allowed(hit.url, allow_domains, deny_domains):
                continue
            seen.add(hit.url)
            outcome.hits.append(hit)
            if len(outcome.hits) >= limit:
                return outcome
    return outcome
