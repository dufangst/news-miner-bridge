from __future__ import annotations

import logging
from typing import Any

import httpx

from .config import Settings

logger = logging.getLogger(__name__)


class DraftError(RuntimeError):
    pass


def _evidence_blocks(sources: list[dict[str, Any]], *, limit: int = 12, chars: int = 4000) -> str:
    blocks = []
    for source in sources[:limit]:
        text = str(source.get("text") or "").strip()
        blocks.append(
            f"[{source.get('source_id')}] {source.get('title')} | {source.get('domain')} | "
            f"{source.get('published_at') or '时间未知'}\n{text[:chars]}"
        )
    return "\n\n".join(blocks)


def build_draft_prompt(topic_name: str, task: str, sources: list[dict[str, Any]]) -> str:
    return f"""{task}

请直接输出可推送到群聊的 Markdown 简报。要求：
1. 只使用下面的证据原文，不要引入证据之外的事实。
2. 每个事实句末尾标注 [Sxx]，编号必须来自证据块。
3. 结论尽量引用两个以上独立域名；单一来源时标注“（单一来源）”。
4. 若某个维度没有足够新信息，写“本期无重要更新”。
5. 不要输出思考过程，不要写参考文献列表。

主题：{topic_name}

证据原文：
{_evidence_blocks(sources)}
"""


async def draft_with_llm(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    topic_name: str,
    task: str,
    sources: list[dict[str, Any]],
    max_tokens: int | None = None,
) -> str:
    prompt = build_draft_prompt(topic_name, task, sources)
    payload = {
        "model": settings.llm_model,
        "messages": [
            {"role": "system", "content": "你是严谨的中文财经/国际新闻编辑，只依据给定证据写作。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": max_tokens or settings.draft_max_tokens,
        "stream": False,
    }
    try:
        response = await client.post(
            f"{settings.llm_base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json=payload,
            timeout=httpx.Timeout(settings.draft_timeout_seconds, connect=15),
        )
        response.raise_for_status()
        data = response.json()
    except httpx.TimeoutException as exc:
        raise DraftError(f"DeepSeek 直连起草超时（{settings.draft_timeout_seconds}s）") from exc
    except httpx.HTTPStatusError as exc:
        raise DraftError(f"DeepSeek 直连起草 HTTP {exc.response.status_code}: {exc.response.text[:200]}") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise DraftError(f"DeepSeek 直连起草失败: {exc}") from exc

    try:
        choice = data["choices"][0]
        content = str(choice["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise DraftError(f"DeepSeek 响应格式异常: {str(data)[:200]}") from exc
    if not content:
        reason = choice.get("finish_reason") or "unknown"
        raise DraftError(f"DeepSeek 返回空内容（finish_reason={reason}）")
    if choice.get("finish_reason") == "length":
        logger.warning("DeepSeek draft hit max_tokens=%s", payload["max_tokens"])
    return content
