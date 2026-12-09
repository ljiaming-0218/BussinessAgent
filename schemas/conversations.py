from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


OrderSuffix = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")]
ReceptionVersion = Annotated[int, Field(ge=0, strict=True)]


class OrderLookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    suffix: OrderSuffix | None = None
    explicit_suffix: bool = False
    use_current_order: bool = False


class ConversationCreate(BaseModel):
    product_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    order_scenario: Literal["single", "multiple"] = "single"
    shop_id: Literal["demo-shop", "demo-shop-b"] = "demo-shop"


class ConversationCreated(BaseModel):
    conversation_id: UUID


class ConversationTakenOver(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation_id: UUID
    reception_mode: Literal["human"]
    reception_version: int
    assigned_agent_id: str
    taken_over_at: datetime


class ResumeAutoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reception_version: ReceptionVersion


class ConversationAutoResumed(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation_id: UUID
    reception_mode: Literal["auto"]
    reception_version: int
