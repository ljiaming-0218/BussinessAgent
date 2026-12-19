(function attachProductParser(globalScope) {
  "use strict";

  const BOILERPLATE_PATTERNS = [
    "闲鱼成立",
    "阿里巴巴旗下",
    "闲鱼简历",
    "鱼小铺PC工作台",
    "闲置交易社区",
    "让你的人生另起一行",
    "下载闲鱼",
    "打开闲鱼",
    "扫码下载",
    "手机扫码",
    "猜你喜欢",
    "为你推荐",
    "更多闲置",
    "闲鱼公约",
    "营业执照",
    "浙ICP备",
    "浙公网安备",
    "网信算备",
    "违法和不良信息举报",
    "请勿脱离平台",
    "平台安全提示",
    "消费者保障",
    "淘宝网",
    "阿里云",
    "登录闲鱼",
    "登录后查看",
    "关于闲鱼",
    "联系客服",
    "隐私政策",
    "服务协议",
  ];

  const OFFICIAL_ASSET_PATTERNS = [
    /!!600000000\d+/i,
    /[-_]tps-\d+-\d+/i,
    /^https?:\/\/(?:gw\.alicdn\.com\/tfs\/|g\.alicdn\.com\/|assets\.alicdn\.com\/|img\.alicdn\.com\/tfs\/|www\.goofish\.com\/)/i,
    /(?:^|[\/_.-])(?:avatar|icon|logo|badge|qrcode|qr[-_]?code|sprite|banner|download|official|placeholder|default[-_]?avatar|sns[-_]?logo|favicon|watermark|loading|app[-_]?guide)(?:[\/_.-]|$)/i,
  ];

  const PRODUCT_PHOTO_CDN_PATTERN =
    /(?:bao\/uploaded|fleamarket|idlefish|cbu01\.alicdn\.com|img\.alicdn\.com\/imgextra\/|gw\.alicdn\.com\/bao\/|2\.taobao\.com)/i;

  function detectSourcePlatform(rawUrl) {
    try {
      const host = new URL(String(rawUrl || ""), "https://www.goofish.com").hostname.toLowerCase();
      if (host.includes("goofish.com") || host === "2.taobao.com") return "goofish";
      if (host.includes("1688.com")) return "1688";
      if (host.includes("tmall.com")) return "tmall";
      if (host.includes("taobao.com")) return "taobao";
      return "other";
    } catch {
      return "other";
    }
  }

  function cleanText(text) {
    return String(text || "").replace(/\s+/g, " ").trim();
  }

  function cleanMultilineText(text) {
    return String(text || "")
      .replace(/\r\n?/g, "\n")
      .split("\n")
      .map((line) => line.replace(/[ \t]+/g, " ").trim())
      .filter(Boolean)
      .join("\n")
      .trim();
  }

  function isBoilerplate(text) {
    const value = String(text || "");
    return BOILERPLATE_PATTERNS.some((phrase) => value.includes(phrase));
  }

  function normalizeImageUrl(raw) {
    if (!raw || typeof raw !== "string") return null;
    let url = raw.trim().replace(/^['"]|['"]$/g, "");
    if (!url || url.startsWith("data:") || url.startsWith("blob:")) return null;
    if (url.startsWith("//")) url = `https:${url}`;
    else if (/^http:\/\//i.test(url)) url = url.replace(/^http:\/\//i, "https://");
    if (!/^https:\/\//i.test(url)) return null;
    return url.split("#")[0];
  }

  function isLikelyOfficialAssetUrl(rawUrl) {
    const url = normalizeImageUrl(rawUrl);
    if (!url) return true;
    return OFFICIAL_ASSET_PATTERNS.some((re) => re.test(url));
  }

  function isLikelyProductPhotoUrl(rawUrl) {
    const url = normalizeImageUrl(rawUrl);
    if (!url || isLikelyOfficialAssetUrl(url)) return false;
    return PRODUCT_PHOTO_CDN_PATTERN.test(url);
  }

  function extractItemIdFromUrl(rawUrl) {
    try {
      const parsed = new URL(String(rawUrl || ""), "https://www.goofish.com");
      return parsed.searchParams.get("id") || parsed.searchParams.get("itemId") || null;
    } catch {
      const match = String(rawUrl || "").match(/[?&](?:id|itemId)=(\d+)/);
      return match ? match[1] : null;
    }
  }

  function parseJsonOrJsonp(text) {
    if (typeof text !== "string" || text.length > 2_000_000) return null;
    const trimmed = text.trim();
    if (!trimmed) return null;
    if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
      try {
        return JSON.parse(trimmed);
      } catch {
        return null;
      }
    }
    const jsonpMatch = trimmed.match(/^(?:\/\*[\s\S]*?\*\/\s*)?[\w$.]+\s*\(([\s\S]*)\)\s*;?$/);
    if (!jsonpMatch) return null;
    try {
      return JSON.parse(jsonpMatch[1]);
    } catch {
      return null;
    }
  }

  function formatFenToYuan(fen) {
    if (typeof fen !== "number" || !Number.isFinite(fen) || fen < 0) return "";
    const rounded = Math.round(fen);
    if (rounded % 100 === 0) return String(rounded / 100);
    return (rounded / 100).toFixed(2).replace(/0$/, "");
  }

  function parseYuanToFen(raw) {
    if (raw === null || raw === undefined || raw === "") return null;
    const cleaned = String(raw).replace(/[¥￥,\s元]/g, "");
    if (!/^\d+(?:\.\d{1,2})?$/.test(cleaned)) return null;
    const value = Number(cleaned);
    if (!Number.isFinite(value) || value < 0) return null;
    return Math.round(value * 100);
  }

  function parseSkuPriceFen(sku, baseYuan) {
    if (!sku || typeof sku !== "object") return null;
    if (sku.priceInCent !== undefined && sku.priceInCent !== null && sku.priceInCent !== "") {
      const n = Number(sku.priceInCent);
      if (Number.isFinite(n) && n >= 0) return Math.round(n);
    }
    for (const yuanKey of ["priceText", "soldPrice", "salePriceText", "displayPrice"]) {
      if (sku[yuanKey] !== undefined && sku[yuanKey] !== null && sku[yuanKey] !== "") {
        const fen = parseYuanToFen(sku[yuanKey]);
        if (fen !== null) return fen;
      }
    }
    const raw = sku.price ?? sku.salePrice ?? sku.promotionPrice;
    if (raw === undefined || raw === null || raw === "") return null;
    if (typeof raw === "string") {
      const stripped = raw.replace(/[¥￥,\s元]/g, "");
      if (stripped.includes(".")) return parseYuanToFen(stripped);
      if (!/^\d+$/.test(stripped)) return null;
      const num = Number(stripped);
      if (baseYuan !== null && baseYuan > 0 && num < baseYuan * 10) {
        return Math.round(num * 100);
      }
      return Math.round(num);
    }
    if (typeof raw === "number" && Number.isFinite(raw) && raw >= 0) {
      if (!Number.isInteger(raw)) return Math.round(raw * 100);
      if (baseYuan !== null && baseYuan > 0 && raw < baseYuan * 10) {
        return Math.round(raw * 100);
      }
      return Math.round(raw);
    }
    return null;
  }

  function sanitizeSkuId(rawId, index) {
    const cleaned = String(rawId || "")
      .trim()
      .replace(/[^\w-]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 64);
    return cleaned || `sku_${index + 1}`;
  }

  function buildPropValueMap(propGroups) {
    const map = new Map();
    if (!Array.isArray(propGroups)) return map;
    for (const group of propGroups) {
      if (!group || typeof group !== "object") continue;
      const pid = group.pid ?? group.propertyId ?? group.id;
      const propName = cleanText(group.name || group.propertyText || group.text || "");
      const values = group.values || group.valueList || group.propertyValues || [];
      if (!Array.isArray(values)) continue;
      for (const val of values) {
        if (!val || typeof val !== "object") continue;
        const vid = val.vid ?? val.valueId ?? val.id;
        const valueName = cleanText(val.name || val.valueText || val.text || "");
        if (pid !== undefined && vid !== undefined && valueName) {
          map.set(`${pid}:${vid}`, { propName, valueName });
        }
      }
    }
    return map;
  }

  function extractSkuName(sku, propMap, index) {
    if (Array.isArray(sku.propertyList) && sku.propertyList.length > 0) {
      const parts = sku.propertyList
        .map((p) => {
          const prop = cleanText(p?.propertyText || p?.propertyName || p?.name || "");
          const val = cleanText(p?.valueText || p?.valueName || p?.value || "");
          if (!val) return "";
          return prop && !val.includes(prop) ? `${prop}:${val}` : val;
        })
        .filter(Boolean);
      if (parts.length > 0) return parts.join(" / ");
    }

    for (const key of ["propertiesName", "skuText", "specName", "skuName", "title", "name"]) {
      const text = cleanText(sku[key] || "");
      if (text) return text;
    }

    const encoded = String(sku.skuProperties || sku.propPath || sku.properties || "").trim();
    if (encoded) {
      const parts = encoded
        .split(";")
        .map((pair) => {
          const hit = propMap.get(pair.trim());
          if (!hit) return "";
          return hit.propName ? `${hit.propName}:${hit.valueName}` : hit.valueName;
        })
        .filter(Boolean);
      if (parts.length > 0) return parts.join(" / ");
    }

    return `规格${index + 1}`;
  }

  function extractItemImages(itemDO) {
    const rawList =
      itemDO.imageInfos ||
      itemDO.images ||
      itemDO.picUrls ||
      itemDO.itemImgs ||
      itemDO.pics ||
      [];
    if (!Array.isArray(rawList)) return [];

    const ordered = [...rawList].sort((a, b) => Number(Boolean(b?.major)) - Number(Boolean(a?.major)));
    const result = [];
    for (const entry of ordered) {
      const candidate =
        typeof entry === "string"
          ? entry
          : entry?.url || entry?.picUrl || entry?.imageUrl || entry?.imgUrl || "";
      const norm = normalizeImageUrl(candidate);
      if (!norm || isLikelyOfficialAssetUrl(norm) || result.includes(norm)) continue;
      result.push(norm);
    }
    return result;
  }

  function extractItemAttributes(itemDO) {
    const attrs = [];
    const seen = new Set();
    const sources = [
      ...(Array.isArray(itemDO.cpvLabels) ? itemDO.cpvLabels : []),
      ...(Array.isArray(itemDO.propertyList) ? itemDO.propertyList : []),
      ...(Array.isArray(itemDO.itemLabelExtList) ? itemDO.itemLabelExtList : []),
    ];
    for (const entry of sources) {
      if (!entry || typeof entry !== "object") continue;
      const key = cleanText(entry.propertyName || entry.propertyText || entry.name || entry.labelName || "");
      const val = cleanText(entry.valueName || entry.valueText || entry.value || entry.text || "");
      if (!val || isBoilerplate(val)) continue;
      const line = key && key !== val ? `${key}：${val}` : val;
      if (!seen.has(line)) {
        seen.add(line);
        attrs.push(line);
      }
    }
    return attrs.slice(0, 12);
  }

  function extractSkusFromPayload(itemDO, dataRoot, baseYuan) {
    const propGroups = [
      ...(Array.isArray(itemDO.skuPropertyList) ? itemDO.skuPropertyList : []),
      ...(Array.isArray(dataRoot?.skuPropertyList) ? dataRoot.skuPropertyList : []),
      ...(Array.isArray(dataRoot?.skuBase?.props) ? dataRoot.skuBase.props : []),
    ];
    const propMap = buildPropValueMap(propGroups);

    const rawSkus =
      (Array.isArray(itemDO.skuList) && itemDO.skuList.length > 0 && itemDO.skuList) ||
      (Array.isArray(dataRoot?.skuList) && dataRoot.skuList.length > 0 && dataRoot.skuList) ||
      (Array.isArray(dataRoot?.skuBase?.skus) && dataRoot.skuBase.skus.length > 0 && dataRoot.skuBase.skus) ||
      [];

    const skus = [];
    const seenIds = new Set();
    for (let i = 0; i < rawSkus.length; i += 1) {
      const sku = rawSkus[i];
      if (!sku || typeof sku !== "object") continue;
      const name = extractSkuName(sku, propMap, i).slice(0, 60);
      const priceFen = parseSkuPriceFen(sku, baseYuan);
      let skuId = sanitizeSkuId(sku.skuId ?? sku.id, i);
      while (seenIds.has(skuId.toLowerCase())) {
        skuId = `${skuId}_${i + 1}`.slice(0, 64);
      }
      seenIds.add(skuId.toLowerCase());
      const quantity =
        sku.quantity !== undefined && sku.quantity !== null && Number.isFinite(Number(sku.quantity))
          ? Number(sku.quantity)
          : null;
      skus.push({
        sku_id: skuId,
        name,
        price_fen: priceFen,
        priceText: priceFen !== null ? `¥${formatFenToYuan(priceFen)}` : "",
        quantity,
      });
    }
    return skus;
  }

  function buildPriceSummary(basePriceFen, skus) {
    const prices = (skus || [])
      .map((s) => s.price_fen)
      .filter((p) => typeof p === "number" && Number.isFinite(p) && p >= 0);
    if (prices.length > 0) {
      const min = Math.min(...prices);
      const max = Math.max(...prices);
      if (min === max) return `¥${formatFenToYuan(min)}`;
      return `¥${formatFenToYuan(min)}~¥${formatFenToYuan(max)}`;
    }
    if (basePriceFen !== null) return `¥${formatFenToYuan(basePriceFen)}`;
    return "";
  }

  function formatSkuLines(skus) {
    if (!Array.isArray(skus) || skus.length === 0) return "";
    const lines = ["【规格与价格】"];
    for (const sku of skus) {
      const pricePart = sku.priceText ? `：${sku.priceText}` : "";
      const stockPart = sku.quantity !== null && sku.quantity !== undefined ? `（库存 ${sku.quantity}）` : "";
      lines.push(`- ${sku.name}${pricePart}${stockPart}`);
    }
    return lines.join("\n");
  }

  function composeDescriptionText({ priceText, description, attributes = [], skus = [] }) {
    const sections = [];
    if (priceText) sections.push(`标价 ${priceText}`);
    if (description) sections.push(description);
    if (attributes.length > 0) {
      sections.push(`【商品参数】${attributes.join("；")}`);
    }
    const skuBlock = formatSkuLines(skus);
    if (skuBlock) sections.push(skuBlock);
    return sections.join("\n\n").slice(0, 1800);
  }

  function parseMtopItemPayload(payload, expectedItemId = null) {
    if (!payload || typeof payload !== "object") return null;
    const dataRoot = payload.data && typeof payload.data === "object" ? payload.data : payload;
    const itemDO = dataRoot.itemDO || dataRoot.itemInfo || payload.itemDO;
    if (!itemDO || typeof itemDO !== "object") return null;

    const payloadItemId = itemDO.itemId ?? itemDO.id ?? dataRoot.itemId;
    if (expectedItemId && payloadItemId !== undefined && payloadItemId !== null) {
      if (String(payloadItemId) !== String(expectedItemId)) {
        return null;
      }
    }

    const images = extractItemImages(itemDO);
    const desc = cleanMultilineText(itemDO.desc || itemDO.description || "");
    const rawTitle = cleanText(itemDO.title || desc.split(/[\n。！？]/)[0] || "");
    const basePriceFen =
      parseYuanToFen(itemDO.soldPrice) ??
      parseYuanToFen(itemDO.price) ??
      parseYuanToFen(itemDO.reservePrice);
    const baseYuan = basePriceFen !== null ? basePriceFen / 100 : null;
    const skus = extractSkusFromPayload(itemDO, dataRoot, baseYuan);
    const attributes = extractItemAttributes(itemDO);
    const priceText = buildPriceSummary(basePriceFen, skus);

    if (!rawTitle && !desc && images.length === 0 && skus.length === 0) {
      return null;
    }

    const sellerDO = dataRoot.sellerDO || dataRoot.sellerInfo || payload.sellerDO || {};
    const rawSellerId =
      sellerDO.sellerId ??
      sellerDO.userId ??
      itemDO.sellerId ??
      itemDO.userId ??
      null;
    const sellerId = rawSellerId !== null && rawSellerId !== undefined && String(rawSellerId).trim()
      ? String(rawSellerId).trim()
      : null;
    const sellerNick =
      cleanText(sellerDO.nick || sellerDO.userNick || sellerDO.uniqueName || itemDO.userNick || "") || null;

    return {
      sourcePlatform: "goofish",
      itemId: payloadItemId ? String(payloadItemId) : expectedItemId || null,
      sellerId,
      sellerNick,
      title: rawTitle.slice(0, 100),
      description: desc.slice(0, 1400),
      basePriceFen,
      priceText,
      imageUrls: images.slice(0, 6),
      allImageUrls: images,
      skus,
      attributes,
      composedDescription: composeDescriptionText({
        priceText,
        description: desc,
        attributes,
        skus,
      }),
    };
  }

  function parse1688Payload(rawPayload) {
    if (!rawPayload || typeof rawPayload !== "object") return null;
    const root = rawPayload.__baSsrType === "1688_init_data" ? rawPayload.payload : rawPayload;
    if (!root || typeof root !== "object") return null;
    const globalData = root.globalData || root.data?.globalData || root;
    const tempModel = globalData.tempModel || globalData.offerBaseInfo || {};
    const skuModel = globalData.skuModel || {};
    const title = cleanText(
      tempModel.offerTitle || globalData.offerTitle || tempModel.subject || "",
    );
    if (!title && !skuModel.skuInfoMap && !Array.isArray(globalData.images)) {
      return null;
    }

    const rawImages =
      globalData.images ||
      tempModel.images ||
      root.data?.images ||
      [];
    const images = [];
    if (Array.isArray(rawImages)) {
      for (const entry of rawImages) {
        const candidate =
          typeof entry === "string"
            ? entry
            : entry?.fullPathImageURI || entry?.originalImageURI || entry?.size310x310ImageURI || entry?.url || "";
        const norm = normalizeImageUrl(candidate);
        if (norm && !isLikelyOfficialAssetUrl(norm) && !images.includes(norm)) {
          images.push(norm);
        }
      }
    }

    const skus = [];
    const skuInfoMap = skuModel.skuInfoMap;
    if (skuInfoMap && typeof skuInfoMap === "object") {
      let idx = 0;
      for (const [specKey, info] of Object.entries(skuInfoMap)) {
        if (!info || typeof info !== "object") continue;
        const name = cleanText(specKey.replace(/&gt;/g, " / ")).slice(0, 60) || `规格${idx + 1}`;
        const priceFen =
          parseYuanToFen(info.discountPrice) ??
          parseYuanToFen(info.price) ??
          parseYuanToFen(skuModel.skuPriceScale?.split?.("-")?.[0]);
        const quantity =
          info.canBookCount !== undefined && Number.isFinite(Number(info.canBookCount))
            ? Number(info.canBookCount)
            : null;
        skus.push({
          sku_id: sanitizeSkuId(info.skuId ?? info.specId, idx),
          name,
          cost_fen: priceFen,
          price_fen: priceFen,
          priceText: priceFen !== null ? `¥${formatFenToYuan(priceFen)}` : "",
          quantity,
        });
        idx += 1;
        if (skus.length >= 100) break;
      }
    }

    const basePriceFen =
      parseYuanToFen(skuModel.skuPriceScale?.split?.("-")?.[0]) ??
      parseYuanToFen(tempModel.price) ??
      (skus[0]?.price_fen ?? null);
    const priceText = buildPriceSummary(basePriceFen, skus);
    const desc = cleanMultilineText(tempModel.description || tempModel.offerDetail || title);
    const sellerId =
      tempModel.sellerUserId || tempModel.userId || globalData.sellerUserId
        ? String(tempModel.sellerUserId || tempModel.userId || globalData.sellerUserId)
        : null;
    const sellerNick = cleanText(tempModel.companyName || tempModel.sellerNick || "") || null;

    return {
      sourcePlatform: "1688",
      itemId: tempModel.offerId ? String(tempModel.offerId) : null,
      sellerId,
      sellerNick,
      title: title.slice(0, 100),
      description: desc.slice(0, 1400),
      basePriceFen,
      priceText,
      imageUrls: images.slice(0, 6),
      allImageUrls: images,
      skus,
      attributes: [],
      composedDescription: composeDescriptionText({ priceText, description: desc, skus }),
    };
  }

  function parseTaobaoPayload(payload, expectedItemId = null, platform = "taobao") {
    if (!payload || typeof payload !== "object") return null;
    const data = payload.data && typeof payload.data === "object" ? payload.data : payload;
    const item = data.item;
    if (!item || typeof item !== "object" || (!item.title && !item.images)) return null;

    const itemId = item.itemId ?? item.id;
    if (expectedItemId && itemId && String(itemId) !== String(expectedItemId)) return null;

    const images = [];
    for (const rawImg of Array.isArray(item.images) ? item.images : []) {
      const norm = normalizeImageUrl(typeof rawImg === "string" ? rawImg : rawImg?.url);
      if (norm && !isLikelyOfficialAssetUrl(norm) && !images.includes(norm)) images.push(norm);
    }

    const skuBase = data.skuBase || {};
    const propMap = buildPropValueMap(skuBase.props || []);
    const sku2info = data.skuCore?.sku2info || {};
    const skus = [];
    const rawSkus = Array.isArray(skuBase.skus) ? skuBase.skus : [];
    for (let i = 0; i < rawSkus.length; i += 1) {
      const entry = rawSkus[i];
      const skuId = sanitizeSkuId(entry.skuId, i);
      const info = sku2info[String(entry.skuId)] || {};
      const name = extractSkuName({ skuProperties: entry.propPath }, propMap, i).slice(0, 60);
      const priceFen =
        parseYuanToFen(info.subPrice?.priceText) ??
        parseYuanToFen(info.price?.priceText) ??
        parseYuanToFen(info.price?.priceMoney ? Number(info.price.priceMoney) / 100 : null);
      const quantity =
        info.quantity !== undefined && Number.isFinite(Number(info.quantity))
          ? Number(info.quantity)
          : null;
      skus.push({
        sku_id: skuId,
        name,
        cost_fen: priceFen,
        price_fen: priceFen,
        priceText: priceFen !== null ? `¥${formatFenToYuan(priceFen)}` : "",
        quantity,
      });
      if (skus.length >= 100) break;
    }

    const defaultInfo = sku2info["0"] || {};
    const basePriceFen =
      parseYuanToFen(defaultInfo.subPrice?.priceText) ??
      parseYuanToFen(defaultInfo.price?.priceText) ??
      (skus[0]?.price_fen ?? null);
    const title = cleanText(item.title || "");
    const desc = cleanMultilineText(item.subtitle || item.title || "");
    const priceText = buildPriceSummary(basePriceFen, skus);
    const seller = data.seller || {};
    const sellerId = seller.userId || seller.sellerId ? String(seller.userId || seller.sellerId) : null;
    const sellerNick = cleanText(seller.shopName || seller.sellerNick || "") || null;

    return {
      sourcePlatform: platform,
      itemId: itemId ? String(itemId) : expectedItemId || null,
      sellerId,
      sellerNick,
      title: title.slice(0, 100),
      description: desc.slice(0, 1400),
      basePriceFen,
      priceText,
      imageUrls: images.slice(0, 6),
      allImageUrls: images,
      skus,
      attributes: [],
      composedDescription: composeDescriptionText({ priceText, description: desc, skus }),
    };
  }

  function parseAnyPlatformPayload(payload, { url = "", expectedItemId = null } = {}) {
    const platform = detectSourcePlatform(url);
    if (platform === "1688" || payload?.__baSsrType === "1688_init_data") {
      return parse1688Payload(payload);
    }
    if (platform === "taobao" || platform === "tmall") {
      return parseTaobaoPayload(payload, expectedItemId, platform) || parseMtopItemPayload(payload, expectedItemId);
    }
    return parseMtopItemPayload(payload, expectedItemId);
  }

  function extractLoggedInXianyuUser(payload) {
    if (!payload || typeof payload !== "object") return null;
    const data = payload.data && typeof payload.data === "object" ? payload.data : payload;
    // Case 1: Item detail response where host confirms current viewer owns this item.
    const itemDO = data.itemDO || data.itemInfo || payload.itemDO;
    const sellerDO = data.sellerDO || data.sellerInfo || payload.sellerDO;
    if (itemDO && sellerDO && (itemDO.isOwner === true || data.isOwner === true || sellerDO.isSelf === true)) {
      const sid = sellerDO.sellerId ?? sellerDO.userId ?? itemDO.sellerId ?? itemDO.userId;
      if (sid !== undefined && sid !== null && String(sid).trim()) {
        return {
          sellerId: String(sid).trim(),
          sellerNick: cleanText(sellerDO.nick || sellerDO.userNick || sellerDO.uniqueName || "") || "",
        };
      }
    }
    // Case 2: MTOP user profile endpoints (mtop.taobao.idle.pc.user.* / idle.user.*).
    const candidates = [data.userInfo, data.userProfile, data.userDO, data.baseInfo, data];
    for (const obj of candidates) {
      if (!obj || typeof obj !== "object") continue;
      if (obj.itemDO || obj.sellerDO) continue;
      const uid = obj.userId ?? obj.unb ?? obj.idleUserId ?? obj.accountId;
      const nick = cleanText(obj.nick || obj.userNick || obj.uniqueName || obj.displayName || "");
      const hasProfileSignal =
        Boolean(nick) &&
        Boolean(obj.avatar || obj.headImg || obj.userRegDay || obj.idleUserId || obj.displayName || obj.isLogin);
      if (uid !== undefined && uid !== null && String(uid).trim() && /^\d+$/.test(String(uid).trim()) && hasProfileSignal) {
        return { sellerId: String(uid).trim(), sellerNick: nick };
      }
    }
    return null;
  }

  function isOwnShopSeller(seller, allowedSellers) {
    if (!Array.isArray(allowedSellers) || allowedSellers.length === 0) return false;
    const sid = String(seller?.sellerId ?? seller?.seller_id ?? "").trim();
    const snick = cleanText(seller?.sellerNick ?? seller?.seller_nick ?? "").toLowerCase();
    for (const entry of allowedSellers) {
      if (!entry || typeof entry !== "object") continue;
      const entryId = String(entry.sellerId ?? entry.seller_id ?? "").trim();
      const entryNick = cleanText(entry.sellerNick ?? entry.seller_nick ?? "").toLowerCase();
      if (sid && entryId && entryId === sid) return true;
      if (!sid && snick && entryNick && entryNick === snick) return true;
    }
    return false;
  }

  function applySingleMarkupFen(costFen, mode, rawValue) {
    if (typeof costFen !== "number" || !Number.isFinite(costFen) || costFen < 0) return null;
    const num = Number(rawValue);
    if (!Number.isFinite(num) || mode === "none" || !mode) return Math.round(costFen);
    if (mode === "ratio" && num > 0) {
      return Math.max(1, Math.round(costFen * num));
    }
    if (mode === "add") {
      return Math.max(1, Math.round(costFen + num * 100));
    }
    return Math.round(costFen);
  }

  function applyPriceMarkup(skus, basePriceFen, { mode = "none", value = 0 } = {}) {
    const updatedSkus = (Array.isArray(skus) ? skus : []).map((sku) => {
      const costFen = sku.cost_fen ?? sku.price_fen ?? null;
      const saleFen = applySingleMarkupFen(costFen, mode, value);
      return {
        ...sku,
        cost_fen: costFen,
        price_fen: saleFen,
        priceText: saleFen !== null ? `¥${formatFenToYuan(saleFen)}` : sku.priceText || "",
      };
    });
    const saleBaseFen = applySingleMarkupFen(basePriceFen, mode, value);
    return {
      costFen: basePriceFen ?? (updatedSkus[0]?.cost_fen ?? null),
      priceFen: saleBaseFen ?? (updatedSkus[0]?.price_fen ?? null),
      priceText: buildPriceSummary(saleBaseFen, updatedSkus),
      skus: updatedSkus,
    };
  }

  function toCatalogSkus(skus) {
    if (!Array.isArray(skus)) return [];
    const seen = new Set();
    const out = [];
    for (let i = 0; i < skus.length; i += 1) {
      const s = skus[i];
      if (!s || !cleanText(s.name)) continue;
      let skuId = sanitizeSkuId(s.sku_id, i);
      while (seen.has(skuId.toLowerCase())) {
        skuId = `${skuId}_${i + 1}`.slice(0, 64);
      }
      seen.add(skuId.toLowerCase());
      const entry = {
        sku_id: skuId,
        name: cleanText(s.name).slice(0, 60),
      };
      if (typeof s.price_fen === "number" && Number.isInteger(s.price_fen) && s.price_fen >= 0) {
        entry.price_fen = s.price_fen;
      }
      out.push(entry);
      if (out.length >= 100) break;
    }
    return out;
  }

  function mergeCatalogSkus(visionSkus, capturedSkus) {
    const captured = toCatalogSkus(capturedSkus);
    const vision = Array.isArray(visionSkus) ? visionSkus : [];
    if (vision.length === 0) return captured;
    if (captured.length === 0) return vision;

    const merged = vision.map((item) => ({ ...item }));
    const usedCaptured = new Set();
    for (const v of merged) {
      const vName = cleanText(v.name || "").toLowerCase();
      const vId = String(v.sku_id || "").toLowerCase();
      const idx = captured.findIndex(
        (c, i) =>
          !usedCaptured.has(i) &&
          (c.sku_id.toLowerCase() === vId || cleanText(c.name).toLowerCase() === vName),
      );
      if (idx >= 0) {
        usedCaptured.add(idx);
        if (v.price_fen === undefined || v.price_fen === null) {
          if (captured[idx].price_fen !== undefined) v.price_fen = captured[idx].price_fen;
        }
      }
    }
    const existingIds = new Set(merged.map((s) => String(s.sku_id || "").toLowerCase()));
    for (let i = 0; i < captured.length; i += 1) {
      if (usedCaptured.has(i)) continue;
      let candidate = { ...captured[i] };
      while (existingIds.has(candidate.sku_id.toLowerCase())) {
        candidate.sku_id = `${candidate.sku_id}_${i + 1}`.slice(0, 64);
      }
      existingIds.add(candidate.sku_id.toLowerCase());
      merged.push(candidate);
      if (merged.length >= 100) break;
    }
    return merged;
  }

  function buildQuickPublishFacts(title, description, skus) {
    const facts = [];
    const descText = cleanMultilineText(description) || `${title}（来自闲鱼商品页）`;
    facts.push({
      aliases: ["介绍", "详情", "说明"],
      question: "这款商品的基本说明是什么？",
      text: descText.slice(0, 480),
    });
    if (Array.isArray(skus) && skus.length > 0) {
      const skuSummary = skus
        .map((s) => `${s.name}${s.priceText ? ` ${s.priceText}` : ""}`)
        .join("；");
      facts.push({
        aliases: ["规格", "价格", "型号", "款式", "多少钱"],
        question: "这款商品有哪些规格和对应价格？",
        text: `可选规格与价格：${skuSummary}`.slice(0, 480),
      });
    }
    return facts;
  }

  const api = {
    BOILERPLATE_PATTERNS,
    cleanText,
    cleanMultilineText,
    isBoilerplate,
    normalizeImageUrl,
    isLikelyOfficialAssetUrl,
    isLikelyProductPhotoUrl,
    detectSourcePlatform,
    extractItemIdFromUrl,
    parseJsonOrJsonp,
    formatFenToYuan,
    parseYuanToFen,
    parseMtopItemPayload,
    parse1688Payload,
    parseTaobaoPayload,
    parseAnyPlatformPayload,
    extractLoggedInXianyuUser,
    isOwnShopSeller,
    applyPriceMarkup,
    composeDescriptionText,
    formatSkuLines,
    toCatalogSkus,
    mergeCatalogSkus,
    buildQuickPublishFacts,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    globalScope.BussinessAgentProductParser = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : self);
