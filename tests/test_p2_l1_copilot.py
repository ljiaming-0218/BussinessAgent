import asyncio
import json
import time
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.graph import AgentLimits, ModelRequest, ModelResult
from agent.l1_triage import check_outbound_safety, extract_buyer_slots
from agent.retrieval import KnowledgeEntry, retrieve_knowledge
from database.repository import ConversationRepository
from routes.conversations import router as conversations_router
from routes.copilot import router as copilot_router
from routes.desk import router as desk_router
from schemas.catalog import CatalogPublish
from schemas.copilot import ItemCardPayload
from server.channels import LocalChannelAdapter
from server.service import ConversationService


class FakeTextModel:
    def __init__(self, responder):
        self._responder = responder
        self.requests: list[ModelRequest] = []

    @staticmethod
    def count_input_tokens(request: ModelRequest) -> int:
        return 200

    async def generate(self, request: ModelRequest) -> ModelResult:
        self.requests.append(request)
        payload = self._responder(request)
        return ModelResult(payload=payload, input_tokens=200, output_tokens=80)


class FakeVisionModel:
    def __init__(self, payload: dict):
        self._payload = payload
        self.calls: list[tuple[str, list[str]]] = []

    async def generate_with_images(self, system_prompt, user_text, image_urls, *, max_output_tokens):
        self.calls.append((user_text, list(image_urls)))
        return ModelResult(payload=self._payload, input_tokens=150, output_tokens=60)


def _sample_product_payload(
    *,
    title: str = "厨房缝隙收纳箱",
    url: str = "https://example.com/items/gap-box",
    bargain_mode: str = "rules",
) -> dict:
    bargain = {"mode": bargain_mode}
    if bargain_mode == "rules":
        bargain["minimum_prices"] = [{"sku_id": "large", "minimum_price_fen": 2500}]
        bargain["quantity_discounts"] = [{"sku_id": "large", "min_quantity": 2, "unit_price_fen": 2700}]
    return {
        "source_url": url,
        "title": title,
        "source_text": f"{title} 食品级 PP 材质，大号内径宽 35cm，适合收纳锅具。",
        "facts": [
            {"aliases": ["异味", "味道"], "text": "食品级 PP 材质，开箱通风后无刺鼻异味。"},
        ],
        "skus": [
            {
                "sku_id": "small",
                "name": "小号",
                "color": "奶白色",
                "price_fen": 1990,
                "outer_cm": {"length": "30", "width": "18", "height": "22"},
                "inner_cm": {"length": "28", "width": "16", "height": "20"},
                "material": "PP",
                "machine_washable": False,
            },
            {
                "sku_id": "large",
                "name": "大号",
                "color": "奶白色",
                "price_fen": 2990,
                "outer_cm": {"length": "42", "width": "38", "height": "25"},
                "inner_cm": {"length": "38", "width": "35", "height": "23"},
                "capacity_ml": "28000",
                "load_kg": "12",
                "material": "PP",
                "temperature_min_c": "-10",
                "temperature_max_c": "80",
                "dishwasher_safe": False,
                "installation_notes": "免安装，开箱即用",
                "usage_scenarios": ["厨房收纳", "炒锅收纳"],
            },
        ],
        "trade_rules": {
            "condition": "new_unopened",
            "condition_notes": "全新未拆塑封",
            "free_shipping": True,
            "courier": "中通快递",
            "dispatch_cutoff": "16:30",
            "regional_shipping": [
                {"region": "新疆", "action": "surcharge", "surcharge_fen": 1200},
                {"region": "西藏", "action": "no_delivery"},
            ],
            "bargain": bargain,
        },
        "expected_version": 0,
    }


def test_outbound_safety_blocks_off_platform_and_unverified_promises():
    assert check_outbound_safety("大号内径 38×35cm，32cm 炒锅可以放下。").blocked is False
    assert check_outbound_safety("亲加我微信 wx123456 聊吧").blocked is True
    assert check_outbound_safety("联系 QQ: 123456789").blocked is True
    assert check_outbound_safety("打电话 13812345678 给你改价").blocked is True
    assert check_outbound_safety("去 https://evil.example/pay 付款").blocked is True
    assert check_outbound_safety("我直接赔你20元红包").blocked is True
    assert check_outbound_safety("直接全额退款不用退货").blocked is True


