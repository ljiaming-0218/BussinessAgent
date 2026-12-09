import asyncio
import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from agent.graph import ModelResult
from database.repository import ConversationRepository
from schemas.catalog import CatalogPublish
from server.main import app
from server.service import ConversationService


def product(title, weight, *, slug="a", expected_version=0):
    return {
        "source_url": f"https://shop.example/items/{slug}", "title": title,
        "facts": [{"aliases": ["重量", "多重"], "text": weight}], "expected_version": expected_version,
    }


def test_catalog_publish_and_reply_for_two_products(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    a = product("轻羽背包", "420 克")
    first = repository.publish_catalog_product("demo-shop", "staff-test", CatalogPublish(**a))
    repository.publish_catalog_product("demo-shop", "staff-test", CatalogPublish(**product("远行背包", "780 克", slug="b")))
    other = repository.publish_catalog_product(
        "demo-shop-b", "staff-test", CatalogPublish(**product("轻羽背包", "999 克")),
    )
    assert first.product_id != other.product_id

    service = ConversationService(repository)
    conversation = service.create_conversation()

    def answer(message_id, question):
        service.record_inbound_message(conversation, message_id, question)
        assert service.dispatch_next_delivery()
        return service.list_messages(conversation)[-1].text

    assert answer("a", "轻羽背包多重？") == "轻羽背包：420 克"
    assert answer("switch", "切换到远行背包") == "已切换到远行背包。"
    assert answer("b", "那这个多重？") == "远行背包：780 克"
    comparison = answer("both", "轻羽背包和远行背包有多重？")
    assert "420 克" in comparison and "780 克" in comparison and "999 克" not in comparison
    assert "你想问的是哪一款" in answer("ambiguous", "那这款多重？")

    update = CatalogPublish(**product("轻羽背包", "460 克", expected_version=1))
    revised = repository.publish_catalog_product("demo-shop", "staff-test", update)
    assert revised.product_id == first.product_id and revised.version == 2
    assert answer("updated", "轻羽背包多重？") == "轻羽背包：460 克"
    service.record_inbound_message(conversation, "updated", "轻羽背包多重？")
    assert not service.dispatch_next_delivery()
    deliveries = repository.read_desk_conversation(conversation, "demo-shop")["deliveries"]
    assert deliveries[0]["evidence_ids"] == [f"catalog:{first.product_id}:faq1:v2"]
    assert deliveries[-1]["evidence_ids"] == [f"catalog:{first.product_id}:faq1:v1"]

    assert answer("link", "https://shop.example/items/a 有多重？") == "轻羽背包：460 克"
    assert "无法确认链接" in answer("different-link", "https://shop.example/items/abc 有多重？")
    assert "请先提供本店商品" in answer("after-unknown", "那这个多重？")

    service.record_inbound_message(conversation, "queued-old", "轻羽背包多重？")
    repository.publish_catalog_product(
        "demo-shop", "staff-test", CatalogPublish(**product("轻羽背包", "480 克", expected_version=2)),
    )
    assert not service.dispatch_next_delivery()
    canceled = repository.read_desk_conversation(conversation, "demo-shop")["deliveries"][0]
    assert (canceled["status"], canceled["last_error"]) == ("canceled", "catalog_version_changed")
    assert answer("after-publish", "轻羽背包多重？") == "轻羽背包：480 克"

    repository.publish_catalog_product(
        "demo-shop", "staff-test", CatalogPublish(**product("轻羽背包", "900 克", slug="same-title")),
    )
    assert "请发商品链接" in answer("same-title", "轻羽背包多重？")
    assert answer("exact-link", "https://shop.example/items/same-title 多重？") == "轻羽背包：900 克"
    assert answer("demo-switch", "切换到商品 B") == "已切换到商品 B。"
    assert answer("demo-size", "那大号呢？") == "大号 80 × 50 厘米"


def test_catalog_answers_in_model_mode_without_demo_fallback(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    repository.publish_catalog_product("demo-shop", "staff-test", CatalogPublish(**product("轻羽背包", "420 克")))

    calls = []

    class CatalogModel:
        async def generate(self, request):
            payload = json.loads(request.user_content)
            calls.append(payload)
            assert [fact["text"] for fact in payload["evidence"]] == ["420 克"]
            return ModelResult({
                "scene": "pre_sale", "action": "reply", "text": "模型不能擅自增加包邮承诺",
                "evidence_ids": [payload["evidence"][0]["evidence_id"]],
            }, output_tokens=40)

        def count_input_tokens(self, request):
            return 0

    service = ConversationService(repository, model=CatalogModel())
    conversation = service.create_conversation()
    service.record_inbound_message(conversation, "message", "轻羽背包多重？")
    assert asyncio.run(service.process_next_agent_turn())
    assert service.dispatch_next_delivery()
    assert service.list_messages(conversation)[-1].text == "420 克"
    assert len(calls) == 1
    assert calls[0]["evidence"][0]["evidence_id"].startswith("catalog:")
    assert calls[0]["evidence"][0]["evidence_id"].endswith(":v1")
    service.record_inbound_message(conversation, "follow-up", "那这款多重？")
    assert asyncio.run(service.process_next_agent_turn())
    assert service.dispatch_next_delivery()
    assert len(calls) == 2
    repository.close()


@pytest.mark.parametrize("change_during_model", [False, True])
def test_desk_published_product_reaches_graph_and_rechecks_version(configure_test_database, monkeypatch, change_during_model):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "p0-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_ENABLE_MODEL", "true")
    calls = []

    class Model:
        def count_input_tokens(self, request):
            return 100

        async def generate(self, request):
            payload = json.loads(request.user_content)
            calls.append(payload)
            assert [item["text"] for item in payload["evidence"]] == ["420 克"]
            if change_during_model:
                app.state.conversation_repository.publish_catalog_product(
                    "demo-shop", "staff", CatalogPublish(**product("轻羽背包", "460 克", expected_version=1)),
                )
            return ModelResult({
                "scene": "pre_sale", "action": "reply", "text": "420 克",
                "evidence_ids": [payload["evidence"][0]["evidence_id"]],
            }, 40)

        async def aclose(self):
            pass

    monkeypatch.setattr("server.main.OpenAICompatibleModel.from_env", lambda **_: Model())
    headers = {"Authorization": "Bearer p0-test"}
    with TestClient(app) as client:
        published = client.post("/api/v1/desk/products", headers=headers, json=product("轻羽背包", "420 克"))
        assert published.status_code == 200
        # Same title in another shop must never enter this model request.
        app.state.conversation_repository.publish_catalog_product(
            "demo-shop-b", "staff", CatalogPublish(**product("轻羽背包", "999 克")),
        )
        service = app.state.conversation_service
        conversation = service.create_conversation()
        service.record_inbound_message(conversation, "p0", "轻羽背包多重？")
        # The worker can claim first, so observe persisted completion rather than claim return value.
        from time import monotonic, sleep
        deadline = monotonic() + 5
        while monotonic() < deadline:
            detail = app.state.conversation_repository.read_desk_conversation(conversation, "demo-shop")
            if detail["deliveries"] or detail["desk_mode"] == "waiting_human":
                break
            sleep(0.02)
        assert len(calls) == 1
        assert calls[0]["evidence"][0]["evidence_id"] == f"catalog:{published.json()['product_id']}:faq1:v1"
        if change_during_model:
            assert detail["desk_mode"] == "waiting_human"
            assert detail["deliveries"] == []
        else:
            assert detail["deliveries"][0]["text"] == "420 克"


def test_desk_catalog_access_preview_and_revision_control(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "catalog-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_WECHAT_CATALOG_SHOP_ID", "demo-shop")
    monkeypatch.delenv("BUSSINESS_AGENT_WECHAT_CATALOG_ACCESS_TOKEN", raising=False)
    headers = {"Authorization": "Bearer catalog-test"}
    url = "/api/v1/desk/products"
    wechat = {"source_url": "https://weixin.qq.com/shop/item?product_id=123", "wechat_product_id": "123"}

    with TestClient(app) as client:
        assert 'id="open-catalog"' in client.get("/desk").text
        assert client.get(url).status_code == 401
        assert client.post(f"{url}/preview", headers=headers, json=wechat).status_code == 503

        monkeypatch.setenv("BUSSINESS_AGENT_WECHAT_CATALOG_ACCESS_TOKEN", "test-placeholder")

        def fake_urlopen(request, timeout):
            assert request.full_url.startswith("https://api.weixin.qq.com/channels/ec/product/get?")
            assert json.loads(request.data) == {"product_id": "123", "data_type": 1}
            return BytesIO(json.dumps({"errcode": 0, "product": {
                "product_id": "123", "title": "商城背包",
                "skus": [{"sku_attrs": [{"attr_key": "颜色", "attr_value": "黑色"}]}],
            }}).encode())

        monkeypatch.setattr("server.catalog_import.urlopen", fake_urlopen)
        preview = client.post(f"{url}/preview", headers=headers, json=wechat)
        assert preview.status_code == 200
        assert "黑色" in preview.json()["draft"]["facts"][0]["text"]
        assert client.get(url, headers=headers).json()["items"] == []
        draft = {**preview.json()["draft"], "expected_version": preview.json()["expected_version"]}
        created = client.post(url, headers=headers, json=draft)
        assert created.status_code == 200 and created.json()["version"] == 1
        assert client.post(url, headers=headers, json=draft).json() == created.json()
        assert client.post(url, headers=headers, json={**draft, "title": "旧草稿"}).status_code == 409
        extra = {"aliases": ["重量"], "text": "420 克"}
        saved = client.post(url, headers=headers, json={
            **draft, "expected_version": 1, "facts": [*draft["facts"], extra],
        })
        assert saved.status_code == 200 and saved.json()["version"] == 2
        refreshed = client.post(f"{url}/preview", headers=headers, json=wechat).json()
        assert refreshed["expected_version"] == 2
        assert any(fact["text"] == "420 克" for fact in refreshed["draft"]["facts"])
        monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop-b")
        assert client.get(url, headers=headers).json()["items"] == []
        assert client.post(f"{url}/preview", headers=headers, json=wechat).status_code == 503


def test_ai_catalog_faq_uses_source_and_stays_draft(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "catalog-faq-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    model_options = {"source_id": 2, "closed": 0}

    class FAQModel:
        def count_input_tokens(self, request):
            return 100

        async def generate(self, request):
            assert json.loads(request.user_content)["sources"]["2"] == "仅防泼水，不支持浸泡。"
            return ModelResult({"items": [
                {"question": "背包能浸水吗？", "aliases": ["防水", "浸水"], "source_id": model_options["source_id"]},
            ]}, output_tokens=40)

        async def aclose(self):
            model_options["closed"] += 1

    monkeypatch.setattr("routes.desk.OpenAICompatibleModel.from_env", lambda **_: FAQModel())
    headers = {"Authorization": "Bearer catalog-faq-test"}
    url = "/api/v1/desk/products"
    materials = {"title": "轻羽背包", "source_text": "净重 420 克。\n仅防泼水，不支持浸泡。"}

    with TestClient(app) as client:
        assert client.post(f"{url}/generate-faq", json=materials).status_code == 401
        draft = client.post(f"{url}/generate-faq", headers=headers, json=materials)
        assert draft.status_code == 200
        fact = draft.json()["facts"][0]
        assert fact["question"] == "背包能浸水吗？" and fact["text"] == "仅防泼水，不支持浸泡。"
        assert client.get(url, headers=headers).json()["items"] == []
        assert client.get("/api/v1/desk/overview", headers=headers).json()["product_count"] == 0

        publish = {**materials, "source_url": "https://shop.example/items/a", "facts": [fact], "expected_version": 0}
        saved = client.post(url, headers=headers, json=publish)
        assert saved.status_code == 200
        assert client.get(url, headers=headers).json()["items"][0]["source_text"] == materials["source_text"]
        assert client.get("/api/v1/desk/overview", headers=headers).json()["product_count"] == 1
        model_options["source_id"] = 9
        assert client.post(f"{url}/generate-faq", headers=headers, json=materials).status_code == 502
        assert model_options["closed"] == 2
