from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from database.catalog import CatalogVersionConflictError
from database.repository import ConversationRepository
from schemas.catalog import CatalogDraft, CatalogPublish, CatalogSource
from server.main import app


def structured_product():
    return {
        "source_url": "https://shop.example/storage-box", "title": "透明收纳盒",
        "facts": [{"aliases": ["材质"], "text": "PET 材质"}], "expected_version": 0,
        "skus": [{"sku_id": "large", "name": "大号", "price_fen": 2990, "pack_count": 1,
                  "outer_cm": {"length": "35", "width": "22.5", "height": "18"},
                  "inner_cm": {"length": "33", "width": "21", "height": "17"},
                  "capacity_ml": "12000", "load_kg": "5", "material": "PET",
                  "temperature_min_c": "-10", "temperature_max_c": "60",
                  "microwave_safe": False, "dishwasher_safe": False,
                  "usage_scenarios": ["厨房收纳"]}],
        "trade_rules": {
            "condition": "new_unopened", "free_shipping": True, "dispatch_cutoff": "16:30",
            "courier": "中通", "regional_shipping": [
                {"region": "新疆", "action": "surcharge", "surcharge_fen": 1000},
                {"region": "西藏", "action": "no_delivery"},
            ],
            "bargain": {"mode": "rules", "minimum_prices": [{"sku_id": "large", "minimum_price_fen": 2571}],
                        "quantity_discounts": [{"sku_id": "large", "min_quantity": 3, "unit_price_fen": 2700}]},
        },
    }


@pytest.mark.parametrize(("field", "value"), [
    ("price_fen", -1), ("price_fen", 29.90), ("price_fen", True),
    ("pack_count", 0), ("microwave_safe", "false"),
    ("capacity_ml", "NaN"), ("load_kg", 0),
    ("outer_cm", {"length": -1}), ("inner_cm", {"length": 99}),
    ("temperature_min_c", 70), ("sku_id", "bad:id"),
])
def test_rejects_invalid_sku_values(field, value):
    payload = structured_product()
    payload["skus"][0][field] = value
    with pytest.raises(ValidationError):
        CatalogPublish(**payload)


@pytest.mark.parametrize("case", ["duplicate_sku", "unknown_sku", "floor_above_price", "discount_below_floor",
                                 "duplicate_discount", "duplicate_region", "no_delivery_fee", "missing_surcharge",
                                 "free_with_fee", "bad_cutoff", "fixed_with_floor", "rules_without_terms"])
def test_rejects_inconsistent_rules(case):
    payload = structured_product()
    rules = payload["trade_rules"]
    bargain = rules["bargain"]
    if case == "duplicate_sku":
        payload["skus"].append({**payload["skus"][0], "sku_id": "LARGE"})
    elif case == "unknown_sku":
        bargain["minimum_prices"][0]["sku_id"] = "small"
    elif case == "floor_above_price":
        bargain["minimum_prices"][0]["minimum_price_fen"] = 3000
    elif case == "discount_below_floor":
        bargain["quantity_discounts"][0]["unit_price_fen"] = 2500
    elif case == "duplicate_discount":
        bargain["quantity_discounts"].append(deepcopy(bargain["quantity_discounts"][0]))
    elif case == "duplicate_region":
        rules["regional_shipping"].append(deepcopy(rules["regional_shipping"][0]))
    elif case == "no_delivery_fee":
        rules["regional_shipping"][1]["surcharge_fen"] = 100
    elif case == "missing_surcharge":
        rules["regional_shipping"][0].pop("surcharge_fen")
    elif case == "free_with_fee":
        rules["base_shipping_fen"] = 100
    elif case == "bad_cutoff":
        rules["dispatch_cutoff"] = "24:00"
    elif case == "fixed_with_floor":
        bargain["mode"] = "fixed_price"
    elif case == "rules_without_terms":
        rules["bargain"] = {"mode": "rules"}
    with pytest.raises(ValidationError):
        CatalogPublish(**payload)


def test_unknown_values_do_not_become_false_or_free_shipping():
    payload = structured_product()
    payload.pop("skus")
    payload.pop("trade_rules")
    draft = CatalogPublish(**payload)
    assert draft.skus == []
    assert draft.trade_rules.free_shipping is None
    assert draft.trade_rules.bargain.mode == "human_only"


