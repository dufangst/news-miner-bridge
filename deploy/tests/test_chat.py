from __future__ import annotations

import base64
import hashlib
import json

import pytest
from Crypto.Cipher import AES

from news_bridge.chat import (
    ChatError,
    ChatCommand,
    answer_from_evidence,
    decode_feishu_callback,
    decrypt_wecom,
    encrypt_wecom,
    parse_chat_command,
    parse_feishu_message,
    verify_feishu_url_verification,
    wecom_signature,
)
from news_bridge.config import Dimension, Topic


TOPICS = [
    Topic(
        slug="gold",
        name="黄金",
        schedule="30 7 * * *",
        queries=("gold",),
        dimensions=(Dimension("价格", ("gold",)),),
    ),
    Topic(
        slug="tech",
        name="科技",
        schedule="0 9 * * *",
        queries=("tech",),
    ),
]


def test_parse_chat_command_extracts_topic_and_question() -> None:
    command = parse_chat_command("帮我分析黄金 美联储降息会怎样？", TOPICS)
    assert command == ChatCommand(
        topic_slug="gold",
        question="美联储降息会怎样？",
        raw="帮我分析黄金 美联储降息会怎样？",
    )


def test_parse_chat_command_rejects_unknown_topic() -> None:
    assert parse_chat_command("今天天气怎么样", TOPICS) is None


def test_free_question_becomes_general_command() -> None:
    from news_bridge.chat import FREE_TOPIC_SLUG, _free_command

    command = _free_command("今日大事有哪些？")
    assert command is not None
    assert command.topic_slug == FREE_TOPIC_SLUG
    assert command.question == "今日大事有哪些？"


def test_free_question_strips_politeness_prefix() -> None:
    from news_bridge.chat import _free_command

    command = _free_command("帮我看看最近国际局势")
    assert command is not None
    assert command.question == "看看最近国际局势"


@pytest.mark.asyncio
async def test_free_question_fetches_evidence_when_db_is_empty(tmp_path, monkeypatch) -> None:
    from news_bridge import chat as chat_module
    from news_bridge.db import Database

    async def fake_fetch(client, settings, db, topic, question):
        return (
            [
                {
                    "source_id": "S01",
                    "title": "Global markets",
                    "domain": "reuters.com",
                    "published_at": "2026-12-01T08:00:00+00:00",
                    "text": "Global markets rose today on rate cut hopes.",
                }
            ],
            "",
        )

    async def fake_synthesize(client, settings, command, topic, evidence):
        return f"{topic.name}: {evidence[0]['title']}"

    monkeypatch.setattr(chat_module, "_fetch_fresh_evidence", fake_fetch)
    monkeypatch.setattr(chat_module, "synthesize_chat_answer", fake_synthesize)
    db = Database(tmp_path / "news.db")
    answer = await chat_module.handle_chat_text(
        None,
        None,
        db,
        TOPICS,
        text="今日大事",
    )
    assert answer == "综合: Global markets"


def test_answer_from_evidence_prefers_matching_sentence() -> None:
    evidence = [
        {
            "source_id": "S01",
            "title": "Gold",
            "domain": "reuters.com",
            "published_at": "2026-11-30T08:00:00+00:00",
            "text": "Gold rose 1.2%. The Fed held rates. Analysts expect demand to stay strong.",
        }
    ]
    answer = answer_from_evidence(
        ChatCommand(topic_slug="gold", question="Fed rates", raw="黄金 Fed rates"),
        TOPICS[0],
        evidence,
    )
    assert "Fed held rates" in answer
    assert "reuters.com" in answer
    assert "[S01]" in answer


