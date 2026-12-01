from __future__ import annotations

from pathlib import Path

from news_bridge.config import load_topics


def test_topics_yaml_has_required_five_topics() -> None:
    path = Path(__file__).resolve().parents[1] / "bridge" / "topics.yaml"
    topics = load_topics(path)
    assert [topic.slug for topic in topics.topics] == ["gold", "us-stocks", "hk-stocks", "tech", "world"]
    for topic in topics.topics:
        assert len(topic.schedule.split()) == 5
        assert topic.queries
        assert topic.domains
