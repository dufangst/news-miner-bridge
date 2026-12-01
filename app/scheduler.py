from __future__ import annotations

import logging
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import Settings
from .db import Database
from .pipeline import run_saved_topic

logger = logging.getLogger(__name__)


class TopicScheduler:
    def __init__(self, db: Database, settings: Settings, client: httpx.AsyncClient):
        self.db = db
        self.settings = settings
        self.client = client
        self.scheduler = AsyncIOScheduler(timezone=settings.timezone)

    def start(self) -> None:
        if not self.settings.scheduler_enabled:
            logger.info("调度器已禁用")
            return
        self.scheduler.start()
        self.sync_jobs()

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def sync_jobs(self) -> None:
        if not self.settings.scheduler_enabled:
            return
        desired: set[str] = set()
        for topic in self.db.list_topics(enabled_only=True):
            job_id = f"topic-{topic['id']}"
            desired.add(job_id)
            try:
                trigger = CronTrigger.from_crontab(topic["schedule"], timezone=self.settings.timezone)
            except ValueError:
                logger.warning("主题 %s 的 cron 表达式无效: %s", topic["name"], topic["schedule"])
                self.scheduler.remove_job(job_id) if self.scheduler.get_job(job_id) else None
                continue
            self.scheduler.add_job(
                self._run_job,
                trigger=trigger,
                id=job_id,
                name=topic["name"],
                args=[int(topic["id"])],
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=3600,
            )
        for job in self.scheduler.get_jobs():
            if job.id.startswith("topic-") and job.id not in desired:
                self.scheduler.remove_job(job.id)

    async def _run_job(self, topic_id: int) -> None:
        topic: dict[str, Any] | None = self.db.get_topic(topic_id)
        if not topic or not topic["enabled"]:
            return
        try:
            await run_saved_topic(self.db, self.settings, self.client, topic)
        except Exception:  # noqa: BLE001 - scheduler must keep running
            logger.exception("定时任务失败: %s", topic["name"])
