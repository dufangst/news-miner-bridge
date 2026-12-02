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


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.getenv(name)
    if raw is None:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


def _normalize_base_path(value: str) -> str:
    path = value.strip()
    if not path or path == "/":
        return ""
    return "/" + path.strip("/")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    topics_file: Path
    timezone: str

    searxng_url: str
    crawl4ai_url: str
    crawl4ai_token: str
    gptr_url: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str

    feishu_webhook: str
    feishu_secret: str
    wecom_webhook: str
    feishu_app_id: str
    feishu_app_secret: str
    feishu_verification_token: str
    feishu_encrypt_key: str
    wecom_corp_id: str
    wecom_agent_id: str
    wecom_app_secret: str
    wecom_callback_token: str
    wecom_encoding_aes_key: str
    push_channels: list[str]
    push_empty: bool

    admin_token: str
    scheduler_enabled: bool
    max_articles_per_run: int
    max_search_results: int
    article_window_hours: int
    min_independent_domains: int
    report_max_bytes: int

    crawl_timeout_seconds: int = 180
    gptr_timeout_seconds: int = 420
    http_timeout_seconds: int = 30
    max_article_chars: int = 14000
    min_article_chars: int = 400
    search_delay_seconds: float = 0.6
    dedupe_days: int = 30
    user_agent: str = "NewsMiner/0.1 (+self-hosted research)"
    public_base_path: str = ""
    chat_async_after_seconds: int = 20
    chat_max_tokens: int = 16000
    draft_max_tokens: int = 32000
    draft_timeout_seconds: int = 300

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(_env("DATA_DIR", "/data"))
        default_topics = Path(__file__).resolve().parents[1] / "topics.yaml"
        return cls(
            data_dir=data_dir,
            topics_file=Path(_env("TOPICS_FILE", str(default_topics))),
            timezone=_env("TZ", "Asia/Shanghai"),
            searxng_url=_env("SEARXNG_URL", "http://searxng:8080").rstrip("/"),
            crawl4ai_url=_env("CRAWL4AI_URL", "http://crawl4ai:11235").rstrip("/"),
            crawl4ai_token=_env("CRAWL4AI_API_TOKEN"),
            gptr_url=_env("GPTR_URL", "http://gpt-researcher:8000").rstrip("/"),
            llm_base_url=_env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            llm_api_key=_env("DEEPSEEK_API_KEY"),
            llm_model=_env("DEEPSEEK_MODEL", "deepseek-chat"),
            feishu_webhook=_env("FEISHU_WEBHOOK"),
            feishu_secret=_env("FEISHU_SECRET"),
            wecom_webhook=_env("WECOM_WEBHOOK"),
            feishu_app_id=_env("FEISHU_APP_ID"),
            feishu_app_secret=_env("FEISHU_APP_SECRET"),
            feishu_verification_token=_env("FEISHU_VERIFICATION_TOKEN"),
            feishu_encrypt_key=_env("FEISHU_ENCRYPT_KEY"),
            wecom_corp_id=_env("WECOM_CORP_ID"),
            wecom_agent_id=_env("WECOM_AGENT_ID"),
            wecom_app_secret=_env("WECOM_APP_SECRET"),
            wecom_callback_token=_env("WECOM_CALLBACK_TOKEN"),
            wecom_encoding_aes_key=_env("WECOM_ENCODING_AES_KEY"),
            push_channels=[c.lower() for c in _env_list("PUSH_CHANNELS", ["feishu", "wecom"])],
            push_empty=_env_bool("PUSH_EMPTY", False),
            admin_token=_env("ADMIN_TOKEN"),
            scheduler_enabled=_env_bool("SCHEDULER_ENABLED", True),
            max_articles_per_run=_env_int("MAX_ARTICLES_PER_RUN", 10),
            max_search_results=_env_int("MAX_SEARCH_RESULTS", 16),
            article_window_hours=_env_int("ARTICLE_WINDOW_HOURS", 36),
            min_independent_domains=_env_int("MIN_INDEPENDENT_DOMAINS", 2),
            report_max_bytes=_env_int("REPORT_MAX_BYTES", 3500),
            crawl_timeout_seconds=_env_int("CRAWL_TIMEOUT_SECONDS", 180),
            gptr_timeout_seconds=_env_int("GPTR_TIMEOUT_SECONDS", 420),
            http_timeout_seconds=_env_int("HTTP_TIMEOUT_SECONDS", 30),
            max_article_chars=_env_int("MAX_ARTICLE_CHARS", 14000),
            min_article_chars=_env_int("MIN_ARTICLE_CHARS", 400),
            search_delay_seconds=float(_env("SEARCH_DELAY_SECONDS", "0.6")),
            dedupe_days=_env_int("DEDUPE_DAYS", 30),
            public_base_path=_normalize_base_path(_env("PUBLIC_BASE_PATH")),
            chat_async_after_seconds=_env_int("CHAT_ASYNC_AFTER_SECONDS", 20),
            chat_max_tokens=_env_int("CHAT_MAX_TOKENS", 16000),
            draft_max_tokens=_env_int("DRAFT_MAX_TOKENS", 32000),
            draft_timeout_seconds=_env_int("DRAFT_TIMEOUT_SECONDS", 300),
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "news.db"

    def configured_channels(self) -> list[str]:
        available: list[str] = []
        if "feishu" in self.push_channels and self.feishu_webhook:
            available.append("feishu")
        if "wecom" in self.push_channels and self.wecom_webhook:
            available.append("wecom")
        return available

    @property
    def feishu_chat_enabled(self) -> bool:
        return bool(
            self.feishu_app_id
            and self.feishu_app_secret
            and (self.feishu_verification_token or self.feishu_encrypt_key)
        )

    @property
    def wecom_chat_enabled(self) -> bool:
        return bool(
            self.wecom_corp_id
            and self.wecom_agent_id
            and self.wecom_app_secret
            and self.wecom_callback_token
            and self.wecom_encoding_aes_key
        )

    def chat_channels(self) -> list[str]:
        channels: list[str] = []
        if self.feishu_chat_enabled:
            channels.append("feishu")
        if self.wecom_chat_enabled:
            channels.append("wecom")
        return channels

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.crawl4ai_token:
            errors.append("CRAWL4AI_API_TOKEN is required")
        if not self.admin_token:
            errors.append("ADMIN_TOKEN is required for manual run APIs")
        if not self.llm_api_key:
            errors.append("DEEPSEEK_API_KEY is required for chat answers")
        if not self.topics_file.exists():
            errors.append(f"topics file not found: {self.topics_file}")
        return errors


@dataclass(frozen=True)
class Dimension:
    name: str
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class Topic:
    slug: str
    name: str
    schedule: str
    queries: tuple[str, ...]
    language: str = "zh-CN"
    lookback_hours: int = 36
    max_results: int = 16
    max_articles: int = 10
    domains: tuple[str, ...] = ()
    exclude_domains: tuple[str, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    instructions: str = ""

    def dimension_names(self) -> list[str]:
        return [dimension.name for dimension in self.dimensions]


@dataclass
class TopicSet:
    topics: list[Topic] = field(default_factory=list)

    def by_slug(self, slug: str) -> Topic | None:
        for topic in self.topics:
            if topic.slug == slug:
                return topic
        return None

    def by_name(self, name: str) -> Topic | None:
        for topic in self.topics:
            if topic.name == name:
                return topic
        return None


def _as_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    raise ValueError(f"expected string or list, got {type(value).__name__}")


def load_topics(path: Path) -> TopicSet:
    import yaml

    with path.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    raw_topics = payload.get("topics")
    if not isinstance(raw_topics, list) or not raw_topics:
        raise ValueError(f"no topics found in {path}")

    topics: list[Topic] = []
    seen: set[str] = set()
    for raw in raw_topics:
        if not isinstance(raw, dict):
            raise ValueError("each topic must be a mapping")
        slug = str(raw.get("slug", "")).strip()
        name = str(raw.get("name", "")).strip()
        schedule = str(raw.get("schedule", "")).strip()
        if not slug or not name or not schedule:
            raise ValueError("topic requires slug, name and schedule")
        if slug in seen:
            raise ValueError(f"duplicate topic slug: {slug}")
        if len(schedule.split()) != 5:
            raise ValueError(f"topic {slug}: schedule must be a 5-field cron expression")
        queries = _as_tuple(raw.get("queries"))
        if not queries:
            raise ValueError(f"topic {slug}: queries cannot be empty")

        dimensions: list[Dimension] = []
        for item in raw.get("dimensions") or []:
            if isinstance(item, str):
                dimensions.append(Dimension(item, (item,)))
            elif isinstance(item, dict) and item.get("name"):
                dimensions.append(
                    Dimension(str(item["name"]), _as_tuple(item.get("keywords")))
                )
            else:
                raise ValueError(f"topic {slug}: invalid dimension")

        topics.append(
            Topic(
                slug=slug,
                name=name,
                schedule=schedule,
                queries=queries,
                language=str(raw.get("language", "zh-CN")),
                lookback_hours=int(raw.get("lookback_hours", 36)),
                max_results=int(raw.get("max_results", 16)),
                max_articles=int(raw.get("max_articles", 10)),
                domains=_as_tuple(raw.get("domains")),
                exclude_domains=_as_tuple(raw.get("exclude_domains")),
                dimensions=tuple(dimensions),
                instructions=str(raw.get("instructions", "")).strip(),
            )
        )
        seen.add(slug)
    return TopicSet(topics)
