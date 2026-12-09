from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow


@dataclass(frozen=True)
class WeChatAccount:
    corp_id: str
    open_kfid: str
    shop_id: str


@dataclass(frozen=True)
class WeChatTarget:
    account: WeChatAccount
    external_userid: str


@dataclass(frozen=True)
class WeChatSync:
    cursor: str | None
    callback_token: str | None
    activation_time: datetime
    notification_version: int
    lease_id: UUID


def initialize_wechat_kf(connection: Connection[DictRow]) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS wechat_kf_accounts (
            corp_id TEXT NOT NULL,
            open_kfid TEXT NOT NULL,
            shop_id TEXT NOT NULL,
            activation_time TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            sync_cursor TEXT,
            callback_token TEXT,
            notified_at TIMESTAMPTZ,
            notification_version BIGINT NOT NULL DEFAULT 0,
            synced_version BIGINT NOT NULL DEFAULT 0,
            lease_id UUID,
            lease_until TIMESTAMPTZ,
            retry_at TIMESTAMPTZ,
            PRIMARY KEY (corp_id, open_kfid)
        );
        CREATE TABLE IF NOT EXISTS wechat_kf_conversations (
            corp_id TEXT NOT NULL,
            open_kfid TEXT NOT NULL,
            external_userid TEXT NOT NULL,
            conversation_id UUID UNIQUE NOT NULL REFERENCES conversations(conversation_id),
            PRIMARY KEY (corp_id, open_kfid, external_userid),
            FOREIGN KEY (corp_id, open_kfid) REFERENCES wechat_kf_accounts(corp_id, open_kfid)
        );
    """)


def activate_account(connection: Connection[DictRow], account: WeChatAccount) -> None:
    connection.execute(
        """INSERT INTO wechat_kf_accounts (corp_id, open_kfid, shop_id) VALUES (%s, %s, %s)
           ON CONFLICT (corp_id, open_kfid) DO NOTHING""",
        (account.corp_id, account.open_kfid, account.shop_id),
    )
    row = connection.execute(
        "SELECT shop_id FROM wechat_kf_accounts WHERE corp_id = %s AND open_kfid = %s",
        (account.corp_id, account.open_kfid),
    ).fetchone()
    if row is None or row["shop_id"] != account.shop_id:
        raise ValueError("The WeChat customer service account is already bound to another shop.")


def note_notification(connection: Connection[DictRow], account: WeChatAccount, callback_token: str) -> None:
    connection.execute(
        """UPDATE wechat_kf_accounts SET callback_token = %s, notified_at = clock_timestamp(),
                  notification_version = notification_version + 1, retry_at = NULL
           WHERE corp_id = %s AND open_kfid = %s AND callback_token IS DISTINCT FROM %s""",
        (callback_token, account.corp_id, account.open_kfid, callback_token),
    )


def claim_sync(connection: Connection[DictRow], account: WeChatAccount) -> WeChatSync | None:
    row = connection.execute(
        """UPDATE wechat_kf_accounts SET lease_id = %s, lease_until = clock_timestamp() + INTERVAL '45 seconds'
           WHERE corp_id = %s AND open_kfid = %s AND notification_version > synced_version
             AND (lease_until IS NULL OR lease_until <= clock_timestamp())
             AND (retry_at IS NULL OR retry_at <= clock_timestamp())
           RETURNING sync_cursor AS cursor, CASE WHEN notified_at > clock_timestamp() - INTERVAL '9 minutes'
                             THEN callback_token END AS callback_token,
                     activation_time, notification_version, lease_id""",
        (uuid4(), account.corp_id, account.open_kfid),
    ).fetchone()
    return WeChatSync(**row) if row else None


def finish_sync(
    connection: Connection[DictRow], account: WeChatAccount, sync: WeChatSync,
    cursor: str | None, *, more: bool, retry: bool,
) -> None:
    connection.execute(
        """UPDATE wechat_kf_accounts SET
               sync_cursor = CASE WHEN %s THEN sync_cursor ELSE %s END,
               synced_version = CASE WHEN %s THEN synced_version ELSE %s END,
               lease_id = NULL, lease_until = NULL,
               retry_at = CASE WHEN %s THEN clock_timestamp() + INTERVAL '30 seconds' END
           WHERE corp_id = %s AND open_kfid = %s AND lease_id = %s""",
        (retry, cursor, more or retry, sync.notification_version, retry or (more and sync.callback_token is None),
         account.corp_id, account.open_kfid, sync.lease_id),
    )


def target_for_conversation(connection: Connection[DictRow], conversation_id: UUID) -> WeChatTarget | None:
    row = connection.execute(
        """SELECT corp_id, open_kfid, shop_id, external_userid FROM wechat_kf_conversations
           JOIN wechat_kf_accounts USING (corp_id, open_kfid) WHERE conversation_id = %s""",
        (conversation_id,),
    ).fetchone()
    if row is None:
        return None
    return WeChatTarget(WeChatAccount(row["corp_id"], row["open_kfid"], row["shop_id"]), row["external_userid"])


def find_conversation(connection: Connection[DictRow], target: WeChatTarget) -> UUID | None:
    row = connection.execute(
        """SELECT conversation_id FROM wechat_kf_conversations WHERE corp_id = %s AND open_kfid = %s AND external_userid = %s""",
        (target.account.corp_id, target.account.open_kfid, target.external_userid),
    ).fetchone()
    return row["conversation_id"] if row else None


def create_conversation(connection: Connection[DictRow], target: WeChatTarget) -> UUID:
    account = target.account
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
        (f"wechat-kf:{account.corp_id}:{account.open_kfid}", target.external_userid),
    )
    existing = find_conversation(connection, target)
    if existing is not None:
        return existing
    conversation_id = uuid4()
    customer_id = "wechat-kf:" + sha256(f"{account.corp_id}:{target.external_userid}".encode()).hexdigest()[:20]
    connection.execute("INSERT INTO conversations (conversation_id) VALUES (%s)", (conversation_id,))
    connection.execute(
        "INSERT INTO conversation_customers (conversation_id, shop_id, customer_id) VALUES (%s, %s, %s)",
        (conversation_id, account.shop_id, customer_id),
    )
    connection.execute(
        """INSERT INTO wechat_kf_conversations (corp_id, open_kfid, external_userid, conversation_id)
           VALUES (%s, %s, %s, %s)""",
        (account.corp_id, account.open_kfid, target.external_userid, conversation_id),
    )
    return conversation_id
