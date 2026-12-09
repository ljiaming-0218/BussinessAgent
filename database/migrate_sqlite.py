"""Import the old SQLite snapshot into PostgreSQL without altering the source."""

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from os import getenv
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from psycopg import connect, sql

from .repository import ConversationRepository

# Parent tables come before dependent tables. Older snapshots can omit later tables.
TABLES = (
    ("conversations", "conversation_id", "conversation_id"),
    ("products", "product_id", "product_id large_length_cm large_width_cm"),
    ("orders", "order_id", "order_id shop_id customer_id"),
    ("shop_policies", "shop_id policy_key", "shop_id policy_key content"),
    ("conversation_products", "conversation_id", "conversation_id product_id"),
    ("conversation_customers", "conversation_id", "conversation_id shop_id customer_id"),
    ("shipment_events", "event_id", "event_id order_id status occurred_at"),
    ("pending_order_choices", "conversation_id order_id", "conversation_id order_id"),
    (
        "messages",
        "message_id",
        "message_id conversation_id direction source text created_at "
        "delivery_status client_message_id channel_message_id",
    ),
)


def _convert(column: str, value):
    if column in {"conversation_id", "message_id"}:
        return UUID(value)
    if column in {"created_at", "occurred_at"}:
        timestamp = datetime.fromisoformat(value)
        return timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC)
    return value


def migrate_sqlite(source: Path, database_url: str) -> dict[str, tuple[int, int]]:
    """Return inserted and already present counts for each source table."""
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        old.execute("BEGIN")
        available_tables = {
            row[0] for row in old.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        }
        if not {"conversations", "messages"} <= available_tables:
            raise ValueError("The SQLite source must contain conversations and messages.")

        # Seed after importing so that the legacy sample data, when present, wins.
        ConversationRepository(database_url).initialize(seed_demo=False)
        counts = {}
        with connect(database_url, connect_timeout=5) as target:
            for table, key_names, column_names in TABLES:
                if table not in available_tables:
                    continue
                keys = key_names.split()
                columns = column_names.split()
                order = " ORDER BY sequence" if table == "messages" else ""
                legacy_rows = old.execute(
                    f"SELECT {', '.join(columns)} FROM {table}{order}"
                )
                identifiers = sql.SQL(", ").join(map(sql.Identifier, columns))
                insert = sql.SQL(
                    "INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO NOTHING"
                ).format(
                    sql.Identifier(table),
                    identifiers,
                    sql.SQL(", ").join(sql.Placeholder() for _ in columns),
                    sql.SQL(", ").join(map(sql.Identifier, keys)),
                )
                lookup = sql.SQL("SELECT {} FROM {} WHERE {}").format(
                    identifiers,
                    sql.Identifier(table),
                    sql.SQL(" AND ").join(
                        sql.SQL("{} = %s").format(sql.Identifier(key)) for key in keys
                    ),
                )
                inserted = existing = 0
                for row in legacy_rows:
                    values = tuple(_convert(col, value) for col, value in zip(columns, row, strict=True))
                    if target.execute(insert, values).rowcount == 1:
                        inserted += 1
                        continue
                    key_values = tuple(values[columns.index(key)] for key in keys)
                    match = target.execute(lookup, key_values).fetchone()
                    if match != values:
                        raise ValueError(f"Conflicting existing row in {table}; all imported rows rolled back.")
                    existing += 1
                counts[table] = inserted, existing
        return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Path to the legacy SQLite file.")
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    database_url = getenv("BUSSINESS_AGENT_DATABASE_URL")
    if not database_url:
        parser.error("Set BUSSINESS_AGENT_DATABASE_URL before importing.")
    for table, (inserted, existing) in migrate_sqlite(args.source, database_url).items():
        print(f"{table}: imported {inserted}, already present {existing}")


if __name__ == "__main__":
    main()
