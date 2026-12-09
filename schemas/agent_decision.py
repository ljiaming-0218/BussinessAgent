from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .messages import NonBlankString


AgentScene = Literal["pre_sale", "in_sale", "after_sale"]


class AgentDecision(BaseModel):
    """Structured result produced by the customer support agent."""

    model_config = ConfigDict(extra="forbid")

    scene: AgentScene
    action: Literal["reply", "clarify", "handoff"]
    text: NonBlankString | None = None
    evidence_ids: list[NonBlankString] = Field(default_factory=list)
    handoff_reason: NonBlankString | None = None

    @model_validator(mode="after")
    def validate_action_fields(self) -> Self:
        if self.action == "handoff":
            if self.handoff_reason is None or self.text is not None:
                raise ValueError("handoff requires handoff_reason and an empty text field")
        elif self.text is None or self.handoff_reason is not None:
            raise ValueError("reply and clarify require text and an empty handoff_reason field")
        return self
