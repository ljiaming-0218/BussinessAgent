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
from schemas.catalog import CatalogFact, CatalogProduct, CatalogPublish, CatalogSource


class CatalogVersionConflictError(Exception):
    """The published product changed after the editor loaded it."""


@dataclass(frozen=True)
class CatalogReply:
    text: str
    evidence_ids: tuple[str, ...] = ()
    clarify: bool = False


_PUBLISHED = """
    SELECT item.product_id, revision.version, revision.title, revision.source_url,
           revision.facts, revision.source_text,
           revision.skus, revision.trade_rules, revision.published_at
    FROM catalog_products item JOIN catalog_versions revision
      ON revision.product_id = item.product_id AND revision.version = item.published_version
    WHERE item.shop_id = %s
"""
_SWITCH = re.compile(r"^(?:切换(?:到|为)|改问|换到|换成)\s*")
_LINK = re.compile(r"https?://[^\s，。、！？）】<>]+", re.IGNORECASE)
_EVIDENCE = re.compile(r"catalog:([0-9a-f-]{36}):(?:faq[0-9]+|sku:[\w-]+|rule:(?:condition|shipping|bargain)):v([0-9]+)")
_CONDITION_LABELS = {
    "new_unopened": "全新未拆封",
    "new": "全新",
    "factory_surplus": "工厂尾单",
    "minor_defect": "微瑕",
    "used": "二手",
}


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
           (product_id, version, title, source_url, source_text, facts, skus, trade_rules, published_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (product_id, version, draft.title, draft.canonical_url,
         draft.source_text, Jsonb([fact.model_dump(mode="json") for fact in draft.facts]),
         Jsonb([sku.model_dump(mode="json") for sku in draft.skus]),
         Jsonb(draft.trade_rules.model_dump(mode="json")), agent_id),
    )
    connection.execute("UPDATE catalog_products SET published_version = %s WHERE product_id = %s", (version, product_id))
    return CatalogProduct(
        product_id=product_id, version=version, title=draft.title, source_url=draft.canonical_url,
        source_text=draft.source_text, facts=draft.facts,
        skus=draft.skus, trade_rules=draft.trade_rules,
    )


def delete_product(connection: Connection[DictRow], shop_id: str, product_id: UUID) -> CatalogProduct:
    row = connection.execute(_PUBLISHED + " AND item.product_id = %s", (shop_id, product_id)).fetchone()
    if row is None:
        raise LookupError(f"Catalog product {product_id} not found")
    product = _product(row)
    connection.execute("DELETE FROM catalog_versions WHERE product_id = %s", (product_id,))
    connection.execute(
        "UPDATE conversation_catalog_context SET product_ids = array_remove(product_ids, %s) WHERE %s = ANY(product_ids)",
        (product_id, product_id),
    )
    connection.execute("DELETE FROM catalog_products WHERE shop_id = %s AND product_id = %s", (shop_id, product_id))
    return product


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


def _format_fen(fen: int) -> str:
    yuan, cents = divmod(int(fen), 100)
    if cents == 0:
        return f"{yuan}元"
    return f"{yuan}.{cents:02d}".rstrip("0") + "元"


def _format_dims(label: str, dims: dict | None) -> str | None:
    if not isinstance(dims, dict):
        return None
    parts = []
    for axis, name in (("length", "长"), ("width", "宽"), ("height", "高"), ("diameter", "直径")):
        val = dims.get(axis)
        if val is not None:
            parts.append(f"{name}{val}cm")
    return f"{label}{'×'.join(parts)}" if parts else None


