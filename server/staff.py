from dataclasses import dataclass
from hmac import compare_digest
from os import getenv
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from database.repository import DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID


STAFF_SESSION_COOKIE = "ba_staff_session"
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class DemoStaff:
    shop_id: str
    agent_id: str
    display_name: str | None = None
    username: str | None = None
    role: str = "owner"


def require_demo_staff(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> DemoStaff:
    cookie_token = request.cookies.get(STAFF_SESSION_COOKIE)
    if cookie_token:
        repository = getattr(request.app.state, "conversation_repository", None)
        if repository is not None:
            user = repository.read_staff_session(cookie_token)
            if user is not None:
                return DemoStaff(
                    shop_id=user.shop_id,
                    agent_id=user.username,
                    display_name=user.display_name,
                    username=user.username,
                    role=user.role,
                )

    token = getenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "").strip()
    shop_id = getenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", DEMO_SHOP_ID).strip()
    agent_id = getenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "local-demo-agent").strip()

    if credentials is not None:
        if not token or token == "<staff-token>" or shop_id not in (DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID) or not agent_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo staff access is unavailable")
        if not compare_digest(credentials.credentials.encode(), token.encode()):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid demo staff credentials are required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return DemoStaff(shop_id=shop_id, agent_id=agent_id, display_name=agent_id, username=agent_id)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid staff credentials are required",
        headers={"WWW-Authenticate": "Bearer"},
    )
