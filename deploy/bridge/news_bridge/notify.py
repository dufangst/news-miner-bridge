from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx


class NotifyError(RuntimeError):
    pass


@dataclass(frozen=True)
class DeliveryResult:
    channel: str
    ok: bool
    detail: str


def feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def truncate_utf8(text: str, limit: int, suffix: str = "\n\n…（内容已截断）") -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    suffix_bytes = suffix.encode("utf-8")
    budget = max(0, limit - len(suffix_bytes))
    truncated = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
    return truncated + suffix


def _split_units(text: str, limit: int) -> list[tuple[str, str]]:
    """Break markdown into atomic units with the separator that preceded each."""
    units: list[tuple[str, str]] = []

    def hard_split(piece: str) -> list[str]:
        remaining = piece
        parts: list[str] = []
        while remaining:
            encoded = remaining.encode("utf-8")
            if len(encoded) <= limit:
                parts.append(remaining)
                break
            cut = limit
            while cut > 0:
                try:
                    head = encoded[:cut].decode("utf-8")
                except UnicodeDecodeError:
                    cut -= 1
                    continue
                break
            if cut <= 0:
                break
            parts.append(head)
            remaining = remaining[len(head):]
        return parts

    def add(piece: str, sep: str) -> None:
        piece = piece.strip()
        if not piece:
            return
        if len(piece.encode("utf-8")) <= limit:
            units.append((piece, sep))
            return
        for index, part in enumerate(hard_split(piece)):
            part = part.strip()
            if part:
                units.append((part, sep if index == 0 else ""))

    for paragraph in re.split(r"\n{2,}", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph.encode("utf-8")) <= limit:
            units.append((paragraph, "\n\n"))
            continue
        for line in paragraph.splitlines():
            add(line, "\n")
    return units


def split_utf8(text: str, limit: int) -> list[str]:
    """Split markdown into chunks of at most ``limit`` UTF-8 bytes.

    Prefers paragraph boundaries, then line boundaries, and only falls back to
    hard byte cuts when a single line is too large. Every non-whitespace
    character of the input is preserved exactly once.
    """
    if limit <= 0:
        raise ValueError("limit must be positive")
    text = text.strip()
    if not text:
        return []
    if len(text.encode("utf-8")) <= limit:
        return [text]

    chunks: list[str] = []
    current = ""
    for piece, sep in _split_units(text, limit):
        candidate = f"{current}{sep}{piece}" if current else piece
        if len(candidate.encode("utf-8")) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        current = piece
    if current:
        chunks.append(current)
    return chunks


def build_feishu_payloads(
    title: str,
    markdown: str,
    sources: list[dict[str, Any]],
    *,
    secret: str = "",
    timestamp: str | None = None,
    max_bytes: int = 18000,
) -> list[dict[str, Any]]:
    content = markdown.strip()
    links = _link_lines(sources)
    if links and "### 证据来源" not in content:
        content = f"{content}\n\n### 证据来源\n{links}"
    chunks = split_utf8(content, max_bytes)
    if not chunks:
        chunks = [""]
    payloads: list[dict[str, Any]] = []
    total = len(chunks)
    for index, chunk in enumerate(chunks, start=1):
        part_title = title[:80] if total == 1 else f"{title[:60]}（{index}/{total}）"
        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True, "enable_forward": True},
                "header": {
                    "template": "blue",
                    "title": {"tag": "plain_text", "content": part_title},
                },
                "elements": [{"tag": "markdown", "content": chunk}],
            },
        }
        if secret:
            ts = timestamp or str(int(time.time()))
            payload["timestamp"] = ts
            payload["sign"] = feishu_sign(ts, secret)
        payloads.append(payload)
    return payloads


def _link_lines(sources: list[dict[str, Any]], limit: int = 8) -> str:
    lines = []
    for source in sources[:limit]:
        title = re.sub(r"[\[\]]", "", source.get("title") or source.get("url") or "")[:70]
        lines.append(f"- [{source.get('source_id', '')}] [{title}]({source.get('url', '')})")
    return "\n".join(lines)


def build_feishu_payload(
    title: str,
    markdown: str,
    sources: list[dict[str, Any]],
    *,
    secret: str = "",
    timestamp: str | None = None,
    max_bytes: int = 18000,
) -> dict[str, Any]:
    return build_feishu_payloads(
        title,
        markdown,
        sources,
        secret=secret,
        timestamp=timestamp,
        max_bytes=max_bytes,
    )[0]


def build_wecom_payload(
    title: str,
    markdown: str,
    sources: list[dict[str, Any]],
    *,
    max_bytes: int = 4000,
) -> dict[str, Any]:
    links = _link_lines(sources)
    content = f"## {title}\n\n{markdown}"
    if links and "### 证据来源" not in content:
        content = f"{content}\n\n### 证据来源\n{links}"
    content = truncate_utf8(content, max_bytes)
    return {"msgtype": "markdown", "markdown": {"content": content}}


async def send_feishu(
    client: httpx.AsyncClient,
    webhook: str,
    title: str,
    markdown: str,
    sources: list[dict[str, Any]],
    *,
    secret: str = "",
) -> DeliveryResult:
    if not webhook:
        raise NotifyError("FEISHU_WEBHOOK is empty")
    payloads = build_feishu_payloads(title, markdown, sources, secret=secret)
    for index, payload in enumerate(payloads, start=1):
        try:
            response = await client.post(webhook, json=payload, timeout=30)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            raise NotifyError(f"Feishu push failed at part {index}/{len(payloads)}: {exc}") from exc
        except ValueError as exc:
            raise NotifyError("Feishu returned non-JSON") from exc
        code = data.get("code", data.get("StatusCode", 0))
        if code not in (0, "0", None):
            message = data.get("msg") or data.get("StatusMessage") or data
            raise NotifyError(f"Feishu error {code}: {message}")
    detail = "ok" if len(payloads) == 1 else f"ok ({len(payloads)} cards)"
    return DeliveryResult("feishu", True, detail)


async def send_wecom(
    client: httpx.AsyncClient,
    webhook: str,
    title: str,
    markdown: str,
    sources: list[dict[str, Any]],
) -> DeliveryResult:
    if not webhook:
        raise NotifyError("WECOM_WEBHOOK is empty")
    payload = build_wecom_payload(title, markdown, sources)
    try:
        response = await client.post(webhook, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise NotifyError(f"WeCom push failed: {exc}") from exc
    except ValueError as exc:
        raise NotifyError("WeCom returned non-JSON") from exc
    if data.get("errcode") != 0:
        raise NotifyError(f"WeCom error {data.get('errcode')}: {data.get('errmsg')}")
    return DeliveryResult("wecom", True, "ok")


async def push_report(
    client: httpx.AsyncClient,
    channels: list[str],
    *,
    feishu_webhook: str,
    feishu_secret: str,
    wecom_webhook: str,
    title: str,
    markdown: str,
    sources: list[dict[str, Any]],
) -> list[DeliveryResult]:
    results: list[DeliveryResult] = []
    for channel in channels:
        try:
            if channel == "feishu":
                results.append(
                    await send_feishu(
                        client,
                        feishu_webhook,
                        title,
                        markdown,
                        sources,
                        secret=feishu_secret,
                    )
                )
            elif channel == "wecom":
                results.append(await send_wecom(client, wecom_webhook, title, markdown, sources))
            else:
                raise NotifyError(f"unknown channel: {channel}")
        except NotifyError as exc:
            results.append(DeliveryResult(channel, False, str(exc)))
    return results
