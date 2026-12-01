from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    topics_file = tmp_path / "topics.yaml"
    topics_file.write_text(
        (Path(__file__).resolve().parents[1] / "bridge" / "topics.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setenv("TOPICS_FILE", str(topics_file))
    monkeypatch.setenv("PUBLIC_BASE_PATH", "/tsnews")
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("CRAWL4AI_API_TOKEN", "test-token")
    monkeypatch.setenv("ADMIN_TOKEN", "test-admin")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-llm-key")
    from news_bridge import main

    with TestClient(main.app) as test_client:
        yield test_client


def test_healthz_works_with_public_prefix(client) -> None:
    response = client.get("/tsnews/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_root_page_mentions_prefix(client) -> None:
    response = client.get("/tsnews/")
    assert response.status_code == 200
    assert "/tsnews/healthz" in response.text


@pytest.mark.asyncio
async def test_slow_chat_answer_is_pushed_instead_of_replied(tmp_path, monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from news_bridge import main as bridge_main

    pushed: list[str] = []
    replied: list[str] = []

    async def slow_answer(*args, **kwargs):
        await asyncio.sleep(0.05)
        return "分析结果"

    async def fake_push(answer, question):
        pushed.append(answer)
        return True

    async def fake_reply(*args, **kwargs):
        replied.append(kwargs.get("text", ""))

    monkeypatch.setattr(bridge_main, "handle_chat_text", slow_answer)
    monkeypatch.setattr(bridge_main, "_push_chat_answer", fake_push)
    monkeypatch.setattr(bridge_main, "reply_feishu", fake_reply)
    monkeypatch.setattr(bridge_main, "client", object())
    monkeypatch.setattr(
        bridge_main,
        "settings",
        SimpleNamespace(chat_async_after_seconds=0),
    )

    await bridge_main._ack_then_answer("feishu", "今日大事", "ou_1", "om_1")
    assert pushed == ["分析结果"]
    assert "分析结果" not in replied