def test_chat_answer_includes_traceable_source_list() -> None:
    from news_bridge.chat import _with_source_list

    answer = "黄金上涨[S01]，美股下跌[S02]。"
    sources = [
        {"source_id": "S01", "title": "Gold rally", "domain": "reuters.com", "url": "https://reuters.com/a", "published_at": "2026-12-01T00:00:00+00:00"},
        {"source_id": "S02", "title": "Stocks fall", "domain": "bbc.com", "url": "https://bbc.com/b"},
    ]
    result = _with_source_list(answer, sources)
    assert "### 来源" in result
    assert "[S01] Gold rally（reuters.com · 2026-12-01）" in result
    assert "https://reuters.com/a" in result
    assert "[S02] Stocks fall（bbc.com）" in result
    for marker in ("[S01]", "[S02]"):
        assert marker in result


def test_chat_answer_flags_unknown_citation_ids() -> None:
    from news_bridge.chat import _with_source_list

    result = _with_source_list(
        "结论[S09]。",
        [{"source_id": "S01", "title": "Gold", "domain": "reuters.com", "url": "https://reuters.com/a"}],
    )
    assert "S09" in result
    assert "未在本次证据中的编号" in result


def test_parse_feishu_text_message() -> None:
    event = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_123"}},
            "message": {
                "message_type": "text",
                "content": "{\"text\":\"黄金 怎么看\"}",
                "message_id": "om_1",
            },
        },
    }
    assert parse_feishu_message(event) == ("黄金 怎么看", "ou_123", "om_1")


def test_wecom_encrypt_decrypt_roundtrip() -> None:
    key = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"
    corp_id = "ww123456"
    plain = "<xml><Content><![CDATA[黄金 怎么看]]></Content></xml>"
    encrypted = encrypt_wecom(plain, corp_id, key)
    assert decrypt_wecom(encrypted, key) == plain


def test_wecom_signature_is_stable() -> None:
    signature = wecom_signature("token", "1700000000", "nonce", "cipher")
    assert len(signature) == 40
    assert signature == wecom_signature("token", "1700000000", "nonce", "cipher")


def _encrypt_feishu(payload: dict, encrypt_key: str) -> str:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    padding = 32 - len(raw) % 32
    padded = raw + bytes([padding]) * padding
    key = hashlib.sha256(encrypt_key.encode()).digest()
    iv = bytes(16)
    cipher = AES.new(key, AES.MODE_CBC, iv)
    encrypted = cipher.encrypt(padded)
    return base64.b64encode(iv + encrypted).decode()


@pytest.mark.parametrize("challenge_len", range(1, 40))
def test_feishu_encrypted_url_verification_handles_official_padding(challenge_len: int) -> None:
    key = "4ca05139aaeb0c90cfb5da546200e311"
    challenge = "c" * challenge_len
    encrypted = _encrypt_feishu(
        {"type": "url_verification", "token": "vt", "challenge": challenge},
        key,
    )
    payload = decode_feishu_callback(
        json.dumps({"encrypt": encrypted}).encode(),
        verification_token="vt",
        encrypt_key=key,
    )
    assert payload["challenge"] == challenge


def test_feishu_encrypted_url_verification_does_not_require_signature() -> None:
    key = "test-encrypt-key"
    encrypted = _encrypt_feishu(
        {"type": "url_verification", "token": "vt", "challenge": "challenge-123"},
        key,
    )
    payload = decode_feishu_callback(
        json.dumps({"encrypt": encrypted}).encode(),
        verification_token="vt",
        encrypt_key=key,
    )
    assert payload == {"type": "url_verification", "token": "vt", "challenge": "challenge-123"}


def test_feishu_encrypted_message_still_requires_signature() -> None:
    key = "test-encrypt-key"
    encrypted = _encrypt_feishu({"type": "event_callback", "header": {"token": "vt"}}, key)
    with pytest.raises(ChatError, match="signature"):
        decode_feishu_callback(
            json.dumps({"encrypt": encrypted}).encode(),
            verification_token="vt",
            encrypt_key=key,
        )


def test_feishu_url_verification_rejects_wrong_token() -> None:
    with pytest.raises(ChatError, match="verification token"):
        verify_feishu_url_verification(
            {"type": "url_verification", "token": "wrong", "challenge": "c"},
            "expected",
        )
