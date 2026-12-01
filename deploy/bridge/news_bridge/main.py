from __future__ import annotations

import asyncio
import hmac
import json
import logging
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from .config import Settings, Topic, TopicSet, load_topics
from .chat import (
    ChatError,
    decode_feishu_callback,
    decrypt_wecom,
    handle_chat_text,
    parse_feishu_message,
    parse_wecom_message,
    reply_feishu,
    reply_wecom,
    wecom_signature,
)
from .db import Database
from .notify import NotifyError, push_report, send_feishu, send_wecom
from .pipeline import run_topic
from .retriever_api import active_sources, clear_active_sources, to_custom_retriever_payload
from .scheduler import TopicScheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

settings = Settings.from_env()
settings.ensure_dirs()
topics: TopicSet = load_topics(settings.topics_file)
db = Database(settings.db_path)
client: httpx.AsyncClient | None = None
scheduler: TopicScheduler | None = None
run_lock = asyncio.Lock()


async def _execute_topic(topic: Topic, trigger: str) -> dict[str, Any]:
    if client is None:
        raise RuntimeError("http client is not initialized")
    async with run_lock:
        return await run_topic(db, settings, client, topic, trigger=trigger)


async def _scheduled_topic(topic: Topic) -> None:
    try:
        result = await _execute_topic(topic, "schedule")
        logger.info("scheduled topic finished: %s status=%s", topic.slug, result.get("status"))
    except Exception:
        logger.exception("scheduled topic failed: %s", topic.slug)


async def _background_topic(topic: Topic) -> None:
    try:
        await _scheduled_topic(topic)
    finally:
        clear_active_sources()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client, scheduler
    errors = settings.validate()
    if errors:
        for error in errors:
            logger.error("configuration error: %s", error)
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.http_timeout_seconds, connect=10),
        headers={"User-Agent": settings.user_agent},
        follow_redirects=True,
    )
    scheduler = TopicScheduler(
        topics.topics,
        _scheduled_topic,
        timezone=settings.timezone,
        enabled=settings.scheduler_enabled,
    )
    scheduler.start()
    try:
        yield
    finally:
        if scheduler:
            scheduler.shutdown()
        if client:
            await client.aclose()


