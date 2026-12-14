from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from database.catalog import CatalogVersionConflictError
from database.drafts import DraftNotFoundError
from schemas.catalog import CatalogProduct
from schemas.drafts import (
    DraftStatus,
    ListingDraftCreate,
    ListingDraftItem,
    ListingDraftList,
    ListingDraftPromote,
    ListingDraftUpdate,
)
from server.staff import DemoStaff, require_demo_staff

from .desk import prevent_caching


router = APIRouter(prefix="/api/v1/desk/drafts", dependencies=[Depends(prevent_caching)])
Staff = Annotated[DemoStaff, Depends(require_demo_staff)]


class DraftPromoteResult(BaseModel):
    draft: ListingDraftItem
    product: CatalogProduct


@router.get("")
def list_listing_drafts(
    request: Request,
    staff: Staff,
    status: DraftStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
) -> ListingDraftList:
    items = request.app.state.conversation_repository.list_listing_drafts(
        staff.shop_id, status=status, limit=limit + 1, offset=offset,
    )
    return ListingDraftList(items=items[:limit], has_more=len(items) > limit)


@router.post("")
def create_listing_draft(
    payload: ListingDraftCreate, request: Request, staff: Staff,
) -> ListingDraftItem:
    return request.app.state.conversation_repository.create_listing_draft(
        staff.shop_id, staff.agent_id, payload,
    )


@router.patch("/{draft_id}")
def update_listing_draft(
    draft_id: UUID, payload: ListingDraftUpdate, request: Request, staff: Staff,
) -> ListingDraftItem:
    try:
        return request.app.state.conversation_repository.update_listing_draft(
            staff.shop_id, draft_id, payload,
        )
    except DraftNotFoundError as error:
        raise HTTPException(status_code=404, detail="Listing draft not found") from error


@router.delete("/{draft_id}")
def delete_listing_draft(draft_id: UUID, request: Request, staff: Staff) -> dict[str, bool]:
    try:
        request.app.state.conversation_repository.delete_listing_draft(staff.shop_id, draft_id)
    except DraftNotFoundError as error:
        raise HTTPException(status_code=404, detail="Listing draft not found") from error
    return {"deleted": True}


@router.post("/{draft_id}/promote")
def promote_listing_draft(
    draft_id: UUID, payload: ListingDraftPromote, request: Request, staff: Staff,
) -> DraftPromoteResult:
    try:
        draft, product = request.app.state.conversation_repository.promote_listing_draft(
            staff.shop_id, staff.agent_id, draft_id, payload,
        )
    except DraftNotFoundError as error:
        raise HTTPException(status_code=404, detail="Listing draft not found") from error
    except CatalogVersionConflictError as error:
        raise HTTPException(status_code=409, detail="Product catalog version changed") from error
    return DraftPromoteResult(draft=draft, product=product)
