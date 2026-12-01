from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

import httpx
from Crypto.Cipher import AES
from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from .config import Settings, Topic
from .db import Database
from .notify import truncate_utf8
from .retriever_api import rank_sources, use_sources

logger = logging.getLogger(__name__)


class ChatError(RuntimeError):
    pass


@dataclass(frozen=True)
class ChatCommand:
    topic_slug: str
    question: str
    raw: str


TOPIC_ALIASES: dict[str, str] = {
    "黄金": "gold",
    "金价": "gold",
    "gold": "gold",
    "美股": "us-stocks",
    "美国股市": "us-stocks",
    "us": "us-stocks",
    "us-stocks": "us-stocks",
    "港股": "hk-stocks",
    "香港股市": "hk-stocks",
    "hk": "hk-stocks",
    "hk-stocks": "hk-stocks",
    "科技": "tech",
    "tech": "tech",
    "国际": "world",
    "国际新闻": "world",
    "world": "world",
}

FREE_TOPIC_SLUG = "general"
FREE_TOPIC_NAME = "综合"
_GENERIC_PREFIXES = ("今日", "今天", "最近", "近期", "有什么", "有哪些", "帮我看看", "帮我看")


def _free_command(text: str) -> ChatCommand | None:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    cleaned = re.sub(r"^(?:@\S+\s*)+", "", cleaned).strip()
    if not cleaned:
        return None
    question = re.sub(r"^(请|帮我|帮忙|能否|可以|给我)\s*", "", cleaned).strip()
    return ChatCommand(topic_slug=FREE_TOPIC_SLUG, question=question or cleaned, raw=text)


def parse_chat_command(text: str, topics: list[Topic]) -> ChatCommand | None:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    cleaned = re.sub(r"^(?:@\S+\s*)+", "", cleaned)
    if not cleaned:
        return None
    cleaned = re.sub(r"^(请|帮我|帮忙|能否|可以)\s*", "", cleaned)
    cleaned = re.sub(r"^(分析|整理|总结|说说|看看|解读)\s*", "", cleaned)
    for topic in topics:
        for alias in {topic.slug, topic.name}:
            if cleaned.startswith(alias):
                question = cleaned[len(alias) :].strip(" ：:，,。")
                return ChatCommand(topic_slug=topic.slug, question=question or f"{topic.name}最新情况", raw=text)
    for alias, slug in TOPIC_ALIASES.items():
        if cleaned.startswith(alias):
            question = cleaned[len(alias) :].strip(" ：:，,。")
            return ChatCommand(topic_slug=slug, question=question or f"{alias}最新情况", raw=text)
    return None


