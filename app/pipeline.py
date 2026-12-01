from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings
from .crawler import Article, crawl_many
from .db import Database
from .llm import LLMError, synthesize_brief
from .notify import NotifyError, send_feishu, send_wecom
from .search import SearchError, SearchHit, search_web

logger = logging.getLogger(__name__)

RUNNING_TOPICS: set[int] = set()


@dataclass
class ChannelConfig:
    feishu_webhook: str
    feishu_secret: str
    wecom_webhook: str


def load_channel_config(db: Database, settings: Settings) -> ChannelConfig:
    return ChannelConfig(
        feishu_webhook=db.get_setting("feishu_webhook") or settings.feishu_webhook,
        feishu_secret=db.get_setting("feishu_secret") or settings.feishu_secret,
        wecom_webhook=db.get_setting("wecom_webhook") or settings.wecom_webhook,
    )


def _fallback_articles(hits: list[SearchHit], limit: int) -> list[Article]:
    articles: list[Article] = []
    for hit in hits:
        if len(articles) >= limit:
            break
        if len(hit.snippet) < 40:
            continue
        articles.append(
            Article(
                url=hit.url,
                title=hit.title,
                text=f"{hit.snippet}\n\n（未能抓取全文，仅使用搜索摘要。）",
                description=hit.snippet,
            )
        )
    return articles


async def _push(
    client: httpx.AsyncClient,
    channel: str,
    channels: ChannelConfig,
    title: str,
    markdown: str,
    sources: list[dict[str, str]],
) -> list[str]:
    errors: list[str] = []
    targets: list[str] = []
    if channel in {"feishu", "both"}:
        targets.append("feishu")
    if channel in {"wecom", "both"}:
        targets.append("wecom")
    for target in targets:
        try:
            if target == "feishu":
                await send_feishu(client, channels.feishu_webhook, channels.feishu_secret, title, markdown, sources)
            else:
                await send_wecom(client, channels.wecom_webhook, title, markdown, sources)
        except NotifyError as exc:
            errors.append(str(exc))
    return errors


async def run_topic(
    db: Database,
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    topic_name: str,
    query: str,
    channel: str = "feishu",
    topic_id: int | None = None,
) -> int:
    if topic_id is not None:
        if topic_id in RUNNING_TOPICS:
            raise RuntimeError(f"主题「{topic_name}」正在执行中")
        RUNNING_TOPICS.add(topic_id)

    report_id = db.add_report(
        topic_id=topic_id,
        topic_name=topic_name,
        title=f"{topic_name} 新闻简报",
        summary="",
        sources=[],
        markdown="",
        status="running",
    )
    try:
        hits = await search_web(
            client,
            settings.searxng_url,
            query,
            limit=settings.max_search_results,
        )
        if not hits:
            raise SearchError("未检索到相关新闻，请调整主题关键词")

        articles = await crawl_many(
            client,
            settings.crawl4ai_url,
            [hit.url for hit in hits],
            token=settings.crawl4ai_token,
            timeout_seconds=settings.crawl_timeout_seconds,
            limit=settings.max_articles_per_run,
        )
        if not articles:
            logger.warning("Crawl4AI 未抓到正文，回退到搜索摘要: %s", topic_name)
            articles = _fallback_articles(hits, settings.max_articles_per_run)
        if not articles:
            raise SearchError("检索结果没有可用正文，请稍后重试")

        brief = await synthesize_brief(
            client,
            settings.deepseek_base_url,
            settings.deepseek_api_key,
            settings.deepseek_model,
            topic_name,
            articles,
            timeout_seconds=settings.llm_timeout_seconds,
        )
        sources = [article.as_source() for article in articles]
        db.update_report(
            report_id,
            title=brief.title,
            summary=brief.summary,
            sources=sources,
            markdown=brief.markdown,
            status="ready",
        )

        if channel == "none":
            return report_id

        channels = load_channel_config(db, settings)
        errors = await _push(client, channel, channels, brief.title, brief.markdown, sources)
        if errors:
            db.update_report(report_id, status="push_failed", error="；".join(errors))
        else:
            db.update_report(report_id, status="sent", error="")
        return report_id
    except (SearchError, LLMError, RuntimeError) as exc:
        logger.exception("主题执行失败: %s", topic_name)
        db.update_report(report_id, status="failed", error=str(exc))
        raise
    except asyncio.CancelledError:
        db.update_report(report_id, status="failed", error="任务被取消")
        raise
    except Exception as exc:  # noqa: BLE001 - persist unexpected failures for the UI
        logger.exception("主题执行出现未预期错误: %s", topic_name)
        db.update_report(report_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if topic_id is not None:
            RUNNING_TOPICS.discard(topic_id)


async def run_saved_topic(
    db: Database,
    settings: Settings,
    client: httpx.AsyncClient,
    topic: dict[str, Any],
) -> int:
    return await run_topic(
        db,
        settings,
        client,
        topic_name=topic["name"],
        query=topic["query"],
        channel=topic["channel"],
        topic_id=int(topic["id"]),
    )