def test_hybrid_retrieval_matches_synonyms_and_bigrams():
    now = datetime(2026, 12, 10, tzinfo=UTC)
    entries = [
        KnowledgeEntry(
            knowledge_id="p1:sku:large",
            shop_id="demo-shop",
            product_id="p1",
            scene="pre_sale",
            text="大号：外径长42cm×宽38cm；不可机洗。",
            source="https://example.com/p1",
            version=1,
            effective_at=now,
            keywords=("大号", "尺寸", "机洗"),
        ),
        KnowledgeEntry(
            knowledge_id="p1:rule:shipping",
            shop_id="demo-shop",
            product_id="p1",
            scene="pre_sale",
            text="默认地区包邮；新疆需补邮费12元。",
            source="https://example.com/p1",
            version=1,
            effective_at=now,
            keywords=("包邮", "快递", "新疆"),
        ),
    ]
    # Synonym hit: 水洗 -> 机洗/清洗
    assert retrieve_knowledge("这个能水洗吗", entries, shop_id="demo-shop", scene="pre_sale", product_id="p1", at=now)[0].knowledge_id == "p1:sku:large"
    # Synonym hit: 运费 -> 邮费/包邮
    assert retrieve_knowledge("运费怎么算", entries, shop_id="demo-shop", scene="pre_sale", product_id="p1", at=now)[0].knowledge_id == "p1:rule:shipping"
    # Slot extraction
    slots = extract_buyer_slots("我家32cm炒锅放得下吗，发新疆买2个")
    assert slots["dimension_cm"] == "32"
    assert slots["region"] == "新疆"
    assert slots["quantity"] == "2"


def test_debounce_merges_burst_messages_into_single_turn(test_database_url):
    repo = ConversationRepository(test_database_url)
    repo.initialize()
    try:
        product = repo.publish_catalog_product("demo-shop", "staff", CatalogPublish(**_sample_product_payload()))

        def responder(req: ModelRequest) -> dict:
            data = json.loads(req.user_content)
            assert "厨房缝隙收纳箱" in data["customer_message"]
            assert "发新疆" in data["customer_message"]
            shipping_ev = next(e for e in data["evidence"] if ":rule:shipping:" in e["evidence_id"])
            return {
                "scene": "pre_sale",
                "action": "reply",
                "text": shipping_ev["text"],
                "evidence_ids": [shipping_ev["evidence_id"]],
                "handoff_reason": None,
            }

        model = FakeTextModel(responder)
        service = ConversationService(repo, LocalChannelAdapter(), model=model, debounce_seconds=0.25)
        cid = service.create_conversation()

        service.record_inbound_message(cid, "m1", "你好在吗")
        service.record_inbound_message(cid, "m2", "厨房缝隙收纳箱")
        service.record_inbound_message(cid, "m3", "发新疆包邮吗")

        # Before debounce window elapses, nothing is claimed.
        assert asyncio.run(service.process_next_agent_turn()) is False

        time.sleep(0.32)
        assert asyncio.run(service.process_next_agent_turn()) is True
        # No second turn should exist because all 3 messages merged into 1 turn.
        assert asyncio.run(service.process_next_agent_turn()) is False
        assert len(model.requests) == 1

        assert service.dispatch_next_delivery() is True
        messages = service.list_messages(cid)
        outbound = [m for m in messages if m.direction == "outbound"]
        assert len(outbound) == 1
        assert "新疆需补邮费12元" in outbound[0].text
        assert product.product_id is not None
    finally:
        repo.close()


