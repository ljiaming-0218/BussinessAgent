from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, ValidationError

from agent.catalog_faq import FAQResponseError, FAQSourceError, generate_catalog_faq
from agent.graph import AgentLimits
from agent.model_client import ModelConfigurationError, OpenAICompatibleModel
from database.catalog import CatalogVersionConflictError
from database.repository import ConversationNotFoundError, PolicyVersionConflictError, ReceptionMode
from schemas.catalog import CatalogFact, CatalogFAQRequest, CatalogProduct, CatalogPublish
from schemas.messages import DeliveryStatus, MessageSource
from server.staff import DemoStaff, require_demo_staff


def prevent_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1", dependencies=[Depends(prevent_caching)])
Staff = Annotated[DemoStaff, Depends(require_demo_staff)]


class DeskConversation(BaseModel):
    conversation_id: UUID
    customer_id: str
    reception_mode: ReceptionMode
    reception_version: int
    assigned_agent_id: str | None
    desk_mode: ReceptionMode
    handoff_reason: str | None
    latest_text: str | None
    latest_at: datetime | None
    channel: Literal["local"]


class DeskList(BaseModel):
    items: list[DeskConversation]
    has_more: bool


class DeskMessage(BaseModel):
    message_id: UUID
    source: MessageSource
    text: str
    created_at: datetime
    delivery_status: DeliveryStatus | None


class DeskDelivery(BaseModel):
    task_id: int
    purpose: Literal["auto_reply", "human_reply"]
    status: DeliveryStatus | Literal["dispatching"]
    text: str
    created_at: datetime
    finished_at: datetime | None
    last_error: str | None
    evidence_ids: list[str] = Field(default_factory=list)


class DeskConversationDetail(DeskConversation):
    messages: list[DeskMessage]
    has_older_messages: bool
    deliveries: list[DeskDelivery]


class DeskSettings(BaseModel):
    shop_id: str
    agent_id: str
    auto_reply: bool
    return_policy: str | None
    policy_version: int | None


class DeskOverview(BaseModel):
    conversation_count: int
    waiting_count: int
    product_count: int


class AutoReplyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class ReturnPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000, pattern=r"^[^\x00]+$")]
    expected_version: Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)]


@router.get("/desk/settings")
async def get_desk_settings(request: Request, staff: Staff) -> DeskSettings:
    cache = getattr(request.app.state, "redis_cache", None)
    settings = await cache.get_desk_settings(staff.shop_id) if cache is not None else None
    if settings is None:
        settings = await run_in_threadpool(
            request.app.state.conversation_repository.read_desk_settings, staff.shop_id,
        )
        if cache is not None:
            await cache.set_desk_settings(staff.shop_id, settings)
    return DeskSettings(shop_id=staff.shop_id, agent_id=staff.agent_id, **settings)


@router.get("/desk/overview")
def get_desk_overview(request: Request, staff: Staff) -> DeskOverview:
    return DeskOverview.model_validate(request.app.state.conversation_repository.read_desk_overview(staff.shop_id))


@router.get("/desk/conversations")
def list_desk_conversations(
    request: Request, staff: Staff, mode: ReceptionMode | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 30, offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
) -> DeskList:
    rows = request.app.state.conversation_repository.list_desk_conversations(staff.shop_id, mode, limit + 1, offset)
    return DeskList(items=rows[:limit], has_more=len(rows) > limit)


@router.get("/desk/conversations/{conversation_id}")
def get_desk_conversation(conversation_id: UUID, request: Request, staff: Staff) -> DeskConversationDetail:
    try:
        row = request.app.state.conversation_repository.read_desk_conversation(conversation_id, staff.shop_id)
    except ConversationNotFoundError as error:
        raise HTTPException(status_code=404, detail="Conversation not found") from error
    return DeskConversationDetail.model_validate(row)


@router.patch("/shops/{shop_id}/auto-reply")
async def set_shop_auto_reply(shop_id: str, payload: AutoReplyUpdate, request: Request, staff: Staff) -> AutoReplyUpdate:
    if shop_id != staff.shop_id:
        raise HTTPException(status_code=404, detail="Shop not found")
    await run_in_threadpool(
        request.app.state.conversation_repository.set_shop_auto_reply, shop_id, payload.enabled,
    )
    cache = getattr(request.app.state, "redis_cache", None)
    if cache is not None:
        await cache.invalidate_desk_settings(shop_id)
    return payload


class SavedReturnPolicy(BaseModel):
    text: str
    version: int


@router.post("/knowledge")
async def save_return_policy(payload: ReturnPolicyUpdate, request: Request, staff: Staff) -> SavedReturnPolicy:
    try:
        version = await run_in_threadpool(
            request.app.state.conversation_repository.save_return_policy,
            staff.shop_id, staff.agent_id, payload.text, payload.expected_version,
        )
    except PolicyVersionConflictError as error:
        raise HTTPException(status_code=409, detail="Shop return policy version changed") from error
    cache = getattr(request.app.state, "redis_cache", None)
    if cache is not None:
        await cache.invalidate_desk_settings(staff.shop_id)
    return SavedReturnPolicy(text=payload.text, version=version)


class CatalogList(BaseModel):
    items: list[CatalogProduct]
    has_more: bool


class CatalogFAQResult(BaseModel):
    facts: list[CatalogFact]


@router.get("/desk/products")
def get_catalog(
    request: Request, staff: Staff, limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
) -> CatalogList:
    products = request.app.state.conversation_repository.list_catalog_products(staff.shop_id, limit + 1, offset)
    return CatalogList(items=products[:limit], has_more=len(products) > limit)


@router.post("/desk/products/generate-faq")
async def draft_catalog_faq(payload: CatalogFAQRequest, staff: Staff) -> CatalogFAQResult:
    try:
        limits = AgentLimits.from_env()
        model = OpenAICompatibleModel.from_env(limits=limits)
    except (ModelConfigurationError, ValueError) as error:
        raise HTTPException(status_code=503, detail="请检查服务端模型配置。") from error
    try:
        facts = await generate_catalog_faq(model, payload, limits)
    except FAQSourceError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail="生成问答超时，请稍后重试。") from error
    except FAQResponseError as error:
        raise HTTPException(status_code=502, detail="模型的问答结果未通过资料校验，请重试。") from error
    except Exception as error:
        raise HTTPException(status_code=502, detail="暂时无法生成问答，请检查模型连接。") from error
    finally:
        await model.aclose()
    return CatalogFAQResult(facts=facts)


@router.post("/desk/products")
def publish_catalog(payload: CatalogPublish, request: Request, staff: Staff) -> CatalogProduct:
    try:
        return request.app.state.conversation_repository.publish_catalog_product(staff.shop_id, staff.agent_id, payload)
    except CatalogVersionConflictError as error:
        raise HTTPException(status_code=409, detail="Product knowledge version changed") from error
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="SKU 与交易规则不一致，请核对 SKU 编号和议价价格。") from error
