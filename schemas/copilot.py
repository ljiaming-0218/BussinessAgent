from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StrictBool, StringConstraints

from agent.l1_triage import TriagePriority, TriageTag
from schemas.catalog import CatalogAlias, CatalogQuestion


OperationMode = Literal["auto", "copilot", "shadow"]
SuggestionStatus = Literal["pending", "adopted", "edited", "dismissed", "auto_sent"]


class ItemCardPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID | None = None
    source_url: HttpUrl | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    compare: StrictBool = False


class CopilotSuggestionItem(BaseModel):
    suggestion_id: int
    conversation_id: UUID
    trigger_message_id: UUID | None
    turn_task_id: int | None
    operation_mode: OperationMode
    triage_tag: TriageTag
    priority: TriagePriority
    action: Literal["reply", "clarify", "handoff"]
    summary: str
    draft_text: str | None
    handoff_reason: str | None
    image_summary: str | None
    evidence_ids: list[str] = Field(default_factory=list)
    safety_blocked: bool = False
    status: SuggestionStatus
    adopted_by: str | None = None
    final_text: str | None = None
    created_at: datetime
    resolved_at: datetime | None = None


class CopilotContextProduct(BaseModel):
    product_id: UUID
    version: int
    title: str
    source_url: str


class CopilotConversationResponse(BaseModel):
    conversation_id: UUID
    operation_mode: OperationMode
    bound_products: list[CopilotContextProduct] = Field(default_factory=list)
    latest: CopilotSuggestionItem | None = None
    items: list[CopilotSuggestionItem] = Field(default_factory=list)


class CopilotAdoptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["adopted", "edited", "dismissed"] = "adopted"
    final_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)] | None = None
    send: StrictBool = False
    reception_version: Annotated[int, Field(strict=True, ge=0)] | None = None
    client_message_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None


class CopilotAdoptResponse(BaseModel):
    suggestion: CopilotSuggestionItem
    sent_message_id: UUID | None = None


class OperationModeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: OperationMode


class PromoteReplyToFaqRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliases: Annotated[list[CatalogAlias], Field(min_length=1, max_length=10)]
    answer_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=480, pattern=r"^[^\x00]+$")]
    question: CatalogQuestion | None = None
    expected_version: Annotated[int, Field(strict=True, ge=1, le=9223372036854775807)] | None = None
