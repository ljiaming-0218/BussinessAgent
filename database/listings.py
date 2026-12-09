from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg import Connection, connect
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from schemas.listings import ListingSummary


@dataclass(frozen=True)
class ListingAccount:
    shop_id: str
    app_key: str
    user_name: str


def initialize_listings(connection: Connection[DictRow]) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS goofish_listings (
            listing_id UUID PRIMARY KEY,
            shop_id TEXT NOT NULL,
            app_key TEXT NOT NULL,
            target_user TEXT NOT NULL,
            source_product_id TEXT NOT NULL,
            source_sku_id TEXT NOT NULL,
            source_url TEXT NOT NULL,
            title TEXT NOT NULL,
            create_body JSONB NOT NULL,
            status TEXT NOT NULL CHECK (status IN (
                'queued', 'creating', 'ready', 'publishing', 'pending', 'published', 'failed', 'unknown'
            )),
            product_id TEXT,
            item_id TEXT,
            error TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (shop_id, app_key, target_user, source_product_id, source_sku_id),
            UNIQUE (app_key, target_user, product_id)
        );
        CREATE INDEX IF NOT EXISTS goofish_listings_shop_updated
            ON goofish_listings (shop_id, updated_at DESC);
    """)


_SUMMARY = "listing_id, title, target_user, status, product_id, item_id, error, updated_at"
_SCOPE = "shop_id = %(shop_id)s AND app_key = %(app_key)s AND target_user = %(target_user)s"


class ListingRepository:
    def __init__(self, database_url: str):
        self._database_url = database_url

    def _connect(self):
        return connect(self._database_url, row_factory=dict_row, connect_timeout=5)

    @staticmethod
    def _scope(account: ListingAccount) -> dict[str, str]:
        return {"shop_id": account.shop_id, "app_key": account.app_key, "target_user": account.user_name}

    def recent(self, shop_id: str) -> list[ListingSummary]:
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT {_SUMMARY} FROM goofish_listings WHERE shop_id = %s ORDER BY updated_at DESC LIMIT 50", (shop_id,),
            ).fetchall()
            return [ListingSummary.model_validate(row) for row in rows]

    def submit(
        self, account: ListingAccount, source_product_id: str, source_sku_id: str, source_url: str, title: str, body: dict,
    ) -> ListingSummary:
        listing_id = uuid4()
        parameters = {
            **self._scope(account), "listing_id": listing_id, "source_product_id": source_product_id,
            "source_sku_id": source_sku_id, "source_url": source_url, "title": title,
            "body": Jsonb({**body, "outer_id": listing_id.hex}),
        }
        with self._connect() as connection:
            row = connection.execute(
                f"""INSERT INTO goofish_listings (
                         listing_id, shop_id, app_key, target_user, source_product_id,
                         source_sku_id, source_url, title, create_body, status
                     ) VALUES (
                         %(listing_id)s, %(shop_id)s, %(app_key)s, %(target_user)s, %(source_product_id)s,
                         %(source_sku_id)s, %(source_url)s, %(title)s, %(body)s, 'queued'
                     ) ON CONFLICT (shop_id, app_key, target_user, source_product_id, source_sku_id) DO NOTHING
                     RETURNING {_SUMMARY}""",
                parameters,
            ).fetchone()
            if row is None:
                row = connection.execute(
                    f"""SELECT {_SUMMARY} FROM goofish_listings WHERE {_SCOPE}
                        AND source_product_id = %(source_product_id)s AND source_sku_id = %(source_sku_id)s""",
                    parameters,
                ).fetchone()
            if row is None:
                raise RuntimeError("The listing submission could not be read")
            return ListingSummary.model_validate(row)

    def claim(self, account: ListingAccount) -> DictRow | None:
        with self._connect() as connection:
            scope = self._scope(account)
            connection.execute(
                f"""UPDATE goofish_listings SET status = 'unknown', error = '结果待核对，请在闲管家核对商家编码或商品 ID。',
                          updated_at = clock_timestamp()
                     WHERE {_SCOPE} AND (
                         (status IN ('creating', 'publishing') AND updated_at < clock_timestamp() - INTERVAL '2 minutes')
                         OR (status = 'pending' AND updated_at < clock_timestamp() - INTERVAL '15 minutes')
                     )""",
                scope,
            )
            return connection.execute(
                f"""UPDATE goofish_listings SET status = CASE WHEN status = 'queued' THEN 'creating' ELSE 'publishing' END,
                          updated_at = clock_timestamp()
                     WHERE listing_id = (
                         SELECT listing_id FROM goofish_listings WHERE {_SCOPE} AND status IN ('queued', 'ready')
                         ORDER BY updated_at, listing_id LIMIT 1 FOR UPDATE SKIP LOCKED
                     ) RETURNING listing_id, status, create_body, product_id""",
                scope,
            ).fetchone()

    def finish(
        self, listing_id: UUID, expected: str, status: str, *, product_id: str | None = None, error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE goofish_listings SET status = %s, product_id = COALESCE(%s, product_id),
                          error = %s, updated_at = clock_timestamp() WHERE listing_id = %s AND status = %s""",
                (status, product_id, error, listing_id, expected),
            )

    def apply_callback(
        self, account: ListingAccount, product_id: str, status: str, item_id: str | None, error: str | None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                f"""UPDATE goofish_listings SET status = %(status)s, item_id = %(item_id)s,
                          error = %(error)s, updated_at = clock_timestamp()
                     WHERE {_SCOPE} AND product_id = %(product_id)s
                       AND status IN ('publishing', 'pending', 'unknown')""",
                {**self._scope(account), "product_id": product_id, "status": status, "item_id": item_id, "error": error},
            )
