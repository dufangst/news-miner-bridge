from __future__ import annotations

import base64
import hashlib
import hmac
import json

from news_bridge.notify import build_feishu_payload, build_wecom_payload, feishu_sign, truncate_utf8


def test_feishu_sign_matches_official_algorithm() -> None:
    timestamp = "1700000000"
    secret = "demo-secret"
    expected = base64.b64encode(
        hmac.new(f"{timestamp}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
    ).decode()
    assert feishu_sign(timestamp, secret) == expected


def test_feishu_payload_contains_signature_and_card() -> None:
    payload = build_feishu_payload(
        "黄金简报",
        "# 标题\n\n正文 [S01]",
        [{"source_id": "S01", "title": "Gold", "url": "https://example.com/a"}],
        secret="s3cret",
        timestamp="1700000000",
    )
    assert payload["msg_type"] == "interactive"
    assert payload["timestamp"] == "1700000000"
    assert payload["sign"] == feishu_sign("1700000000", "s3cret")
    content = payload["card"]["elements"][0]["content"]
    assert "[S01]" in content
    assert "https://example.com/a" in content


def test_wecom_payload_never_exceeds_4096_utf8_bytes() -> None:
    markdown = "# 标题\n\n" + ("黄金价格上涨，市场关注美联储政策。" * 800)
    payload = build_wecom_payload(
        "黄金简报",
        markdown,
        [{"source_id": "S01", "title": "测试来源", "url": "https://example.com"}],
    )
    content = payload["markdown"]["content"]
    assert len(content.encode("utf-8")) <= 4096
    json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_truncate_utf8_keeps_chinese_characters_intact() -> None:
    text = "中文内容" * 100
    truncated = truncate_utf8(text, 100)
    assert len(truncated.encode("utf-8")) <= 100
    assert "�" not in truncated
