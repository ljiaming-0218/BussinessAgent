import re
from collections import Counter
from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from pydantic import HttpUrl, ValidationError

from agent.retrieval import KnowledgeEntry, retrieve_knowledge
from memory.context import requests_human
from schemas.catalog import CatalogProduct, CatalogPublish, CatalogSource


class CatalogVersionConflictError(Exception):
    """The published product changed after the editor loaded it."""


@dataclass(frozen=True)
class CatalogReply:
    text: str
    evidence_ids: tuple[str, ...] = ()
    clarify: bool = False


_PUBLISHED = """
    SELECT item.product_id, revision.version, revision.title, revision.source_url,
           revision.wechat_product_id, revision.facts, revision.source_text,
           revision.skus, revision.trade_rules, revision.published_at
    FROM catalog_products item JOIN catalog_versions revision
      ON revision.product_id = item.product_id AND revision.version = item.published_version
    WHERE item.shop_id = %s
"""
_SWITCH = re.compile(r"^(?:切换(?:到|为)|改问|换到|换成)\s*")
_LINK = re.compile(r"https?://[^\s，。、！？）】<>]+", re.IGNORECASE)
_EVIDENCE = re.compile(r"catalog:([0-9a-f-]{36}):faq[0-9]+:v([0-9]+)")


def _product(row: DictRow) -> CatalogProduct:
    return CatalogProduct.model_validate({key: value for key, value in row.items() if key != "published_at"})


def initialize_catalog(connection: Connection[DictRow]) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS catalog_products (
            product_id UUID PRIMARY KEY,
            shop_id TEXT NOT NULL,
            product_key TEXT NOT NULL,
            published_version BIGINT NOT NULL DEFAULT 0,
            UNIQUE (shop_id, product_key)
        );
        CREATE TABLE IF NOT EXISTS catalog_versions (
            product_id UUID NOT NULL REFERENCES catalog_products(product_id),
            version BIGINT NOT NULL,
            title TEXT NOT NULL,
            source_url TEXT NOT NULL,
            wechat_product_id TEXT,
            source_text TEXT NOT NULL DEFAULT '',
            facts JSONB NOT NULL,
            published_by TEXT NOT NULL,
            published_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (product_id, version)
        );
        ALTER TABLE catalog_versions ADD COLUMN IF NOT EXISTS source_text TEXT NOT NULL DEFAULT '';
        ALTER TABLE catalog_versions ADD COLUMN IF NOT EXISTS skus JSONB NOT NULL DEFAULT '[]'::jsonb;
        ALTER TABLE catalog_versions ADD COLUMN IF NOT EXISTS trade_rules JSONB NOT NULL DEFAULT '{}'::jsonb;
        CREATE TABLE IF NOT EXISTS conversation_catalog_context (
            conversation_id UUID PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            product_ids UUID[] NOT NULL
        );
    """)


def list_products(connection: Connection[DictRow], shop_id: str, limit: int, offset: int) -> list[CatalogProduct]:
    rows = connection.execute(
        _PUBLISHED + " ORDER BY revision.published_at DESC, item.product_id LIMIT %s OFFSET %s",
        (shop_id, limit, offset),
    ).fetchall()
    return [_product(row) for row in rows]


def find_product(connection: Connection[DictRow], shop_id: str, source: CatalogSource) -> CatalogProduct | None:
    row = connection.execute(_PUBLISHED + " AND item.product_key = %s", (shop_id, source.product_key)).fetchone()
    return _product(row) if row is not None else None


def publish_product(
    connection: Connection[DictRow], shop_id: str, agent_id: str, draft: CatalogPublish,
) -> CatalogProduct:
    connection.execute(
        """INSERT INTO catalog_products (product_id, shop_id, product_key) VALUES (%s, %s, %s)
           ON CONFLICT (shop_id, product_key) DO NOTHING""",
        (uuid4(), shop_id, draft.product_key),
    )
    item = connection.execute(
        """SELECT product_id, published_version FROM catalog_products
           WHERE shop_id = %s AND product_key = %s FOR UPDATE""",
        (shop_id, draft.product_key),
    ).fetchone()
    assert item is not None
    current = find_product(connection, shop_id, draft)
    retained = {}
    if current is not None:
        # Old editors omit structured fields. Preserve them; explicit [] / {} clears them.
        retained = {
            field: getattr(current, field) for field in ("skus", "trade_rules")
            if field not in draft.model_fields_set
        }
    draft = CatalogPublish.model_validate({**draft.model_dump(), **retained})
    if current and (current.title, str(current.source_url), current.facts, current.source_text,
                    current.skus, current.trade_rules) == (
        draft.title, draft.canonical_url, draft.facts, draft.source_text, draft.skus, draft.trade_rules,
    ):
        return current
    if item["published_version"] != draft.expected_version:
        raise CatalogVersionConflictError(draft.product_key)

    version = draft.expected_version + 1
    product_id = item["product_id"]
    connection.execute(
        """INSERT INTO catalog_versions
           (product_id, version, title, source_url, wechat_product_id, source_text, facts, skus, trade_rules, published_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (product_id, version, draft.title, draft.canonical_url, draft.wechat_product_id,
         draft.source_text, Jsonb([fact.model_dump(mode="json") for fact in draft.facts]),
         Jsonb([sku.model_dump(mode="json") for sku in draft.skus]),
         Jsonb(draft.trade_rules.model_dump(mode="json")), agent_id),
    )
    connection.execute("UPDATE catalog_products SET published_version = %s WHERE product_id = %s", (version, product_id))
    return CatalogProduct(
        product_id=product_id, version=version, title=draft.title, source_url=draft.canonical_url,
        wechat_product_id=draft.wechat_product_id, source_text=draft.source_text, facts=draft.facts,
        skus=draft.skus, trade_rules=draft.trade_rules,
    )


