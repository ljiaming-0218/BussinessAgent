import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path
from time import monotonic

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from agent.graph import AgentLimits
from agent.model_client import OpenAICompatibleModel
from database.repository import ConversationRepository
from routes.conversations import router as conversations_router
from routes.desk import router as desk_router
from routes.catalog_vision import router as catalog_vision_router
from routes.health import router as health_router
from routes.pages import router as pages_router
from routes.wechat_kf import router as wechat_kf_router
from routes.widget import router as widget_router
from .channels import LocalChannelAdapter
from .service import ConversationService
from .wechat_kf import WeChatConfig, WeChatKfClient, WeChatSyncWorker
from .widget import load_widget_sites

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
logger = logging.getLogger(__name__)


async def run_queue_worker(
    name: str,
    process_next: Callable[[], Awaitable[bool]],
    stop: asyncio.Event,
    *,
    sweep_stale: Callable[[], Awaitable[int]] | None = None,
    sweep_interval_seconds: float = 3.0,
) -> None:
    last_sweep = 0.0
    while not stop.is_set():
        try:
            if sweep_stale is not None and monotonic() - last_sweep >= sweep_interval_seconds:
                await sweep_stale()
                last_sweep = monotonic()
            if await process_next():
                continue
        except Exception as error:
            logger.warning("%s worker will retry polling: %s", name, type(error).__name__)

        try:
            await asyncio.wait_for(stop.wait(), timeout=0.25)
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv(PROJECT_ROOT / ".env")
    database_url = getenv("BUSSINESS_AGENT_DATABASE_URL")
    if not database_url:
        raise RuntimeError("Set BUSSINESS_AGENT_DATABASE_URL to a PostgreSQL connection URL.")
    app.state.widget_sites = load_widget_sites(getenv("BUSSINESS_AGENT_WIDGET_SITES", ""))

    repository = ConversationRepository(database_url)
    model = None
    stop = asyncio.Event()
    workers: list[asyncio.Task[None]] = []
    try:
        await run_in_threadpool(repository.initialize)
        wechat_config = WeChatConfig.from_env()
        app.state.wechat_kf_config = wechat_config
        wechat_client = WeChatKfClient(wechat_config) if wechat_config is not None else None
        if wechat_config is not None:
            await run_in_threadpool(repository.activate_wechat, wechat_config.account)
        model_enabled = getenv("BUSSINESS_AGENT_ENABLE_MODEL", "false").strip().lower() in ("true", "1")
        agent_limits = AgentLimits.from_env() if model_enabled else AgentLimits()
        model = OpenAICompatibleModel.from_env(limits=agent_limits) if model_enabled else None
        app.state.channel_adapter = LocalChannelAdapter()
        service = ConversationService(
            repository, app.state.channel_adapter, model=model, agent_limits=agent_limits, wechat_client=wechat_client,
        )
        app.state.conversation_service = service
        app.state.conversation_repository = repository
        workers.append(asyncio.create_task(run_queue_worker(
            "Delivery",
            lambda: run_in_threadpool(lambda: service.dispatch_next_delivery(expire_stale=False)),
            stop,
            sweep_stale=lambda: run_in_threadpool(repository.expire_stale_deliveries),
        )))
        if model is not None:
            workers.append(asyncio.create_task(run_queue_worker(
                "Agent",
                lambda: service.process_next_agent_turn(expire_stale=False),
                stop,
                sweep_stale=lambda: run_in_threadpool(repository.expire_stale_turns),
            )))
        if wechat_client is not None:
            worker = WeChatSyncWorker(wechat_client, repository, service)
            workers.append(asyncio.create_task(run_queue_worker("WeChat", lambda: run_in_threadpool(worker.process_next), stop)))
        yield
    finally:
        stop.set()
        try:
            await asyncio.gather(*workers)
        finally:
            try:
                if model is not None:
                    await model.aclose()
            finally:
                await run_in_threadpool(repository.close)


app = FastAPI(title="电商客服 Agent", lifespan=lifespan)
app.state.templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))

app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
app.include_router(health_router)
app.include_router(pages_router)
app.include_router(conversations_router)
app.include_router(desk_router)
app.include_router(catalog_vision_router)
app.include_router(widget_router)
app.include_router(wechat_kf_router)
