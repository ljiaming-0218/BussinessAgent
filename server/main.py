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
from agent.model_client import ModelConfigurationError, OpenAICompatibleModel
from database.redis_cache import RedisCache
from database.repository import ConversationRepository
from routes.auth import router as auth_router
from routes.conversations import router as conversations_router
from routes.copilot import router as copilot_router
from routes.desk import router as desk_router
from routes.drafts import router as drafts_router
from routes.catalog_vision import router as catalog_vision_router
from routes.catalog_batch import router as catalog_batch_router
from routes.health import router as health_router
from routes.pages import router as pages_router
from routes.widget import router as widget_router
from .channels import LocalChannelAdapter
from .service import ConversationService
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
    redis_cache = RedisCache.from_env()
    model = None
    vision_model = None
    stop = asyncio.Event()
    workers: list[asyncio.Task[None]] = []
    try:
        await run_in_threadpool(repository.initialize)
        app.state.redis_cache = redis_cache
        model_enabled = getenv("BUSSINESS_AGENT_ENABLE_MODEL", "false").strip().lower() in ("true", "1")
        agent_limits = AgentLimits.from_env() if model_enabled else AgentLimits()
        model = OpenAICompatibleModel.from_env(limits=agent_limits) if model_enabled else None
        if model_enabled:
            try:
                vision_model = OpenAICompatibleModel.from_vision_env(limits=agent_limits)
            except ModelConfigurationError:
                vision_model = None
        app.state.channel_adapter = LocalChannelAdapter()
        service = ConversationService(
            repository,
            app.state.channel_adapter,
            model=model,
            vision_model=vision_model,
            agent_limits=agent_limits,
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
        yield
    finally:
        stop.set()
        try:
            await asyncio.gather(*workers)
        finally:
            try:
                if model is not None:
                    await model.aclose()
                if vision_model is not None:
                    await vision_model.aclose()
            finally:
                await redis_cache.aclose()
                await run_in_threadpool(repository.close)


app = FastAPI(title="电商客服 Agent", lifespan=lifespan)
app.state.templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))


@app.middleware("http")
async def revalidate_static_assets(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(pages_router)
app.include_router(conversations_router)
app.include_router(copilot_router)
app.include_router(desk_router)
app.include_router(drafts_router)
app.include_router(catalog_vision_router)
app.include_router(catalog_batch_router)
app.include_router(widget_router)
