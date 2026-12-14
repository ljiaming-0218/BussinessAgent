from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from schemas.copilot import CopilotSuggestionItem, OperationMode


def initialize_copilot(connection: Connection[DictRow]) -> None:
    connection.execute("""
        ALTER TABLE shop_settings
            ADD COLUMN IF NOT EXISTS operation_mode TEXT NOT NULL DEFAULT 'auto'
                CHECK (operation_mode IN ('auto', 'copilot', 'shadow'));
        CREATE TABLE IF NOT EXISTS copilot_suggestions (
            suggestion_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            conversation_id UUID NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            shop_id TEXT NOT NULL,
            trigger_message_id UUID REFERENCES messages(message_id),
            turn_task_id BIGINT REFERENCES agent_turns(task_id),
            operation_mode TEXT NOT NULL DEFAULT 'copilot'
                CHECK (operation_mode IN ('auto', 'copilot', 'shadow')),
            triage_tag TEXT NOT NULL DEFAULT 'pre_sale_auto_safe',
            priority TEXT NOT NULL DEFAULT 'normal'
                CHECK (priority IN ('normal', 'high', 'urgent')),
            action TEXT NOT NULL CHECK (action IN ('reply', 'clarify', 'handoff')),
            summary TEXT NOT NULL DEFAULT '',
            draft_text TEXT,
            handoff_reason TEXT,
            image_summary TEXT,
            evidence_ids TEXT[] NOT NULL DEFAULT '{}',
            safety_blocked BOOLEAN NOT NULL DEFAULT false,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'adopted', 'edited', 'dismissed', 'auto_sent')),
            adopted_by TEXT,
            final_text TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            resolved_at TIMESTAMPTZ
        );
        CREATE INDEX IF NOT EXISTS copilot_suggestions_by_conversation
            ON copilot_suggestions (conversation_id, suggestion_id DESC);
    """)


def get_shop_operation_mode(connection: Connection[DictRow], shop_id: str | None) -> OperationMode:
    if not shop_id:
        return "auto"
    row = connection.execute(
        "SELECT operation_mode FROM shop_settings WHERE shop_id = %s", (shop_id,),
    ).fetchone()
    if row is None or row["operation_mode"] not in ("auto", "copilot", "shadow"):
        return "auto"
    return row["operation_mode"]


def set_shop_operation_mode(connection: Connection[DictRow], shop_id: str, mode: OperationMode) -> None:
    connection.execute(
        """INSERT INTO shop_settings (shop_id, operation_mode) VALUES (%s, %s)
           ON CONFLICT (shop_id) DO UPDATE SET operation_mode = EXCLUDED.operation_mode""",
        (shop_id, mode),
    )


def record_suggestion(
    connection: Connection[DictRow],
    *,
    conversation_id: UUID,
    shop_id: str,
    trigger_message_id: UUID | None,
    turn_task_id: int | None,
    operation_mode: OperationMode,
    triage_tag: str,
    priority: str,
    action: str,
    summary: str,
    draft_text: str | None,
    handoff_reason: str | None,
    image_summary: str | None,
    evidence_ids: tuple[str, ...] | list[str],
    safety_blocked: bool,
    status: str,
) -> int:
    row = connection.execute(
        """INSERT INTO copilot_suggestions (
               conversation_id, shop_id, trigger_message_id, turn_task_id, operation_mode,
               triage_tag, priority, action, summary, draft_text, handoff_reason,
               image_summary, evidence_ids, safety_blocked, status,
               resolved_at
           ) VALUES (
               %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
               CASE WHEN %s = 'auto_sent' THEN clock_timestamp() ELSE NULL END
           )
           RETURNING suggestion_id""",
        (
            conversation_id, shop_id, trigger_message_id, turn_task_id, operation_mode,
            triage_tag, priority, action, summary, draft_text, handoff_reason,
            image_summary, list(evidence_ids), safety_blocked, status, status,
        ),
    ).fetchone()
    assert row is not None
    return int(row["suggestion_id"])


def list_suggestions(
    connection: Connection[DictRow], conversation_id: UUID, shop_id: str, limit: int = 20,
) -> list[CopilotSuggestionItem]:
    rows = connection.execute(
        """SELECT suggestion_id, conversation_id, trigger_message_id, turn_task_id, operation_mode,
                  triage_tag, priority, action, summary, draft_text, handoff_reason,
                  image_summary, evidence_ids, safety_blocked, status, adopted_by, final_text,
                  created_at, resolved_at
           FROM copilot_suggestions
           WHERE conversation_id = %s AND shop_id = %s
           ORDER BY suggestion_id DESC
           LIMIT %s""",
        (conversation_id, shop_id, limit),
    ).fetchall()
    return [CopilotSuggestionItem.model_validate(row) for row in rows]


def adopt_suggestion(
    connection: Connection[DictRow],
    suggestion_id: int,
    shop_id: str,
    agent_id: str,
    *,
    action: str,
    final_text: str | None,
) -> CopilotSuggestionItem | None:
    row = connection.execute(
        """UPDATE copilot_suggestions
           SET status = %s,
               adopted_by = %s,
               final_text = COALESCE(%s, draft_text),
               resolved_at = clock_timestamp()
           WHERE suggestion_id = %s AND shop_id = %s
           RETURNING suggestion_id, conversation_id, trigger_message_id, turn_task_id, operation_mode,
                     triage_tag, priority, action, summary, draft_text, handoff_reason,
                     image_summary, evidence_ids, safety_blocked, status, adopted_by, final_text,
                     created_at, resolved_at""",
        (action, agent_id, final_text, suggestion_id, shop_id),
    ).fetchone()
    return CopilotSuggestionItem.model_validate(row) if row is not None else None