def clear_product_context(connection: Connection[DictRow], conversation_id: UUID) -> None:
    connection.execute("DELETE FROM conversation_catalog_context WHERE conversation_id = %s", (conversation_id,))


def _remember_products(connection: Connection[DictRow], conversation_id: UUID, rows: list[DictRow]) -> None:
    connection.execute(
        """INSERT INTO conversation_catalog_context (conversation_id, product_ids) VALUES (%s, %s)
           ON CONFLICT (conversation_id) DO UPDATE SET product_ids = EXCLUDED.product_ids""",
        (conversation_id, [row["product_id"] for row in rows]),
    )


def evidence_is_current(connection: Connection[DictRow], conversation_id: UUID, evidence_ids: list[str]) -> bool:
    expected = {}
    for evidence_id in evidence_ids:
        match = _EVIDENCE.fullmatch(evidence_id)
        if match:
            expected[UUID(match[1])] = int(match[2])
    if not expected:
        return True
    rows = connection.execute(
        """SELECT item.product_id, item.published_version FROM catalog_products item
           JOIN conversation_customers customer ON customer.shop_id = item.shop_id
           WHERE customer.conversation_id = %s AND item.product_id = ANY(%s) FOR SHARE OF item""",
        (conversation_id, list(expected)),
    ).fetchall()
    return expected == {row["product_id"]: row["published_version"] for row in rows}


def _catalog_links(text: str) -> tuple[str, list[str]]:
    urls = []
    for match in _LINK.finditer(text):
        try:
            urls.append(str(HttpUrl(match[0].rstrip(".,!?)]"))).partition("#")[0])
        except ValidationError:
            continue
    return _LINK.sub(" ", text), urls


def _match_products_in_text(
    connection: Connection[DictRow], shop_id: str, text: str
) -> tuple[list[DictRow], list[str], str, list[DictRow]]:
    cleaned = text.strip().rstrip("。.!！?？")
    without_links, urls = _catalog_links(cleaned)
    matches = connection.execute(
        _PUBLISHED + """ AND (strpos(lower(%s), lower(revision.title)) > 0 OR revision.source_url = ANY(%s))
            ORDER BY length(revision.title) DESC, item.product_id LIMIT 12 FOR SHARE OF item""",
        (shop_id, without_links, urls),
    ).fetchall()
    return matches, urls, cleaned, [row for row in matches if row["source_url"] in urls]


def _product_entries(shop_id: str, row: DictRow) -> list[KnowledgeEntry]:
    product_id = str(row["product_id"])
    return [
        KnowledgeEntry(
            knowledge_id=f"catalog:{product_id}:faq{index}",
            shop_id=shop_id,
            product_id=product_id,
            scene="pre_sale",
            text=fact["text"],
            source=row["source_url"],
            version=row["version"],
            effective_at=row["published_at"],
            keywords=tuple(fact["aliases"]),
        )
        for index, fact in enumerate(row["facts"], start=1)
    ]