def test_item_card_switch_history_and_safety_interception(test_database_url):
    repo = ConversationRepository(test_database_url)
    repo.initialize()
    try:
        prod_a = repo.publish_catalog_product(
            "demo-shop", "staff", CatalogPublish(**_sample_product_payload(title="收纳箱A", url="https://example.com/a")),
        )
        prod_b_payload = _sample_product_payload(title="收纳箱B", url="https://example.com/b", bargain_mode="fixed_price")
        prod_b_payload["skus"][1]["outer_cm"] = {"length": "54", "width": "48", "height": "32"}
        prod_b_payload["skus"][1]["inner_cm"] = {"length": "50", "width": "45", "height": "30"}
        prod_b = repo.publish_catalog_product("demo-shop", "staff", CatalogPublish(**prod_b_payload))

        seen_payloads: list[dict] = []
        mode_flag = {"unsafe": False}

        def responder(req: ModelRequest) -> dict:
            data = json.loads(req.user_content)
            seen_payloads.append(data)
            sku_ev = next(e for e in data["evidence"] if ":sku:large:" in e["evidence_id"])
            if mode_flag["unsafe"]:
                return {
                    "scene": "pre_sale",
                    "action": "reply",
                    "text": "加我微信 wx999888 给你优惠",
                    "evidence_ids": [sku_ev["evidence_id"]],
                    "handoff_reason": None,
                }
            return {
                "scene": "pre_sale",
                "action": "reply",
                "text": sku_ev["text"],
                "evidence_ids": [sku_ev["evidence_id"]],
                "handoff_reason": None,
            }

        model = FakeTextModel(responder)
        service = ConversationService(repo, LocalChannelAdapter(), model=model)
        cid = service.create_conversation()

        # Bind product A via item_card and ask about 32cm pan fit
        service.record_inbound_message(
            cid, "c1", "32cm炒锅放得下大号吗", item_card=ItemCardPayload(product_id=prod_a.product_id),
        )
        assert asyncio.run(service.process_next_agent_turn()) is True
        assert service.dispatch_next_delivery() is True
        assert seen_payloads[-1]["buyer_slots"]["dimension_cm"] == "32"
        assert any("内径长38cm×宽35cm" in e["text"] for e in seen_payloads[-1]["evidence"])

        # Switch to product B via item_card — must NOT mix product A specs, and passes recent_history
        service.record_inbound_message(
            cid, "c2", "那这款大号内径多大", item_card=ItemCardPayload(product_id=prod_b.product_id),
        )
        assert asyncio.run(service.process_next_agent_turn()) is True
        assert service.dispatch_next_delivery() is True
        assert any("内径长50cm×宽45cm" in e["text"] for e in seen_payloads[-1]["evidence"])
        assert not any("内径长38cm×宽35cm" in e["text"] for e in seen_payloads[-1]["evidence"])
        assert len(seen_payloads[-1]["recent_history"]) >= 2

        # Product B is fixed_price -> bargain_policy auto reply without calling model
        calls_before = len(model.requests)
        service.record_inbound_message(cid, "c3", "能便宜点吗小刀一下")
        assert asyncio.run(service.process_next_agent_turn()) is True
        assert len(model.requests) == calls_before
        assert service.dispatch_next_delivery() is True
        assert "一口价" in service.list_messages(cid)[-1].text

        # Unsafe model output -> blocked by safety filter & turned into handoff
        mode_flag["unsafe"] = True
        service.record_inbound_message(cid, "c4", "大号什么材质")
        assert asyncio.run(service.process_next_agent_turn()) is True
        assert service.dispatch_next_delivery() is False  # blocked from delivery!
        copilot_data = repo.read_copilot_conversation(cid, "demo-shop")
        assert copilot_data["latest"].safety_blocked is True
        assert copilot_data["latest"].triage_tag == "safety_blocked"
    finally:
        repo.close()


def test_buyer_damage_vision_emotion_and_bargain_floor_handoff(test_database_url):
    repo = ConversationRepository(test_database_url)
    repo.initialize()
    try:
        prod = repo.publish_catalog_product("demo-shop", "staff", CatalogPublish(**_sample_product_payload()))
        vision = FakeVisionModel({"summary": "收纳箱盖子右下角有约3cm明显裂纹", "detected_issue": "箱盖裂纹", "measured_cm": None})
        model = FakeTextModel(lambda _: pytest.fail("Triage handoff should not call text model"))
        service = ConversationService(repo, LocalChannelAdapter(), model=model, vision_model=vision)

        # 1) Bargain below floor (20元 < 25元 floor) -> handoff, never leak floor
        cid_bargain = service.create_conversation()
        service.record_inbound_message(
            cid_bargain, "b1", "20元包邮出吗", item_card=ItemCardPayload(product_id=prod.product_id),
        )
        assert asyncio.run(service.process_next_agent_turn()) is True
        assert service.dispatch_next_delivery() is False
        bargain_sug = repo.read_copilot_conversation(cid_bargain, "demo-shop")["latest"]
        assert bargain_sug.triage_tag == "bargain_handoff"
        assert "25" not in (bargain_sug.draft_text or "")

        # 2) Damage report + buyer image -> vision summary + waiting_human + handoff card
        cid_dmg = service.create_conversation()
        service.record_inbound_message(
            cid_dmg,
            "d1",
            "收到货盖子裂了，你看图",
            item_card=ItemCardPayload(product_id=prod.product_id),
            image_urls=["https://example.com/buyer-crack.jpg"],
        )
        assert asyncio.run(service.process_next_agent_turn()) is True
        assert len(vision.calls) == 1
        assert service.dispatch_next_delivery() is False
        dmg_sug = repo.read_copilot_conversation(cid_dmg, "demo-shop")["latest"]
        assert dmg_sug.triage_tag == "after_sale_damage"
        assert dmg_sug.priority == "high"
        assert "裂纹" in (dmg_sug.image_summary or "")
        detail = repo.read_desk_conversation(cid_dmg, "demo-shop")
        assert detail["reception_mode"] == "waiting_human"

        # 3) Emotion escalation -> urgent priority
        cid_emo = service.create_conversation()
        service.record_inbound_message(cid_emo, "e1", "什么破玩意太垃圾了我要投诉小法庭")
        assert asyncio.run(service.process_next_agent_turn()) is True
        emo_sug = repo.read_copilot_conversation(cid_emo, "demo-shop")["latest"]
        assert emo_sug.triage_tag == "emotion_escalation"
        assert emo_sug.priority == "urgent"
    finally:
        repo.close()


