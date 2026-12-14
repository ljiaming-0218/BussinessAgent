from dataclasses import dataclass
from datetime import timedelta
from hashlib import scrypt, sha256
from hmac import compare_digest
from os import getenv
from secrets import token_bytes, token_urlsafe
from typing import Literal

from psycopg import Connection
from psycopg.rows import DictRow


StaffRole = Literal["owner", "agent"]


@dataclass(frozen=True)
class StaffAccount:
    user_id: int
    username: str
    display_name: str
    shop_id: str
    role: StaffRole


def _encode_password(password: str) -> str:
    salt = token_bytes(16)
    digest = scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    candidate = scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return compare_digest(expected, candidate)


def hash_session_token(raw_token: str) -> bytes:
    return sha256(raw_token.encode("utf-8")).digest()


def initialize_staff_auth(connection: Connection[DictRow]) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS staff_users (
            user_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            shop_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'owner' CHECK (role IN ('owner', 'agent')),
            active BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            last_login_at TIMESTAMPTZ
        );
        CREATE TABLE IF NOT EXISTS staff_sessions (
            token_hash BYTEA PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES staff_users(user_id) ON DELETE CASCADE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            expires_at TIMESTAMPTZ NOT NULL
        );
        CREATE INDEX IF NOT EXISTS staff_sessions_by_user
            ON staff_sessions (user_id, expires_at DESC);
    """)
    username = getenv("BUSSINESS_AGENT_STAFF_DEFAULT_USERNAME", "admin").strip() or "admin"
    password = getenv("BUSSINESS_AGENT_STAFF_DEFAULT_PASSWORD", "admin123456").strip() or "admin123456"
    display_name = getenv("BUSSINESS_AGENT_STAFF_DEFAULT_NAME", "店铺管理员").strip() or "店铺管理员"
    shop_id = getenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop").strip() or "demo-shop"
    ensure_user(connection, username, password, shop_id, display_name, "owner")


def ensure_user(
    connection: Connection[DictRow],
    username: str,
    password: str,
    shop_id: str,
    display_name: str,
    role: str = "owner",
) -> bool:
    cleaned = username.strip()
    if not cleaned or not password:
        return False
    existing = connection.execute(
        "SELECT 1 FROM staff_users WHERE username = %s",
        (cleaned,),
    ).fetchone()
    if existing is not None:
        return False
    cursor = connection.execute(
        """INSERT INTO staff_users (username, display_name, password_hash, shop_id, role)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (username) DO NOTHING""",
        (cleaned, display_name.strip() or cleaned, _encode_password(password), shop_id, role),
    )
    return cursor.rowcount > 0


def authenticate(connection: Connection[DictRow], username: str, password: str) -> StaffAccount | None:
    row = connection.execute(
        """SELECT user_id, username, display_name, shop_id, role, password_hash, active
           FROM staff_users WHERE username = %s""",
        (username.strip(),),
    ).fetchone()
    if row is None or not row["active"]:
        return None
    if not _verify_password(password, row["password_hash"]):
        return None
    connection.execute(
        "UPDATE staff_users SET last_login_at = clock_timestamp() WHERE user_id = %s",
        (row["user_id"],),
    )
    return StaffAccount(
        user_id=row["user_id"],
        username=row["username"],
        display_name=row["display_name"],
        shop_id=row["shop_id"],
        role=row["role"],
    )


def create_session(
    connection: Connection[DictRow],
    user_id: int,
    lifetime: timedelta = timedelta(days=7),
) -> str:
    raw_token = token_urlsafe(32)
    connection.execute(
        """INSERT INTO staff_sessions (token_hash, user_id, expires_at)
           VALUES (%s, %s, clock_timestamp() + %s)""",
        (hash_session_token(raw_token), user_id, lifetime),
    )
    return raw_token


def read_session(connection: Connection[DictRow], raw_token: str) -> StaffAccount | None:
    if not raw_token or len(raw_token) > 256:
        return None
    row = connection.execute(
        """SELECT u.user_id, u.username, u.display_name, u.shop_id, u.role
           FROM staff_sessions s
           JOIN staff_users u USING (user_id)
           WHERE s.token_hash = %s AND s.expires_at > clock_timestamp() AND u.active""",
        (hash_session_token(raw_token),),
    ).fetchone()
    if row is None:
        return None
    return StaffAccount(**row)


def delete_session(connection: Connection[DictRow], raw_token: str) -> None:
    if not raw_token:
        return
    connection.execute(
        "DELETE FROM staff_sessions WHERE token_hash = %s",
        (hash_session_token(raw_token),),
    )
