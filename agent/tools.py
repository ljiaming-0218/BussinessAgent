from collections.abc import Awaitable, Callable
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from memory.context import parse_order_suffix as parse_order_suffix
from schemas.conversations import OrderLookupRequest, OrderSuffix
from schemas.messages import NonBlankString


class SupportEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: NonBlankString
    text: NonBlankString
    source: NonBlankString


class OrderLookupScope(BaseModel):
    """Identity from the authenticated server-side conversation context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    conversation_id: UUID
    shop_id: NonBlankString
    customer_id: NonBlankString


class OrderLookupResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence: tuple[SupportEvidence, ...] = ()
    candidate_suffixes: tuple[OrderSuffix, ...] = ()


OrderLookup = Callable[[OrderLookupScope, OrderLookupRequest], Awaitable[OrderLookupResult]]
