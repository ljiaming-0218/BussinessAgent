from fastapi.testclient import TestClient

from server.main import app


def test_allowed_sellers_crud_and_cache_invalidation(configure_test_database, monkeypatch) -> None:
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "seller-gate-token")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    headers = {"Authorization": "Bearer seller-gate-token"}

    with TestClient(app) as client:
        # Initially empty
        s0 = client.get("/api/v1/desk/settings", headers=headers)
        assert s0.status_code == 200
        assert s0.json()["allowed_sellers"] == []

        # Auto-bind / add seller idempotently
        a1 = client.post(
            "/api/v1/desk/settings/sellers",
            headers=headers,
            json={"seller_id": "22001122", "seller_nick": "我的闲鱼小店"},
        )
        assert a1.status_code == 200
        assert a1.json()["allowed_sellers"] == [{"seller_id": "22001122", "seller_nick": "我的闲鱼小店"}]

        # Duplicate add does not create a second entry
        a2 = client.post(
            "/api/v1/desk/settings/sellers",
            headers=headers,
            json={"seller_id": "22001122", "seller_nick": "我的闲鱼小店"},
        )
        assert a2.status_code == 200
        assert len(a2.json()["allowed_sellers"]) == 1

        # Settings endpoint reflects persisted seller whitelist
        s1 = client.get("/api/v1/desk/settings", headers=headers)
        assert s1.status_code == 200
        assert s1.json()["allowed_sellers"] == [{"seller_id": "22001122", "seller_nick": "我的闲鱼小店"}]

        # Non-whitelisted seller_id is blocked (403) from entering catalog_products
        blocked = client.post(
            "/api/v1/desk/products",
            headers=headers,
            json={
                "source_url": "https://www.goofish.com/item?id=999999",
                "seller_id": "88887777",
                "title": "别人家的收纳盒",
                "facts": [{"aliases": ["尺寸"], "text": "30cm"}],
                "expected_version": 0,
            },
        )
        assert blocked.status_code == 403

        # Whitelisted seller_id is allowed (200)
        allowed = client.post(
            "/api/v1/desk/products",
            headers=headers,
            json={
                "source_url": "https://www.goofish.com/item?id=111111",
                "seller_id": "22001122",
                "title": "本店的收纳盒",
                "source_text": "食品级 PP 材质",
                "facts": [{"aliases": ["材质"], "text": "食品级 PP"}],
                "skus": [{"sku_id": "m1", "name": "中号", "price_fen": 1990}],
                "expected_version": 0,
            },
        )
        assert allowed.status_code == 200
        product_id = allowed.json()["product_id"]

        # Move product from knowledge base to pending drafts atomically
        moved = client.post(f"/api/v1/desk/products/{product_id}/move-to-drafts", headers=headers, json={})
        assert moved.status_code == 200
        assert moved.json()["source_platform"] == "goofish"
        assert moved.json()["title"] == "本店的收纳盒"
        assert moved.json()["price_fen"] == 1990
        assert client.get("/api/v1/desk/products", headers=headers).json()["items"] == []

        # Draft appears in /desk/drafts and re-saving same source_url deduplicates
        drafts = client.get("/api/v1/desk/drafts", headers=headers)
        assert drafts.status_code == 200
        assert len(drafts.json()["items"]) == 1
        draft_id = drafts.json()["items"][0]["draft_id"]

        dup_draft = client.post(
            "/api/v1/desk/drafts",
            headers=headers,
            json={
                "source_platform": "goofish",
                "source_url": "https://www.goofish.com/item?id=111111",
                "title": "本店的收纳盒（更新版）",
                "description": "重新抓取覆盖原草稿",
                "price_fen": 2590,
                "image_urls": [],
                "skus": [],
            },
        )
        assert dup_draft.status_code == 200
        assert dup_draft.json()["draft_id"] == draft_id
        assert len(client.get("/api/v1/desk/drafts", headers=headers).json()["items"]) == 1

        # Create another catalog product and delete it cleanly
        extra = client.post(
            "/api/v1/desk/products",
            headers=headers,
            json={
                "source_url": "https://www.goofish.com/item?id=222222",
                "seller_id": "22001122",
                "title": "待删除测试商品",
                "facts": [{"aliases": ["介绍"], "text": "测试"}],
                "expected_version": 0,
            },
        )
        assert extra.status_code == 200
        extra_id = extra.json()["product_id"]
        deleted = client.delete(f"/api/v1/desk/products/{extra_id}", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}
        assert client.get("/api/v1/desk/products", headers=headers).json()["items"] == []
        assert client.delete(f"/api/v1/desk/products/{extra_id}", headers=headers).status_code == 404

        # Replace allowed_sellers list via PUT
        replaced = client.put("/api/v1/desk/settings/sellers", headers=headers, json={"sellers": []})
        assert replaced.status_code == 200
        assert replaced.json()["allowed_sellers"] == []
        assert client.get("/api/v1/desk/settings", headers=headers).json()["allowed_sellers"] == []
