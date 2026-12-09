from datetime import UTC, datetime

from database.repository import DEMO_PRODUCT_SPECS, DEMO_RETURN_POLICY, DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID

from .retrieval import KnowledgeEntry


DEMO_KNOWLEDGE_EFFECTIVE_AT = datetime(2026, 11, 28, tzinfo=UTC)

DEMO_KNOWLEDGE = (
    *(
        KnowledgeEntry(
            knowledge_id=f"{shop_id}:{product_id}:large-size",
            shop_id=shop_id,
            product_id=product_id,
            scene="pre_sale",
            text=f"大号 {length} × {width} 厘米",
            source="演示商品规格",
            version=1,
            effective_at=DEMO_KNOWLEDGE_EFFECTIVE_AT,
            keywords=("尺寸", "规格"),
            aliases=("多大", "大小", "长宽", "大号呢"),
        )
        for shop_id in (DEMO_SHOP_ID, SECOND_DEMO_SHOP_ID)
        for product_id, length, width in DEMO_PRODUCT_SPECS
    ),
    KnowledgeEntry(
        knowledge_id=f"{DEMO_SHOP_ID}:return-policy",
        shop_id=DEMO_SHOP_ID,
        scene="after_sale",
        text=DEMO_RETURN_POLICY,
        source="演示店铺退货政策",
        version=1,
        effective_at=DEMO_KNOWLEDGE_EFFECTIVE_AT,
        keywords=("退货",),
        aliases=("寄回", "退回商品"),
    ),
)
