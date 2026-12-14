from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, StringConstraints

from server.staff import STAFF_SESSION_COOKIE, DemoStaff, require_demo_staff


def prevent_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1/auth", dependencies=[Depends(prevent_caching)])


class StaffLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    remember: bool = True


class StaffProfile(BaseModel):
    username: str
    display_name: str
    shop_id: str
    role: str


@router.post("/login")
def staff_login(payload: StaffLoginRequest, request: Request, response: Response) -> StaffProfile:
    repository = request.app.state.conversation_repository
    user = repository.authenticate_staff(payload.username, payload.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号或密码不正确",
        )
    lifetime = timedelta(days=7) if payload.remember else timedelta(hours=12)
    raw_token = repository.create_staff_session(user.user_id, lifetime)
    max_age = int(lifetime.total_seconds()) if payload.remember else None
    response.set_cookie(
        key=STAFF_SESSION_COOKIE,
        value=raw_token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=max_age,
    )
    return StaffProfile(
        username=user.username,
        display_name=user.display_name,
        shop_id=user.shop_id,
        role=user.role,
    )


@router.post("/logout")
def staff_logout(request: Request, response: Response) -> dict[str, bool]:
    raw_token = request.cookies.get(STAFF_SESSION_COOKIE)
    if raw_token:
        request.app.state.conversation_repository.delete_staff_session(raw_token)
    response.delete_cookie(key=STAFF_SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def staff_me(staff: Annotated[DemoStaff, Depends(require_demo_staff)]) -> StaffProfile:
    return StaffProfile(
        username=staff.username or staff.agent_id,
        display_name=staff.display_name or staff.agent_id,
        shop_id=staff.shop_id,
        role=staff.role,
    )
