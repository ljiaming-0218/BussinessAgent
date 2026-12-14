from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from database.catalog import CatalogVersionConflictError
from database.repository import (
    ConversationNotFoundError,
    DuplicateMessageConflictError,
    MissingSuggestionTextError,
    ReceptionConflictError,
)
from schemas.catalog import CatalogFact, CatalogProduct
from schemas.copilot import (
    CopilotAdoptRequest,
    CopilotAdoptResponse,
    CopilotConversationResponse,
    OperationModeUpdate,
    PromoteReplyToFaqRequest,
)
from server.staff import DemoStaff, require_demo_staff


def prevent_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1", dependencies=[Depends(prevent_caching)])
Staff = Annotated[DemoStaff, Depends(require_demo_staff)]


@router.get("/desk/conversations/{conversation_id}/copilot")
def get_copilot_conversation(
    conversation_id: UUID,
    request: Request,
    staff: Staff,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> CopilotConversationResponse:
    try:
        data = request.app.state.conversation_repository.read_copilot_conversation(
            conversation_id, staff.shop_id, limit=limit,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc
    return CopilotConversationResponse.model_validate(data)


@router.post("/desk/copilot/{suggestion_id}/adopt")
def adopt_copilot_suggestion(
    suggestion_id: int,
    payload: CopilotAdoptRequest,
    request: Request,
    staff: Staff,
) -> CopilotAdoptResponse:
    repo = request.app.state.conversation_repository
    if not payload.send:
        suggestion = repo.adopt_copilot_suggestion(
            suggestion_id, staff.shop_id, staff.agent_id, action=payload.action, final_text=payload.final_text,
        )
        if suggestion is None:
            raise HTTPException(status_code=404, detail="Copilot suggestion not found")
        return CopilotAdoptResponse(suggestion=suggestion)

    if payload.action == "dismissed":
        raise HTTPException(status_code=422, detail="Dismissed suggestion cannot be sent")
    if payload.reception_version is None or not payload.client_message_id:
        raise HTTPException(status_code=422, detail="send=true requires reception_version and client_message_id")
    try:
        suggestion, sent_message_id = repo.adopt_and_enqueue_copilot(
            suggestion_id, staff.shop_id, staff.agent_id, action=payload.action, final_text=payload.final_text,
            reception_version=payload.reception_version, client_message_id=payload.client_message_id,
        )
    except MissingSuggestionTextError as exc:
        raise HTTPException(status_code=422, detail="No text available to send") from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Suggestion or conversation not found") from exc
    except DuplicateMessageConflictError as exc:
        raise HTTPException(status_code=409, detail="Conflicting human message request") from exc
    except ReceptionConflictError as exc:
        raise HTTPException(status_code=409, detail="Conversation assignment or version changed") from exc

    # Legacy field: this identifies the queued message, not confirmed delivery.
    return CopilotAdoptResponse(suggestion=suggestion, sent_message_id=sent_message_id)


@router.patch("/shops/{shop_id}/copilot-mode")
def set_shop_copilot_mode(
    shop_id: str,
    payload: OperationModeUpdate,
    request: Request,
    staff: Staff,
) -> OperationModeUpdate:
    if shop_id != staff.shop_id:
        raise HTTPException(status_code=404, detail="Shop not found")
    request.app.state.conversation_repository.set_shop_operation_mode(shop_id, payload.mode)
    return payload


@router.post("/desk/products/{product_id}/faqs/from-reply")
def promote_reply_to_faq(
    product_id: UUID,
    payload: PromoteReplyToFaqRequest,
    request: Request,
    staff: Staff,
) -> CatalogProduct:
    fact = CatalogFact(
        aliases=payload.aliases,
        text=payload.answer_text,
        question=payload.question,
        imported=False,
    )
    try:
        return request.app.state.conversation_repository.promote_reply_to_product_faq(
            staff.shop_id,
            staff.agent_id,
            product_id,
            fact,
            expected_version=payload.expected_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Catalog product not found") from exc
    except CatalogVersionConflictError as exc:
        raise HTTPException(status_code=409, detail="Product knowledge version changed") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
