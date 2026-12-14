from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints

from schemas.conversations import ReceptionVersion
from schemas.copilot import ItemCardPayload

NonBlankString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MessageDirection = Literal["inbound", "outbound"]
MessageSource = Literal["customer", "assistant", "human"]
DeliveryStatus = Literal["pending", "sent", "failed", "unknown", "canceled"]


class MessageCreate(BaseModel):
    client_message_id: NonBlankString
    text: NonBlankString
    item_card: ItemCardPayload | None = None
    image_urls: Annotated[list[HttpUrl], Field(max_length=4)] = Field(default_factory=list)


class HumanMessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_message_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    reception_version: ReceptionVersion


class MessageAccepted(BaseModel):
    message_id: UUID


class MessageItem(BaseModel):
    message_id: UUID
    direction: MessageDirection
    source: MessageSource
    text: str
    delivery_status: DeliveryStatus | None = None
    client_message_id: str | None = None
    channel_message_id: str | None = None
    created_at: datetime


class MessageListResponse(BaseModel):
    conversation_id: UUID
    items: list[MessageItem]
