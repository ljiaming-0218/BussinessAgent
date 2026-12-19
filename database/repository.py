from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from threading import Lock
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent.retrieval import KnowledgeEntry
from memory.context import ProductSelection, requests_human
from schemas.catalog import CatalogFact, CatalogProduct, CatalogPublish, CatalogSource
from schemas.conversations import OrderLookupRequest
from schemas.copilot import CopilotSuggestionItem, ItemCardPayload, OperationMode
from schemas.drafts import (
    DraftPlatform,
    DraftSKU,
    DraftStatus,
    ListingDraftCreate,
    ListingDraftItem,
    ListingDraftPromote,
    ListingDraftUpdate,
)

from . import catalog, copilot, drafts, staff_auth
from .staff_auth import StaffAccount


DEFAULT_DEMO_PRODUCT_ID = "demo-a"
DEMO_PRODUCT_SPECS = (
    (DEFAULT_DEMO_PRODUCT_ID, 60, 40),
    ("demo-b", 80, 50),
)
DEMO_SHOP_ID = "demo-shop"
SECOND_DEMO_SHOP_ID = "demo-shop-b"
DEMO_RETURN_POLICY = (
    "请从订单详情页发起退货申请。申请通过后，"
    "按售后页面显示的地址寄回商品，并在该页面填写物流单号。"
)
DEMO_CUSTOMER_ID = "demo-customer"
DEMO_ORDER_ID = "demo-order-1234"
DEMO_MULTI_CUSTOMER_ID = "demo-multi-customer"
DEMO_MULTI_FIRST_ORDER_ID = "demo-multi-order-1234"
DEMO_MULTI_SECOND_ORDER_ID = "demo-multi-order-5678"
SECOND_DEMO_ORDER_ID = "demo-shop-b-order-1234"
SECOND_DEMO_MULTI_FIRST_ORDER_ID = "demo-shop-b-multi-order-1234"
SECOND_DEMO_MULTI_SECOND_ORDER_ID = "demo-shop-b-multi-order-9012"
ReplyIntent = Literal["product", "previous_product", "order", "return_policy"]
ReceptionMode = Literal["auto", "waiting_human", "human"]
SHOP_AUTO_DISABLED_REASON = "店铺已关闭自动接待"


_DESK_CONVERSATION_SELECT = """
    SELECT conversation.conversation_id, customer.customer_id, conversation.reception_mode,
           conversation.reception_version, conversation.assigned_agent_id,
           CASE WHEN conversation.reception_mode = 'auto' AND turn.status = 'handoff' THEN 'waiting_human'
                ELSE conversation.reception_mode END AS desk_mode,
           CASE WHEN turn.status = 'handoff' THEN turn.handoff_reason END AS handoff_reason,
           latest.text AS latest_text, latest.created_at AS latest_at,
           'local' AS channel
    FROM conversation_customers customer JOIN conversations conversation USING (conversation_id)
    LEFT JOIN LATERAL (
        SELECT left(text, 180) AS text, created_at FROM messages
        WHERE conversation_id = conversation.conversation_id ORDER BY sequence DESC LIMIT 1
    ) latest ON true
    LEFT JOIN LATERAL (
        SELECT status, handoff_reason FROM agent_turns
        WHERE conversation_id = conversation.conversation_id
          AND reception_version = conversation.reception_version - CASE WHEN conversation.reception_mode = 'human'
                                                                        THEN 1 ELSE 0 END
          AND status IN ('reply', 'clarify', 'handoff')
          AND handoff_reason IS DISTINCT FROM %(disabled_reason)s
          AND handoff_reason IS DISTINCT FROM '会话已由坐席接管'
        ORDER BY task_id DESC LIMIT 1
    ) turn ON true
    WHERE customer.shop_id = %(shop_id)s
      AND (customer.customer_id IN (%(customer)s, %(multi_customer)s)
           OR EXISTS (SELECT 1 FROM widget_sessions session WHERE session.conversation_id = conversation.conversation_id))
"""


class ConversationNotFoundError(Exception):
    """The requested conversation does not exist."""


class WidgetSessionExpiredError(Exception):
    """The widget credential has expired."""


class DuplicateMessageConflictError(Exception):
    """A client message ID was reused with different text."""


class ProductNotFoundError(Exception):
    """The requested product does not exist."""


class CustomerNoteSourceError(Exception):
    """A confirmed note requires an inbound customer message in the same demo conversation."""


class ConversationAlreadyTakenError(Exception):
    """The conversation is assigned to another agent."""


class ReceptionConflictError(Exception):
    """The requested reception version is stale or is assigned to a different agent."""


class MissingSuggestionTextError(Exception):
    """The requested suggestion has no sendable text."""


class PolicyVersionConflictError(Exception):
    """The policy was edited after the current draft was opened."""


@dataclass(frozen=True)
class ConversationReception:
    conversation_id: UUID
    reception_mode: ReceptionMode
    reception_version: int
    assigned_agent_id: str | None
    taken_over_at: datetime | None


@dataclass(frozen=True)
class ProductSpec:
    large_length_cm: int
    large_width_cm: int


@dataclass(frozen=True)
class PreviousProductLookup:
    spec: ProductSpec | None = None
    note_id: int | None = None


@dataclass(frozen=True)
class CustomerProductNote:
    note_id: int
    product_id: str
    source_message_id: UUID
    confirmed_by: str
    confirmed_at: datetime
    expires_at: datetime
    supersedes_note_id: int | None


@dataclass(frozen=True)
class OrderLookup:
    order_count: int
    latest_status: str | None = None
    candidate_suffixes: tuple[str, ...] = ()
    selection_failed: bool = False
    selected_suffix: str | None = None
    order_ids: tuple[str, ...] = ()
    latest_event_id: str | None = None


@dataclass(frozen=True)
class ShopPolicyLookup:
    text: str | None
    evidence_id: str | None = None


ReplyData = ProductSpec | PreviousProductLookup | OrderLookup | ShopPolicyLookup


@dataclass(frozen=True)
class MessageRecord:
    message_id: UUID
    direction: Literal["inbound", "outbound"]
    source: Literal["customer", "assistant", "human"]
    text: str
    created_at: datetime
    delivery_status: Literal["pending", "sent", "failed", "unknown", "canceled"] | None = None
    client_message_id: str | None = None
    channel_message_id: str | None = None


@dataclass(frozen=True)
class DeliveryTask:
    task_id: int
    conversation_id: UUID
    text: str


@dataclass(frozen=True)
class ConversationScope:
    shop_id: str | None
    customer_id: str | None
    product_id: str | None
    awaiting_order_choice: bool
    current_order_id: str | None = None
    explicitly_selected: bool = False
    verified_customer: bool = False

    @property
    def is_demo_customer(self) -> bool:
        return self.shop_id in (DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID) and self.customer_id in (
            DEMO_CUSTOMER_ID, DEMO_MULTI_CUSTOMER_ID
        )

    @property
    def can_lookup_orders(self) -> bool:
        return self.verified_customer or self.is_demo_customer


@dataclass(frozen=True)
class WidgetSession:
    customer_id: str
    verified_customer: bool
    token_hash: bytes
    lifetime: timedelta


@dataclass(frozen=True)
class AgentTurnTask:
    task_id: int
    conversation_id: UUID
    text: str
    received_at: datetime
    deadline: datetime
    reception_version: int
    scope: ConversationScope
    image_urls: tuple[str, ...] = ()
    merged_message_ids: tuple[UUID, ...] = ()
    operation_mode: OperationMode = "auto"


@dataclass(frozen=True)
class AgentResolution:
    action: Literal["reply", "clarify", "handoff"]
    delivery_text: str | None = None
    draft_text: str | None = None
    evidence_ids: tuple[str, ...] = ()
    handoff_reason: str | None = None
    product_selection: ProductSelection | None = None
    triage_tag: str = "pre_sale_auto_safe"
    priority: str = "normal"
    summary: str = ""
    image_summary: str | None = None
    safety_blocked: bool = False
    mark_waiting_human: bool = False


