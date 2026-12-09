from dataclasses import replace
from datetime import UTC, datetime, timedelta

from agent.demo_knowledge import DEMO_KNOWLEDGE
from agent.retrieval import KnowledgeEntry, retrieve_knowledge


AS_OF = datetime(2026, 12, 4, tzinfo=UTC)
SIZE_ENTRY = KnowledgeEntry(
    knowledge_id="shop-a:bag-a:size",
    shop_id="shop-a",
    product_id="bag-a",
    scene="pre_sale",
    text="商品 A 大号是 60 × 40 厘米",
    source="商品规格",
    version=1,
    effective_at=AS_OF - timedelta(days=3),
    keywords=("尺寸",),
    aliases=("LARGE",),
)


def test_retrieval_filters_scope_then_prioritizes_product_matches():
    general = replace(SIZE_ENTRY, knowledge_id="shop-a:general-size", product_id=None, aliases=("LARGE", "大号"))
    entries = (
        general,
        replace(SIZE_ENTRY, knowledge_id="shop-b:size", shop_id="shop-b"),
        replace(SIZE_ENTRY, knowledge_id="shop-a:bag-b:size", product_id="bag-b"),
        replace(SIZE_ENTRY, knowledge_id="shop-a:after-sale:size", scene="after_sale"),
        SIZE_ENTRY,
    )
    scope = {"shop_id": "shop-a", "scene": "pre_sale", "at": AS_OF}

    assert retrieve_knowledge("大号 ＬＡＲＧＥ", entries, product_id="bag-a", **scope) == [SIZE_ENTRY, general]
    assert retrieve_knowledge("尺寸", entries, product_id="bag-a", limit=1, **scope) == [SIZE_ENTRY]
    assert retrieve_knowledge("尺寸", entries, **scope) == [general]
    assert retrieve_knowledge("发票", entries, product_id="bag-a", **scope) == []


def test_retrieval_uses_latest_effective_revision_and_ignores_future_versions():
    current = replace(SIZE_ENTRY, version=2, effective_at=AS_OF, text="商品 A 大号是 62 × 42 厘米")
    future = replace(current, version=3, effective_at=AS_OF + timedelta(days=1))
    result = retrieve_knowledge(
        "尺寸", (future, SIZE_ENTRY, current), shop_id="shop-a", scene="pre_sale", product_id="bag-a", at=AS_OF
    )
    assert result == [current]
    assert result[0].evidence_id == "shop-a:bag-a:size:v2"


def test_retrieval_does_not_revive_old_knowledge_when_latest_version_expires_or_changes_scope():
    general = replace(SIZE_ENTRY, product_id=None)
    revisions = (
        replace(general, version=2, effective_at=AS_OF, expires_at=AS_OF),
        replace(general, version=2, effective_at=AS_OF, product_id="bag-a"),
    )
    for revision in revisions:
        assert retrieve_knowledge(
            "尺寸", (general, revision), shop_id="shop-a", scene="pre_sale", at=AS_OF
        ) == []


def test_demo_knowledge_reuses_seeded_product_specs_and_shop_policy():
    specs = retrieve_knowledge(
        "大号多大", DEMO_KNOWLEDGE, shop_id="demo-shop", scene="pre_sale", product_id="demo-b", at=AS_OF
    )
    assert [entry.text for entry in specs] == ["大号 80 × 50 厘米"]
    policy = retrieve_knowledge("怎么退货", DEMO_KNOWLEDGE, shop_id="demo-shop", scene="after_sale", at=AS_OF)
    assert [entry.evidence_id for entry in policy] == ["demo-shop:return-policy:v1"]
    assert retrieve_knowledge("怎么退货", DEMO_KNOWLEDGE, shop_id="demo-shop-b", scene="after_sale", at=AS_OF) == []
