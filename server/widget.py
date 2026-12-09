from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as DecodeError
from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest, digest
from re import fullmatch
from time import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import (
    BaseModel, ConfigDict, Field, SecretStr, StringConstraints, TypeAdapter, ValidationError, field_validator,
)

from database.repository import DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID


SESSION_LIFETIME = timedelta(minutes=30)
ASSERTION_SECONDS = 300
ASSERTION_AUDIENCE = "bussiness-agent-widget"
SiteKey = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]
CustomerId = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.@-]+$")]
DemoShopId = Literal[DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID]


class WidgetSite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    shop_id: DemoShopId
    origins: Annotated[tuple[str, ...], Field(min_length=1, max_length=16)]
    customer_assertion_secret: SecretStr | None = None

    @field_validator("origins")
    @classmethod
    def validate_origins(cls, origins: tuple[str, ...]) -> tuple[str, ...]:
        for origin in origins:
            if not fullmatch(r"https?://[a-z0-9.-]+(?::[1-9][0-9]{0,4})?", origin):
                raise ValueError("Expected a browser origin with a lowercase ASCII host and optional port")
            parsed = urlsplit(origin)
            if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1"):
                raise ValueError("HTTP origins must be loopback")
            if parsed.port == (443 if parsed.scheme == "https" else 80):
                raise ValueError("Omit the default port")
        return tuple(dict.fromkeys(origins))

    @field_validator("customer_assertion_secret")
    @classmethod
    def validate_secret(cls, secret: SecretStr | None) -> SecretStr | None:
        if secret is not None and len(secret.get_secret_value().encode()) < 32:
            raise ValueError("Expected a secret of at least 32 bytes")
        return secret


def load_widget_sites(raw: str) -> dict[str, WidgetSite]:
    try:
        return TypeAdapter(dict[SiteKey, WidgetSite]).validate_json(raw or "{}")
    except ValidationError:
        raise RuntimeError("Invalid BUSSINESS_AGENT_WIDGET_SITES configuration") from None


class CustomerClaims(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    iss: SiteKey
    aud: Literal[ASSERTION_AUDIENCE]
    shop_id: DemoShopId
    sub: CustomerId
    iat: int
    exp: int


def _base64url(raw: bytes) -> str:
    return urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def issue_customer_assertion(site_key: str, site: WidgetSite, customer_id: str) -> str:
    """Create an assertion after the storefront server authenticates its customer."""
    if site.customer_assertion_secret is None:
        raise ValueError("Customer assertions are unavailable on this website")
    now = int(time())
    claims = CustomerClaims(
        iss=site_key, aud=ASSERTION_AUDIENCE, shop_id=site.shop_id, sub=customer_id, iat=now, exp=now + ASSERTION_SECONDS,
    )
    payload = _base64url(claims.model_dump_json().encode())
    signature = digest(site.customer_assertion_secret.get_secret_value().encode(), payload.encode(), "sha256")
    return f"{payload}.{_base64url(signature)}"


def read_customer_assertion(assertion: str, site_key: str, site: WidgetSite) -> str | None:
    secret = site.customer_assertion_secret
    if secret is None or not fullmatch(r"[A-Za-z0-9_-]{1,1024}\.[A-Za-z0-9_-]{43}", assertion):
        return None
    payload, signature = assertion.split(".")
    expected = digest(secret.get_secret_value().encode(), payload.encode(), "sha256")
    if not compare_digest(signature, _base64url(expected)):
        return None
    try:
        claims = CustomerClaims.model_validate_json(urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (DecodeError, ValidationError):
        return None
    now = int(time())
    if claims.iss != site_key or claims.shop_id != site.shop_id:
        return None
    if not claims.iat <= now < claims.exp <= claims.iat + ASSERTION_SECONDS:
        return None
    return claims.sub


def hash_widget_token(token: str) -> bytes:
    return sha256(token.encode()).digest()


_bearer = HTTPBearer(auto_error=False)


def widget_message_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> bytes | None:
    return hash_widget_token(credentials.credentials) if credentials else None
