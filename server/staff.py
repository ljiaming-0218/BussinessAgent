from dataclasses import dataclass
from hmac import compare_digest
from os import getenv
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from database.repository import DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID


_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class DemoStaff:
    shop_id: str
    agent_id: str


def require_demo_staff(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> DemoStaff:
    token = getenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "").strip()
    shop_id = getenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", DEMO_SHOP_ID).strip()
    agent_id = getenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "local-demo-agent").strip()
    if not token or token == "<staff-token>" or shop_id not in (DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID) or not agent_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo staff access is unavailable")
    if credentials is None or not compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid demo staff credentials are required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return DemoStaff(shop_id, agent_id)
