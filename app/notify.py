from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Any

import httpx


class NotifyError(RuntimeError):
    pass


@dataclass
class NotifyResult:
    channel: str
    ok: bool
    detail: str


def feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def truncate_utf8(text: str, limit: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[: max(0, limit - 20)].decode("utf-8", errors="ignore").rstrip() + "\n\n…（内容已截断）"


def _source_links(sources: list[dict[str, str]], limit: int = 8) -> str:
    lines = []
    for idx, source in enumerate(sources[:limit], start=1):
        title = (source.get("title") or source.get("url") or "").strip()
        url = source.get("url") or ""
        if url:
            lines.append(f"[{idx}] [{title[:60]}]({url})")
    return "\n".join(lines)


async def send_feishu(
    client: httpx.AsyncClient,
    webhook: str,
    secret: str,
    title: str,
    markdown: str,
    sources: list[dict[str, str]],
) -> NotifyResult:
    if not webhook:
        raise NotifyError("未配置飞书 webhook")
    content = f"{markdown}\n\n### 参考链接\n{_source_links(sources)}"
    content = truncate_utf8(content, 18000)
    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "blue",
                "title": {"tag": "plain_text", "content": title[:80]},
            },
            "elements": [{"tag": "markdown", "content": content}],
        },
    }
    if secret:
        timestamp = str(int(time.time()))
        payload["timestamp"] = timestamp
        payload["sign"] = feishu_sign(timestamp, secret)
    try:
        response = await client.post(webhook, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise NotifyError(f"飞书推送失败: {exc}") from exc
    except ValueError as exc:
        raise NotifyError("飞书返回非 JSON") from exc
    code = data.get("code", data.get("StatusCode", 0))
    if code not in (0, "0", None):
        raise NotifyError(f"飞书返回错误 {code}: {data.get('msg') or data.get('StatusMessage')}")
    return NotifyResult("feishu", True, "ok")


async def send_wecom(
    client: httpx.AsyncClient,
    webhook: str,
    title: str,
    markdown: str,
    sources: list[dict[str, str]],
) -> NotifyResult:
    if not webhook:
        raise NotifyError("未配置企业微信 webhook")
    body = f"## {title}\n\n{markdown}\n\n### 参考链接\n{_source_links(sources)}"
    payload = {"msgtype": "markdown", "markdown": {"content": truncate_utf8(body, 4000)}}
    try:
        response = await client.post(webhook, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise NotifyError(f"企业微信推送失败: {exc}") from exc
    except ValueError as exc:
        raise NotifyError("企业微信返回非 JSON") from exc
    if data.get("errcode") != 0:
        raise NotifyError(f"企业微信返回错误 {data.get('errcode')}: {data.get('errmsg')}")
    return NotifyResult("wecom", True, "ok")


async def send_test(client: httpx.AsyncClient, channel: str, webhook: str, secret: str = "") -> NotifyResult:
    markdown = "## 连接测试成功\n\n这是一条来自 **News Digger** 的测试消息。"
    if channel == "feishu":
        return await send_feishu(client, webhook, secret, "News Digger 测试", markdown, [])
    if channel == "wecom":
        return await send_wecom(client, webhook, "News Digger 测试", markdown, [])
    raise NotifyError(f"不支持的渠道: {channel}")
