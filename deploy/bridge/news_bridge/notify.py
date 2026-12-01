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
    content = markdown
    links = _link_lines(sources)
    if links and "### 证据来源" not in content:
        content = f"{content}\n\n### 证据来源\n{links}"
    content = truncate_utf8(content, max_bytes)
    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True, "enable_forward": True},
            "header": {
                "template": "blue",
                "title": {"tag": "plain_text", "content": title[:80]},
            },
            "elements": [{"tag": "markdown", "content": content}],
        },
    }
    if secret:
        ts = timestamp or str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = feishu_sign(ts, secret)
    return payload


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
    payload = build_feishu_payload(title, markdown, sources, secret=secret)
    try:
        response = await client.post(webhook, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise NotifyError(f"Feishu push failed: {exc}") from exc
    except ValueError as exc:
        raise NotifyError("Feishu returned non-JSON") from exc
    code = data.get("code", data.get("StatusCode", 0))
    if code not in (0, "0", None):
        message = data.get("msg") or data.get("StatusMessage") or data
        raise NotifyError(f"Feishu error {code}: {message}")
    return DeliveryResult("feishu", True, "ok")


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