def _sku_entries(shop_id: str, row: DictRow) -> list[KnowledgeEntry]:
    product_id = str(row["product_id"])
    skus = row.get("skus") or []
    entries: list[KnowledgeEntry] = []
    for sku in skus:
        if not isinstance(sku, dict) or not sku.get("sku_id"):
            continue
        sku_id = str(sku["sku_id"])
        name = str(sku.get("name") or sku_id)
        header = name
        meta_bits = []
        if sku.get("color"):
            meta_bits.append(str(sku["color"]))
        if sku.get("pack_count") and int(sku["pack_count"]) > 1:
            meta_bits.append(f"{sku['pack_count']}个装")
        if meta_bits:
            header = f"{name}（{'，'.join(meta_bits)}）"

        details: list[str] = []
        keywords: list[str] = [name, sku_id, "规格", "型号"]
        if sku.get("color"):
            keywords.append(str(sku["color"]))
        if sku.get("price_fen") is not None:
            details.append(f"标价{_format_fen(sku['price_fen'])}")
            keywords.extend(["价格", "多少钱", "标价"])
        for field, label in (("outer_cm", "外径"), ("inner_cm", "内径"), ("folded_cm", "折叠")):
            formatted = _format_dims(label, sku.get(field))
            if formatted:
                details.append(formatted)
                keywords.extend(["尺寸", "大小", "多大", "长宽", label, "cm", "厘米", "放得下"])
        if sku.get("capacity_ml") is not None:
            details.append(f"容量{sku['capacity_ml']}ml")
            keywords.extend(["容量", "毫升", "ml"])
        if sku.get("load_kg") is not None:
            details.append(f"承重{sku['load_kg']}kg")
            keywords.extend(["承重", "结实", "kg"])
        if sku.get("material"):
            details.append(f"材质{sku['material']}")
            keywords.extend(["材质", "材料", str(sku["material"])])
        tmin, tmax = sku.get("temperature_min_c"), sku.get("temperature_max_c")
        if tmin is not None or tmax is not None:
            if tmin is not None and tmax is not None:
                details.append(f"耐温{tmin}℃至{tmax}℃")
            elif tmax is not None:
                details.append(f"最高耐温{tmax}℃")
            else:
                details.append(f"最低耐温{tmin}℃")
            keywords.extend(["耐温", "耐高温", "热水", "开水"])
        for flag, yes_text, no_text, flag_kw in (
            ("machine_washable", "可机洗", "不可机洗", ("机洗", "洗衣机", "清洗")),
            ("microwave_safe", "可进微波炉", "不可进微波炉", ("微波炉", "加热")),
            ("dishwasher_safe", "可进洗碗机", "不可进洗碗机", ("洗碗机", "清洗")),
        ):
            if sku.get(flag) is True:
                details.append(yes_text)
                keywords.extend(flag_kw)
            elif sku.get(flag) is False:
                details.append(no_text)
                keywords.extend(flag_kw)
        if sku.get("installation_notes"):
            details.append(f"安装：{sku['installation_notes']}")
            keywords.extend(["安装", "免打孔", "墙面"])
        if sku.get("usage_scenarios"):
            scenarios = [str(s) for s in sku["usage_scenarios"] if s]
            if scenarios:
                details.append(f"适用场景：{'、'.join(scenarios)}")
                keywords.extend(scenarios)
        if not details:
            continue
        entries.append(
            KnowledgeEntry(
                knowledge_id=f"catalog:{product_id}:sku:{sku_id}",
                shop_id=shop_id,
                product_id=product_id,
                scene="pre_sale",
                text=f"{header}：{'；'.join(details)}。",
                source=row["source_url"],
                version=row["version"],
                effective_at=row["published_at"],
                keywords=tuple(dict.fromkeys(keywords)),
            )
        )
    return entries