def test_structured_versions_round_trip_and_keep_private_prices_out_of_knowledge(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    payload = structured_product()
    first = repository.publish_catalog_product("demo-shop", "staff", CatalogPublish(**payload))
    assert repository.find_catalog_product("demo-shop", CatalogSource(source_url=payload["source_url"])) == first
    assert repository.publish_catalog_product("demo-shop", "staff", CatalogPublish(**payload)) == first
    changed = deepcopy(payload)
    changed["expected_version"] = 1
    changed["skus"][0]["price_fen"] = 3190
    second = repository.publish_catalog_product("demo-shop", "staff", CatalogPublish(**changed))
    assert second.version == 2
    rules_only = deepcopy(payload)
    rules_only.pop("skus")
    rules_only["expected_version"] = 2
    rules_only["trade_rules"]["dispatch_cutoff"] = "15:00"
    third = repository.publish_catalog_product("demo-shop", "staff", CatalogPublish(**rules_only))
    assert third.version == 3 and third.skus == second.skus
    assert third.trade_rules.dispatch_cutoff == "15:00"
    with pytest.raises(CatalogVersionConflictError):
        repository.publish_catalog_product("demo-shop", "staff", CatalogPublish(**payload))
    assert repository.list_catalog_products("demo-shop-b") == []
    other = repository.publish_catalog_product("demo-shop-b", "staff", CatalogPublish(**payload))
    assert other.product_id != first.product_id
    from server.service import ConversationService
    conversation_id = ConversationService(repository).create_conversation()
    _, knowledge = repository.load_catalog_knowledge(conversation_id, "demo-shop", "透明收纳盒材质")
    assert [entry.text for entry in knowledge] == ["PET 材质"]
    assert "2571" not in repr(knowledge) and "minimum_price" not in repr(knowledge)
    with repository._connect() as connection:
        rows = connection.execute(
            "SELECT version, skus FROM catalog_versions WHERE product_id = %s ORDER BY version", (first.product_id,),
        ).fetchall()
    assert [row["skus"][0]["price_fen"] for row in rows] == [2990, 3190, 3190]


def test_legacy_schema_upgrade_is_repeatable_and_keeps_faq(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    payload = structured_product()
    payload.pop("skus")
    payload.pop("trade_rules")
    old = repository.publish_catalog_product("demo-shop", "staff", CatalogPublish(**payload))
    # Simulate the schema before P1.1, exclusively inside this test's temporary schema.
    with repository._connect() as connection:
        connection.execute("ALTER TABLE catalog_versions DROP COLUMN skus, DROP COLUMN trade_rules")
    repository.initialize()
    repository.initialize()
    restored = repository.find_catalog_product("demo-shop", CatalogSource(source_url=payload["source_url"]))
    assert restored.product_id == old.product_id and restored.version == 1
    assert restored.facts == old.facts and restored.skus == []
    assert restored.trade_rules.bargain.mode == "human_only"


def test_api_preserves_omitted_fields_validates_merges_and_allows_explicit_clear(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "sku-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    headers = {"Authorization": "Bearer sku-test"}
    url = "/api/v1/desk/products"
    payload = structured_product()
    with TestClient(app) as client:
        assert client.post(url, json=payload).status_code == 401
        first = client.post(url, headers=headers, json=payload)
        assert first.status_code == 200
        assert first.json()["skus"][0]["outer_cm"]["width"] == "22.5"
        legacy = {key: value for key, value in payload.items() if key not in ("skus", "trade_rules")}
        legacy.update(expected_version=1, title="透明收纳盒新版")
        updated = client.post(url, headers=headers, json=legacy)
        assert updated.status_code == 200 and updated.json()["version"] == 2
        assert updated.json()["skus"] == first.json()["skus"]
        assert updated.json()["trade_rules"] == first.json()["trade_rules"]
        # Removing a SKU alone would leave an invalid retained floor reference.
        assert client.post(url, headers=headers, json={**legacy, "expected_version": 2, "skus": []}).status_code == 422
        listed = client.get(url, headers=headers).json()["items"][0]
        assert listed["version"] == 2
        cleared = client.post(url, headers=headers, json={
            **legacy, "expected_version": 2, "skus": [], "trade_rules": {},
        })
        assert cleared.status_code == 200 and cleared.json()["version"] == 3
        assert cleared.json()["skus"] == []
        assert cleared.json()["trade_rules"]["bargain"]["mode"] == "human_only"
        assert client.post(url, headers=headers, json={**payload, "expected_version": 2}).status_code == 409
        monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop-b")
        assert client.get(url, headers=headers).json()["items"] == []


def test_platform_preview_retains_merchant_skus_and_trade_rules(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "sku-preview")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    payload = structured_product()
    payload.update(source_url="https://weixin.qq.com/shop/item?product_id=123", wechat_product_id="123")
    draft = CatalogDraft(source_url=payload["source_url"], wechat_product_id="123", title="平台名称", facts=[])
    monkeypatch.setattr("routes.desk.import_wechat_product", lambda *_: draft)
    headers = {"Authorization": "Bearer sku-preview"}
    with TestClient(app) as client:
        saved = client.post("/api/v1/desk/products", headers=headers, json=payload)
        assert saved.status_code == 200
        preview = client.post("/api/v1/desk/products/preview", headers=headers, json={
            "source_url": payload["source_url"], "wechat_product_id": "123",
        })
        assert preview.status_code == 200
        assert preview.json()["draft"]["skus"] == saved.json()["skus"]
        assert preview.json()["draft"]["trade_rules"] == saved.json()["trade_rules"]
