from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

router = APIRouter()


@router.get("/demo/chat", response_class=HTMLResponse)
async def demo_chat_page(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="chat.html",
    )


@router.get("/desk", response_class=HTMLResponse)
async def desk_page(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(request=request, name="desk.html")