def _trade_rule_entries(shop_id: str, row: DictRow) -> list[KnowledgeEntry]:
    """Build buyer-visible trade rule entries; NEVER expose bargain.minimum_prices."""
    product_id = str(row["product_id"])
    rules = row.get("trade_rules") or {}
    if not isinstance(rules, dict) or not rules:
        return []
    entries: list[KnowledgeEntry] = []

    cond = rules.get("condition")
    cond_notes = rules.get("condition_notes")
    if cond or cond_notes:
        parts = []
        if cond:
            parts.append(f"商品成色：{_CONDITION_LABELS.get(cond, cond)}")
        if cond_notes:
            parts.append(str(cond_notes))
        entries.append(
            KnowledgeEntry(
                knowledge_id=f"catalog:{product_id}:rule:condition",
                shop_id=shop_id,
                product_id=product_id,
                scene="pre_sale",
                text="；".join(parts) + "。",
                source=row["source_url"],
                version=row["version"],
                effective_at=row["published_at"],
                keywords=("成色", "全新", "二手", "尾单", "瑕疵", "微瑕", "拆封"),
            )
        )

    shipping_parts: list[str] = []
    shipping_kw: list[str] = ["包邮", "邮费", "运费", "快递", "发货", "截单", "偏远"]
    if rules.get("free_shipping") is True:
        shipping_parts.append("默认地区包邮")
    elif rules.get("base_shipping_fen") is not None:
        shipping_parts.append(f"默认基础邮费{_format_fen(rules['base_shipping_fen'])}")
    elif rules.get("free_shipping") is False:
        shipping_parts.append("默认不包邮")
    if rules.get("courier"):
        shipping_parts.append(f"默认发{rules['courier']}")
        shipping_kw.append(str(rules["courier"]))
    if rules.get("dispatch_cutoff"):
        shipping_parts.append(f"每天{rules['dispatch_cutoff']}前下单当天发货")
    for reg in rules.get("regional_shipping") or []:
        if not isinstance(reg, dict) or not reg.get("region"):
            continue
        region = str(reg["region"])
        shipping_kw.append(region)
        if reg.get("action") == "no_delivery":
            shipping_parts.append(f"{region}暂不发货")
        elif reg.get("action") == "surcharge" and reg.get("surcharge_fen"):
            shipping_parts.append(f"{region}需补邮费{_format_fen(reg['surcharge_fen'])}")
    if shipping_parts:
        entries.append(
            KnowledgeEntry(
                knowledge_id=f"catalog:{product_id}:rule:shipping",
                shop_id=shop_id,
                product_id=product_id,
                scene="pre_sale",
                text="；".join(shipping_parts) + "。",
                source=row["source_url"],
                version=row["version"],
                effective_at=row["published_at"],
                keywords=tuple(dict.fromkeys(shipping_kw)),
            )
        )

    bargain = rules.get("bargain") or {}
    if isinstance(bargain, dict):
        mode = bargain.get("mode")
        bargain_parts: list[str] = []
        sku_names = {
            str(s.get("sku_id", "")).casefold(): str(s.get("name") or s.get("sku_id", ""))
            for s in (row.get("skus") or []) if isinstance(s, dict)
        }
        if mode == "fixed_price":
            bargain_parts.append("本商品一口价不议价")
        elif mode == "rules":
            for disc in bargain.get("quantity_discounts") or []:
                if not isinstance(disc, dict):
                    continue
                sku_label = sku_names.get(str(disc.get("sku_id", "")).casefold(), str(disc.get("sku_id", "")))
                bargain_parts.append(
                    f"{sku_label}买满{disc['min_quantity']}件可享单价{_format_fen(disc['unit_price_fen'])}"
                )
        if bargain_parts:
            entries.append(
                KnowledgeEntry(
                    knowledge_id=f"catalog:{product_id}:rule:bargain",
                    shop_id=shop_id,
                    product_id=product_id,
                    scene="pre_sale",
                    text="；".join(bargain_parts) + "。",
                    source=row["source_url"],
                    version=row["version"],
                    effective_at=row["published_at"],
                    keywords=("议价", "砍价", "便宜", "少点", "小刀", "一口价", "优惠", "多件", "买两个", "买几个"),
                )
            )
    return entries