def test_copilot_mode_adopt_and_promote_reply_to_faq_api(test_database_url, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "test-staff-token")
    repo = ConversationRepository(test_database_url)
    repo.initialize()
    try:
        prod = repo.publish_catalog_product("demo-shop", "staff", CatalogPublish(**_sample_product_payload()))
        app = FastAPI()
        app.state.conversation_repository = repo
        app.state.conversation_service = ConversationService(repo, LocalChannelAdapter())
        app.include_router(conversations_router)
        app.include_router(copilot_router)
        app.include_router(desk_router)
        headers = {"Authorization": "Bearer test-staff-token"}

        with TestClient(app) as client:
            # Switch shop to copilot mode
            resp = client.patch("/api/v1/shops/demo-shop/copilot-mode", json={"mode": "copilot"}, headers=headers)
            assert resp.status_code == 200 and resp.json()["mode"] == "copilot"

            # Customer asks a question with item_card -> Copilot generates suggestion, does NOT auto-send
            cid = client.post("/api/v1/demo/conversations").json()["conversation_id"]
            msg_resp = client.post(
                f"/api/v1/conversations/{cid}/messages",
                json={
                    "client_message_id": "cop-1",
                    "text": "这个有异味吗",
                    "item_card": {"product_id": str(prod.product_id)},
                },
            )
            assert msg_resp.status_code == 201
            assert app.state.conversation_service.dispatch_next_delivery() is False

            # Staff fetches copilot suggestions
            cop_resp = client.get(f"/api/v1/desk/conversations/{cid}/copilot", headers=headers)
            assert cop_resp.status_code == 200
            cop_body = cop_resp.json()
            assert cop_body["operation_mode"] == "copilot"
            assert cop_body["bound_products"][0]["product_id"] == str(prod.product_id)
            assert cop_body["latest"]["status"] == "pending"
            assert "食品级 PP 材质" in cop_body["latest"]["draft_text"]
            suggestion_id = cop_body["latest"]["suggestion_id"]

            # Staff takes over and adopts + edits + sends the suggestion
            takeover = client.post(f"/api/v1/conversations/{cid}/takeover", headers=headers)
            assert takeover.status_code == 200
            version = takeover.json()["reception_version"]
            adopt = client.post(
                f"/api/v1/desk/copilot/{suggestion_id}/adopt",
                json={
                    "action": "edited",
                    "final_text": "亲，这款是食品级 PP 材质，无刺鼻异味，放心用哦~",
                    "send": True,
                    "reception_version": version,
                    "client_message_id": "human-adopt-1",
                },
                headers=headers,
            )
            assert adopt.status_code == 200
            assert adopt.json()["suggestion"]["status"] == "edited"
            assert adopt.json()["sent_message_id"] is not None
            assert app.state.conversation_service.dispatch_next_delivery() is True

            # One-click promote human reply to product FAQ (v1 -> v2)
            promote = client.post(
                f"/api/v1/desk/products/{prod.product_id}/faqs/from-reply",
                json={
                    "aliases": ["保质期", "耐用", "老化"],
                    "question": "正常用能用几年？",
                    "answer_text": "加厚 PP 材质室内避晒正常使用 3-5 年不易发黄老化。",
                    "expected_version": 1,
                },
                headers=headers,
            )
            assert promote.status_code == 200
            assert promote.json()["version"] == 2
            assert any("3-5 年" in f["text"] for f in promote.json()["facts"])

            # Stale expected_version returns 409 conflict
            conflict = client.post(
                f"/api/v1/desk/products/{prod.product_id}/faqs/from-reply",
                json={
                    "aliases": ["测试冲突"],
                    "answer_text": "旧版本不应写入",
                    "expected_version": 1,
                },
                headers=headers,
            )
            assert conflict.status_code == 409
    finally:
        repo.close()