app = FastAPI(title="News Miner Bridge", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def strip_public_base_path(request: Request, call_next):
    base = settings.public_base_path
    if base and request.url.path.startswith(base):
        rest = request.url.path[len(base):]
        if not rest or rest.startswith("/"):
            scope = request.scope
            scope["path"] = rest or "/"
            raw_path = scope.get("raw_path", b"")
            if raw_path.startswith(base.encode()):
                scope["raw_path"] = raw_path[len(base):] or b"/"
    return await call_next(request)


@app.get("/")
async def index() -> PlainTextResponse:
    base = settings.public_base_path or ""
    return PlainTextResponse(
        "News Miner Bridge\n"
        f"health: {base}/healthz\n"
        f"api docs: {base}/docs\n"
        f"topics: {base}/api/topics\n"
    )


def _token_from_request(authorization: str | None, x_admin_token: str | None) -> str:
    if x_admin_token:
        return x_admin_token
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def require_admin(
    authorization: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
) -> None:
    token = _token_from_request(authorization, x_admin_token)
    if not settings.admin_token or not hmac.compare_digest(token, settings.admin_token):
        raise HTTPException(status_code=401, detail="invalid admin token")


def _topic_or_404(slug: str) -> Topic:
    topic = topics.by_slug(slug)
    if topic is None:
        raise HTTPException(status_code=404, detail=f"unknown topic: {slug}")
    return topic


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    errors = settings.validate()
    return {
        "status": "ok" if not errors else "degraded",
        "time": datetime.now(ZoneInfo(settings.timezone)).isoformat(timespec="seconds"),
        "configured_channels": settings.configured_channels(),
        "chat_channels": settings.chat_channels(),
        "scheduler_enabled": settings.scheduler_enabled,
        "config_errors": errors,
    }


async def _answer_and_reply(channel: str, text: str, user_id: str, reply_to: str) -> None:
    if client is None:
        return
    try:
        answer = await handle_chat_text(client, settings, db, topics.topics, text=text)
        if channel == "feishu":
            await reply_feishu(client, settings, open_id=user_id, text=answer, reply_to=reply_to)
        else:
            await reply_wecom(client, settings, user_id=user_id, text=answer)
    except Exception:
        logger.exception("chat reply failed")


async def _ack_then_answer(channel: str, text: str, user_id: str, reply_to: str) -> None:
    if client is None:
        return
    if channel == "feishu":
        try:
            await reply_feishu(
                client,
                settings,
                open_id=user_id,
                text="正在检索并分析，请稍候…",
                reply_to=reply_to,
            )
        except Exception:
            logger.warning("failed to send chat acknowledgement", exc_info=True)
    started = asyncio.get_running_loop().time()
    try:
        answer = await handle_chat_text(client, settings, db, topics.topics, text=text)
    except Exception:
        logger.exception("chat reply failed")
        return
    elapsed = asyncio.get_running_loop().time() - started
    if elapsed >= settings.chat_async_after_seconds and await _push_chat_answer(answer, text):
        return
    try:
        if channel == "feishu":
            await reply_feishu(client, settings, open_id=user_id, text=answer, reply_to=reply_to)
        else:
            await reply_wecom(client, settings, user_id=user_id, text=answer)
    except Exception:
        logger.exception("chat reply failed")


async def _push_chat_answer(answer: str, question: str) -> bool:
    if client is None:
        return False
    title = f"问答结果 · {question[:30]}"
    results = await push_report(
        client,
        settings.configured_channels(),
        feishu_webhook=settings.feishu_webhook,
        feishu_secret=settings.feishu_secret,
        wecom_webhook=settings.wecom_webhook,
        title=title,
        markdown=answer,
        sources=[],
    )
    if any(item.ok for item in results):
        logger.info("chat answer pushed: %s", [item.channel for item in results if item.ok])
        return True
    logger.warning("chat answer push failed: %s", [item.detail for item in results])
    return False


@app.post("/webhooks/feishu")
async def feishu_webhook(request: Request) -> JSONResponse:
    if not settings.feishu_chat_enabled:
        raise HTTPException(status_code=503, detail="Feishu chat app is not configured")
    raw = await request.body()
    try:
        payload = decode_feishu_callback(
            raw,
            timestamp=request.headers.get("X-Lark-Request-Timestamp", ""),
            nonce=request.headers.get("X-Lark-Request-Nonce", ""),
            signature=request.headers.get("X-Lark-Signature", ""),
            verification_token=settings.feishu_verification_token,
            encrypt_key=settings.feishu_encrypt_key,
        )
    except ChatError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    if payload.get("type") == "url_verification":
        return JSONResponse({"challenge": payload.get("challenge", "")})

    parsed = parse_feishu_message(payload)
    if parsed is None:
        header = payload.get("header") or {}
        logger.info(
            "feishu event ignored: event_type=%s schema=%s keys=%s",
            header.get("event_type"),
            payload.get("schema"),
            sorted(payload.keys()),
        )
        return JSONResponse({"code": 0})
    text, open_id, message_id = parsed
    logger.info("feishu chat message: open_id=%s message_id=%s", open_id, message_id)
    asyncio.create_task(_ack_then_answer("feishu", text, open_id, message_id))
    return JSONResponse({"code": 0})


def _wecom_plain_xml(encrypt: str) -> str:
    return decrypt_wecom(encrypt, settings.wecom_encoding_aes_key)


@app.get("/webhooks/wecom", response_class=PlainTextResponse)
async def wecom_verify(
    msg_signature: str = Query(default=""),
    timestamp: str = Query(default=""),
    nonce: str = Query(default=""),
    echostr: str = Query(default=""),
) -> str:
    if not settings.wecom_chat_enabled:
        raise HTTPException(status_code=503, detail="WeCom chat app is not configured")
    expected = wecom_signature(settings.wecom_callback_token, timestamp, nonce, echostr)
    if not hmac.compare_digest(expected, msg_signature):
        raise HTTPException(status_code=401, detail="invalid WeCom signature")
    return _wecom_plain_xml(echostr)


@app.post("/webhooks/wecom", response_class=PlainTextResponse)
async def wecom_callback(
    request: Request,
    msg_signature: str = Query(default=""),
    timestamp: str = Query(default=""),
    nonce: str = Query(default=""),
) -> str:
    if not settings.wecom_chat_enabled:
        raise HTTPException(status_code=503, detail="WeCom chat app is not configured")
    raw = await request.text()
    try:
        outer = SafeET.fromstring(raw)
        encrypt = outer.findtext("Encrypt") or ""
    except (ET.ParseError, DefusedXmlException) as exc:
        raise HTTPException(status_code=400, detail="invalid WeCom XML") from exc
    expected = wecom_signature(settings.wecom_callback_token, timestamp, nonce, encrypt)
    if not hmac.compare_digest(expected, msg_signature):
        raise HTTPException(status_code=401, detail="invalid WeCom signature")
    plain = _wecom_plain_xml(encrypt)
    parsed = parse_wecom_message(plain)
    if parsed is None:
        return "success"
    text, user_id = parsed
    asyncio.create_task(_ack_then_answer("wecom", text, user_id, ""))
    return "success"


@app.get("/api/topics", dependencies=[Depends(require_admin)])
async def api_topics() -> dict[str, Any]:
    return {
        "topics": [
            {
                "slug": topic.slug,
                "name": topic.name,
                "schedule": topic.schedule,
                "queries": list(topic.queries),
                "domains": list(topic.domains),
                "dimensions": topic.dimension_names(),
            }
            for topic in topics.topics
        ],
        "jobs": scheduler.jobs() if scheduler else [],
    }


@app.get("/api/reports", dependencies=[Depends(require_admin)])
async def api_reports(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    return {"reports": db.list_reports(limit=limit)}


@app.get("/api/reports/{report_id}", dependencies=[Depends(require_admin)])
async def api_report(report_id: int) -> dict[str, Any]:
    report = db.get_report(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="report not found")
    return report


@app.get("/api/runs", dependencies=[Depends(require_admin)])
async def api_runs(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
    return {"runs": db.list_runs(limit=limit)}


class RunRequest(BaseModel):
    slug: str
    wait: bool = False


@app.post("/api/run", dependencies=[Depends(require_admin)])
async def api_run(payload: RunRequest, background: BackgroundTasks) -> JSONResponse:
    topic = _topic_or_404(payload.slug)
    if payload.wait:
        result = await _execute_topic(topic, "manual")
        return JSONResponse(result)
    if run_lock.locked():
        raise HTTPException(status_code=409, detail="another topic run is active")
    background.add_task(_background_topic, topic)
    return JSONResponse({"status": "accepted", "topic": topic.slug}, status_code=202)


@app.post("/api/run/{slug}", dependencies=[Depends(require_admin)])
async def api_run_slug(slug: str, background: BackgroundTasks, wait: bool = False) -> JSONResponse:
    topic = _topic_or_404(slug)
    if wait:
        result = await _execute_topic(topic, "manual")
        return JSONResponse(result)
    if run_lock.locked():
        raise HTTPException(status_code=409, detail="another topic run is active")
    background.add_task(_background_topic, topic)
    return JSONResponse({"status": "accepted", "topic": topic.slug}, status_code=202)


@app.post("/api/test-push", dependencies=[Depends(require_admin)])
async def api_test_push(channel: str = Query(default="feishu")) -> dict[str, Any]:
    if client is None:
        raise HTTPException(status_code=503, detail="client not ready")
    title = "News Miner 测试消息"
    markdown = "## 连接测试成功\n\n这是一条来自 News Miner 的测试消息。"
    try:
        if channel == "feishu":
            result = await send_feishu(
                client,
                settings.feishu_webhook,
                title,
                markdown,
                [],
                secret=settings.feishu_secret,
            )
        elif channel == "wecom":
            result = await send_wecom(client, settings.wecom_webhook, title, markdown, [])
        else:
            raise HTTPException(status_code=400, detail="channel must be feishu or wecom")
    except NotifyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"channel": result.channel, "ok": result.ok, "detail": result.detail}


@app.get("/search")
async def custom_retriever(
    query: str = Query(..., min_length=1),
    topic: str = "",
    run_id: int | None = None,
    limit: int = Query(default=8, ge=1, le=20),
) -> list[dict[str, str]]:
    sources = active_sources(topic or None)
    if not sources and run_id is not None:
        sources = db.list_evidence(run_id)
    if not sources and topic:
        sources = db.latest_evidence(topic, hours=72, limit=100)
    return to_custom_retriever_payload(query, sources, limit=limit)


@app.get("/api/snapshot/{run_id}", dependencies=[Depends(require_admin)])
async def api_snapshot(run_id: int) -> dict[str, Any]:
    evidence = db.list_evidence(run_id)
    return {"run_id": run_id, "evidence": evidence}
