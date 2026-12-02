from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import Settings, Topic
from .crawler import crawl_urls
from .db import Database
from .draft import DraftError, draft_with_llm
from .evidence import build_evidence_bundle, write_snapshot
from .gptr import GptrError, build_task_prompt, generate_report
from .notify import push_report
from .retriever_api import use_sources
from .search import search_topic
from .verify import fallback_brief, render_verified_markdown, verify_report

logger = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    pass


def _title_for(topic: Topic, generated_at: datetime) -> str:
    local = generated_at
    return f"{topic.name}简报 · {local:%m-%d %H:%M}"


def _source_payload(articles: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "source_id": article.source_id,
            "url": article.url,
            "title": article.title,
            "domain": article.domain,
            "published_at": article.published_at,
            "fetched_at": article.fetched_at,
            "text": article.text,
        }
        for article in articles
    ]


def _report_title(markdown: str, topic: Topic, generated_at: datetime) -> str:
    for line in markdown.splitlines():
        cleaned = re.sub(r"^#+\s*", "", line).strip()
        if cleaned:
            return cleaned[:80]
    return _title_for(topic, generated_at)


async def run_topic(
    db: Database,
    settings: Settings,
    client: httpx.AsyncClient,
    topic: Topic,
    *,
    trigger: str = "manual",
    force_push: bool = False,
) -> dict[str, Any]:
    run_id = db.create_run(topic.slug, topic.name, trigger)
    snapshot_dir = settings.data_dir / "evidence" / topic.slug
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    try:
        search_outcome = await search_topic(
            client,
            settings.searxng_url,
            list(topic.queries),
            language=topic.language,
            limit=min(topic.max_results, settings.max_search_results),
            allow_domains=topic.domains,
            deny_domains=topic.exclude_domains,
            delay_seconds=settings.search_delay_seconds,
        )
        if not search_outcome.hits:
            message = "未检索到候选新闻"
            if search_outcome.errors:
                message += f"：{'；'.join(search_outcome.errors[:3])}"
            db.finish_run(run_id, status="empty", error=message)
            return {"status": "empty", "run_id": run_id, "message": message}

        crawl_batch = await crawl_urls(
            client,
            settings.crawl4ai_url,
            settings.crawl4ai_token,
            search_outcome.hits,
            topic_slug=topic.slug,
            language=topic.language,
            max_articles=min(topic.max_articles, settings.max_articles_per_run),
            window_hours=min(topic.lookback_hours, settings.article_window_hours),
            max_chars=settings.max_article_chars,
            min_chars=settings.min_article_chars,
            timeout_seconds=settings.crawl_timeout_seconds,
        )
        if not crawl_batch.articles:
            message = "检索到候选链接，但正文抓取全部失败"
            if crawl_batch.errors:
                message += f"：{'；'.join(crawl_batch.errors[:3])}"
            db.finish_run(run_id, status="crawl_failed", error=message)
            return {"status": "crawl_failed", "run_id": run_id, "message": message}

        for article in crawl_batch.articles:
            db.add_evidence(run_id, article.to_evidence(topic.slug))

        generated_at = datetime.now(ZoneInfo(settings.timezone))
        evidence = build_evidence_bundle(
            topic_slug=topic.slug,
            topic_name=topic.name,
            articles=crawl_batch.articles,
            generated_at=generated_at.isoformat(timespec="seconds"),
            window_hours=min(topic.lookback_hours, settings.article_window_hours),
        )
        snapshot_path = snapshot_dir / f"run-{run_id}.json"
        write_snapshot(snapshot_path, evidence)

        sources = _source_payload(crawl_batch.articles)
        dimensions = [{"name": dim.name, "keywords": list(dim.keywords)} for dim in topic.dimensions]
        task = build_task_prompt(
            topic_name=topic.name,
            dimensions=topic.dimension_names(),
            instructions=topic.instructions,
            sources=sources,
            generated_at=generated_at,
            timezone=settings.timezone,
            lookback_hours=min(topic.lookback_hours, settings.article_window_hours),
        )
        gptr_error = ""
        async with use_sources(topic.slug, sources):
            try:
                draft = await generate_report(
                    client,
                    settings.gptr_url,
                    task,
                    timeout_seconds=settings.gptr_timeout_seconds,
                )
            except GptrError as exc:
                logger.warning("GPT-Researcher failed for %s: %s", topic.slug, exc)
                gptr_error = str(exc)
                try:
                    draft = await draft_with_llm(
                        client,
                        settings,
                        topic_name=topic.name,
                        task=task,
                        sources=sources,
                    )
                    gptr_error = f"{gptr_error}（已改用 DeepSeek 直连起草）"
                except DraftError as draft_exc:
                    logger.warning("DeepSeek fallback draft failed for %s: %s", topic.slug, draft_exc)
                    gptr_error = f"{gptr_error}；DeepSeek 直连起草也失败：{draft_exc}"
                    draft = fallback_brief(topic.name, sources, gptr_error)

        verification = verify_report(
            draft,
            sources,
            dimensions=dimensions,
            min_independent_domains=settings.min_independent_domains,
        )
        if gptr_error:
            verification["warnings"].append(f"GPT-Researcher 调用失败，已输出降级版：{gptr_error}")
            verification["ok"] = False

        markdown = render_verified_markdown(
            draft,
            sources,
            verification,
            topic_name=topic.name,
            generated_at=generated_at.strftime("%Y-%m-%d %H:%M %Z"),
            min_independent_domains=settings.min_independent_domains,
        )
        title = _title_for(topic, generated_at)
        report_id = db.add_report(
            run_id=run_id,
            topic_slug=topic.slug,
            topic_name=topic.name,
            title=title,
            markdown=markdown,
            verification=verification,
            source_count=len(sources),
            domain_count=verification["independent_domains"],
            status="ready" if verification["ok"] else "ready_with_warnings",
        )

        channels = settings.configured_channels()
        if not channels:
            db.finish_run(run_id, status="ready_no_push", evidence_count=len(sources), report_id=report_id)
            return {
                "status": "ready_no_push",
                "run_id": run_id,
                "report_id": report_id,
                "verification": verification,
                "message": "没有配置推送渠道，报告已保存",
            }

        deliveries = await push_report(
            client,
            channels,
            feishu_webhook=settings.feishu_webhook,
            feishu_secret=settings.feishu_secret,
            wecom_webhook=settings.wecom_webhook,
            title=title,
            markdown=markdown,
            sources=sources,
        )
        for delivery in deliveries:
            db.add_delivery(report_id, delivery.channel, "sent" if delivery.ok else "failed", delivery.detail)
        if not any(delivery.ok for delivery in deliveries):
            detail = "；".join(f"{item.channel}: {item.detail}" for item in deliveries)
            db.finish_run(run_id, status="push_failed", evidence_count=len(sources), report_id=report_id, error=detail)
            return {
                "status": "push_failed",
                "run_id": run_id,
                "report_id": report_id,
                "verification": verification,
                "message": detail,
            }

        db.finish_run(run_id, status="sent", evidence_count=len(sources), report_id=report_id)
        return {
            "status": "sent",
            "run_id": run_id,
            "report_id": report_id,
            "verification": verification,
            "deliveries": [delivery.__dict__ for delivery in deliveries],
        }
    except Exception as exc:
        logger.exception("topic run failed: %s", topic.slug)
        db.finish_run(run_id, status="failed", error=str(exc)[:1000])
        raise
