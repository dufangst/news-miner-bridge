from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import Topic

logger = logging.getLogger(__name__)


class TopicScheduler:
    def __init__(
        self,
        topics: list[Topic],
        runner: Callable[[Topic], Awaitable[None]],
        *,
        timezone: str,
        enabled: bool = True,
    ):
        self.topics = topics
        self.runner = runner
        self.timezone = timezone
        self.enabled = enabled
        self.lock = asyncio.Lock()
        self.scheduler = AsyncIOScheduler(timezone=timezone)
        self._registered = False

    async def _run_locked(self, topic: Topic) -> None:
        if self.lock.locked():
            logger.warning("skip %s: another topic run is active", topic.slug)
            return
        async with self.lock:
            try:
                await self.runner(topic)
            except Exception:
                logger.exception("scheduled run failed: %s", topic.slug)

    def start(self) -> None:
        if not self.enabled or self._registered:
            return
        for topic in self.topics:
            self.scheduler.add_job(
                self._run_locked,
                CronTrigger.from_crontab(topic.schedule, timezone=self.timezone),
                args=[topic],
                id=topic.slug,
                name=f"{topic.name} ({topic.schedule})",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=1800,
                replace_existing=True,
            )
        self.scheduler.start()
        self._registered = True
        logger.info("scheduler started with %d jobs", len(self.topics))

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def jobs(self) -> list[dict[str, str]]:
        if not self._registered:
            return []
        return [
            {
                "id": job.id,
                "name": str(job.name),
                "next_run": job.next_run_time.isoformat() if job.next_run_time else "",
            }
            for job in self.scheduler.get_jobs()
        ]
