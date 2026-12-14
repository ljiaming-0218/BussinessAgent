from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool

from database.repository import (
    ConversationAlreadyTakenError,
    ConversationNotFoundError,
    DuplicateMessageConflictError,
    ProductNotFoundError,
    ReceptionConflictError,
    WidgetSessionExpiredError,
)
from schemas.conversations import (
    ConversationAutoResumed,
    ConversationCreate,
    ConversationCreated,
    ConversationTakenOver,
    ResumeAutoRequest,
)
from schemas.messages import (
    HumanMessageCreate,
    MessageAccepted,
    MessageCreate,
    MessageItem,
    MessageListResponse,
)
from server.staff import DemoStaff, require_demo_staff
from server.widget import widget_message_token

router = APIRouter(prefix="/api/v1")
WidgetToken = Annotated[bytes | None, Depends(widget_message_token)]


@router.post("/demo/conversations", status_code=status.HTTP_201_CREATED)
def create_demo_conversation(
    request: Request, payload: ConversationCreate | None = None
) -> ConversationCreated:
    payload = payload or ConversationCreate()
    try:
        conversation_id = request.app.state.conversation_service.create_conversation(
            payload.product_id,
            multiple_orders=payload.order_scenario == "multiple",
            shop_id=payload.shop_id,
        )
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        ) from exc
    return ConversationCreated(conversation_id=conversation_id)


@router.post("/conversations/{conversation_id}/takeover")
def take_over_conversation(
    conversation_id: UUID, request: Request, staff: Annotated[DemoStaff, Depends(require_demo_staff)]
) -> ConversationTakenOver:
    try:
        reception = request.app.state.conversation_service.take_over_conversation(
            conversation_id, staff.shop_id, staff.agent_id
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found") from exc
    except ConversationAlreadyTakenError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conversation already assigned") from exc
    return ConversationTakenOver.model_validate(reception)


@router.post("/conversations/{conversation_id}/human-messages", status_code=status.HTTP_202_ACCEPTED)
def post_human_message(
    conversation_id: UUID, payload: HumanMessageCreate, request: Request,
    staff: Annotated[DemoStaff, Depends(require_demo_staff)],
) -> MessageAccepted:
    try:
        message_id = request.app.state.conversation_service.send_human_message(
            conversation_id, staff.shop_id, staff.agent_id, payload.reception_version,
            payload.client_message_id, payload.text,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found") from exc
    except DuplicateMessageConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conflicting human message request") from exc
    except ReceptionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conversation assignment or version changed") from exc
    return MessageAccepted(message_id=message_id)


@router.post("/conversations/{conversation_id}/resume-auto")
def resume_auto(
    conversation_id: UUID, payload: ResumeAutoRequest, request: Request,
    staff: Annotated[DemoStaff, Depends(require_demo_staff)],
) -> ConversationAutoResumed:
    try:
        reception = request.app.state.conversation_service.resume_auto(
            conversation_id, staff.shop_id, staff.agent_id, payload.reception_version
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found") from exc
    except ReceptionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conversation assignment or version changed") from exc
    return ConversationAutoResumed.model_validate(reception)


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=status.HTTP_201_CREATED,
)
async def post_message(
    conversation_id: UUID, payload: MessageCreate, request: Request, widget_token: WidgetToken,
) -> MessageAccepted:
    if widget_token is not None and (
        len(payload.text) > 2000 or len(payload.client_message_id) > 128
        or "\x00" in payload.text or "\x00" in payload.client_message_id
    ):
        raise HTTPException(status_code=422, detail="Invalid widget message length or text")
    cache = getattr(request.app.state, "redis_cache", None)
    if cache is not None:
        identity = await run_in_threadpool(
            request.app.state.conversation_repository.read_conversation_rate_limit_identity,
            conversation_id,
        )
        if identity is not None:
            shop_id, customer_id = identity
            allowed, retry_after = await cache.check_inbound_rate_limit(shop_id, customer_id)
            if not allowed:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many messages; please slow down",
                    headers={"Retry-After": str(retry_after)},
                )
    try:
        message_id = await run_in_threadpool(
            request.app.state.conversation_service.record_inbound_message,
            conversation_id=conversation_id,
            client_message_id=payload.client_message_id,
            text=payload.text,
            item_card=payload.item_card,
            image_urls=[str(url) for url in payload.image_urls],
            widget_token_hash=widget_token,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except DuplicateMessageConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate client_message_id with different text",
        ) from exc
    except WidgetSessionExpiredError as exc:
        raise HTTPException(status_code=401, detail="Widget session expired") from exc

    return MessageAccepted(message_id=message_id)


@router.get("/conversations/{conversation_id}/messages")
def list_messages(
    conversation_id: UUID, request: Request, response: Response, widget_token: WidgetToken,
) -> MessageListResponse:
    try:
        records = request.app.state.conversation_service.list_messages(
            conversation_id=conversation_id, widget_token_hash=widget_token,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
            headers={"Cache-Control": "no-store"},
        ) from exc
    except WidgetSessionExpiredError as exc:
        raise HTTPException(status_code=401, detail="Widget session expired", headers={"Cache-Control": "no-store"}) from exc

    response.headers["Cache-Control"] = "no-store"

    items = [
        MessageItem(
            message_id=record.message_id,
            direction=record.direction,
            source=record.source,
            text=record.text,
            delivery_status=record.delivery_status,
            client_message_id=record.client_message_id,
            channel_message_id=record.channel_message_id,
            created_at=record.created_at,
        )
        for record in records
    ]
    return MessageListResponse(conversation_id=conversation_id, items=items)
