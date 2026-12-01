from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from .crawler import Article


class LLMError(RuntimeError):
    pass


@dataclass
class Brief:
    title: str
    summary: str
    markdown: str
    raw: str = ""


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


async def chat_completion(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    timeout_seconds: int = 180,
    temperature: float = 0.2,
    max_tokens: int = 8000,
) -> str:
    if not api_key:
        raise LLMError("未配置 DEEPSEEK_API_KEY")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    try:
        response = await client.post(
            _endpoint(base_url),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:1000]
        raise LLMError(f"DeepSeek HTTP {exc.response.status_code}: {detail}") from exc
    except httpx.HTTPError as exc:
        raise LLMError(f"DeepSeek 请求失败: {exc}") from exc
    except ValueError as exc:
        raise LLMError("DeepSeek 返回非 JSON") from exc

    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"DeepSeek 返回结构异常: {str(data)[:500]}") from exc


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型输出不是合法 JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise LLMError("模型输出 JSON 不是对象")
    return value


def _article_block(index: int, article: Article, max_chars: int = 5000) -> str:
    return (
        f"[{index}] 标题: {article.title}\n"
        f"链接: {article.url}\n"
        f"正文摘录:\n{article.text[:max_chars]}\n"
    )


async def synthesize_brief(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
    topic: str,
    articles: list[Article],
    timeout_seconds: int = 180,
) -> Brief:
    corpus = "\n---\n".join(_article_block(i + 1, a) for i, a in enumerate(articles))
    system = (
        "你是一名严谨的中文新闻主编。你只依据给定材料写作，不编造事实、数字、引语或链接。"
        "如果材料之间冲突，要明确标注分歧。输出必须是单个 JSON 对象，不要输出 JSON 以外的文字。"
    )
    user = f"""请围绕主题「{topic}」整理一份可直接推送到飞书/企业微信的中文新闻简报。

要求：
1. 只保留与该主题直接相关的内容，剔除广告、导航和无关段落。
2. 先给出一句话结论，再给出 3-6 条关键进展；每条尽量包含主体、动作、时间、影响。
3. 至少给出 2 个“值得继续关注”的观察点，区分事实与判断。
4. 每个事实性要点后用 [编号] 标注来源，编号必须来自下方材料。
5. 不要使用 Markdown 表格；不要输出一级标题以外的超长段落。
6. 全文控制在 1200-1800 个中文字符。

严格返回如下 JSON：
{{
  "title": "简报标题，20字以内",
  "summary": "一句话结论，80字以内",
  "markdown": "完整中文 Markdown 简报，包含 ## 今日要点、## 值得关注、## 来源"
}}

材料：
{corpus}
"""
    content = await chat_completion(
        client,
        base_url,
        api_key,
        model,
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        timeout_seconds=timeout_seconds,
    )
    data = _extract_json(content)
    title = str(data.get("title") or f"{topic} 新闻简报").strip()
    summary = str(data.get("summary") or "").strip()
    markdown = str(data.get("markdown") or "").strip()
    if not markdown:
        raise LLMError("模型未返回 markdown 字段")
    return Brief(title=title, summary=summary, markdown=markdown, raw=content)
