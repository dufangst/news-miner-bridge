from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str = field(default_factory=lambda: _env("APP_NAME", "News Digger"))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "/data")))
    timezone: str = field(default_factory=lambda: _env("TZ", "Asia/Shanghai"))

    deepseek_api_key: str = field(default_factory=lambda: _env("DEEPSEEK_API_KEY"))
    deepseek_base_url: str = field(
        default_factory=lambda: _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    )
    deepseek_model: str = field(default_factory=lambda: _env("DEEPSEEK_MODEL", "deepseek-flash"))
    llm_timeout_seconds: int = field(default_factory=lambda: _env_int("LLM_TIMEOUT_SECONDS", 180))

    searxng_url: str = field(default_factory=lambda: _env("SEARXNG_URL", "http://searxng:8080").rstrip("/"))
    crawl4ai_url: str = field(
        default_factory=lambda: _env("CRAWL4AI_URL", "http://crawl4ai:11235").rstrip("/")
    )
    crawl4ai_token: str = field(default_factory=lambda: _env("CRAWL4AI_API_TOKEN"))
    crawl_timeout_seconds: int = field(default_factory=lambda: _env_int("CRAWL_TIMEOUT_SECONDS", 90))

    scheduler_enabled: bool = field(
        default_factory=lambda: _env("SCHEDULER_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
    )
    admin_token: str = field(default_factory=lambda: _env("ADMIN_TOKEN"))
    max_articles_per_run: int = field(default_factory=lambda: _env_int("MAX_ARTICLES_PER_RUN", 8))
    max_search_results: int = field(default_factory=lambda: _env_int("MAX_SEARCH_RESULTS", 12))

    feishu_webhook: str = field(default_factory=lambda: _env("FEISHU_WEBHOOK"))
    feishu_secret: str = field(default_factory=lambda: _env("FEISHU_SECRET"))
    wecom_webhook: str = field(default_factory=lambda: _env("WECOM_WEBHOOK"))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "news.db"


settings = Settings()
