from __future__ import annotations

import json

import httpx
import pytest

from news_bridge.config import Settings
from news_bridge.draft import DraftError, build_draft_prompt, draft_with_llm


def _settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        topics_file=tmp_path / "topics.yaml",
        timezone="Asia/Shanghai",
        searxng_url="http://searxng:8080",
        crawl4ai_url="http://crawl4ai:11235",
        crawl4ai_token="token",
        gptr_url="http://gpt-researcher:8000",
        llm_base_url="https://llm.example/v1",
        llm_api_key="key",
        llm_model="deepseek-v4.1-flash",
        feishu_webhook="",
        feishu_secret="",
        wecom_webhook="",
        feishu_app_id="",
        feishu_app_secret="",
        feishu_verification_token="",
        feishu_encrypt_key="",
        wecom_corp_id="",
        wecom_agent_id="",
        wecom_app_secret="",
        wecom_callback_token="",
        wecom_encoding_aes_key="",
        push_channels=[],
        push_empty=False,
        admin_token="admin",
        scheduler_enabled=False,
        max_articles_per_run=10,
        max_search_results=16,
        article_window_hours=36,
        min_independent_domains=2,
        report_max_bytes=3500,
        draft_max_tokens=12345,
    )


SOURCES = [
    {
        "source_id": "S01",
        "title": "Gold rises",
        "domain": "reuters.com",
        "published_at": "2026-12-01T10:00:00+00:00",
        "url": "https://reuters.com/a",
        "text": "Gold rose 1% on Monday.",
    }
]


def test_build_draft_prompt_keeps_source_ids_and_text() -> None:
    prompt = build_draft_prompt("黄金", "写一份简报", SOURCES)
    assert "[S01]" in prompt
    assert "Gold rose 1% on Monday." in prompt


@pytest.mark.asyncio
async def test_draft_with_llm_returns_content_and_uses_token_budget(tmp_path) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "黄金上涨 [S01]。"}, "finish_reason": "stop"}
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        draft = await draft_with_llm(
            client, _settings(tmp_path), topic_name="黄金", task="写简报", sources=SOURCES
        )

    assert draft == "黄金上涨 [S01]。"
    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert payload["max_tokens"] == 12345
    assert payload["model"] == "deepseek-v4.1-flash"


@pytest.mark.asyncio
async def test_draft_with_llm_rejects_empty_content(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(DraftError, match="空内容"):
            await draft_with_llm(
                client, _settings(tmp_path), topic_name="黄金", task="写简报", sources=SOURCES
            )