def _product_entries(shop_id: str, row: DictRow) -> list[KnowledgeEntry]:
    product_id = str(row["product_id"])
    faqs = [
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
    return [*faqs, *_sku_entries(shop_id, row), *_trade_rule_entries(shop_id, row)]


def bind_item_card(
    connection: Connection[DictRow],
    conversation_id: UUID,
    shop_id: str,
    *,
    product_id: UUID | None = None,
    source_url: str | None = None,
    title: str | None = None,
    compare: bool = False,
) -> CatalogProduct | None:
    """Anchor conversation catalog context from a channel item card (primary + up to 3 compared)."""
    row = None
    if product_id is not None:
        row = connection.execute(
            _PUBLISHED + " AND item.product_id = %s FOR SHARE OF item", (shop_id, product_id),
        ).fetchone()
    if row is None and source_url:
        canonical = source_url.strip().partition("#")[0]
        row = connection.execute(
            _PUBLISHED + " AND revision.source_url = %s FOR SHARE OF item", (shop_id, canonical),
        ).fetchone()
    if row is None and title:
        row = connection.execute(
            _PUBLISHED + " AND lower(revision.title) = lower(%s) LIMIT 1 FOR SHARE OF item", (shop_id, title.strip()),
        ).fetchone()
    if row is None:
        return None
    target_id = row["product_id"]
    product_ids = [target_id]
    if compare:
        existing = connection.execute(
            "SELECT product_ids FROM conversation_catalog_context WHERE conversation_id = %s", (conversation_id,),
        ).fetchone()
        if existing and existing["product_ids"]:
            for prev_id in existing["product_ids"]:
                if prev_id != target_id and len(product_ids) < 3:
                    product_ids.append(prev_id)
    connection.execute(
        """INSERT INTO conversation_catalog_context (conversation_id, product_ids) VALUES (%s, %s)
           ON CONFLICT (conversation_id) DO UPDATE SET product_ids = EXCLUDED.product_ids""",
        (conversation_id, product_ids),
    )
    return _product(row)


def get_context_products(
    connection: Connection[DictRow], conversation_id: UUID, shop_id: str | None,
) -> list[CatalogProduct]:
    """Return full published products currently bound to the conversation in priority order."""
    if shop_id is None:
        return []
    context = connection.execute(
        "SELECT product_ids FROM conversation_catalog_context WHERE conversation_id = %s", (conversation_id,),
    ).fetchone()
    if not context or not context["product_ids"]:
        return []
    rows = connection.execute(
        _PUBLISHED + " AND item.product_id = ANY(%s) FOR SHARE OF item",
        (shop_id, context["product_ids"]),
    ).fetchall()
    by_id = {row["product_id"]: _product(row) for row in rows}
    return [by_id[pid] for pid in context["product_ids"] if pid in by_id]


def append_product_faq(
    connection: Connection[DictRow],
    shop_id: str,
    agent_id: str,
    product_id: UUID,
    fact: CatalogFact,
    *,
    expected_version: int | None = None,
) -> CatalogProduct:
    """Append a staff-confirmed FAQ to a published product and publish a new version."""
    item = connection.execute(
        """SELECT product_id, published_version FROM catalog_products
           WHERE shop_id = %s AND product_id = %s FOR UPDATE""",
        (shop_id, product_id),
    ).fetchone()
    if item is None:
        raise LookupError(f"Catalog product {product_id} not found")
    current_row = connection.execute(
        _PUBLISHED + " AND item.product_id = %s", (shop_id, product_id),
    ).fetchone()
    if current_row is None:
        raise LookupError(f"Catalog product {product_id} has no published version")
    current = _product(current_row)
    if expected_version is not None and current.version != expected_version:
        raise CatalogVersionConflictError(str(product_id))
    facts = list(current.facts)
    if any(existing.text == fact.text and set(existing.aliases) == set(fact.aliases) for existing in facts):
        return current
    if len(facts) >= 20:
        raise ValueError("该商品 FAQ 已达 20 条上限，请先在工作台精简后再沉淀。")
    facts.append(fact)
    draft = CatalogPublish(
        source_url=current.source_url,
        title=current.title,
        source_text=current.source_text,
        facts=facts,
        skus=current.skus,
        trade_rules=current.trade_rules,
        expected_version=current.version,
    )
    return publish_product(connection, shop_id, agent_id, draft)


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