def resolve_turn_knowledge(
    connection: Connection[DictRow], conversation_id: UUID, shop_id: str | None, text: str,
) -> tuple[str | None, list[KnowledgeEntry]] | None:
    """Read published catalog entries relevant to the current message or conversation context."""
    if shop_id is None or requests_human(text):
        return None, []
    matches, urls, _, linked = _match_products_in_text(connection, shop_id, text)
    if urls and set(urls) - {row["source_url"] for row in linked}:
        return None, []
    named = linked.copy()
    linked_titles = {row["title"].casefold() for row in linked}
    title_counts = Counter(row["title"].casefold() for row in matches)
    remaining = text.strip().casefold()
    for row in matches:
        title = row["title"].casefold()
        if title not in remaining:
            continue
        if title not in linked_titles:
            if title_counts[title] > 1:
                return None, []
            named.append(row)
        remaining = remaining.replace(title, " ")
    if not named:
        context = connection.execute(
            "SELECT product_ids FROM conversation_catalog_context WHERE conversation_id = %s", (conversation_id,),
        ).fetchone()
        if context is None:
            return None
        if context["product_ids"]:
            named = connection.execute(
                _PUBLISHED + " AND item.product_id = ANY(%s) ORDER BY revision.title FOR SHARE OF item",
                (shop_id, context["product_ids"]),
            ).fetchall()
    if not named or len(named) > 3:
        return None, []
    _remember_products(connection, conversation_id, named)
    entries = [entry for row in named for entry in _product_entries(shop_id, row)]
    effective_product_id = str(named[0]["product_id"]) if len(named) == 1 else None
    return effective_product_id, entries


def answer_product_message(
    connection: Connection[DictRow], conversation_id: UUID, shop_id: str | None, text: str,
) -> CatalogReply | None:
    if shop_id is None or requests_human(text):
        return None
    matches, urls, cleaned, linked = _match_products_in_text(connection, shop_id, text)
    without_links, _ = _catalog_links(cleaned)
    if urls and set(urls) - {row["source_url"] for row in linked}:
        _remember_products(connection, conversation_id, [])
        return CatalogReply("暂时无法确认链接里的商品，请提供本店商品的完整名称。", clarify=True)
    named = linked.copy()
    linked_titles = {row["title"].casefold() for row in linked}
    title_counts = Counter(row["title"].casefold() for row in matches)
    remaining = without_links.casefold()
    for row in matches:
        title = row["title"].casefold()
        if title not in remaining:
            continue
        if title not in linked_titles:
            if title_counts[title] > 1:
                _remember_products(connection, conversation_id, [])
                return CatalogReply(f"店里有多件叫{row['title']}的商品，请发商品链接确认。", clarify=True)
            named.append(row)
        remaining = remaining.replace(title, " ")

    switching = _SWITCH.match(cleaned)
    if len(named) > 3 or len(matches) == 12:
        _remember_products(connection, conversation_id, [])
        return CatalogReply("你想比较哪两三件商品？请提供完整商品名。", clarify=True)
    if not named and switching:
        _remember_products(connection, conversation_id, [])
        return CatalogReply("暂时查不到这款商品，请提供完整商品名或商品链接。", clarify=True)
    if named:
        _remember_products(connection, conversation_id, named)
    else:
        context = connection.execute(
            "SELECT product_ids FROM conversation_catalog_context WHERE conversation_id = %s", (conversation_id,),
        ).fetchone()
        if context is None:
            return None
        named = connection.execute(
            _PUBLISHED + " AND item.product_id = ANY(%s) ORDER BY revision.title FOR SHARE OF item",
            (shop_id, context["product_ids"]),
        ).fetchall()
        if len(named) > 1:
            names = "、".join(row["title"] for row in named)
            return CatalogReply(f"你想问的是哪一款？刚才提到了{names}。", clarify=True)
    if not named:
        return CatalogReply("请先提供本店商品的完整名称或链接。", clarify=True)
    if switching and len(named) == 1 and not remaining[switching.end():].strip(" ，,：:"):
        return CatalogReply(f"已切换到{named[0]['title']}。")

    lines = []
    evidence = []
    for row in named:
        entries = _product_entries(shop_id, row)
        product_id = str(row["product_id"])
        matches = retrieve_knowledge(remaining, entries, shop_id=shop_id, product_id=product_id, scene="pre_sale", limit=1)
        if matches:
            evidence.append(matches[0].evidence_id)
            lines.append(f"{row['title']}：{matches[0].text}")
        else:
            lines.append(f"{row['title']}：这项信息暂时没有已发布资料。")
    if evidence:
        return CatalogReply("\n".join(lines), tuple(evidence))
    return CatalogReply("这项信息暂时没有已发布资料，请补充你想了解的规格或请客服确认。", clarify=True)