def _normalize(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[\s\u3000]+", "", text)
    return text


def _split_sentences(text: str) -> list[str]:
    pieces = re.split(r"(?<=[。！？!?])\s*|\n+", text)
    return [piece.strip() for piece in pieces if len(piece.strip()) >= 12]


def answer_from_evidence(
    command: ChatCommand,
    topic: Topic,
    evidence: list[dict[str, Any]],
    *,
    limit: int = 5,
) -> str:
    if not evidence:
        return f"「{topic.name}」当前没有可用的已抓取证据。可以发送“{topic.name}”触发一次最新分析，或稍后再试。"
    ranked = rank_sources(command.question, evidence, limit=limit)
    if not ranked:
        ranked = evidence[:limit]
    lines = [f"**{topic.name} · 证据摘要**", ""]
    terms = {term for term in re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9.+-]{2,}", command.question.lower())}
    for source in ranked:
        sentences = _split_sentences(str(source.get("text") or ""))
        chosen = sentences[0] if sentences else str(source.get("text") or "")[:160]
        if terms:
            matched = [sentence for sentence in sentences if any(_normalize(term) in _normalize(sentence) for term in terms)]
            if matched:
                chosen = matched[0]
        if len(chosen) > 220:
            chosen = chosen[:220].rstrip() + "…"
        published = str(source.get("published_at") or "时间未知")[:10]
        lines.append(f"- [{source.get('source_id')}] {chosen}（{source.get('domain')} · {published}）")
    lines.extend(
        [
            "",
            "> 以上为已抓取原文的摘录，不是模型推断。需要更完整的分析请发送“分析" + topic.name + " <问题>”，会基于同一批证据生成带引用的回答。",
        ]
    )
    return "\n".join(lines)


async def synthesize_chat_answer(
    client: httpx.AsyncClient,
    settings: Settings,
    command: ChatCommand,
    topic: Topic,
    evidence: list[dict[str, Any]],
) -> str:
    ranked = rank_sources(command.question, evidence, limit=6)
    if not ranked:
        return answer_from_evidence(command, topic, evidence)
    blocks = []
    for source in ranked:
        blocks.append(
            f"[{source.get('source_id')}] {source.get('title')} | {source.get('domain')} | "
            f"{source.get('published_at') or '时间未知'}\n{str(source.get('text') or '')[:3500]}"
        )
    prompt = f"""你是{topic.name}领域的新闻分析助手。请只基于下面的证据回答用户问题。

用户问题：{command.question}

规则：
1. 每个事实句末尾用 [Sxx] 标注来源。
2. 数字、日期、比例必须与原文一致；没有证据就写“现有证据未披露”。
3. 结论尽量有两个以上独立域名支撑；只有一个来源时标注“（单一来源）”。
4. 回答控制在 500 字以内，先给结论，再给证据要点。
5. 不要使用证据以外的知识。

证据：
{chr(10).join(blocks)}
"""
    try:
        answer = await call_chat_model(client, settings, prompt)
    except ChatError as exc:
        logger.warning("chat synthesis failed: %s", exc)
        return answer_from_evidence(command, topic, evidence)
    return _with_source_list(answer.strip(), ranked)


def _with_source_list(answer: str, sources: list[dict[str, Any]]) -> str:
    if not sources:
        return answer
    valid_ids = {str(source.get("source_id") or "") for source in sources}
    cited = set(re.findall(r"\[(S\d+)\]", answer))
    unknown = sorted(cited - valid_ids)
    lines = ["", "### 来源"]
    for source in sources:
        title = re.sub(r"[\[\]]", "", str(source.get("title") or ""))[:60] or "无标题"
        domain = source.get("domain") or ""
        published = str(source.get("published_at") or "")[:10]
        suffix = " · ".join(part for part in (domain, published) if part)
        lines.append(f"- [{source.get('source_id')}] {title}（{suffix}）")
        if source.get("url"):
            lines.append(f"  {source.get('url')}")
    result = answer + "\n" + "\n".join(lines)
    if unknown:
        result += "\n\n> 注意：回答引用了未在本次证据中的编号 " + "、".join(unknown) + "，请谨慎采信。"
    return result


async def call_chat_model(client: httpx.AsyncClient, settings: Settings, prompt: str) -> str:
    url = f"{settings.llm_base_url}/chat/completions"
    payload = {
        "model": settings.llm_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": settings.chat_max_tokens,
        "stream": False,
    }
    try:
        response = await client.post(
            url,
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json=payload,
            timeout=httpx.Timeout(180, connect=15),
        )
        response.raise_for_status()
        data = response.json()
    except httpx.TimeoutException as exc:
        raise ChatError("模型响应超时") from exc
    except httpx.HTTPStatusError as exc:
        raise ChatError(f"模型返回 HTTP {exc.response.status_code}: {exc.response.text[:200]}") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise ChatError(f"模型调用失败: {exc}") from exc
    try:
        choice = data["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ChatError(f"模型响应格式异常: {str(data)[:200]}") from exc
    if choice.get("finish_reason") == "length":
        raise ChatError("模型输出达到 token 上限被截断")
    if not str(content).strip():
        raise ChatError("模型返回空内容")
    return str(content)


def _chat_queries(question: str, topic: Topic | None) -> list[str]:
    base = question.strip()
    if not base:
        return []
    queries = [base]
    if topic is not None:
        for query in topic.queries[:2]:
            if query not in queries:
                queries.append(query)
    return queries[:3]


async def _fetch_fresh_evidence(
    client: httpx.AsyncClient,
    settings: Settings,
    db: Database,
    topic: Topic | None,
    question: str,
) -> tuple[list[dict[str, Any]], str]:
    from .crawler import crawl_urls
    from .search import search_topic

    queries = _chat_queries(question, topic)
    if not queries:
        return [], "问题为空"
    allow_domains = topic.domains if topic is not None else ()
    deny_domains = topic.exclude_domains if topic is not None else ()
    outcome = await search_topic(
        client,
        settings.searxng_url,
        queries,
        language=topic.language if topic is not None else "zh-CN",
        limit=min(8, settings.max_search_results),
        allow_domains=allow_domains,
        deny_domains=deny_domains,
        delay_seconds=min(settings.search_delay_seconds, 1.0),
    )
    if not outcome.hits:
        detail = "；".join(outcome.errors[:2]) if outcome.errors else "未检索到相关新闻"
        return [], detail
    batch = await crawl_urls(
        client,
        settings.crawl4ai_url,
        settings.crawl4ai_token,
        outcome.hits,
        topic_slug=topic.slug if topic is not None else FREE_TOPIC_SLUG,
        language=topic.language if topic is not None else "zh-CN",
        max_articles=min(5, settings.max_articles_per_run),
        window_hours=max(24, min(topic.lookback_hours if topic is not None else 72, 168)),
        max_chars=settings.max_article_chars,
        min_chars=settings.min_article_chars,
        timeout_seconds=settings.crawl_timeout_seconds,
    )
    if not batch.articles:
        detail = "；".join(batch.errors[:2]) if batch.errors else "正文抓取失败"
        return [], detail
    slug = topic.slug if topic is not None else FREE_TOPIC_SLUG
    name = topic.name if topic is not None else FREE_TOPIC_NAME
    run_id = db.create_run(slug, name, "chat")
    for article in batch.articles:
        db.add_evidence(run_id, article.to_evidence(slug))
    db.finish_run(run_id, status="ready_no_push", evidence_count=len(batch.articles))
    return [article.to_evidence(slug) for article in batch.articles], ""


async def get_feishu_tenant_token(client: httpx.AsyncClient, settings: Settings) -> str:
    response = await client.post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": settings.feishu_app_id, "app_secret": settings.feishu_app_secret},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0 or not payload.get("tenant_access_token"):
        raise ChatError(f"Feishu token error: {payload.get('msg') or payload}")
    return str(payload["tenant_access_token"])


async def reply_feishu(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    open_id: str,
    text: str,
    reply_to: str | None = None,
) -> None:
    token = await get_feishu_tenant_token(client, settings)
    content = json.dumps({"text": text}, ensure_ascii=False)
    if reply_to:
        url = f"https://open.feishu.cn/open-apis/im/v1/messages/{reply_to}/reply"
        payload = {"content": content, "msg_type": "text"}
    else:
        url = "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id"
        payload = {"receive_id": open_id, "content": content, "msg_type": "text"}
    response = await client.post(
        url,
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
        timeout=30,
    )
    response.raise_for_status()
    body = response.json()
    if body.get("code") != 0:
        raise ChatError(f"Feishu send error: {body.get('msg') or body}")


def decrypt_feishu_event(encrypt: str, encrypt_key: str) -> dict[str, Any]:
    raw = base64.b64decode(encrypt)
    key = hashlib.sha256(encrypt_key.encode()).digest()
    plain = AES.new(key, AES.MODE_CBC, raw[:16]).decrypt(raw[16:])
    padding = plain[-1]
    if padding < 1 or padding > 32:
        raise ChatError("invalid Feishu event padding")
    return json.loads(plain[:-padding].decode("utf-8"))


def verify_feishu_signature(
    timestamp: str,
    nonce: str,
    encrypt_key: str,
    body: bytes,
    signature: str,
) -> bool:
    digest = hashlib.sha256((timestamp + nonce + encrypt_key).encode() + body).hexdigest()
    return hmac.compare_digest(digest, signature or "")


def _verify_feishu_token(payload: dict[str, Any], verification_token: str) -> None:
    if not verification_token:
        return
    token = str((payload.get("header") or {}).get("token") or payload.get("token") or "")
    if not token or not hmac.compare_digest(token, verification_token):
        raise ChatError("invalid Feishu verification token")


def verify_feishu_url_verification(payload: dict[str, Any], verification_token: str) -> None:
    if payload.get("type") != "url_verification":
        raise ChatError("not a Feishu URL verification request")
    _verify_feishu_token(payload, verification_token)


def decode_feishu_callback(
    raw: bytes,
    *,
    timestamp: str = "",
    nonce: str = "",
    signature: str = "",
    verification_token: str = "",
    encrypt_key: str = "",
) -> dict[str, Any]:
    try:
        payload = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ChatError("invalid Feishu JSON") from exc
    if not isinstance(payload, dict):
        raise ChatError("invalid Feishu payload")

    if payload.get("encrypt"):
        if not encrypt_key:
            raise ChatError("Feishu event is encrypted but FEISHU_ENCRYPT_KEY is empty")
        try:
            payload = decrypt_feishu_event(str(payload["encrypt"]), encrypt_key)
        except (ValueError, TypeError, binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChatError("invalid encrypted Feishu event") from exc

    if payload.get("type") == "url_verification":
        verify_feishu_url_verification(payload, verification_token)
        return payload

    if encrypt_key:
        if not signature or not verify_feishu_signature(
            timestamp, nonce, encrypt_key, raw, signature
        ):
            raise ChatError("invalid Feishu signature")
    _verify_feishu_token(payload, verification_token)
    return payload


def parse_feishu_message(event: dict[str, Any]) -> tuple[str, str, str] | None:
    header = event.get("header") or {}
    if header.get("event_type") != "im.message.receive_v1":
        return None
    payload = event.get("event") or {}
    message = payload.get("message") or {}
    if message.get("message_type") != "text":
        return None
    try:
        content = json.loads(message.get("content") or "{}")
    except json.JSONDecodeError:
        return None
    text = str(content.get("text") or "").strip()
    sender = payload.get("sender") or {}
    open_id = str((sender.get("sender_id") or {}).get("open_id") or "")
    message_id = str(message.get("message_id") or "")
    if not text or not open_id:
        return None
    return text, open_id, message_id


def _pkcs7_pad(data: bytes, block_size: int = 32) -> bytes:
    padding = block_size - len(data) % block_size
    return data + bytes([padding]) * padding


def _pkcs7_unpad(data: bytes) -> bytes:
    padding = data[-1]
    if padding < 1 or padding > 32:
        raise ChatError("invalid WeCom padding")
    return data[:-padding]


def wecom_signature(token: str, timestamp: str, nonce: str, encrypt: str) -> str:
    parts = sorted([token, timestamp, nonce, encrypt])
    return hashlib.sha1("".join(parts).encode()).hexdigest()


def decrypt_wecom(encrypt: str, encoding_aes_key: str) -> str:
    key = base64.b64decode(encoding_aes_key + "=")
    if len(key) != 32:
        raise ChatError("WECOM_ENCODING_AES_KEY must decode to 32 bytes")
    cipher = AES.new(key, AES.MODE_CBC, key[:16])
    plain = _pkcs7_unpad(cipher.decrypt(base64.b64decode(encrypt)))
    if len(plain) < 20:
        raise ChatError("WeCom payload too short")
    content_length = struct.unpack("!I", plain[16:20])[0]
    return plain[20 : 20 + content_length].decode("utf-8")


def encrypt_wecom(text: str, corp_id: str, encoding_aes_key: str) -> str:
    key = base64.b64decode(encoding_aes_key + "=")
    raw = text.encode("utf-8")
    payload = (
        os.urandom(16)
        + struct.pack("!I", len(raw))
        + raw
        + corp_id.encode("utf-8")
    )
    cipher = AES.new(key, AES.MODE_CBC, key[:16])
    return base64.b64encode(cipher.encrypt(_pkcs7_pad(payload))).decode()


def parse_wecom_message(xml_text: str) -> tuple[str, str] | None:
    try:
        root = SafeET.fromstring(xml_text)
    except (ET.ParseError, DefusedXmlException):
        return None
    msg_type = (root.findtext("MsgType") or "").strip()
    if msg_type != "text":
        return None
    content = (root.findtext("Content") or "").strip()
    user = (root.findtext("FromUserName") or "").strip()
    if not content or not user:
        return None
    return content, user


async def get_wecom_access_token(client: httpx.AsyncClient, settings: Settings) -> str:
    response = await client.get(
        "https://qyapi.weixin.qq.com/cgi-bin/gettoken",
        params={"corpid": settings.wecom_corp_id, "corpsecret": settings.wecom_app_secret},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("errcode") != 0 or not payload.get("access_token"):
        raise ChatError(f"WeCom token error: {payload.get('errmsg') or payload}")
    return str(payload["access_token"])


async def reply_wecom(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    user_id: str,
    text: str,
) -> None:
    token = await get_wecom_access_token(client, settings)
    response = await client.post(
        "https://qyapi.weixin.qq.com/cgi-bin/message/send",
        params={"access_token": token},
        json={
            "touser": user_id,
            "msgtype": "markdown",
            "agentid": int(settings.wecom_agent_id),
            "markdown": {"content": truncate_utf8(text, 4000)},
        },
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("errcode") != 0:
        raise ChatError(f"WeCom send error: {payload.get('errmsg') or payload}")


async def handle_chat_text(
    client: httpx.AsyncClient,
    settings: Settings,
    db: Database,
    topics: list[Topic],
    *,
    text: str,
) -> str:
    command = parse_chat_command(text, topics)
    if command is None:
        command = _free_command(text)
    if command is None:
        return "请直接提问，例如“今日大事”或“黄金 美联储降息影响？”。"
    topic = next((item for item in topics if item.slug == command.topic_slug), None)
    if topic is None and command.topic_slug != FREE_TOPIC_SLUG:
        return "未知主题。"
    slug = topic.slug if topic is not None else FREE_TOPIC_SLUG
    evidence = db.latest_evidence(slug, hours=96, limit=40)
    if not evidence and topic is not None:
        evidence = db.latest_evidence(topic.slug, hours=24 * 30, limit=40)
    if not evidence:
        evidence, error = await _fetch_fresh_evidence(client, settings, db, topic, command.question)
        if not evidence:
            label = topic.name if topic is not None else FREE_TOPIC_NAME
            return f"「{label}」暂时没有抓到可用证据：{error}。请换个问法，或稍后再试。"
    if topic is None:
        topic = Topic(slug=FREE_TOPIC_SLUG, name=FREE_TOPIC_NAME, schedule="", queries=())
    return await synthesize_chat_answer(client, settings, command, topic, evidence)
