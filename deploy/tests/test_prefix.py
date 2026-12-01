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
