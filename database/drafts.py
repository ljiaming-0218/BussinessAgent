from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from schemas.catalog import CatalogFact, CatalogProduct, CatalogPublish, CatalogSKU
from schemas.drafts import (
    DraftStatus,
    ListingDraftCreate,
    ListingDraftItem,
    ListingDraftPromote,
    ListingDraftUpdate,
)

from . import catalog


class DraftNotFoundError(LookupError):
    """The requested listing draft does not exist for this shop."""


_SELECT = """
    SELECT draft_id, shop_id, source_platform, source_url, seller_id, seller_nick,
           title, description, cost_fen, price_fen, image_urls, skus,
           status, published_url, created_at, updated_at
    FROM listing_drafts
"""


def _draft(row: DictRow) -> ListingDraftItem:
    return ListingDraftItem.model_validate(dict(row))


def initialize_drafts(connection: Connection[DictRow]) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS listing_drafts (
            draft_id UUID PRIMARY KEY,
            shop_id TEXT NOT NULL,
            source_platform TEXT NOT NULL,
            source_url TEXT NOT NULL,
            seller_id TEXT,
            seller_nick TEXT,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            cost_fen INTEGER,
            price_fen INTEGER,
            image_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
            skus JSONB NOT NULL DEFAULT '[]'::jsonb,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published')),
            published_url TEXT,
            created_by TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX IF NOT EXISTS listing_drafts_shop_updated
            ON listing_drafts (shop_id, updated_at DESC);
    """)


def create_draft(
    connection: Connection[DictRow], shop_id: str, agent_id: str, payload: ListingDraftCreate,
) -> ListingDraftItem:
    canonical_url = str(payload.source_url).partition("#")[0]
    existing = connection.execute(
        """SELECT draft_id FROM listing_drafts
           WHERE shop_id = %s AND source_url = %s AND status = 'draft'
           ORDER BY updated_at DESC LIMIT 1""",
        (shop_id, canonical_url),
    ).fetchone()
    if existing is not None:
        row = connection.execute(
            """UPDATE listing_drafts
               SET source_platform = %s, seller_id = %s, seller_nick = %s,
                   title = %s, description = %s, cost_fen = %s, price_fen = %s,
                   image_urls = %s, skus = %s, updated_at = clock_timestamp()
               WHERE shop_id = %s AND draft_id = %s
               RETURNING draft_id, shop_id, source_platform, source_url, seller_id, seller_nick,
                         title, description, cost_fen, price_fen, image_urls, skus,
                         status, published_url, created_at, updated_at""",
            (
                payload.source_platform,
                payload.seller_id,
                payload.seller_nick,
                payload.title,
                payload.description,
                payload.cost_fen,
                payload.price_fen,
                Jsonb([str(u) for u in payload.image_urls]),
                Jsonb([sku.model_dump(mode="json") for sku in payload.skus]),
                shop_id,
                existing["draft_id"],
            ),
        ).fetchone()
        assert row is not None
        return _draft(row)

    draft_id = uuid4()
    row = connection.execute(
        """INSERT INTO listing_drafts (
               draft_id, shop_id, source_platform, source_url, seller_id, seller_nick,
               title, description, cost_fen, price_fen, image_urls, skus, created_by
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING draft_id, shop_id, source_platform, source_url, seller_id, seller_nick,
                     title, description, cost_fen, price_fen, image_urls, skus,
                     status, published_url, created_at, updated_at""",
        (
            draft_id,
            shop_id,
            payload.source_platform,
            canonical_url,
            payload.seller_id,
            payload.seller_nick,
            payload.title,
            payload.description,
            payload.cost_fen,
            payload.price_fen,
            Jsonb([str(u) for u in payload.image_urls]),
            Jsonb([sku.model_dump(mode="json") for sku in payload.skus]),
            agent_id,
        ),
    ).fetchone()
    assert row is not None
    return _draft(row)


def list_drafts(
    connection: Connection[DictRow],
    shop_id: str,
    *,
    status: DraftStatus | None = None,
    limit: int = 30,
    offset: int = 0,
) -> list[ListingDraftItem]:
    if status is not None:
        rows = connection.execute(
            _SELECT + " WHERE shop_id = %s AND status = %s ORDER BY updated_at DESC, draft_id LIMIT %s OFFSET %s",
            (shop_id, status, limit, offset),
        ).fetchall()
    else:
        rows = connection.execute(
            _SELECT + " WHERE shop_id = %s ORDER BY updated_at DESC, draft_id LIMIT %s OFFSET %s",
            (shop_id, limit, offset),
        ).fetchall()
    return [_draft(row) for row in rows]


def get_draft(connection: Connection[DictRow], shop_id: str, draft_id: UUID) -> ListingDraftItem:
    row = connection.execute(
        _SELECT + " WHERE shop_id = %s AND draft_id = %s",
        (shop_id, draft_id),
    ).fetchone()
    if row is None:
        raise DraftNotFoundError(str(draft_id))
    return _draft(row)


def update_draft(
    connection: Connection[DictRow], shop_id: str, draft_id: UUID, payload: ListingDraftUpdate,
) -> ListingDraftItem:
    current = get_draft(connection, shop_id, draft_id)
    fields = payload.model_fields_set
    title = payload.title if "title" in fields and payload.title is not None else current.title
    description = payload.description if "description" in fields and payload.description is not None else current.description
    cost_fen = payload.cost_fen if "cost_fen" in fields else current.cost_fen
    price_fen = payload.price_fen if "price_fen" in fields else current.price_fen
    image_urls = [str(u) for u in payload.image_urls] if "image_urls" in fields and payload.image_urls is not None else current.image_urls
    skus = [sku.model_dump(mode="json") for sku in payload.skus] if "skus" in fields and payload.skus is not None else [s.model_dump(mode="json") for s in current.skus]
    status = payload.status if "status" in fields and payload.status is not None else current.status
    published_url = (
        str(payload.published_url).partition("#")[0] if payload.published_url is not None else None
    ) if "published_url" in fields else current.published_url

    row = connection.execute(
        """UPDATE listing_drafts
           SET title = %s, description = %s, cost_fen = %s, price_fen = %s,
               image_urls = %s, skus = %s, status = %s, published_url = %s,
               updated_at = clock_timestamp()
           WHERE shop_id = %s AND draft_id = %s
           RETURNING draft_id, shop_id, source_platform, source_url, seller_id, seller_nick,
                     title, description, cost_fen, price_fen, image_urls, skus,
                     status, published_url, created_at, updated_at""",
        (title, description, cost_fen, price_fen, Jsonb(image_urls), Jsonb(skus), status, published_url, shop_id, draft_id),
    ).fetchone()
    assert row is not None
    return _draft(row)


def delete_draft(connection: Connection[DictRow], shop_id: str, draft_id: UUID) -> None:
    deleted = connection.execute(
        "DELETE FROM listing_drafts WHERE shop_id = %s AND draft_id = %s RETURNING draft_id",
        (shop_id, draft_id),
    ).fetchone()
    if deleted is None:
        raise DraftNotFoundError(str(draft_id))


def _format_yuan(fen: int) -> str:
    if fen % 100 == 0:
        return f"¥{fen // 100}"
    return f"¥{fen / 100:.2f}".rstrip("0")


def promote_draft_to_catalog(
    connection: Connection[DictRow],
    shop_id: str,
    agent_id: str,
    draft_id: UUID,
    payload: ListingDraftPromote,
) -> tuple[ListingDraftItem, CatalogProduct]:
    draft = get_draft(connection, shop_id, draft_id)
    title = payload.title or draft.title
    source_text = draft.description or f"{title}（已上架商品）"
    facts: list[CatalogFact] = [
        CatalogFact(
            aliases=["介绍", "详情", "说明"],
            question="这款商品的基本说明是什么？",
            text=source_text[:480],
        )
    ]
    catalog_skus: list[CatalogSKU] = []
    seen_ids: set[str] = set()
    for idx, sku in enumerate(draft.skus):
        sku_id = sku.sku_id
        while sku_id.casefold() in seen_ids:
            sku_id = f"{sku_id}_{idx + 1}"[:64]
        seen_ids.add(sku_id.casefold())
        catalog_skus.append(CatalogSKU(sku_id=sku_id, name=sku.name, price_fen=sku.price_fen))

    if catalog_skus:
        sku_summary = "；".join(
            f"{s.name} {_format_yuan(s.price_fen)}" if s.price_fen is not None else s.name
            for s in catalog_skus
        )
        facts.append(
            CatalogFact(
                aliases=["规格", "价格", "型号", "款式", "多少钱"],
                question="这款商品有哪些规格和对应价格？",
                text=f"可选规格与价格：{sku_summary}"[:480],
            )
        )

    publish_req = CatalogPublish(
        source_url=payload.published_url,
        title=title,
        source_text=source_text[:2000],
        facts=facts,
        skus=catalog_skus,
        expected_version=payload.expected_version,
    )
    product = catalog.publish_product(connection, shop_id, agent_id, publish_req)
    updated_draft = update_draft(
        connection,
        shop_id,
        draft_id,
        ListingDraftUpdate(status="published", published_url=payload.published_url),
    )
    return updated_draft, product
