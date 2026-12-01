from __future__ import annotations

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import Settings, settings
from .db import Database
from .notify import NotifyError, send_test
from .pipeline import load_channel_config, run_saved_topic, run_topic
from .scheduler import TopicScheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

db = Database(settings.db_path)
client: httpx.AsyncClient
scheduler: TopicScheduler
background_tasks: set[asyncio.Task[Any]] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client, scheduler
    client = httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "NewsDigger/1.0"})
    scheduler = TopicScheduler(db, settings, client)
    scheduler.start()
    app.state.client = client
    app.state.db = db
    app.state.scheduler = scheduler
    yield
    scheduler.shutdown()
    await client.aclose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _is_authed(request: Request) -> bool:
    if not settings.admin_token:
        return True
    supplied = request.cookies.get("admin_token") or request.headers.get("x-admin-token", "")
    return hmac.compare_digest(supplied, settings.admin_token)


def require_admin(request: Request) -> None:
    if not _is_authed(request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="需要管理口令")


def _spawn(coro: Any) -> None:
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


def _channels(db: Database, settings: Settings) -> dict[str, str]:
    config = load_channel_config(db, settings)
    return {
        "feishu_webhook": config.feishu_webhook,
        "feishu_secret": config.feishu_secret,
        "wecom_webhook": config.wecom_webhook,
    }


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "llm_configured": bool(settings.deepseek_api_key),
        "scheduler": settings.scheduler_enabled,
    }


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if settings.admin_token and not _is_authed(request):
        return templates.TemplateResponse("login.html", {"request": request, "app_name": settings.app_name})
    topics = db.list_topics()
    reports = db.list_reports(limit=15)
    channels = _channels(db, settings)
    jobs = {
        job.id: job.next_run_time.isoformat() if job.next_run_time else None
        for job in scheduler.scheduler.get_jobs()
    } if settings.scheduler_enabled else {}
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "app_name": settings.app_name,
            "topics": topics,
            "reports": reports,
            "channels": channels,
            "jobs": jobs,
            "model": settings.deepseek_model,
            "base_url": settings.deepseek_base_url,
            "timezone": settings.timezone,
        },
    )


@app.post("/login")
async def login(request: Request, token: str = Form("")):
    if not settings.admin_token or hmac.compare_digest(token, settings.admin_token):
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("admin_token", token, httponly=True, samesite="lax", max_age=30 * 24 * 3600)
        return response
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "app_name": settings.app_name, "error": "口令不正确"},
        status_code=401,
    )


@app.post("/logout")
async def logout() -> RedirectResponse:
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie("admin_token")
    return response


@app.post("/topics", dependencies=[Depends(require_admin)])
async def create_topic(
    name: str = Form(...),
    query: str = Form(...),
    schedule: str = Form("0 8 * * *"),
    channel: str = Form("feishu"),
    enabled: str | None = Form(None),
):
    db.upsert_topic(
        name=name.strip(),
        query=query.strip(),
        schedule=schedule.strip() or "0 8 * * *",
        channel=channel,
        enabled=enabled is not None,
    )
    scheduler.sync_jobs()
    return RedirectResponse("/", status_code=303)


@app.post("/topics/{topic_id}/delete", dependencies=[Depends(require_admin)])
async def delete_topic(topic_id: int):
    db.delete_topic(topic_id)
    scheduler.sync_jobs()
    return RedirectResponse("/", status_code=303)


@app.post("/topics/{topic_id}/run", dependencies=[Depends(require_admin)])
async def run_topic_now(topic_id: int):
    topic = db.get_topic(topic_id)
    if not topic:
        raise HTTPException(404, "主题不存在")
    _spawn(run_saved_topic(db, settings, client, topic))
    return RedirectResponse("/", status_code=303)


@app.post("/run", dependencies=[Depends(require_admin)])
async def run_once(
    topic_name: str = Form(...),
    query: str = Form(...),
    channel: str = Form("none"),
):
    _spawn(
        run_topic(
            db,
            settings,
            client,
            topic_name=topic_name.strip(),
            query=query.strip(),
            channel=channel,
        )
    )
    return RedirectResponse("/", status_code=303)


@app.post("/channels", dependencies=[Depends(require_admin)])
async def save_channels(
    feishu_webhook: str = Form(""),
    feishu_secret: str = Form(""),
    wecom_webhook: str = Form(""),
):
    db.set_setting("feishu_webhook", feishu_webhook.strip())
    db.set_setting("feishu_secret", feishu_secret.strip())
    db.set_setting("wecom_webhook", wecom_webhook.strip())
    return RedirectResponse("/", status_code=303)


@app.post("/channels/test", dependencies=[Depends(require_admin)])
async def test_channel(channel: str = Form(...)):
    config = load_channel_config(db, settings)
    webhook = config.feishu_webhook if channel == "feishu" else config.wecom_webhook
    secret = config.feishu_secret if channel == "feishu" else ""
    try:
        await send_test(client, channel, webhook, secret)
    except NotifyError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse("/", status_code=303)


@app.get("/reports/{report_id}", response_class=HTMLResponse)
async def report_detail(request: Request, report_id: int):
    if settings.admin_token and not _is_authed(request):
        return RedirectResponse("/", status_code=303)
    report = db.get_report(report_id)
    if not report:
        raise HTTPException(404, "报告不存在")
    return templates.TemplateResponse(
        "report.html",
        {"request": request, "app_name": settings.app_name, "report": report},
    )


@app.get("/api/topics")
async def api_topics(request: Request):
    if not _is_authed(request):
        raise HTTPException(401, "需要管理口令")
    return db.list_topics()


@app.get("/api/reports")
async def api_reports(request: Request, limit: int = 20):
    if not _is_authed(request):
        raise HTTPException(401, "需要管理口令")
    return db.list_reports(limit=min(max(limit, 1), 100))
