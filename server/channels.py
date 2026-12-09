from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4


@dataclass(frozen=True)
class DeliveryReceipt:
    """Result returned by a channel adapter after attempting to send a message."""

    ok: bool
    delivery_status: Literal["sent", "failed"]
    channel_message_id: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class LocalInboxMessage:
    """Outbound message delivered to a conversation's local customer inbox."""

    channel_message_id: str
    conversation_id: UUID
    text: str
    sent_at: datetime


class LocalChannelAdapter:
    """In-memory local channel adapter used for demo chat and stage 0 delivery."""

    def __init__(self) -> None:
        self._inboxes: dict[UUID, list[LocalInboxMessage]] = {}

    def send_text(self, conversation_id: UUID, text: str) -> DeliveryReceipt:
        """Deliver an outbound text message to the conversation's local inbox."""
        receipt = self.prepare_delivery(text)
        channel_message_id = receipt.channel_message_id
        if channel_message_id is None:
            return receipt

        inbox = self._inboxes.setdefault(conversation_id, [])
        inbox.append(
            LocalInboxMessage(
                channel_message_id=channel_message_id,
                conversation_id=conversation_id,
                text=text,
                sent_at=datetime.now(UTC),
            )
        )
        return receipt

    @staticmethod
    def prepare_delivery(text: str) -> DeliveryReceipt:
        """Prepare a receipt for a local delivery committed by the caller."""
        if not text.strip():
            return DeliveryReceipt(
                ok=False,
                delivery_status="failed",
                error="Outbound text must not be empty",
            )

        return DeliveryReceipt(
            ok=True,
            delivery_status="sent",
            channel_message_id=f"local-{uuid4()}",
        )

    def list_inbox(self, conversation_id: UUID) -> list[LocalInboxMessage]:
        """Return a copy of outbound messages delivered to the local inbox."""
        return list(self._inboxes.get(conversation_id, []))
