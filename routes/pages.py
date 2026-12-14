from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

router = APIRouter()
STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "static"


def _static_version() -> int:
    try:
        return int(max((p.stat().st_mtime for p in STATIC_DIR.iterdir() if p.is_file()), default=0))
    except OSError:
        return 0


@router.get("/demo/chat", response_class=HTMLResponse)
async def demo_chat_page(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="chat.html",
    )


@router.get("/desk", response_class=HTMLResponse)
async def desk_page(request: Request) -> HTMLResponse:
    response = request.app.state.templates.TemplateResponse(
        request=request,
        name="desk.html",
        context={"asset_v": _static_version()},
    )
    response.headers["Cache-Control"] = "no-store"
    return response