class ConversationRepository:
    def __init__(self, database_url: str, *, min_size: int = 0, max_size: int = 10) -> None:
        self._database_url = database_url
        self._min_size = min_size
        self._max_size = max_size
        self._pool: ConnectionPool[Connection[DictRow]] | None = None
        self._pool_lock = Lock()

    def initialize(self, *, seed_demo: bool = True) -> None:
        with self._connect() as connection:
            # Make initialization safe when app workers start together.
            connection.execute("SELECT pg_advisory_xact_lock(148452591, 5001)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id UUID PRIMARY KEY NOT NULL
                );
                ALTER TABLE conversations
                    ADD COLUMN IF NOT EXISTS reception_mode TEXT NOT NULL DEFAULT 'auto'
                        CHECK (reception_mode IN ('auto', 'waiting_human', 'human')),
                    ADD COLUMN IF NOT EXISTS reception_version BIGINT NOT NULL DEFAULT 0,
                    ADD COLUMN IF NOT EXISTS assigned_agent_id TEXT,
                    ADD COLUMN IF NOT EXISTS taken_over_at TIMESTAMPTZ;
                CREATE TABLE IF NOT EXISTS messages (
                    sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    message_id UUID NOT NULL UNIQUE,
                    conversation_id UUID NOT NULL REFERENCES conversations(conversation_id),
                    direction TEXT NOT NULL,
                    source TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    delivery_status TEXT,
                    client_message_id TEXT,
                    channel_message_id TEXT,
                    UNIQUE (conversation_id, client_message_id)
                );
                CREATE INDEX IF NOT EXISTS messages_by_conversation
                    ON messages (conversation_id, sequence);
                CREATE TABLE IF NOT EXISTS agent_turns (
                    task_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    trigger_message_id UUID NOT NULL UNIQUE REFERENCES messages(message_id),
                    conversation_id UUID NOT NULL REFERENCES conversations(conversation_id),
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'processing', 'reply', 'clarify', 'handoff')),
                    deadline TIMESTAMPTZ NOT NULL,
                    finished_at TIMESTAMPTZ,
                    draft_text TEXT,
                    evidence_ids TEXT[],
                    handoff_reason TEXT
                );
                CREATE INDEX IF NOT EXISTS agent_turns_pending
                    ON agent_turns (task_id) WHERE status = 'pending';
                CREATE INDEX IF NOT EXISTS agent_turns_active_by_conversation
                    ON agent_turns (conversation_id, task_id) WHERE status IN ('pending', 'processing');
                ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS reception_version BIGINT NOT NULL DEFAULT 0;
                ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS ready_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp();
                ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS merged_text TEXT;
                ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS merged_message_ids UUID[] NOT NULL DEFAULT '{}';
                ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS image_urls TEXT[] NOT NULL DEFAULT '{}';
                CREATE TABLE IF NOT EXISTS delivery_tasks (
                    task_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    trigger_message_id UUID NOT NULL REFERENCES messages(message_id),
                    conversation_id UUID NOT NULL REFERENCES conversations(conversation_id),
                    purpose TEXT NOT NULL DEFAULT 'auto_reply',
                    text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'dispatching', 'sent', 'failed', 'unknown', 'canceled')),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                    expires_at TIMESTAMPTZ NOT NULL DEFAULT (clock_timestamp() + INTERVAL '30 seconds'),
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    dispatch_started_at TIMESTAMPTZ,
                    dispatch_deadline TIMESTAMPTZ,
                    finished_at TIMESTAMPTZ,
                    channel_message_id TEXT,
                    last_error TEXT,
                    UNIQUE (trigger_message_id, purpose)
                );
                CREATE INDEX IF NOT EXISTS delivery_tasks_pending
                    ON delivery_tasks (task_id) WHERE status = 'pending';
                CREATE INDEX IF NOT EXISTS delivery_tasks_active_by_conversation
                    ON delivery_tasks (conversation_id, task_id)
                    WHERE status IN ('pending', 'dispatching');
                ALTER TABLE delivery_tasks
                    ADD COLUMN IF NOT EXISTS reception_version BIGINT NOT NULL DEFAULT 0,
                    ADD COLUMN IF NOT EXISTS evidence_ids TEXT[] NOT NULL DEFAULT '{}',
                    ALTER COLUMN trigger_message_id DROP NOT NULL,
                    ADD COLUMN IF NOT EXISTS human_message_id UUID,
                    ADD COLUMN IF NOT EXISTS staff_shop_id TEXT,
                    ADD COLUMN IF NOT EXISTS staff_agent_id TEXT,
                    ADD COLUMN IF NOT EXISTS staff_client_message_id TEXT,
                    ADD COLUMN IF NOT EXISTS copilot_suggestion_id BIGINT,
                    ADD COLUMN IF NOT EXISTS copilot_action TEXT;
                CREATE UNIQUE INDEX IF NOT EXISTS delivery_tasks_human_operation
                    ON delivery_tasks (conversation_id, staff_shop_id, staff_agent_id, staff_client_message_id)
                    WHERE purpose = 'human_reply';
                CREATE TABLE IF NOT EXISTS products (
                    product_id TEXT PRIMARY KEY NOT NULL,
                    large_length_cm INTEGER NOT NULL CHECK (large_length_cm > 0),
                    large_width_cm INTEGER NOT NULL CHECK (large_width_cm > 0)
                );
                CREATE TABLE IF NOT EXISTS conversation_products (
                    conversation_id UUID PRIMARY KEY NOT NULL REFERENCES conversations(conversation_id),
                    product_id TEXT NOT NULL REFERENCES products(product_id)
                );
                ALTER TABLE conversation_products ADD COLUMN IF NOT EXISTS explicitly_selected BOOLEAN;
                CREATE TABLE IF NOT EXISTS conversation_customers (
                    conversation_id UUID PRIMARY KEY NOT NULL REFERENCES conversations(conversation_id),
                    shop_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL
                );
                ALTER TABLE conversation_customers
                    ADD COLUMN IF NOT EXISTS verified_customer BOOLEAN NOT NULL DEFAULT false;
                CREATE TABLE IF NOT EXISTS widget_sessions (
                    conversation_id UUID PRIMARY KEY REFERENCES conversations(conversation_id),
                    token_hash BYTEA NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE IF NOT EXISTS customer_product_notes (
                    note_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    shop_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    product_id TEXT NOT NULL REFERENCES products(product_id),
                    source_message_id UUID NOT NULL REFERENCES messages(message_id),
                    confirmed_by TEXT NOT NULL CHECK (length(trim(confirmed_by)) > 0),
                    confirmed_at TIMESTAMPTZ NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL CHECK (expires_at > confirmed_at),
                    supersedes_note_id BIGINT UNIQUE REFERENCES customer_product_notes(note_id)
                );
                CREATE INDEX IF NOT EXISTS customer_product_notes_by_scope
                    ON customer_product_notes (shop_id, customer_id, note_id DESC);
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY NOT NULL,
                    shop_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS orders_by_customer
                    ON orders (shop_id, customer_id);
                CREATE TABLE IF NOT EXISTS conversation_current_orders (
                    conversation_id UUID PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    order_id TEXT NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS shipment_events (
                    event_id TEXT PRIMARY KEY NOT NULL,
                    order_id TEXT NOT NULL REFERENCES orders(order_id),
                    status TEXT NOT NULL,
                    occurred_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS shipment_events_by_order
                    ON shipment_events (order_id, occurred_at DESC);
                CREATE TABLE IF NOT EXISTS pending_order_choices (
                    conversation_id UUID NOT NULL REFERENCES conversations(conversation_id),
                    order_id TEXT NOT NULL REFERENCES orders(order_id),
                    PRIMARY KEY (conversation_id, order_id)
                );
                CREATE TABLE IF NOT EXISTS shop_policies (
                    shop_id TEXT NOT NULL,
                    policy_key TEXT NOT NULL,
                    content TEXT NOT NULL CHECK (length(trim(content)) > 0),
                    PRIMARY KEY (shop_id, policy_key)
                );
                ALTER TABLE shop_policies ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
                CREATE TABLE IF NOT EXISTS shop_settings (
                    shop_id TEXT PRIMARY KEY,
                    auto_reply BOOLEAN NOT NULL DEFAULT true
                );
                ALTER TABLE shop_settings ADD COLUMN IF NOT EXISTS allowed_sellers JSONB NOT NULL DEFAULT '[]'::jsonb;
                INSERT INTO shop_settings (shop_id) VALUES ('demo-shop'), ('demo-shop-b')
                ON CONFLICT (shop_id) DO NOTHING;
                CREATE INDEX IF NOT EXISTS conversation_customers_by_shop
                    ON conversation_customers (shop_id, conversation_id);
                CREATE INDEX IF NOT EXISTS agent_turns_by_conversation
                    ON agent_turns (conversation_id, task_id DESC);
                CREATE INDEX IF NOT EXISTS delivery_tasks_by_conversation
                    ON delivery_tasks (conversation_id, task_id DESC);
                CREATE TABLE IF NOT EXISTS shop_policy_versions (
                    shop_id TEXT NOT NULL,
                    policy_key TEXT NOT NULL,
                    version BIGINT NOT NULL,
                    content TEXT NOT NULL CHECK (length(trim(content)) > 0),
                    updated_by TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                    PRIMARY KEY (shop_id, policy_key, version)
                );
                """)
            catalog.initialize_catalog(connection)
            copilot.initialize_copilot(connection)
            drafts.initialize_drafts(connection)
            staff_auth.initialize_staff_auth(connection)
            if seed_demo:
                self._seed_demo(connection)
            connection.execute("""
                INSERT INTO shop_policy_versions (shop_id, policy_key, version, content)
                SELECT shop_id, policy_key, version, content FROM shop_policies
                ON CONFLICT (shop_id, policy_key, version) DO NOTHING
            """)

    @staticmethod
    def _seed_demo(connection: Connection[DictRow]) -> None:
        with connection.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO products (product_id, large_length_cm, large_width_cm)
                   VALUES (%s, %s, %s) ON CONFLICT(product_id) DO NOTHING""",
                DEMO_PRODUCT_SPECS,
            )
            cursor.executemany(
                """INSERT INTO orders (order_id, shop_id, customer_id)
                   VALUES (%s, %s, %s) ON CONFLICT(order_id) DO NOTHING""",
                (
                    (DEMO_ORDER_ID, DEMO_SHOP_ID, DEMO_CUSTOMER_ID),
                    (DEMO_MULTI_FIRST_ORDER_ID, DEMO_SHOP_ID, DEMO_MULTI_CUSTOMER_ID),
                    (DEMO_MULTI_SECOND_ORDER_ID, DEMO_SHOP_ID, DEMO_MULTI_CUSTOMER_ID),
                    (SECOND_DEMO_ORDER_ID, SECOND_DEMO_SHOP_ID, DEMO_CUSTOMER_ID),
                    (SECOND_DEMO_MULTI_FIRST_ORDER_ID, SECOND_DEMO_SHOP_ID, DEMO_MULTI_CUSTOMER_ID),
                    (SECOND_DEMO_MULTI_SECOND_ORDER_ID, SECOND_DEMO_SHOP_ID, DEMO_MULTI_CUSTOMER_ID),
                ),
            )
            cursor.executemany(
                """INSERT INTO shipment_events (event_id, order_id, status, occurred_at)
                   VALUES (%s, %s, %s, %s) ON CONFLICT(event_id) DO NOTHING""",
                (
                    ("demo-event-001", DEMO_ORDER_ID, "运输中", "2026-11-28T10:00:00+00:00"),
                    ("demo-event-002", DEMO_MULTI_FIRST_ORDER_ID, "运输中", "2026-11-28T10:00:00+00:00"),
                    ("demo-event-003", DEMO_MULTI_SECOND_ORDER_ID, "已签收", "2026-11-28T11:00:00+00:00"),
                    ("demo-shop-b-event-001", SECOND_DEMO_ORDER_ID, "已签收", "2026-11-28T12:00:00+00:00"),
                    ("demo-shop-b-event-002", SECOND_DEMO_MULTI_FIRST_ORDER_ID, "已签收", "2026-11-28T12:00:00+00:00"),
                    ("demo-shop-b-event-003", SECOND_DEMO_MULTI_SECOND_ORDER_ID, "运输中", "2026-11-28T10:00:00+00:00"),
                ),
            )
            cursor.execute(
                """INSERT INTO shop_policies (shop_id, policy_key, content)
                   VALUES (%s, %s, %s) ON CONFLICT(shop_id, policy_key) DO NOTHING""",
                (
                    DEMO_SHOP_ID,
                    "return",
                    DEMO_RETURN_POLICY,
                ),
            )

    def _get_pool(self) -> ConnectionPool[Connection[DictRow]]:
        pool = self._pool
        if pool is None:
            with self._pool_lock:
                pool = self._pool
                if pool is None:
                    pool = ConnectionPool(
                        self._database_url,
                        min_size=self._min_size,
                        max_size=self._max_size,
                        connection_class=Connection,
                        kwargs={"row_factory": dict_row, "connect_timeout": 5},
                        open=True,
                    )
                    self._pool = pool
        return pool

    def close(self) -> None:
        with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()

    def ensure_staff_user(
        self, username: str, password: str, shop_id: str, display_name: str, role: str = "owner",
    ) -> bool:
        with self._connect() as connection:
            return staff_auth.ensure_user(connection, username, password, shop_id, display_name, role)

    def authenticate_staff(self, username: str, password: str) -> StaffAccount | None:
        with self._connect() as connection:
            return staff_auth.authenticate(connection, username, password)

    def create_staff_session(self, user_id: int, lifetime: timedelta) -> str:
        with self._connect() as connection:
            return staff_auth.create_session(connection, user_id, lifetime)

    def read_staff_session(self, token: str) -> StaffAccount | None:
        with self._connect() as connection:
            return staff_auth.read_session(connection, token)

    def delete_staff_session(self, token: str) -> None:
        with self._connect() as connection:
            staff_auth.delete_session(connection, token)

    @contextmanager
    def _connect(self) -> Iterator[Connection[DictRow]]:
        with self._get_pool().connection() as connection:
            yield connection

    def create_conversation(
        self,
        conversation_id: UUID,
        product_id: str | None = None,
        *,
        multiple_orders: bool = False,
        shop_id: str = DEMO_SHOP_ID,
        widget_session: WidgetSession | None = None,
    ) -> None:
        customer_id = (
            widget_session.customer_id if widget_session else
            (DEMO_MULTI_CUSTOMER_ID if multiple_orders else DEMO_CUSTOMER_ID)
        )
        explicitly_selected = product_id is not None
        product_id = product_id if explicitly_selected else DEFAULT_DEMO_PRODUCT_ID
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM products WHERE product_id = %s", (product_id,)
            ).fetchone() is None:
                raise ProductNotFoundError(product_id)

            connection.execute(
                "INSERT INTO conversations (conversation_id) VALUES (%s)",
                (conversation_id,),
            )
            connection.execute(
                """INSERT INTO conversation_products (conversation_id, product_id, explicitly_selected)
                   VALUES (%s, %s, %s)""",
                (conversation_id, product_id, explicitly_selected),
            )
            connection.execute(
                """INSERT INTO conversation_customers (conversation_id, shop_id, customer_id, verified_customer)
                   VALUES (%s, %s, %s, %s)""",
                (conversation_id, shop_id, customer_id, bool(widget_session and widget_session.verified_customer)),
            )
            if widget_session is not None:
                connection.execute(
                    """INSERT INTO widget_sessions (conversation_id, token_hash, expires_at)
                       VALUES (%s, %s, clock_timestamp() + %s)""",
                    (conversation_id, widget_session.token_hash, widget_session.lifetime),
                )

    def record_inbound(
        self,
        conversation_id: UUID,
        inbound: MessageRecord,
        intent: ReplyIntent | None,
        build_reply_text: Callable[[ReplyData], str],
        *,
        order_request: OrderLookupRequest = OrderLookupRequest(),
        agent_turn_seconds: float | None = None,
        debounce_seconds: float = 0.0,
        product_selection: ProductSelection | None = None,
        item_card: ItemCardPayload | None = None,
        image_urls: Sequence[str] = (),
        widget_token_hash: bytes | None = None,
    ) -> UUID:
        with self._connect() as connection:
            reception = self._require_conversation(connection, conversation_id, for_update=True)
            self._require_widget_access(connection, conversation_id, widget_token_hash)
            existing = connection.execute(
                """SELECT message_id, text FROM messages
                   WHERE conversation_id = %s AND client_message_id = %s""",
                (conversation_id, inbound.client_message_id),
            ).fetchone()
            if existing is not None:
                if existing["text"] != inbound.text:
                    raise DuplicateMessageConflictError(inbound.client_message_id)
                return existing["message_id"]

            self._insert_message(connection, conversation_id, inbound)
            scope = self._read_conversation_scope(connection, conversation_id)
            if item_card is not None and scope.shop_id:
                catalog.bind_item_card(
                    connection,
                    conversation_id,
                    scope.shop_id,
                    product_id=item_card.product_id,
                    source_url=str(item_card.source_url) if item_card.source_url else None,
                    title=item_card.title,
                    compare=item_card.compare,
                )
            if reception.reception_mode != "auto" or not self._auto_reply_enabled(connection, conversation_id):
                return inbound.message_id
            cleaned_images = [str(url).strip() for url in image_urls if str(url).strip()][:4]
            if agent_turn_seconds is not None:
                wait_seconds = max(0.0, float(debounce_seconds))
                ready_at = inbound.created_at + timedelta(seconds=wait_seconds)
                deadline = ready_at + timedelta(seconds=agent_turn_seconds)
                if wait_seconds > 0:
                    pending = connection.execute(
                        """SELECT task_id, COALESCE(merged_text, '') AS merged_text,
                                  merged_message_ids, image_urls, trigger_message_id
                           FROM agent_turns
                           WHERE conversation_id = %s AND status = 'pending'
                             AND reception_version = %s AND deadline > clock_timestamp()
                           ORDER BY task_id DESC LIMIT 1 FOR UPDATE""",
                        (conversation_id, reception.reception_version),
                    ).fetchone()
                    if pending is not None:
                        base_text = pending["merged_text"]
                        if not base_text:
                            orig = connection.execute(
                                "SELECT text FROM messages WHERE message_id = %s",
                                (pending["trigger_message_id"],),
                            ).fetchone()
                            base_text = orig["text"] if orig else ""
                        combined_text = (base_text + "\n" + inbound.text).strip()[:2000]
                        merged_ids = list(pending["merged_message_ids"] or [pending["trigger_message_id"]])
                        merged_ids.append(inbound.message_id)
                        merged_images = list(dict.fromkeys([*(pending["image_urls"] or []), *cleaned_images]))[:4]
                        connection.execute(
                            """UPDATE agent_turns
                               SET merged_text = %s,
                                   merged_message_ids = %s,
                                   image_urls = %s,
                                   ready_at = %s,
                                   deadline = %s
                               WHERE task_id = %s""",
                            (combined_text, merged_ids, merged_images, ready_at, deadline, pending["task_id"]),
                        )
                        return inbound.message_id
                connection.execute(
                    """INSERT INTO agent_turns (
                           trigger_message_id, conversation_id, deadline, reception_version,
                           ready_at, merged_text, merged_message_ids, image_urls
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        inbound.message_id, conversation_id, deadline, reception.reception_version,
                        ready_at, inbound.text, [inbound.message_id], cleaned_images,
                    ),
                )
                return inbound.message_id

            operation_mode = copilot.get_shop_operation_mode(connection, scope.shop_id)
            if product_selection is not None:
                text = self._select_product(connection, conversation_id, product_selection)
                if operation_mode == "auto":
                    self._enqueue_delivery(connection, conversation_id, inbound.message_id, text, reception.reception_version)
                elif scope.shop_id:
                    copilot.record_suggestion(
                        connection, conversation_id=conversation_id, shop_id=scope.shop_id,
                        trigger_message_id=inbound.message_id, turn_task_id=None, operation_mode=operation_mode,
                        triage_tag="pre_sale_auto_safe", priority="normal", action="reply",
                        summary="买家切换演示商品", draft_text=text, handoff_reason=None, image_summary=None,
                        evidence_ids=(), safety_blocked=False, status="pending" if operation_mode == "copilot" else "dismissed",
                    )
                return inbound.message_id

            if intent not in ("order", "previous_product", "return_policy"):
                reply = catalog.answer_product_message(connection, conversation_id, scope.shop_id, inbound.text)
                if reply is not None:
                    if operation_mode == "auto":
                        self._enqueue_delivery(
                            connection, conversation_id, inbound.message_id, reply.text, reception.reception_version,
                            reply.evidence_ids,
                        )
                    elif scope.shop_id:
                        copilot.record_suggestion(
                            connection, conversation_id=conversation_id, shop_id=scope.shop_id,
                            trigger_message_id=inbound.message_id, turn_task_id=None, operation_mode=operation_mode,
                            triage_tag="pre_sale_auto_safe", priority="normal",
                            action="clarify" if reply.clarify else "reply",
                            summary="商品知识库匹配建议", draft_text=reply.text, handoff_reason=None, image_summary=None,
                            evidence_ids=reply.evidence_ids, safety_blocked=False,
                            status="pending" if operation_mode == "copilot" else "dismissed",
                        )
                    return inbound.message_id

            result = self._read_reply_data(connection, conversation_id, intent, order_request)
            if result is not None:
                if isinstance(result, OrderLookup):
                    self._remember_order_lookup(connection, conversation_id, result, order_request)
                reply_text = build_reply_text(result)
                if operation_mode == "auto":
                    self._enqueue_delivery(
                        connection, conversation_id, inbound.message_id, reply_text, reception.reception_version
                    )
                elif scope.shop_id:
                    copilot.record_suggestion(
                        connection, conversation_id=conversation_id, shop_id=scope.shop_id,
                        trigger_message_id=inbound.message_id, turn_task_id=None, operation_mode=operation_mode,
                        triage_tag="pre_sale_auto_safe", priority="normal", action="reply",
                        summary="规则引擎生成建议", draft_text=reply_text, handoff_reason=None, image_summary=None,
                        evidence_ids=(), safety_blocked=False,
                        status="pending" if operation_mode == "copilot" else "dismissed",
                    )
            return inbound.message_id

    def take_over_conversation(self, conversation_id: UUID, shop_id: str, agent_id: str) -> ConversationReception:
        with self._connect() as connection:
            reception = self._require_staff_conversation(connection, conversation_id, shop_id)
            if reception.reception_mode == "human":
                if reception.assigned_agent_id != agent_id:
                    raise ConversationAlreadyTakenError(conversation_id)
                return reception

            row = connection.execute(
                """UPDATE conversations SET reception_mode = 'human', reception_version = reception_version + 1,
                          assigned_agent_id = %s, taken_over_at = clock_timestamp()
                   WHERE conversation_id = %s
                   RETURNING conversation_id, reception_mode, reception_version, assigned_agent_id, taken_over_at""",
                (agent_id, conversation_id),
            ).fetchone()
            connection.execute(
                """UPDATE delivery_tasks SET status = 'canceled', last_error = 'human_takeover',
                          finished_at = clock_timestamp()
                   WHERE conversation_id = %s AND purpose = 'auto_reply' AND status = 'pending'""",
                (conversation_id,),
            )
            connection.execute(
                """UPDATE agent_turns SET status = 'handoff', handoff_reason = '会话已由坐席接管',
                          finished_at = clock_timestamp()
                   WHERE conversation_id = %s AND status IN ('pending', 'processing')""",
                (conversation_id,),
            )
            return ConversationReception(**row)

    @staticmethod
    def _auto_reply_enabled(connection: Connection[DictRow], conversation_id: UUID) -> bool:
        row = connection.execute(
            """SELECT setting.auto_reply FROM shop_settings setting
               JOIN conversation_customers customer USING (shop_id)
               WHERE customer.conversation_id = %s FOR SHARE OF setting""",
            (conversation_id,),
        ).fetchone()
        return row is None or row["auto_reply"]

    def enqueue_human_message(
        self,
        conversation_id: UUID,
        shop_id: str,
        agent_id: str,
        reception_version: int,
        client_message_id: str,
        text: str,
    ) -> UUID:
        with self._connect() as connection:
            message_id, _ = self._enqueue_human_in_transaction(
                connection, conversation_id, shop_id, agent_id, reception_version, client_message_id, text,
            )
            return message_id

    def _enqueue_human_in_transaction(
        self,
        connection: Connection[DictRow],
        conversation_id: UUID,
        shop_id: str,
        agent_id: str,
        reception_version: int,
        client_message_id: str,
        text: str,
        *,
        suggestion_id: int | None = None,
        action: str | None = None,
    ) -> tuple[UUID, bool]:
        """Return (message ID, created). The conversation row serializes send and takeover."""
        reception = self._require_staff_conversation(connection, conversation_id, shop_id)
        existing = connection.execute(
            """SELECT human_message_id, text, reception_version, copilot_suggestion_id, copilot_action
               FROM delivery_tasks
               WHERE conversation_id = %s AND staff_shop_id = %s AND staff_agent_id = %s
                 AND staff_client_message_id = %s AND purpose = 'human_reply'""",
            (conversation_id, shop_id, agent_id, client_message_id),
        ).fetchone()
        if existing is not None:
            prior = (existing["text"], existing["reception_version"],
                     existing["copilot_suggestion_id"], existing["copilot_action"])
            if prior != (text, reception_version, suggestion_id, action):
                raise DuplicateMessageConflictError(client_message_id)
            return existing["human_message_id"], False

        self._require_current_assignment(reception, agent_id, reception_version)
        message_id = uuid4()
        connection.execute(
            """INSERT INTO delivery_tasks (
                   conversation_id, purpose, text, reception_version, human_message_id,
                   staff_shop_id, staff_agent_id, staff_client_message_id, copilot_suggestion_id, copilot_action
               ) VALUES (%s, 'human_reply', %s, %s, %s, %s, %s, %s, %s, %s)""",
            (conversation_id, text, reception_version, message_id, shop_id, agent_id, client_message_id,
             suggestion_id, action),
        )
        return message_id, True

    def resume_auto(
        self, conversation_id: UUID, shop_id: str, agent_id: str, reception_version: int
    ) -> ConversationReception:
        with self._connect() as connection:
            reception = self._require_staff_conversation(connection, conversation_id, shop_id)
            if reception.reception_mode == "auto" and reception.reception_version == reception_version + 1:
                return reception
            self._require_current_assignment(reception, agent_id, reception_version)
            row = connection.execute(
                """UPDATE conversations SET reception_mode = 'auto', reception_version = reception_version + 1,
                          assigned_agent_id = NULL, taken_over_at = NULL
                   WHERE conversation_id = %s
                   RETURNING conversation_id, reception_mode, reception_version, assigned_agent_id, taken_over_at""",
                (conversation_id,),
            ).fetchone()
            return ConversationReception(**row)

    def _require_staff_conversation(
        self, connection: Connection[DictRow], conversation_id: UUID, shop_id: str
    ) -> ConversationReception:
        reception = self._require_conversation(connection, conversation_id, for_update=True)
        scope = self._read_conversation_scope(connection, conversation_id)
        if scope.shop_id != shop_id:
            raise ConversationNotFoundError(conversation_id)
        if not scope.is_demo_customer and connection.execute(
            "SELECT 1 FROM widget_sessions WHERE conversation_id = %s", (conversation_id,),
        ).fetchone() is None:
            raise ConversationNotFoundError(conversation_id)
        return reception

    @staticmethod
    def _require_current_assignment(reception: ConversationReception, agent_id: str, version: int) -> None:
        if (reception.reception_mode, reception.assigned_agent_id, reception.reception_version) != (
            "human", agent_id, version
        ):
            raise ReceptionConflictError(reception.conversation_id)

    @staticmethod
    def _desk_scope(shop_id: str) -> dict[str, str]:
        return {
            "shop_id": shop_id, "customer": DEMO_CUSTOMER_ID, "multi_customer": DEMO_MULTI_CUSTOMER_ID,
            "disabled_reason": SHOP_AUTO_DISABLED_REASON,
        }

    def list_desk_conversations(
        self, shop_id: str, mode: ReceptionMode | None, limit: int, offset: int
    ) -> list[DictRow]:
        filters = "WHERE desk_mode = %(mode)s" if mode else ""
        with self._connect() as connection:
            return connection.execute(
                f"""SELECT * FROM ({_DESK_CONVERSATION_SELECT}) scoped
                    {filters} ORDER BY latest_at DESC NULLS LAST, conversation_id
                    LIMIT %(limit)s OFFSET %(offset)s""",
                {**self._desk_scope(shop_id), "mode": mode, "limit": limit, "offset": offset},
            ).fetchall()

    def read_desk_conversation(self, conversation_id: UUID, shop_id: str) -> DictRow:
        with self._connect() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conversation = connection.execute(
                _DESK_CONVERSATION_SELECT + " AND conversation.conversation_id = %(conversation_id)s",
                {**self._desk_scope(shop_id), "conversation_id": conversation_id},
            ).fetchone()
            if conversation is None:
                raise ConversationNotFoundError(conversation_id)
            messages = connection.execute(
                """SELECT message_id, source, text, created_at, delivery_status FROM messages
                   WHERE conversation_id = %s ORDER BY sequence DESC LIMIT 101""",
                (conversation_id,),
            ).fetchall()
            deliveries = connection.execute(
                """SELECT task_id, purpose, status, text, created_at, finished_at, last_error, evidence_ids FROM delivery_tasks
                   WHERE conversation_id = %s ORDER BY task_id DESC LIMIT 20""",
                (conversation_id,),
            ).fetchall()
            return {**conversation, "messages": list(reversed(messages[:100])),
                    "has_older_messages": len(messages) > 100, "deliveries": deliveries}

    def load_catalog_knowledge(
        self, conversation_id: UUID, shop_id: str | None, text: str
    ) -> tuple[str | None, list[KnowledgeEntry]] | None:
        """Load published catalog knowledge relevant to the current conversation turn."""
        with self._connect() as connection:
            return catalog.resolve_turn_knowledge(connection, conversation_id, shop_id, text)

    def get_context_catalog_products(self, conversation_id: UUID, shop_id: str | None) -> list[CatalogProduct]:
        with self._connect() as connection:
            return catalog.get_context_products(connection, conversation_id, shop_id)

    def list_recent_history(self, conversation_id: UUID, *, limit: int = 10) -> tuple[dict[str, str], ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT source, text FROM (
                       SELECT sequence, source, text FROM messages
                       WHERE conversation_id = %s
                       ORDER BY sequence DESC
                       LIMIT %s
                   ) recent ORDER BY sequence ASC""",
                (conversation_id, limit),
            ).fetchall()
            return tuple(
                {"role": "customer" if row["source"] == "customer" else "assistant", "text": row["text"]}
                for row in rows
            )

    def get_shop_operation_mode(self, shop_id: str) -> OperationMode:
        with self._connect() as connection:
            return copilot.get_shop_operation_mode(connection, shop_id)

    def set_shop_operation_mode(self, shop_id: str, mode: OperationMode) -> None:
        with self._connect() as connection:
            copilot.set_shop_operation_mode(connection, shop_id, mode)

    def read_copilot_conversation(self, conversation_id: UUID, shop_id: str, *, limit: int = 20) -> dict:
        with self._connect() as connection:
            self._require_staff_conversation(connection, conversation_id, shop_id)
            mode = copilot.get_shop_operation_mode(connection, shop_id)
            bound = catalog.get_context_products(connection, conversation_id, shop_id)
            items = copilot.list_suggestions(connection, conversation_id, shop_id, limit=limit)
            return {
                "conversation_id": conversation_id,
                "operation_mode": mode,
                "bound_products": [
                    {
                        "product_id": p.product_id,
                        "version": p.version,
                        "title": p.title,
                        "source_url": str(p.source_url),
                    }
                    for p in bound
                ],
                "latest": items[0] if items else None,
                "items": items,
            }

    def adopt_copilot_suggestion(
        self,
        suggestion_id: int,
        shop_id: str,
        agent_id: str,
        *,
        action: str,
        final_text: str | None = None,
    ) -> CopilotSuggestionItem | None:
        with self._connect() as connection:
            return copilot.adopt_suggestion(
                connection, suggestion_id, shop_id, agent_id, action=action, final_text=final_text,
            )

    def adopt_and_enqueue_copilot(
        self, suggestion_id: int, shop_id: str, agent_id: str, *,
        action: Literal["adopted", "edited"], final_text: str | None,
        reception_version: int, client_message_id: str,
    ) -> tuple[CopilotSuggestionItem, UUID]:
        """Atomically save the decision and queue one human reply, never a channel receipt."""
        with self._connect() as connection:
            lookup = "SELECT * FROM copilot_suggestions WHERE suggestion_id = %s AND shop_id = %s"
            args = (suggestion_id, shop_id)
            row = connection.execute(lookup, args).fetchone()
            if row is None:
                raise ConversationNotFoundError(suggestion_id)
            text = final_text or row["draft_text"]
            if not text or not text.strip():
                raise MissingSuggestionTextError(suggestion_id)
            message_id, created = self._enqueue_human_in_transaction(
                connection, row["conversation_id"], shop_id, agent_id, reception_version,
                client_message_id, text, suggestion_id=suggestion_id, action=action,
            )
            if created:
                suggestion = copilot.adopt_suggestion(
                    connection, suggestion_id, shop_id, agent_id, action=action, final_text=text,
                )
            else:
                # A retry must not overwrite a newer decision or its audit timestamp.
                current = connection.execute(lookup, args).fetchone()
                suggestion = CopilotSuggestionItem.model_validate(current) if current is not None else None
            if suggestion is None:
                raise ConversationNotFoundError(suggestion_id)
            return suggestion, message_id

    def promote_reply_to_product_faq(
        self,
        shop_id: str,
        agent_id: str,
        product_id: UUID,
        fact: CatalogFact,
        *,
        expected_version: int | None = None,
    ) -> CatalogProduct:
        with self._connect() as connection:
            return catalog.append_product_faq(
                connection, shop_id, agent_id, product_id, fact, expected_version=expected_version,
            )

    def read_desk_overview(self, shop_id: str) -> DictRow:
        with self._connect() as connection:
            row = connection.execute(
                f"""SELECT count(*) AS conversation_count,
                           count(*) FILTER (WHERE desk_mode = 'waiting_human') AS waiting_count,
                           (SELECT count(*) FROM catalog_products
                            WHERE shop_id = %(shop_id)s AND published_version > 0) AS product_count
                    FROM ({_DESK_CONVERSATION_SELECT}) scoped""",
                self._desk_scope(shop_id),
            ).fetchone()
            assert row is not None
            return row

    def list_catalog_products(self, shop_id: str, limit: int = 20, offset: int = 0) -> list[CatalogProduct]:
        with self._connect() as connection:
            return catalog.list_products(connection, shop_id, limit, offset)

    def find_catalog_product(self, shop_id: str, source: CatalogSource) -> CatalogProduct | None:
        with self._connect() as connection:
            return catalog.find_product(connection, shop_id, source)

    def publish_catalog_product(self, shop_id: str, agent_id: str, draft: CatalogPublish) -> CatalogProduct:
        with self._connect() as connection:
            return catalog.publish_product(connection, shop_id, agent_id, draft)

    def publish_catalog_batch(self, shop_id: str, agent_id: str, drafts: list[CatalogPublish]) -> list[CatalogProduct]:
        # Stable lock order prevents batches from locking the same products in opposite orders.
        with self._connect() as connection:
            return [catalog.publish_product(connection, shop_id, agent_id, draft)
                    for draft in sorted(drafts, key=lambda item: item.product_key)]

    def delete_catalog_product(self, shop_id: str, product_id: UUID) -> CatalogProduct:
        with self._connect() as connection:
            return catalog.delete_product(connection, shop_id, product_id)

    def move_catalog_product_to_drafts(self, shop_id: str, agent_id: str, product_id: UUID) -> ListingDraftItem:
        with self._connect() as connection:
            product = catalog.delete_product(connection, shop_id, product_id)
            host = (product.source_url.host or "").lower()
            platform: DraftPlatform = "other"
            if "goofish.com" in host or host == "2.taobao.com":
                platform = "goofish"
            elif "1688.com" in host:
                platform = "1688"
            elif "tmall.com" in host:
                platform = "tmall"
            elif "taobao.com" in host:
                platform = "taobao"
            draft_skus = [
                DraftSKU(sku_id=s.sku_id, name=s.name, cost_fen=s.price_fen, price_fen=s.price_fen)
                for s in product.skus
            ]
            sku_prices = [s.price_fen for s in product.skus if s.price_fen is not None]
            base_price = min(sku_prices) if sku_prices else None
            description = product.source_text or "\n".join(fact.text for fact in product.facts)[:2000]
            create_payload = ListingDraftCreate(
                source_platform=platform,
                source_url=product.source_url,
                title=product.title,
                description=description,
                cost_fen=base_price,
                price_fen=base_price,
                image_urls=[],
                skus=draft_skus,
            )
            return drafts.create_draft(connection, shop_id, agent_id, create_payload)

    def read_desk_settings(self, shop_id: str) -> DictRow:
        with self._connect() as connection:
            return connection.execute(
                """SELECT setting.auto_reply,
                          COALESCE(setting.allowed_sellers, '[]'::jsonb) AS allowed_sellers,
                          policy.content AS return_policy,
                          policy.version AS policy_version
                   FROM shop_settings setting LEFT JOIN shop_policies policy
                       ON policy.shop_id = setting.shop_id AND policy.policy_key = 'return'
                   WHERE setting.shop_id = %s""",
                (shop_id,),
            ).fetchone()

    def update_shop_allowed_sellers(self, shop_id: str, sellers: list[dict[str, str]]) -> list[dict[str, str]]:
        deduped: dict[str, dict[str, str]] = {}
        for item in sellers:
            sid = str(item.get("seller_id", "")).strip()
            if not sid:
                continue
            nick = str(item.get("seller_nick", "")).strip()
            if sid not in deduped or (nick and not deduped[sid]["seller_nick"]):
                deduped[sid] = {"seller_id": sid, "seller_nick": nick}
        normalized = list(deduped.values())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO shop_settings (shop_id, allowed_sellers) VALUES (%s, %s) "
                "ON CONFLICT (shop_id) DO UPDATE SET allowed_sellers = EXCLUDED.allowed_sellers",
                (shop_id, Jsonb(normalized)),
            )
        return normalized

    def add_shop_allowed_seller(self, shop_id: str, seller_id: str, seller_nick: str = "") -> list[dict[str, str]]:
        sid = seller_id.strip()
        nick = seller_nick.strip()
        if not sid:
            return []
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(allowed_sellers, '[]'::jsonb) AS allowed_sellers FROM shop_settings WHERE shop_id = %s FOR UPDATE",
                (shop_id,),
            ).fetchone()
            current: list[dict[str, str]] = list(row["allowed_sellers"]) if row and row["allowed_sellers"] else []
            updated = False
            found = False
            for entry in current:
                if str(entry.get("seller_id", "")).strip() == sid:
                    found = True
                    if nick and not str(entry.get("seller_nick", "")).strip():
                        entry["seller_nick"] = nick
                        updated = True
                    break
            if not found:
                current.append({"seller_id": sid, "seller_nick": nick})
                updated = True
            if row is None or updated:
                connection.execute(
                    "INSERT INTO shop_settings (shop_id, allowed_sellers) VALUES (%s, %s) "
                    "ON CONFLICT (shop_id) DO UPDATE SET allowed_sellers = EXCLUDED.allowed_sellers",
                    (shop_id, Jsonb(current)),
                )
            return current

    def set_shop_auto_reply(self, shop_id: str, enabled: bool) -> None:
        with self._connect() as connection:
            connection.execute("UPDATE shop_settings SET auto_reply = %s WHERE shop_id = %s", (enabled, shop_id))
            if enabled:
                return
            connection.execute(
                """UPDATE delivery_tasks task SET status = 'canceled', last_error = 'shop_auto_reply_disabled',
                          finished_at = clock_timestamp()
                   FROM conversation_customers customer
                   WHERE customer.shop_id = %s AND task.conversation_id = customer.conversation_id
                     AND task.purpose = 'auto_reply' AND task.status = 'pending'""",
                (shop_id,),
            )
            connection.execute(
                """UPDATE agent_turns turn SET status = 'handoff', handoff_reason = %s, finished_at = clock_timestamp()
                   FROM conversation_customers customer
                   WHERE customer.shop_id = %s AND turn.conversation_id = customer.conversation_id
                     AND turn.status IN ('pending', 'processing')""",
                (SHOP_AUTO_DISABLED_REASON, shop_id),
            )

    def save_return_policy(self, shop_id: str, agent_id: str, text: str, expected_version: int) -> int:
        with self._connect() as connection:
            connection.execute("SELECT shop_id FROM shop_settings WHERE shop_id = %s FOR UPDATE", (shop_id,))
            policy = connection.execute(
                "SELECT content, version FROM shop_policies WHERE shop_id = %s AND policy_key = 'return'", (shop_id,),
            ).fetchone()
            if policy is not None and policy["content"] == text:
                return policy["version"]
            version = policy["version"] if policy else 0
            if expected_version != version:
                raise PolicyVersionConflictError(shop_id)
            version += 1
            connection.execute(
                """INSERT INTO shop_policies (shop_id, policy_key, content, version) VALUES (%s, 'return', %s, %s)
                   ON CONFLICT (shop_id, policy_key) DO UPDATE
                   SET content = EXCLUDED.content, version = EXCLUDED.version""",
                (shop_id, text, version),
            )
            connection.execute(
                """INSERT INTO shop_policy_versions (shop_id, policy_key, version, content, updated_by)
                   VALUES (%s, 'return', %s, %s, %s)""",
                (shop_id, version, text, agent_id),
            )
            return version

    @staticmethod
    def _select_product(connection: Connection[DictRow], conversation_id: UUID, selection: ProductSelection) -> str:
        updated = connection.execute(
            """INSERT INTO conversation_products (conversation_id, product_id, explicitly_selected)
               SELECT %s, product_id, true FROM products WHERE product_id = %s
               ON CONFLICT (conversation_id) DO UPDATE
                   SET product_id = EXCLUDED.product_id, explicitly_selected = true""",
            (conversation_id, selection.product_id),
        )
        if updated.rowcount == 0:
            return f"暂时查不到{selection.label}，本次没有切换。"
        catalog.clear_product_context(connection, conversation_id)
        return f"已切换到{selection.label}。"

    @staticmethod
    def _enqueue_delivery(
        connection: Connection[DictRow], conversation_id: UUID, trigger_message_id: UUID,
        text: str, reception_version: int, evidence_ids: tuple[str, ...] = (),
    ) -> None:
        connection.execute(
            """INSERT INTO delivery_tasks (trigger_message_id, conversation_id, text, reception_version, evidence_ids)
               VALUES (%s, %s, %s, %s, %s)""",
            (trigger_message_id, conversation_id, text, reception_version, list(evidence_ids)),
        )

    def expire_stale_turns(self) -> int:
        """Transition expired pending or processing agent turns to handoff."""
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE agent_turns SET status = 'handoff', handoff_reason = '本轮接待已超过处理时限',
                          finished_at = statement_timestamp()
                   WHERE status IN ('pending', 'processing') AND deadline <= statement_timestamp()"""
            )
            return cursor.rowcount

    def claim_next_agent_turn(self, *, expire_stale: bool = True) -> AgentTurnTask | None:
        if expire_stale:
            self.expire_stale_turns()
        with self._connect() as connection:
            row = connection.execute(
                """UPDATE agent_turns turn SET status = 'processing'
                   FROM messages message
                   WHERE message.message_id = turn.trigger_message_id AND turn.status = 'pending'
                     AND turn.ready_at <= clock_timestamp()
                     AND turn.deadline > clock_timestamp() AND turn.task_id = (
                       SELECT pending.task_id FROM agent_turns pending
                       JOIN conversations conversation USING (conversation_id)
                       WHERE pending.status = 'pending'
                         AND pending.ready_at <= statement_timestamp()
                         AND pending.deadline > statement_timestamp()
                         AND conversation.reception_mode = 'auto'
                         AND pending.reception_version = conversation.reception_version
                         AND NOT EXISTS (
                             SELECT 1 FROM conversation_customers customer JOIN shop_settings setting USING (shop_id)
                             WHERE customer.conversation_id = pending.conversation_id AND NOT setting.auto_reply
                         )
                         AND NOT EXISTS (
                             SELECT 1 FROM agent_turns earlier
                             WHERE earlier.conversation_id = pending.conversation_id
                               AND earlier.task_id < pending.task_id
                               AND earlier.status IN ('pending', 'processing')
                         )
                       ORDER BY pending.task_id
                       LIMIT 1 FOR UPDATE OF conversation SKIP LOCKED
                   )
                    RETURNING turn.task_id, turn.conversation_id,
                              COALESCE(turn.merged_text, message.text) AS text,
                              message.created_at AS received_at, turn.deadline, turn.reception_version,
                              turn.image_urls, turn.merged_message_ids"""
            ).fetchone()
            if row is None:
                return None
            scope = self._read_conversation_scope(connection, row["conversation_id"])
            mode = copilot.get_shop_operation_mode(connection, scope.shop_id)
            return AgentTurnTask(
                task_id=row["task_id"],
                conversation_id=row["conversation_id"],
                text=row["text"],
                received_at=row["received_at"],
                deadline=row["deadline"],
                reception_version=row["reception_version"],
                scope=scope,
                image_urls=tuple(row["image_urls"] or ()),
                merged_message_ids=tuple(row["merged_message_ids"] or ()),
                operation_mode=mode,
            )

    @staticmethod
    def _read_conversation_scope(connection: Connection[DictRow], conversation_id: UUID) -> ConversationScope:
        row = connection.execute(
            """SELECT customer.shop_id, customer.customer_id, product.product_id, current_order.order_id AS current_order_id,
                      COALESCE(customer.verified_customer, false) AS verified_customer,
                      COALESCE(product.explicitly_selected, product.product_id IS NOT NULL) AS explicitly_selected,
                      EXISTS (SELECT 1 FROM pending_order_choices choices
                              WHERE choices.conversation_id = conversation.conversation_id) AS awaiting_order_choice
               FROM conversations conversation
               LEFT JOIN conversation_customers customer USING (conversation_id)
               LEFT JOIN conversation_products product USING (conversation_id)
               LEFT JOIN conversation_current_orders current_order USING (conversation_id)
               WHERE conversation.conversation_id = %s""",
            (conversation_id,),
        ).fetchone()
        if row is None:
            raise ConversationNotFoundError(conversation_id)
        return ConversationScope(**row)

    def confirm_customer_product(
        self,
        conversation_id: UUID,
        source_message_id: UUID,
        product_id: str,
        confirmed_by: str,
        *,
        validity: timedelta,
    ) -> CustomerProductNote:
        """Save a note confirmed by a local operator, scoped by the source conversation."""
        confirmed_by = confirmed_by.strip()
        if not confirmed_by or validity <= timedelta(0):
            raise ValueError("A confirmer and positive validity are required")
        with self._connect() as connection:
            self._require_conversation(connection, conversation_id, for_update=True)
            scope = self._read_conversation_scope(connection, conversation_id)
            if not scope.is_demo_customer or connection.execute(
                """SELECT 1 FROM messages WHERE conversation_id = %s AND message_id = %s
                   AND direction = 'inbound' AND source = 'customer'""",
                (conversation_id, source_message_id),
            ).fetchone() is None:
                raise CustomerNoteSourceError(source_message_id)
            if connection.execute("SELECT 1 FROM products WHERE product_id = %s", (product_id,)).fetchone() is None:
                raise ProductNotFoundError(product_id)

            # A customer's notes can be confirmed concurrently from different conversations.
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext('customer-product:' || %s), hashtext(%s))",
                (scope.shop_id, scope.customer_id),
            )
            latest = connection.execute(
                """SELECT note_id, product_id, source_message_id, confirmed_by, confirmed_at,
                          expires_at, supersedes_note_id
                   FROM customer_product_notes WHERE shop_id = %s AND customer_id = %s
                   ORDER BY note_id DESC LIMIT 1""",
                (scope.shop_id, scope.customer_id),
            ).fetchone()
            now = datetime.now(UTC)
            if latest is not None and (
                (latest["product_id"], latest["source_message_id"], latest["confirmed_by"])
                == (product_id, source_message_id, confirmed_by)
                and latest["expires_at"] > now
                and latest["expires_at"] - latest["confirmed_at"] == validity
            ):
                return CustomerProductNote(**latest)

            row = connection.execute(
                """INSERT INTO customer_product_notes (
                       shop_id, customer_id, product_id, source_message_id, confirmed_by,
                       confirmed_at, expires_at, supersedes_note_id
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING note_id, product_id, source_message_id, confirmed_by, confirmed_at,
                             expires_at, supersedes_note_id""",
                (scope.shop_id, scope.customer_id, product_id, source_message_id, confirmed_by,
                 now, now + validity, latest["note_id"] if latest else None),
            ).fetchone()
            return CustomerProductNote(**row)

    def preview_order(
        self, conversation_id: UUID, shop_id: str, customer_id: str, order_request: OrderLookupRequest
    ) -> OrderLookup | None:
        """Look up an order without changing the pending choices used by the conversation."""
        with self._connect() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            scope = self._read_conversation_scope(connection, conversation_id)
            if not scope.can_lookup_orders or (scope.shop_id, scope.customer_id) != (shop_id, customer_id):
                return None
            return self._lookup_order(connection, conversation_id, order_request)

    def finish_agent_turn(
        self,
        task: AgentTurnTask,
        intent: ReplyIntent | None = None,
        order_request: OrderLookupRequest | None = None,
        resolve: Callable[[ReplyData | None], AgentResolution] | None = None,
    ) -> bool:
        """Finish a claimed turn, or try the catalog first if no resolver is supplied."""
        with self._connect() as connection:
            reception = self._require_conversation(connection, task.conversation_id, for_update=True)
            if reception.reception_mode != "auto" or reception.reception_version != task.reception_version:
                return True
            if not self._auto_reply_enabled(connection, task.conversation_id):
                return True
            claimed = connection.execute(
                """SELECT trigger_message_id FROM agent_turns
                   WHERE task_id = %s AND conversation_id = %s AND status = 'processing'
                     AND reception_version = %s AND deadline > clock_timestamp() FOR UPDATE""",
                (task.task_id, task.conversation_id, task.reception_version),
            ).fetchone()
            if claimed is None:
                return True
            current: ReplyData | None = None
            if self._read_conversation_scope(connection, task.conversation_id) != task.scope:
                resolution = AgentResolution("handoff", handoff_reason="会话归属、商品或待确认订单已变化，请人工核实")
            elif resolve is None:
                reply = catalog.answer_product_message(connection, task.conversation_id, task.scope.shop_id, task.text)
                if reply is None:
                    return False
                resolution = AgentResolution(
                    "clarify" if reply.clarify else "reply", delivery_text=reply.text, evidence_ids=reply.evidence_ids,
                )
            else:
                current = self._read_reply_data(connection, task.conversation_id, intent, order_request)
                resolution = resolve(current)
                if (
                    resolution.evidence_ids
                    and any(evidence_id.startswith("catalog:") for evidence_id in resolution.evidence_ids)
                    and not catalog.evidence_is_current(connection, task.conversation_id, list(resolution.evidence_ids))
                ):
                    resolution = AgentResolution(
                        "handoff",
                        draft_text=resolution.draft_text,
                        handoff_reason="引用的商品资料版本已更新，请人工核实",
                    )

            finished = connection.execute(
                """UPDATE agent_turns
                   SET status = %s, draft_text = %s, evidence_ids = %s, handoff_reason = %s,
                       finished_at = clock_timestamp()
                   WHERE task_id = %s AND status = 'processing' AND deadline > clock_timestamp()
                   RETURNING task_id""",
                (resolution.action, resolution.draft_text, list(resolution.evidence_ids),
                 resolution.handoff_reason, task.task_id),
            ).fetchone()
            if finished is None:
                if resolve is None:
                    connection.rollback()
                return True
            delivery_text = resolution.delivery_text
            if resolution.product_selection is not None:
                delivery_text = self._select_product(connection, task.conversation_id, resolution.product_selection)
            operation_mode = copilot.get_shop_operation_mode(connection, task.scope.shop_id)
            should_deliver = delivery_text is not None and operation_mode == "auto"
            if task.scope.shop_id:
                suggestion_status = (
                    "auto_sent" if should_deliver
                    else ("dismissed" if operation_mode == "shadow" else "pending")
                )
                copilot.record_suggestion(
                    connection,
                    conversation_id=task.conversation_id,
                    shop_id=task.scope.shop_id,
                    trigger_message_id=claimed["trigger_message_id"],
                    turn_task_id=task.task_id,
                    operation_mode=operation_mode,
                    triage_tag=resolution.triage_tag,
                    priority=resolution.priority,
                    action=resolution.action,
                    summary=resolution.summary or (resolution.handoff_reason or "本轮 AI 接待建议"),
                    draft_text=resolution.draft_text or delivery_text,
                    handoff_reason=resolution.handoff_reason,
                    image_summary=resolution.image_summary,
                    evidence_ids=resolution.evidence_ids,
                    safety_blocked=resolution.safety_blocked,
                    status=suggestion_status,
                )
            if resolution.mark_waiting_human and reception.reception_mode == "auto":
                connection.execute(
                    "UPDATE conversations SET reception_mode = 'waiting_human' WHERE conversation_id = %s",
                    (task.conversation_id,),
                )
            if not should_deliver:
                return True
            if isinstance(current, OrderLookup):
                self._remember_order_lookup(connection, task.conversation_id, current, order_request)
            self._enqueue_delivery(
                connection, task.conversation_id, claimed["trigger_message_id"], delivery_text, task.reception_version,
                resolution.evidence_ids,
            )
            return True

    def _read_reply_data(
        self,
        connection: Connection[DictRow],
        conversation_id: UUID,
        intent: ReplyIntent | None,
        order_request: OrderLookupRequest | None,
    ) -> ReplyData | None:
        if intent == "product":
            return self._get_product_spec(connection, conversation_id)
        if intent == "previous_product":
            return self._get_previous_product(connection, conversation_id)
        if intent == "order":
            if not self._read_conversation_scope(connection, conversation_id).can_lookup_orders:
                return OrderLookup(order_count=0)
            return self._lookup_order(connection, conversation_id, order_request or OrderLookupRequest(), lock_orders=True)
        if intent == "return_policy":
            return self._lookup_return_policy(connection, conversation_id)
        return None

    def _get_previous_product(
        self, connection: Connection[DictRow], conversation_id: UUID
    ) -> PreviousProductLookup:
        scope = self._read_conversation_scope(connection, conversation_id)
        if scope.explicitly_selected:
            return PreviousProductLookup(spec=self._get_product_spec(connection, conversation_id))
        if not scope.is_demo_customer:
            return PreviousProductLookup()
        row = connection.execute(
            """SELECT latest.note_id, product.large_length_cm, product.large_width_cm
               FROM (
                   SELECT note_id, product_id, expires_at FROM customer_product_notes
                   WHERE shop_id = %s AND customer_id = %s ORDER BY note_id DESC LIMIT 1
               ) latest JOIN products product USING (product_id)
               WHERE latest.expires_at > statement_timestamp()""",
            (scope.shop_id, scope.customer_id),
        ).fetchone()
        if row is None:
            return PreviousProductLookup()
        return PreviousProductLookup(ProductSpec(row["large_length_cm"], row["large_width_cm"]), row["note_id"])

    def expire_stale_deliveries(self) -> int:
        """Cancel expired pending deliveries and mark timed-out dispatches as unknown."""
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE delivery_tasks
                   SET status = CASE WHEN status = 'pending' THEN 'canceled' ELSE 'unknown' END,
                       last_error = CASE WHEN status = 'pending' THEN 'expired' ELSE 'dispatch_timeout' END,
                       finished_at = statement_timestamp()
                   WHERE (status = 'pending' AND expires_at <= statement_timestamp())
                      OR (status = 'dispatching' AND dispatch_deadline <= statement_timestamp())"""
            )
            return cursor.rowcount

    def claim_next_delivery(self, *, expire_stale: bool = True) -> DeliveryTask | None:
        if expire_stale:
            self.expire_stale_deliveries()
        with self._connect() as connection:
            row = connection.execute(
                """UPDATE delivery_tasks task
                   SET status = 'dispatching',
                       attempt_count = task.attempt_count + 1,
                       dispatch_started_at = statement_timestamp(),
                       dispatch_deadline = statement_timestamp() + INTERVAL '3 seconds'
                   WHERE task.status = 'pending' AND task.expires_at > clock_timestamp() AND task.task_id = (
                       SELECT pending.task_id FROM delivery_tasks pending
                       JOIN conversations conversation USING (conversation_id)
                       WHERE pending.status = 'pending'
                         AND pending.expires_at > statement_timestamp()
                         AND (
                             (pending.purpose = 'auto_reply' AND conversation.reception_mode = 'auto'
                              AND pending.reception_version = conversation.reception_version
                              AND NOT EXISTS (
                                  SELECT 1 FROM conversation_customers customer JOIN shop_settings setting USING (shop_id)
                                  WHERE customer.conversation_id = pending.conversation_id AND NOT setting.auto_reply
                              ))
                             OR (pending.purpose = 'human_reply' AND pending.human_message_id IS NOT NULL
                                 AND EXISTS (
                                     SELECT 1 FROM conversation_customers customer
                                     WHERE customer.conversation_id = pending.conversation_id
                                       AND customer.shop_id = pending.staff_shop_id
                                 ))
                         )
                         AND NOT EXISTS (
                             SELECT 1 FROM delivery_tasks earlier
                             WHERE earlier.conversation_id = pending.conversation_id
                               AND earlier.task_id < pending.task_id
                               AND earlier.status IN ('pending', 'dispatching')
                         )
                       ORDER BY pending.task_id
                       LIMIT 1 FOR UPDATE OF conversation SKIP LOCKED
                   )
                   RETURNING task.task_id, task.conversation_id, task.text, task.evidence_ids"""
            ).fetchone()
            if row is None:
                return None
            evidence_ids = row.pop("evidence_ids")
            if not catalog.evidence_is_current(connection, row["conversation_id"], evidence_ids):
                connection.execute(
                    """UPDATE delivery_tasks SET status = 'canceled', last_error = 'catalog_version_changed',
                              finished_at = statement_timestamp() WHERE task_id = %s""",
                    (row["task_id"],),
                )
                return None
            return DeliveryTask(**row)

    def finish_delivery(
        self,
        task_id: int,
        status: Literal["sent", "failed", "unknown"],
        *,
        channel_message_id: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            target = connection.execute(
                """SELECT conversation.conversation_id FROM delivery_tasks task
                   JOIN conversations conversation USING (conversation_id)
                   WHERE task.task_id = %s FOR UPDATE OF conversation""",
                (task_id,),
            ).fetchone()
            if target is None:
                return
            row = connection.execute(
                """UPDATE delivery_tasks
                   SET status = %s, channel_message_id = COALESCE(%s, channel_message_id), last_error = %s,
                       finished_at = clock_timestamp()
                   WHERE task_id = %s AND status = 'dispatching'
                     AND dispatch_deadline > clock_timestamp()
                   RETURNING conversation_id, text, finished_at, human_message_id""",
                (status, channel_message_id, error, task_id),
            ).fetchone()
            if row is not None and status == "sent":
                human_message_id = row["human_message_id"]
                self._insert_message(
                    connection,
                    row["conversation_id"],
                    MessageRecord(
                        message_id=human_message_id or uuid4(),
                        direction="outbound",
                        source="human" if human_message_id is not None else "assistant",
                        text=row["text"],
                        created_at=row["finished_at"],
                        delivery_status="sent",
                        channel_message_id=channel_message_id,
                    ),
                )

    @staticmethod
    def _lookup_return_policy(
        connection: Connection[DictRow], conversation_id: UUID
    ) -> ShopPolicyLookup:
        row = connection.execute(
            """SELECT shop_policies.shop_id, shop_policies.content, shop_policies.version
               FROM conversation_customers
               JOIN shop_policies ON shop_policies.shop_id = conversation_customers.shop_id
               WHERE conversation_customers.conversation_id = %s
                 AND shop_policies.policy_key = 'return'""",
            (conversation_id,),
        ).fetchone()
        if row is None:
            return ShopPolicyLookup(text=None)
        return ShopPolicyLookup(row["content"], f"{row['shop_id']}:return-policy:v{row['version']}")

    def get_return_policy(self, conversation_id: UUID) -> ShopPolicyLookup:
        with self._connect() as connection:
            return self._lookup_return_policy(connection, conversation_id)

    @staticmethod
    def _lookup_order(
        connection: Connection[DictRow], conversation_id: UUID, request: OrderLookupRequest, *, lock_orders: bool = False
    ) -> OrderLookup | None:
        query = """SELECT orders.order_id, current_order.order_id AS current_order_id,
                      pending_order_choices.order_id IS NOT NULL AS pending
               FROM conversation_customers
               JOIN orders ON orders.shop_id = conversation_customers.shop_id
                          AND orders.customer_id = conversation_customers.customer_id
               LEFT JOIN conversation_current_orders current_order
                 ON current_order.conversation_id = conversation_customers.conversation_id
               LEFT JOIN pending_order_choices
                 ON pending_order_choices.conversation_id = conversation_customers.conversation_id
                AND pending_order_choices.order_id = orders.order_id
               WHERE conversation_customers.conversation_id = %s
               ORDER BY orders.order_id"""
        if lock_orders:
            query += " FOR SHARE OF orders"
        rows = connection.execute(query, (conversation_id,)).fetchall()
        if not rows:
            return None if request.suffix else OrderLookup(order_count=0)

        order_ids = [row["order_id"] for row in rows]
        pending_ids = [row["order_id"] for row in rows if row["pending"]]
        selected_suffix = request.suffix
        if request.suffix is not None:
            candidates = order_ids if request.explicit_suffix else pending_ids
            if not candidates:
                return None
            matches = [order_id for order_id in candidates if order_id.endswith(request.suffix)]
            if len(matches) != 1:
                return ConversationRepository._order_clarification(candidates, selection_failed=True)
            order_ids = matches
        elif request.use_current_order:
            current_order_id = rows[0]["current_order_id"]
            if pending_ids or current_order_id not in order_ids:
                return ConversationRepository._order_clarification(pending_ids or order_ids)
            order_ids = [current_order_id]
            selected_suffix = current_order_id[-4:]

        if len(order_ids) > 1:
            return ConversationRepository._order_clarification(order_ids)

        event = connection.execute(
            """SELECT status, event_id FROM shipment_events WHERE order_id = %s
               ORDER BY occurred_at DESC, event_id DESC LIMIT 1""",
            (order_ids[0],),
        ).fetchone()
        return OrderLookup(
            order_count=1,
            latest_status=event["status"] if event else None,
            selected_suffix=selected_suffix,
            order_ids=tuple(order_ids),
            latest_event_id=event["event_id"] if event else None,
        )

    @staticmethod
    def _order_clarification(order_ids: list[str], *, selection_failed: bool = False) -> OrderLookup:
        return OrderLookup(
            order_count=len(order_ids),
            candidate_suffixes=tuple(dict.fromkeys(order_id[-4:] for order_id in order_ids)),
            selection_failed=selection_failed,
            order_ids=tuple(order_ids),
        )

    @staticmethod
    def _remember_order_lookup(
        connection: Connection[DictRow], conversation_id: UUID, lookup: OrderLookup, request: OrderLookupRequest | None
    ) -> None:
        choices = lookup.order_ids if lookup.candidate_suffixes else ()
        ConversationRepository._remember_order_choices(connection, conversation_id, choices)
        if request is None or request.suffix is None or choices or lookup.order_count != 1:
            return
        connection.execute(
            """INSERT INTO conversation_current_orders (conversation_id, order_id)
               SELECT customer.conversation_id, orders.order_id
               FROM conversation_customers customer
               JOIN orders ON orders.shop_id = customer.shop_id AND orders.customer_id = customer.customer_id
               WHERE customer.conversation_id = %s AND orders.order_id = %s
               ON CONFLICT (conversation_id) DO UPDATE SET order_id = EXCLUDED.order_id""",
            (conversation_id, lookup.order_ids[0]),
        )

    @staticmethod
    def _remember_order_choices(connection: Connection[DictRow], conversation_id: UUID, order_ids: tuple[str, ...]) -> None:
        connection.execute("DELETE FROM pending_order_choices WHERE conversation_id = %s", (conversation_id,))
        if order_ids:
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO pending_order_choices (conversation_id, order_id) VALUES (%s, %s)",
                    [(conversation_id, order_id) for order_id in order_ids],
                )

    @staticmethod
    def _get_product_spec(connection: Connection[DictRow], conversation_id: UUID) -> ProductSpec:
        row = connection.execute(
            """SELECT products.large_length_cm, products.large_width_cm
               FROM conversations
               LEFT JOIN conversation_products USING (conversation_id)
               JOIN products
                 ON products.product_id = COALESCE(conversation_products.product_id, %s)
               WHERE conversations.conversation_id = %s""",
            (DEFAULT_DEMO_PRODUCT_ID, conversation_id),
        ).fetchone()
        if row is None:
            raise ProductNotFoundError(conversation_id)
        return ProductSpec(
            large_length_cm=row["large_length_cm"],
            large_width_cm=row["large_width_cm"],
        )

    def list_listing_drafts(
        self,
        shop_id: str,
        *,
        status: DraftStatus | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> list[ListingDraftItem]:
        with self._connect() as connection:
            return drafts.list_drafts(connection, shop_id, status=status, limit=limit, offset=offset)

    def create_listing_draft(
        self, shop_id: str, agent_id: str, payload: ListingDraftCreate,
    ) -> ListingDraftItem:
        with self._connect() as connection:
            return drafts.create_draft(connection, shop_id, agent_id, payload)

    def update_listing_draft(
        self, shop_id: str, draft_id: UUID, payload: ListingDraftUpdate,
    ) -> ListingDraftItem:
        with self._connect() as connection:
            return drafts.update_draft(connection, shop_id, draft_id, payload)

    def delete_listing_draft(self, shop_id: str, draft_id: UUID) -> None:
        with self._connect() as connection:
            drafts.delete_draft(connection, shop_id, draft_id)

    def promote_listing_draft(
        self, shop_id: str, agent_id: str, draft_id: UUID, payload: ListingDraftPromote,
    ) -> tuple[ListingDraftItem, CatalogProduct]:
        with self._connect() as connection:
            return drafts.promote_draft_to_catalog(connection, shop_id, agent_id, draft_id, payload)

    def read_conversation_rate_limit_identity(self, conversation_id: UUID) -> tuple[str, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT shop_id, customer_id FROM conversation_customers WHERE conversation_id = %s",
                (conversation_id,),
            ).fetchone()
        if row is None:
            return None
        return row["shop_id"], row["customer_id"]

    def list_messages(self, conversation_id: UUID, *, widget_token_hash: bytes | None = None) -> list[MessageRecord]:
        with self._connect() as connection:
            self._require_conversation(connection, conversation_id)
            self._require_widget_access(connection, conversation_id, widget_token_hash)
            query = """SELECT message_id, direction, source, text, created_at, delivery_status,
                              client_message_id, channel_message_id FROM messages WHERE conversation_id = %s"""
            if widget_token_hash is not None:
                query += " ORDER BY sequence DESC LIMIT 100"
            else:
                query += " ORDER BY sequence"
            rows = connection.execute(query, (conversation_id,)).fetchall()
            if widget_token_hash is not None:
                rows.reverse()

        return [
            MessageRecord(
                message_id=row["message_id"],
                direction=row["direction"],
                source=row["source"],
                text=row["text"],
                created_at=row["created_at"],
                delivery_status=row["delivery_status"],
                client_message_id=row["client_message_id"],
                channel_message_id=row["channel_message_id"],
            )
            for row in rows
        ]

    @staticmethod
    def _require_widget_access(
        connection: Connection[DictRow], conversation_id: UUID, widget_token_hash: bytes | None
    ) -> None:
        session = connection.execute(
            """SELECT token_hash, expires_at > clock_timestamp() AS active
               FROM widget_sessions WHERE conversation_id = %s""",
            (conversation_id,),
        ).fetchone()
        if session is None and widget_token_hash is None:
            return
        if session is None or widget_token_hash is None or not compare_digest(session["token_hash"], widget_token_hash):
            raise ConversationNotFoundError(conversation_id)
        if not session["active"]:
            raise WidgetSessionExpiredError(conversation_id)

    @staticmethod
    def _require_conversation(
        connection: Connection[DictRow], conversation_id: UUID, *, for_update: bool = False
    ) -> ConversationReception:
        query = """SELECT conversation_id, reception_mode, reception_version, assigned_agent_id, taken_over_at
                   FROM conversations WHERE conversation_id = %s"""
        if for_update:
            query += " FOR UPDATE"
        row = connection.execute(query, (conversation_id,)).fetchone()
        if row is None:
            raise ConversationNotFoundError(conversation_id)
        return ConversationReception(**row)

    @staticmethod
    def _insert_message(
        connection: Connection[DictRow], conversation_id: UUID, message: MessageRecord
    ) -> None:
        connection.execute(
            """INSERT INTO messages (
                   message_id, conversation_id, direction, source, text, created_at,
                   delivery_status, client_message_id, channel_message_id
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                message.message_id,
                conversation_id,
                message.direction,
                message.source,
                message.text,
                message.created_at,
                message.delivery_status,
                message.client_message_id,
                message.channel_message_id,
            ),
        )
