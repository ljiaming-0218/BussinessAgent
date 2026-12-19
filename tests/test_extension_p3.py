import json
import shutil
import subprocess
from pathlib import Path

import pytest


EXT_DIR = Path(__file__).resolve().parent.parent / "extension"


def test_extension_manifest_v3_and_referenced_files_exist() -> None:
    manifest_path = EXT_DIR / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["manifest_version"] == 3
    assert (EXT_DIR / manifest["background"]["service_worker"]).is_file()
    assert (EXT_DIR / manifest["action"]["default_popup"]).is_file()

    scripts = manifest["content_scripts"]
    assert any(cs.get("world") == "MAIN" and "content/network-hook.js" in cs["js"] for cs in scripts)
    assert any("content/im-copilot.js" in cs["js"] and "shared/guardrails.js" in cs["js"] for cs in scripts)
    assert any("content/product-capture.js" in cs["js"] and "shared/product-parser.js" in cs["js"] for cs in scripts)
    assert any("content/publish-autofill.js" in cs["js"] and "shared/product-parser.js" in cs["js"] for cs in scripts)

    for cs in scripts:
        for rel in cs["js"]:
            assert (EXT_DIR / rel).is_file(), f"Missing content script {rel}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JS syntax and guardrail checks")
def test_extension_js_syntax_and_guardrails_behavior() -> None:
    js_files = sorted(EXT_DIR.rglob("*.js"))
    assert len(js_files) >= 6
    for path in js_files:
        proc = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Syntax error in {path}: {proc.stderr}"

    script = r"""
const assert = require("assert");
const g = require("./extension/shared/guardrails.js");

// 1. Outbound safety rules
assert.strictEqual(g.checkOutboundSafety("大号内径 36 × 26 厘米，32cm 炒锅可以放进去。").ok, true);
assert.strictEqual(g.checkOutboundSafety("亲加我微信 vx123456 优惠").ok, false);
assert.strictEqual(g.checkOutboundSafety("联系手机号 13812345678").ok, false);
assert.strictEqual(g.checkOutboundSafety("点击 https://evil.example.com 领取").ok, false);
assert.strictEqual(g.checkOutboundSafety("直接全额退款不用退货").ok, false);

// 2. Auto send gate
const baseConfig = {
  operationMode: "auto",
  autoAllowBargainPolicy: false,
  autoNightOnly: true,
  autoNightStartHour: 22,
  autoNightEndHour: 9,
  autoDelayMinMs: 2000,
  autoDelayMaxMs: 5000,
  buyerCooldownMs: 8000,
};
const safeSuggestion = {
  action: "reply",
  triage_tag: "pre_sale_auto_safe",
  safety_blocked: false,
  draft_text: "材质是食品级 PP，无异味。",
};

const night = new Date("2026-12-12T23:30:00");
const day = new Date("2026-12-12T14:00:00");

assert.strictEqual(g.evaluateAutoSend({ config: baseConfig, suggestion: safeSuggestion, now: night }).allowed, true);
assert.strictEqual(g.evaluateAutoSend({ config: baseConfig, suggestion: safeSuggestion, now: day }).allowed, false);
assert.strictEqual(
  g.evaluateAutoSend({ config: { ...baseConfig, operationMode: "copilot" }, suggestion: safeSuggestion, now: night }).allowed,
  false,
);
assert.strictEqual(
  g.evaluateAutoSend({
    config: baseConfig,
    suggestion: { ...safeSuggestion, triage_tag: "after_sale" },
    now: night,
  }).allowed,
  false,
);
assert.strictEqual(
  g.evaluateAutoSend({
    config: baseConfig,
    suggestion: safeSuggestion,
    now: night,
    lastHumanActivityAt: night.getTime() - 3000,
  }).allowed,
  false,
);
assert.strictEqual(
  g.evaluateAutoSend({
    config: baseConfig,
    suggestion: safeSuggestion,
    now: night,
    lastAutoSentAt: night.getTime() - 2000,
  }).allowed,
  false,
);

// 3. Human delay jitter
const minDelay = g.computeHumanDelayMs(baseConfig, () => 0);
const maxDelay = g.computeHumanDelayMs(baseConfig, () => 1);
assert.strictEqual(minDelay, 2000);
assert.strictEqual(maxDelay, 5000);
console.log("GUARDRAILS_OK");
"""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(EXT_DIR.parent),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert "GUARDRAILS_OK" in proc.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JS product parser checks")
def test_extension_product_parser_images_skus_and_catalog_schema() -> None:
    from schemas.catalog import CatalogPublish

    script = r"""
const assert = require("assert");
const p = require("./extension/shared/product-parser.js");

// 1. Official Xianyu website assets vs real product photos
assert.strictEqual(
  p.isLikelyOfficialAssetUrl("https://gw.alicdn.com/imgextra/i1/O1CN01abc_!!6000000001234-2-tps-320-120.webp"),
  true,
);
assert.strictEqual(
  p.isLikelyOfficialAssetUrl("https://www.goofish.com/assets/logo-banner.png"),
  true,
);
assert.strictEqual(
  p.isLikelyOfficialAssetUrl("https://img.alicdn.com/bao/uploaded/i2/O1CN01xyz_!!2214567890-0-fleamarket.jpg"),
  false,
);
assert.strictEqual(
  p.isLikelyProductPhotoUrl("https://img.alicdn.com/bao/uploaded/i2/O1CN01xyz_!!2214567890-0-fleamarket.jpg"),
  true,
);

// 2. JSONP parsing
const jsonp = p.parseJsonOrJsonp(' mtopjsonp1({"ret":["SUCCESS::调用成功"],"data":{"itemDO":{"itemId":"123"}}}); ');
assert.strictEqual(jsonp.data.itemDO.itemId, "123");

// 3. MTOP item detail with multi-SKU different prices + official asset filtering
const mtopPayload = {
  ret: ["SUCCESS::调用成功"],
  data: {
    itemDO: {
      itemId: "99887766",
      title: "加厚食品级PP厨房收纳盒",
      desc: "全新未拆封，多种尺寸可选\n承重强可叠加，当天发货",
      soldPrice: "19.90",
      imageInfos: [
        { url: "https://gw.alicdn.com/imgextra/i1/O1CN01ui_!!6000000009999-2-tps-750-200.png", major: false },
        { url: "//img.alicdn.com/bao/uploaded/i1/O1CN01item2_!!2214567890-0-fleamarket.jpg", major: false },
        { url: "http://img.alicdn.com/bao/uploaded/i2/O1CN01item1_!!2214567890-0-fleamarket.jpg", major: true },
      ],
      cpvLabels: [
        { propertyName: "成色", valueName: "全新" },
        { propertyName: "材质", valueName: "食品级PP" },
      ],
      skuList: [
        {
          skuId: "1001",
          priceInCent: 1990,
          quantity: 12,
          propertyList: [{ propertyText: "规格", valueText: "中号 28x18cm" }],
        },
        {
          skuId: "1002",
          priceInCent: 2990,
          quantity: 8,
          propertyList: [{ propertyText: "规格", valueText: "大号 36x26cm" }],
        },
      ],
    },
  },
};

// Mismatched itemId must be ignored so feed items never clobber the current product
assert.strictEqual(p.parseMtopItemPayload(mtopPayload, "11111111"), null);

const parsed = p.parseMtopItemPayload(mtopPayload, "99887766");
assert.ok(parsed);
assert.deepStrictEqual(parsed.imageUrls, [
  "https://img.alicdn.com/bao/uploaded/i2/O1CN01item1_!!2214567890-0-fleamarket.jpg",
  "https://img.alicdn.com/bao/uploaded/i1/O1CN01item2_!!2214567890-0-fleamarket.jpg",
]);
assert.strictEqual(parsed.priceText, "¥19.9~¥29.9");
assert.strictEqual(parsed.skus.length, 2);
assert.strictEqual(parsed.skus[0].name, "规格:中号 28x18cm");
assert.strictEqual(parsed.skus[0].price_fen, 1990);
assert.strictEqual(parsed.skus[1].price_fen, 2990);
assert.ok(parsed.composedDescription.includes("【规格与价格】"));
assert.ok(parsed.composedDescription.includes("中号 28x18cm：¥19.9"));
assert.ok(parsed.composedDescription.includes("大号 36x26cm：¥29.9"));

// 4. pid:vid fallback via skuPropertyList + price in fen
const pidVidPayload = {
  data: {
    itemDO: {
      itemId: "5566",
      title: "保温杯",
      desc: "316不锈钢",
      soldPrice: "39",
      skuPropertyList: [
        { pid: 10, name: "容量", values: [{ vid: 1, name: "500ml" }, { vid: 2, name: "750ml" }] },
      ],
      skuList: [
        { skuId: "s1", price: 3900, skuProperties: "10:1", quantity: 5 },
        { skuId: "s2", price: 4900, skuProperties: "10:2", quantity: 3 },
      ],
    },
  },
};
const parsed2 = p.parseMtopItemPayload(pidVidPayload, "5566");
assert.strictEqual(parsed2.skus[0].name, "容量:500ml");
assert.strictEqual(parsed2.skus[0].price_fen, 3900);
assert.strictEqual(parsed2.skus[1].name, "容量:750ml");
assert.strictEqual(parsed2.skus[1].price_fen, 4900);

// 5. Merge captured SKUs with vision SKUs and emit a valid CatalogPublish payload
const merged = p.mergeCatalogSkus(
  [{ sku_id: "1001", name: "规格:中号 28x18cm", material: "PP" }],
  parsed.skus,
);
assert.strictEqual(merged.length, 2);
assert.strictEqual(merged[0].price_fen, 1990);
assert.strictEqual(merged[0].material, "PP");
assert.strictEqual(merged[1].sku_id, "1002");

const publishPayload = {
  source_url: "https://www.goofish.com/item?id=99887766",
  title: parsed.title,
  source_text: parsed.composedDescription,
  facts: p.buildQuickPublishFacts(parsed.title, parsed.composedDescription, parsed.skus),
  skus: p.toCatalogSkus(parsed.skus),
  expected_version: 0,
};
console.log(JSON.stringify(publishPayload));
"""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(EXT_DIR.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip())
    validated = CatalogPublish.model_validate(payload)
    assert len(validated.skus) == 2
    assert validated.skus[0].price_fen == 1990
    assert validated.skus[1].price_fen == 2990
    assert len(validated.facts) == 2
    assert "大号 36x26cm" in validated.facts[1].text


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JS multi-platform parser checks")
def test_extension_multi_platform_seller_gate_markup_and_draft_schema() -> None:
    from schemas.drafts import ListingDraftCreate

    script = r"""
const assert = require("assert");
const p = require("./extension/shared/product-parser.js");

// 1. Seller ownership gate
const allowed = [{ sellerId: "2214567890", sellerNick: "我的日百小店" }];
assert.strictEqual(p.isOwnShopSeller({ sellerId: "2214567890", sellerNick: "随便改名" }, allowed), true);
assert.strictEqual(p.isOwnShopSeller({ sellerId: "9999999999", sellerNick: "别人家店铺" }, allowed), false);
assert.strictEqual(p.isOwnShopSeller({ sellerId: "2214567890", sellerNick: "我的日百小店" }, []), false);

// 2. 1688 __INIT_DATA parsing + ratio markup
const init1688 = {
  __baSsrType: "1688_init_data",
  payload: {
    globalData: {
      tempModel: {
        offerId: "77889900",
        offerTitle: "工厂直发食品级厨房沥水篮",
        companyName: "义乌日用品源头厂",
        sellerUserId: "b2b_1001",
      },
      images: [
        { fullPathImageURI: "https://cbu01.alicdn.com/img/ibank/O1CN01abc123.jpg" },
      ],
      skuModel: {
        skuPriceScale: "10.00-15.00",
        skuInfoMap: {
          "白色&gt;中号": { skuId: "a1", price: "10.00", canBookCount: 200 },
          "白色&gt;大号": { skuId: "a2", price: "15.00", canBookCount: 150 },
        },
      },
    },
  },
};
const parsed1688 = p.parseAnyPlatformPayload(init1688, { url: "https://detail.1688.com/offer/77889900.html" });
assert.ok(parsed1688);
assert.strictEqual(parsed1688.sourcePlatform, "1688");
assert.strictEqual(parsed1688.skus.length, 2);
assert.strictEqual(parsed1688.skus[0].name, "白色 / 中号");
assert.strictEqual(parsed1688.skus[0].cost_fen, 1000);

const marked = p.applyPriceMarkup(parsed1688.skus, parsed1688.basePriceFen, { mode: "ratio", value: 1.5 });
assert.strictEqual(marked.skus[0].cost_fen, 1000);
assert.strictEqual(marked.skus[0].price_fen, 1500);
assert.strictEqual(marked.skus[1].price_fen, 2250);
assert.strictEqual(marked.priceText, "¥15~¥22.5");

const added = p.applyPriceMarkup(parsed1688.skus, parsed1688.basePriceFen, { mode: "add", value: 8 });
assert.strictEqual(added.skus[0].price_fen, 1800);

// 3. Taobao detail parsing
const tbPayload = {
  data: {
    item: {
      itemId: "554433",
      title: "免打孔不锈钢置物架",
      images: ["//img.alicdn.com/imgextra/i1/2214567890/O1CN01tb.jpg"],
    },
    seller: { userId: "tb_99", shopName: "居家旗舰店" },
    skuBase: {
      props: [{ pid: "1", name: "层数", values: [{ vid: "11", name: "两层" }, { vid: "12", name: "三层" }] }],
      skus: [{ skuId: "s1", propPath: "1:11" }, { skuId: "s2", propPath: "1:12" }],
    },
    skuCore: {
      sku2info: {
        "0": { price: { priceText: "29.9" } },
        "s1": { price: { priceText: "29.9" }, quantity: 20 },
        "s2": { price: { priceText: "39.9" }, quantity: 10 },
      },
    },
  },
};
const parsedTb = p.parseAnyPlatformPayload(tbPayload, {
  url: "https://item.taobao.com/item.htm?id=554433",
  expectedItemId: "554433",
});
assert.ok(parsedTb);
assert.strictEqual(parsedTb.sourcePlatform, "taobao");
assert.strictEqual(parsedTb.skus.length, 2);
assert.strictEqual(parsedTb.skus[1].name, "层数:三层");
assert.strictEqual(parsedTb.skus[1].price_fen, 3990);

const draftPayload = {
  source_platform: parsed1688.sourcePlatform,
  source_url: "https://detail.1688.com/offer/77889900.html",
  seller_id: parsed1688.sellerId,
  seller_nick: parsed1688.sellerNick,
  title: parsed1688.title,
  description: p.composeDescriptionText({
    priceText: marked.priceText,
    description: parsed1688.description,
    skus: marked.skus,
  }),
  cost_fen: marked.costFen,
  price_fen: marked.priceFen,
  image_urls: parsed1688.imageUrls,
  skus: marked.skus.map((s) => ({
    sku_id: s.sku_id,
    name: s.name,
    cost_fen: s.cost_fen,
    price_fen: s.price_fen,
    quantity: s.quantity,
  })),
};
console.log(JSON.stringify(draftPayload));
"""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(EXT_DIR.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    validated = ListingDraftCreate.model_validate(json.loads(proc.stdout.strip()))
    assert validated.source_platform == "1688"
    assert validated.cost_fen == 1000
    assert validated.price_fen == 1500
    assert len(validated.skus) == 2
    assert validated.skus[1].price_fen == 2250


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JS auto-bind parser checks")
def test_extension_extract_logged_in_user_and_snake_case_whitelist() -> None:
    script = r"""
const assert = require("assert");
const p = require("./extension/shared/product-parser.js");

// 1. Owner flag on item detail payload
const ownerItem = {
  data: {
    itemDO: { itemId: "123", isOwner: true },
    sellerDO: { sellerId: "22112233", nick: "我自己的店" },
  },
};
assert.deepStrictEqual(p.extractLoggedInXianyuUser(ownerItem), {
  sellerId: "22112233",
  sellerNick: "我自己的店",
});

// 2. Non-owner item detail must NOT auto-bind
const otherItem = {
  data: {
    itemDO: { itemId: "456", isOwner: false },
    sellerDO: { sellerId: "99887766", nick: "同行卖家" },
  },
};
assert.strictEqual(p.extractLoggedInXianyuUser(otherItem), null);

// 3. MTOP user profile response
const userProfile = {
  data: {
    userId: "33445566",
    userNick: "闲鱼店主A",
    avatar: "https://img.alicdn.com/avatar.jpg",
  },
};
assert.deepStrictEqual(p.extractLoggedInXianyuUser(userProfile), {
  sellerId: "33445566",
  sellerNick: "闲鱼店主A",
});

// 4. isOwnShopSeller accepts backend snake_case and extension camelCase
assert.strictEqual(
  p.isOwnShopSeller({ sellerId: "22112233" }, [{ seller_id: "22112233", seller_nick: "我的店" }]),
  true,
);
assert.strictEqual(
  p.isOwnShopSeller({ seller_id: "33445566" }, [{ sellerId: "33445566", sellerNick: "A" }]),
  true,
);
assert.strictEqual(
  p.isOwnShopSeller({ sellerId: "99999999" }, [{ seller_id: "22112233", seller_nick: "我的店" }]),
  false,
);
console.log("AUTO_BIND_OK");
"""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(EXT_DIR.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    assert "AUTO_BIND_OK" in proc.stdout
