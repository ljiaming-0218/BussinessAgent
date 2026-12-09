from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from database.repository import WidgetSession
from server.widget import SESSION_LIFETIME, SiteKey, WidgetSite, hash_widget_token, read_customer_assertion


router = APIRouter()


class WidgetSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_assertion: Annotated[str, StringConstraints(min_length=1, max_length=1068)] | None = None


class WidgetSessionCreated(BaseModel):
    conversation_id: UUID
    session_token: str


def _resolve_site(request: Request, site_key: str) -> WidgetSite:
    site = request.app.state.widget_sites.get(site_key)
    if site is None:
        raise HTTPException(status_code=404, detail="Widget site not found")
    return site


def _session_origin_headers(request: Request, site: WidgetSite) -> dict[str, str]:
    origin = request.headers.get("origin")
    if origin not in site.origins:
        raise HTTPException(status_code=403, detail="Widget origin is not allowed", headers={"Vary": "Origin"})
    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin", "Cache-Control": "no-store"}


@router.get("/widget/chat", response_class=HTMLResponse)
def widget_chat(request: Request, site_key: SiteKey) -> HTMLResponse:
    site = _resolve_site(request, site_key)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="chat.html",
        context={"widget_origins": site.origins},
        headers={
            "Content-Security-Policy": "frame-ancestors " + " ".join(site.origins),
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )


@router.options("/api/v1/widget/sessions", include_in_schema=False)
def widget_session_preflight(request: Request, site_key: SiteKey) -> Response:
    headers = _session_origin_headers(request, _resolve_site(request, site_key))
    headers.update({"Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type"})
    return Response(status_code=204, headers=headers)


@router.post("/api/v1/widget/sessions", status_code=201)
def create_widget_session(
    request: Request, response: Response, site_key: SiteKey, payload: WidgetSessionCreate,
) -> WidgetSessionCreated:
    site = _resolve_site(request, site_key)
    headers = _session_origin_headers(request, site)
    response.headers.update(headers)
    customer_id = None
    if payload.customer_assertion is not None:
        customer_id = read_customer_assertion(payload.customer_assertion, site_key, site)
        if customer_id is None:
            raise HTTPException(status_code=401, detail="Invalid storefront customer assertion", headers=headers)

    token = token_urlsafe(32)
    session = WidgetSession(
        customer_id=customer_id or f"widget-guest:{uuid4().hex}",
        verified_customer=customer_id is not None,
        token_hash=hash_widget_token(token),
        lifetime=SESSION_LIFETIME,
    )
    conversation_id = request.app.state.conversation_service.create_conversation(shop_id=site.shop_id, widget_session=session)
    return WidgetSessionCreated(conversation_id=conversation_id, session_token=token)
