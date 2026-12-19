(() => {
  "use strict";

  if (window.__baProductCaptureMounted) return;
  window.__baProductCaptureMounted = true;

  const Parser = window.BussinessAgentProductParser;
  const apiItemCacheById = new Map();
  let extConfig = { allowedSellers: [], defaultMarkupMode: "none", defaultMarkupValue: "" };
  const autoBoundSellerIds = new Set();

  const PLATFORM_LABELS = {
    goofish: "闲鱼",
    "1688": "1688",
    taobao: "淘宝",
    tmall: "天猫",
    other: "外部页面",
  };

  function currentPlatform() {
    return Parser.detectSourcePlatform(window.location.href);
  }

  function currentItemId() {
    return Parser.extractItemIdFromUrl(window.location.href) || "__current__";
  }

  function requestNetworkReplay() {
    try {
      window.postMessage(
        { source: "ba-xianyu-net-control", action: "replay" },
        window.location.origin,
      );
    } catch {
      // Ignore postMessage failures.
    }
  }

  async function refreshExtensionConfig() {
    try {
      const synced = await chrome.runtime.sendMessage({ type: "BA_SYNC_ALLOWED_SELLERS" });
      if (synced?.ok && synced.config) {
        extConfig = synced.config;
        return;
      }
      const res = await chrome.runtime.sendMessage({ type: "BA_GET_CONFIG" });
      if (res?.ok && res.config) extConfig = res.config;
    } catch {
      // Keep default config.
    }
  }

  async function tryAutoBindSeller(seller) {
    if (currentPlatform() !== "goofish") return;
    const sid = seller?.sellerId ? String(seller.sellerId).trim() : "";
    const snick = seller?.sellerNick ? String(seller.sellerNick).trim() : "";
    if (!sid || autoBoundSellerIds.has(sid)) return;
    if (Parser.isOwnShopSeller({ sellerId: sid, sellerNick: snick }, extConfig.allowedSellers)) {
      autoBoundSellerIds.add(sid);
      return;
    }
    autoBoundSellerIds.add(sid);
    try {
      const res = await chrome.runtime.sendMessage({
        type: "BA_AUTO_BIND_SELLER",
        payload: { sellerId: sid, sellerNick: snick },
      });
      if (res?.ok && res.config) {
        extConfig = res.config;
        if (captured) renderOwnershipGate();
      }
    } catch {
      // Ignore background errors during silent auto-bind.
    }
  }

  function detectLoggedInUserFromDom() {
    if (currentPlatform() !== "goofish") return null;
    const headerLink = document.querySelector(
      'header a[href*="personal?userId="], [class*="header" i] a[href*="userId="], nav a[href*="personal?userId="]',
    );
    if (!headerLink) return null;
    const href = headerLink.getAttribute("href") || "";
    const match = href.match(/userId=(\d+)/);
    if (!match) return null;
    return {
      sellerId: match[1],
      sellerNick: Parser.cleanText(headerLink.textContent || "").slice(0, 40),
    };
  }

  // Listen to MAIN-world network-hook for Xianyu / 1688 / Taobao / Tmall detail JSON
  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin) return;
    if (event.data?.source !== "ba-xianyu-net") return;
    if (currentPlatform() === "goofish") {
      const loggedIn = Parser.extractLoggedInXianyuUser(event.data.data);
      if (loggedIn) void tryAutoBindSeller(loggedIn);
    }
    const expectedId = Parser.extractItemIdFromUrl(window.location.href);
    const parsed = Parser.parseAnyPlatformPayload(event.data.data, {
      url: window.location.href,
      expectedItemId: expectedId,
    });
    if (!parsed) return;
    const key = parsed.itemId || expectedId || "__current__";
    const existing = apiItemCacheById.get(key);
    if (
      !existing ||
      parsed.skus.length > existing.skus.length ||
      parsed.allImageUrls.length > existing.allImageUrls.length ||
      parsed.description.length > existing.description.length ||
      (parsed.sellerId && !existing.sellerId)
    ) {
      apiItemCacheById.set(key, parsed);
    }
  });

  requestNetworkReplay();
  void refreshExtensionConfig();

  const EXCLUDED_CONTAINER_SELECTOR = [
    "header",
    "footer",
    "nav",
    "aside",
    "[class*='header' i]",
    "[class*='footer' i]",
    "[class*='nav' i]",
    "[class*='sidebar' i]",
    "[class*='modal' i]",
    "[class*='dialog' i]",
    "[class*='popup' i]",
    "[class*='download' i]",
    "[class*='qrcode' i]",
    "[class*='banner' i]",
    "[class*='float' i]",
    "[class*='recommend' i]",
    "[class*='guess' i]",
    "[class*='feed' i]",
    "[class*='similar' i]",
    "[class*='more-item' i]",
    "[class*='related' i]",
    "[class*='avatar' i]",
    "[class*='icon' i]",
    "[class*='logo' i]",
    "[class*='badge' i]",
    "[class*='tag' i]",
    "#ba-product-capture-host",
  ].join(", ");

  const GALLERY_CONTAINER_SELECTOR = [
    "[class*='carousel' i]",
    "[class*='gallery' i]",
    "[class*='slider' i]",
    "[class*='swiper' i]",
    "[class*='item-main' i]",
    "[class*='main-img' i]",
    "[class*='image-container' i]",
    "[class*='img-container' i]",
    "[class*='pic-list' i]",
    "[class*='photo' i]",
    "[class*='preview' i]",
    "[class*='detail-gallery' i]",
  ].join(", ");

  function isExcludedElement(el) {
    if (!el || !el.closest) return false;
    return Boolean(el.closest(EXCLUDED_CONTAINER_SELECTOR));
  }

  function isInGalleryContainer(el) {
    if (!el || !el.closest) return false;
    return Boolean(el.closest(GALLERY_CONTAINER_SELECTOR));
  }

  function extractDomSeller() {
    let sellerId = null;
    let sellerNick = null;
    const profileLink = document.querySelector(
      'a[href*="personal?userId="], a[href*="userId="], a[href*="sellerId="]',
    );
    if (profileLink) {
      const href = profileLink.getAttribute("href") || "";
      const idMatch = href.match(/(?:userId|sellerId)=([0-9a-zA-Z_-]+)/);
      if (idMatch) sellerId = idMatch[1];
      const text = Parser.cleanText(profileLink.textContent);
      if (text && text.length <= 40 && !Parser.isBoilerplate(text)) sellerNick = text;
    }
    if (!sellerNick) {
      const nickEl = document.querySelector(
        "[class*='seller-name' i], [class*='user-nick' i], [class*='shop-name' i], [class*='company-name' i]",
      );
      if (nickEl) {
        const text = Parser.cleanText(nickEl.textContent);
        if (text && text.length <= 40 && !Parser.isBoilerplate(text)) sellerNick = text;
      }
    }
    return { sellerId, sellerNick };
  }

  function extractDomImages() {
    const scored = [];
    const seen = new Set();

    function consider(rawUrl, rect, el) {
      const url = Parser.normalizeImageUrl(rawUrl);
      if (!url || seen.has(url)) return;
      if (isExcludedElement(el)) return;
      if (Parser.isLikelyOfficialAssetUrl(url)) return;

      const alt = Parser.cleanText(el?.getAttribute?.("alt") || "");
      if (/(?:闲鱼|logo|下载|二维码|头像|icon|客服)/i.test(alt)) return;

      const inGallery = isInGalleryContainer(el);
      const minSide = inGallery ? 80 : 160;
      if (rect.width < minSide || rect.height < minSide) return;
      if (rect.top < -40 || rect.top > window.innerHeight * 1.5) return;
      const aspect = rect.width / Math.max(1, rect.height);
      if (aspect > 3 || aspect < 0.33) return;

      const isProductCdn = Parser.isLikelyProductPhotoUrl(url);
      if (!isProductCdn && !inGallery) return;

      seen.add(url);
      const area = rect.width * rect.height;
      const score = (inGallery ? 2_000_000 : 0) + (isProductCdn ? 1_000_000 : 0) + area;
      scored.push({ url, score });
    }

    for (const img of document.querySelectorAll("img")) {
      const rect = img.getBoundingClientRect();
      const src =
        img.currentSrc ||
        img.getAttribute("src") ||
        img.getAttribute("data-src") ||
        img.getAttribute("data-original") ||
        "";
      consider(src, rect, img);
    }

    for (const el of document.querySelectorAll("div, span, a, li")) {
      const bg = el.style?.backgroundImage || "";
      if (!bg.includes("url(")) continue;
      const match = bg.match(/url\(([^)]+)\)/);
      if (!match) continue;
      consider(match[1], el.getBoundingClientRect(), el);
    }

    scored.sort((a, b) => b.score - a.score);
    return scored.slice(0, 6).map((item) => item.url);
  }

  function extractDomDescription(title) {
    const preferredSelectors = [
      "[class*='desc--' i]",
      "[class*='item-desc' i]",
      "[class*='detail-desc' i]",
      "[class*='desc-content' i]",
      "[data-spm*='desc']",
      "[class*='desc' i]",
    ];

    const candidates = [];
    const seen = new Set();

    function collectFrom(selector, priorityBonus) {
      for (const el of document.querySelectorAll(selector)) {
        if (isExcludedElement(el)) continue;
        if (el.children.length > 6) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width < 100 || rect.height < 16) continue;
        if (rect.top < 0 || rect.top > window.innerHeight * 1.6) continue;
        const text = Parser.cleanMultilineText(el.innerText || el.textContent);
        if (text.length < 10 || text.length > 1500) continue;
        if (Parser.isBoilerplate(text) || text === title) continue;
        if (seen.has(text)) continue;
        seen.add(text);
        const topScore = Math.max(0, 1200 - Math.round(rect.top));
        candidates.push({ text, score: priorityBonus + topScore + Math.min(text.length, 400) });
      }
    }

    for (const sel of preferredSelectors) {
      collectFrom(sel, 5000);
    }
    if (candidates.length === 0) {
      collectFrom("main p, main div, [class*='detail' i] p, [class*='detail' i] span", 0);
    }

    candidates.sort((a, b) => b.score - a.score);
    return candidates[0]?.text || "";
  }

  function extractDomPrice() {
    const priceSelectors = [
      "[class*='price--' i]",
      "[class*='item-price' i]",
      "[class*='sale-price' i]",
      "[class*='price' i]",
    ];
    for (const sel of priceSelectors) {
      for (const el of document.querySelectorAll(sel)) {
        if (isExcludedElement(el)) continue;
        const rect = el.getBoundingClientRect();
        if (rect.top < 0 || rect.top > window.innerHeight) continue;
        const text = Parser.cleanText(el.textContent);
        const match = text.match(/¥\s*\d+(?:\.\d{1,2})?(?:\s*[-~]\s*¥?\s*\d+(?:\.\d{1,2})?)?/);
        if (match) return match[0].replace(/\s+/g, "");
      }
    }
    const bodyMatch = document.body?.innerText?.match(/¥\s*\d+(?:\.\d{1,2})?/);
    return bodyMatch ? bodyMatch[0].replace(/\s+/g, "") : "";
  }

  function extractDomSkus() {
    const skus = [];
    const seen = new Set();
    const containers = document.querySelectorAll(
      "[class*='sku' i], [class*='spec' i], [class*='prop-list' i], [class*='option-list' i]",
    );
    for (const container of containers) {
      if (isExcludedElement(container)) continue;
      const rect = container.getBoundingClientRect();
      if (rect.top < 0 || rect.top > window.innerHeight * 1.4) continue;
      const items = container.querySelectorAll(
        "button, li, [role='radio'], [role='option'], [class*='item' i], [class*='tag' i]",
      );
      for (const item of items) {
        if (item.children.length > 3) continue;
        const raw = Parser.cleanText(item.textContent);
        if (!raw || raw.length > 50 || Parser.isBoilerplate(raw)) continue;
        if (/^(?:规格|颜色|型号|款式|尺码|分类|数量|立即购买|我想要|聊一聊|收藏|加入进货单)$/.test(raw)) continue;
        const priceMatch = raw.match(/¥\s*(\d+(?:\.\d{1,2})?)/);
        const name = Parser.cleanText(raw.replace(/¥\s*\d+(?:\.\d{1,2})?/, "")).slice(0, 60);
        if (!name || seen.has(name.toLowerCase())) continue;
        seen.add(name.toLowerCase());
        const priceFen = priceMatch ? Parser.parseYuanToFen(priceMatch[1]) : null;
        skus.push({
          sku_id: `dom_sku_${skus.length + 1}`,
          name,
          cost_fen: priceFen,
          price_fen: priceFen,
          priceText: priceFen !== null ? `¥${Parser.formatFenToYuan(priceFen)}` : "",
          quantity: null,
        });
        if (skus.length >= 30) return skus;
      }
    }
    return skus;
  }

  function extractProductFromPage() {
    const url = `${window.location.origin}${window.location.pathname}${window.location.search}`;
    const platform = currentPlatform();
    const itemId = currentItemId();
    const cached = apiItemCacheById.get(itemId) || apiItemCacheById.get("__current__");
    const domSeller = extractDomSeller();

    if (cached) {
      const title =
        cached.title ||
        Parser.cleanText(document.title.replace(/[-_—|]\s*(?:闲鱼|淘宝网|天猫|阿里巴巴|1688).*$/, "")).slice(0, 100) ||
        "商品";
      const imageUrls = cached.imageUrls.length ? [...cached.imageUrls] : extractDomImages();
      const rawSkus = (cached.skus || []).map((s) => ({
        ...s,
        cost_fen: s.cost_fen ?? s.price_fen ?? null,
      }));
      return {
        sourcePlatform: cached.sourcePlatform || platform,
        sourceUrl: url,
        sellerId: cached.sellerId || domSeller.sellerId,
        sellerNick: cached.sellerNick || domSeller.sellerNick,
        title,
        rawDescription: cached.description,
        attributes: cached.attributes || [],
        baseCostFen: cached.basePriceFen ?? (rawSkus[0]?.cost_fen ?? null),
        rawSkus,
        skus: rawSkus,
        priceText: cached.priceText,
        composedDescription: cached.composedDescription,
        imageUrls,
        fromApi: true,
      };
    }

    const h1 = document.querySelector("h1")?.textContent;
    const rawTitle = Parser.cleanText(
      h1 || document.title.replace(/[-_—|]\s*(?:闲鱼|淘宝网|天猫|阿里巴巴|1688).*$/, ""),
    );
    const title = rawTitle.slice(0, 100) || `${PLATFORM_LABELS[platform] || ""}商品`;
    const rawDescription = extractDomDescription(title);
    const priceText = extractDomPrice();
    const baseCostFen = Parser.parseYuanToFen(priceText.split(/[-~]/)[0]);
    const rawSkus = extractDomSkus();
    const imageUrls = extractDomImages();
    const composedDescription = Parser.composeDescriptionText({
      priceText,
      description: rawDescription,
      skus: rawSkus,
    });

    return {
      sourcePlatform: platform,
      sourceUrl: url,
      sellerId: domSeller.sellerId,
      sellerNick: domSeller.sellerNick,
      title,
      rawDescription,
      attributes: [],
      baseCostFen,
      rawSkus,
      skus: rawSkus,
      priceText,
      composedDescription,
      imageUrls,
      fromApi: false,
    };
  }

  const host = document.createElement("div");
  host.id = "ba-product-capture-host";
  host.style.cssText = "position:fixed;right:20px;bottom:24px;z-index:2147483640;";
  const shadow = host.attachShadow({ mode: "open" });

  shadow.innerHTML = `
    <style>
      :host { font: 13px/1.5 "PingFang SC", "Microsoft YaHei", system-ui, sans-serif; color: #0f172a; }
      * { box-sizing: border-box; }
      .fab {
        border: 0; border-radius: 999px; padding: 10px 16px;
        background: #0f766e; color: #fff; font-weight: 600; cursor: pointer;
        box-shadow: 0 8px 24px rgba(15, 23, 42, .2);
      }
      .fab:hover { background: #0d5e58; }
      .panel {
        width: 400px; max-height: 84vh; overflow: auto;
        background: #fff; border: 1px solid #e2e8f0; border-radius: 12px;
        box-shadow: 0 16px 40px rgba(15, 23, 42, .18); padding: 14px;
        display: grid; gap: 10px;
      }
      [hidden] { display: none !important; }
      .head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
      .head strong { font-size: 14px; }
      .head-actions { display: flex; align-items: center; gap: 6px; }
      .mini-btn {
        border: 1px solid #cbd5e1; background: #f8fafc; color: #334155;
        border-radius: 6px; padding: 2px 8px; font-size: 11px; cursor: pointer;
      }
      .close { border: 0; background: transparent; color: #64748b; cursor: pointer; font-size: 16px; }
      .banner {
        border-radius: 8px; padding: 8px 10px; font-size: 12px;
        display: flex; justify-content: space-between; align-items: center; gap: 8px;
      }
      .banner.own { background: #ecfdf5; border: 1px solid #a7f3d0; color: #065f46; }
      .banner.external { background: #fffbeb; border: 1px solid #fde68a; color: #92400e; }
      .banner.sourcing { background: #eff6ff; border: 1px solid #bfdbfe; color: #1e40af; }
      .field { display: grid; gap: 4px; font-size: 12px; font-weight: 600; }
      input, textarea, select {
        width: 100%; border: 1px solid #cbd5e1; border-radius: 7px; padding: 6px 8px;
        font: inherit; font-weight: 400; background: #fff;
      }
      .markup-row { display: grid; grid-template-columns: 1fr 100px auto; gap: 6px; align-items: center; }
      .sku-list {
        display: grid; gap: 4px; max-height: 110px; overflow: auto;
        background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 7px; padding: 6px 8px;
        font-size: 12px;
      }
      .sku-row { display: flex; justify-content: space-between; gap: 8px; }
      .sku-price { color: #b91c1c; font-weight: 600; white-space: nowrap; }
      .thumbs { display: flex; gap: 8px; flex-wrap: wrap; }
      .thumb { position: relative; width: 62px; height: 62px; }
      .thumb img { width: 100%; height: 100%; object-fit: cover; border-radius: 7px; border: 1px solid #e2e8f0; display: block; }
      .thumb button {
        position: absolute; top: -6px; right: -6px; width: 18px; height: 18px;
        border: 0; border-radius: 999px; background: #0f172a; color: #fff;
        font-size: 11px; line-height: 1; cursor: pointer; padding: 0;
      }
      .actions { display: flex; gap: 8px; flex-wrap: wrap; }
      .btn {
        border: 1px solid #cbd5e1; background: #fff; color: #0f172a;
        border-radius: 7px; padding: 7px 12px; font: inherit; font-weight: 600; cursor: pointer;
      }
      .btn.primary { background: #0f766e; border-color: #0f766e; color: #fff; }
      .btn.accent { background: #1d4ed8; border-color: #1d4ed8; color: #fff; }
      .btn:disabled { opacity: .5; cursor: not-allowed; }
      .status { font-size: 12px; color: #475569; margin: 0; white-space: pre-wrap; }
      .status.error { color: #b91c1c; }
      .draft-box { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; font-size: 12px; display: grid; gap: 6px; white-space: pre-wrap; }
    </style>
    <button class="fab" id="ba-fab" type="button">抓取到 BussinessAgent</button>
    <section class="panel" id="ba-panel" hidden>
      <div class="head">
        <strong id="ba-panel-title">商品采集与建库</strong>
        <div class="head-actions">
          <button class="mini-btn" id="ba-refresh" type="button">重新抓取</button>
          <button class="close" id="ba-close" type="button" aria-label="关闭">×</button>
        </div>
      </div>
      <div class="banner external" id="ba-owner-banner">
        <span id="ba-owner-text">正在检测商品归属…</span>
        <button class="mini-btn" id="ba-bind-seller" type="button" hidden>设为本店卖家</button>
      </div>
      <label class="field"><span>商品标题</span><input id="ba-title" type="text" maxlength="100"></label>
      <div class="field">
        <span>上架加价（可选，存草稿箱时生效）</span>
        <div class="markup-row">
          <select id="ba-markup-mode">
            <option value="none">保持原价</option>
            <option value="ratio">按倍率（如 1.3）</option>
            <option value="add">固定加价（元）</option>
          </select>
          <input id="ba-markup-val" type="number" step="0.1" placeholder="1.3 / 10">
          <button class="mini-btn" id="ba-apply-markup" type="button">重算价格</button>
        </div>
      </div>
      <label class="field"><span>商品详情 / 规格价格备注</span><textarea id="ba-desc" rows="5" maxlength="1800"></textarea></label>
      <div id="ba-sku-section" hidden>
        <div class="field"><span id="ba-sku-label">已识别规格与价格</span></div>
        <div class="sku-list" id="ba-sku-list"></div>
      </div>
      <div>
        <div class="field"><span>抓取到的商品图（可点 × 移除无关图，最多 6 张）</span></div>
        <div class="thumbs" id="ba-thumbs"></div>
      </div>
      <div class="actions">
        <button class="btn accent" id="ba-save-draft" type="button">存为待上架草稿</button>
        <button class="btn" id="ba-open-publish" type="button">去闲鱼发布页</button>
      </div>
      <div class="actions" id="ba-catalog-actions">
        <button class="btn primary" id="ba-vision-btn" type="button">AI 识图入客服库</button>
        <button class="btn" id="ba-quick-publish" type="button">快速发布进客服库</button>
      </div>
      <div class="draft-box" id="ba-draft-box" hidden></div>
      <div class="actions">
        <button class="btn primary" id="ba-publish-vision" type="button" hidden>确认发布识图草稿</button>
        <button class="btn" id="ba-open-desk" type="button">打开工作台</button>
      </div>
      <p class="status" id="ba-status"></p>
    </section>
  `;

  document.documentElement.appendChild(host);

  const $ = (id) => shadow.getElementById(id);
  let captured = null;
  let visionResult = null;

  function setStatus(text, isError = false) {
    const el = $("ba-status");
    el.textContent = text || "";
    el.classList.toggle("error", isError);
  }

  function renderOwnershipGate() {
    const banner = $("ba-owner-banner");
    const text = $("ba-owner-text");
    const bindBtn = $("ba-bind-seller");
    const catalogActions = $("ba-catalog-actions");

    const platform = captured.sourcePlatform;
    const isGoofish = platform === "goofish";
    const sellerLabel = captured.sellerNick || captured.sellerId || "未识别卖家";
    const isOwn = isGoofish && Parser.isOwnShopSeller(
      { sellerId: captured.sellerId, sellerNick: captured.sellerNick },
      extConfig.allowedSellers,
    );

    captured.isOwnShop = isOwn;
    banner.classList.remove("own", "external", "sourcing");

    if (!isGoofish) {
      banner.classList.add("sourcing");
      text.textContent = `货源采集（${PLATFORM_LABELS[platform] || platform}）· 仅可存为待上架草稿，不污染客服知识库`;
      bindBtn.hidden = true;
      catalogActions.hidden = true;
      return;
    }

    if (isOwn) {
      banner.classList.add("own");
      text.textContent = `本店商品（${sellerLabel}）· 允许直接入客服知识库`;
      bindBtn.hidden = true;
      catalogActions.hidden = false;
      return;
    }

    banner.classList.add("external");
    const hasWhitelist = (extConfig.allowedSellers || []).length > 0;
    text.textContent = hasWhitelist
      ? `非本店商品（卖家：${sellerLabel}）· 已禁止直接入客服库，可存待上架草稿`
      : `尚未绑定本店卖家（当前：${sellerLabel}）· 确认是自己家后再点右侧绑定`;
    bindBtn.hidden = !(captured.sellerId || captured.sellerNick);
    catalogActions.hidden = true;
  }

  function applyCurrentMarkupToCaptured() {
    if (!captured) return;
    const mode = $("ba-markup-mode").value;
    const val = $("ba-markup-val").value;
    const result = Parser.applyPriceMarkup(captured.rawSkus, captured.baseCostFen, { mode, value: val });
    captured.skus = result.skus;
    captured.costFen = result.costFen;
    captured.priceFen = result.priceFen;
    captured.priceText = result.priceText || captured.priceText;
    captured.composedDescription = Parser.composeDescriptionText({
      priceText: captured.priceText,
      description: captured.rawDescription,
      attributes: captured.attributes,
      skus: captured.skus,
    });
    $("ba-desc").value = captured.composedDescription;
    renderSkus();
  }

  function renderSkus() {
    const section = $("ba-sku-section");
    const list = $("ba-sku-list");
    list.replaceChildren();
    const skus = captured?.skus || [];
    if (skus.length === 0) {
      section.hidden = true;
      return;
    }
    $("ba-sku-label").textContent = `已识别规格与价格（${skus.length} 项）`;
    for (const sku of skus) {
      const row = document.createElement("div");
      row.className = "sku-row";
      const nameSpan = document.createElement("span");
      nameSpan.textContent = sku.name;
      const priceSpan = document.createElement("span");
      priceSpan.className = "sku-price";
      priceSpan.textContent = sku.priceText || "价格未标明";
      row.append(nameSpan, priceSpan);
      list.appendChild(row);
    }
    section.hidden = false;
  }

  function renderThumbs() {
    const thumbs = $("ba-thumbs");
    thumbs.replaceChildren();
    for (const url of captured.imageUrls) {
      const wrap = document.createElement("div");
      wrap.className = "thumb";
      const img = document.createElement("img");
      img.src = url;
      img.alt = "商品图";
      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.textContent = "×";
      removeBtn.title = "移除此图";
      removeBtn.addEventListener("click", () => {
        captured.imageUrls = captured.imageUrls.filter((u) => u !== url);
        renderThumbs();
      });
      wrap.append(img, removeBtn);
      thumbs.appendChild(wrap);
    }
  }

  async function populateCapturePanel() {
    await refreshExtensionConfig();
    const domLoggedIn = detectLoggedInUserFromDom();
    if (domLoggedIn) await tryAutoBindSeller(domLoggedIn);
    captured = extractProductFromPage();
    visionResult = null;
    $("ba-panel-title").textContent = `${PLATFORM_LABELS[captured.sourcePlatform] || "商品"}采集与建库`;
    $("ba-title").value = captured.title;
    $("ba-markup-mode").value = extConfig.defaultMarkupMode || "none";
    $("ba-markup-val").value = extConfig.defaultMarkupValue || "";
    applyCurrentMarkupToCaptured();
    renderOwnershipGate();
    renderThumbs();
    $("ba-draft-box").hidden = true;
    $("ba-publish-vision").hidden = true;

    const skuNote = captured.skus.length ? `、${captured.skus.length} 个规格` : "";
    if (captured.fromApi) {
      setStatus(`已从页面接口抓取 ${captured.imageUrls.length} 张商品图${skuNote}。`);
    } else {
      const imgNote = captured.imageUrls.length
        ? `已从页面抓取 ${captured.imageUrls.length} 张商品图${skuNote}`
        : "未检测到商品主图";
      setStatus(`${imgNote}（未拦截到详情接口；如刚重载插件，请刷新本商品页后再抓取，可完整获取所有规格与价格）。`);
    }
  }

  $("ba-fab").addEventListener("click", async () => {
    requestNetworkReplay();
    await populateCapturePanel();
    $("ba-fab").hidden = true;
    $("ba-panel").hidden = false;
    if (!captured.fromApi) {
      setTimeout(() => {
        if (captured && !captured.fromApi && apiItemCacheById.has(currentItemId())) {
          void populateCapturePanel();
        }
      }, 80);
    }
  });

  $("ba-refresh").addEventListener("click", () => {
    requestNetworkReplay();
    setTimeout(() => void populateCapturePanel(), 60);
  });

  $("ba-close").addEventListener("click", () => {
    $("ba-panel").hidden = true;
    $("ba-fab").hidden = false;
  });

  $("ba-apply-markup").addEventListener("click", () => {
    applyCurrentMarkupToCaptured();
    setStatus("已按加价规则重算售价与规格明细。");
  });

  $("ba-bind-seller").addEventListener("click", async () => {
    if (!captured) return;
    const res = await chrome.runtime.sendMessage({
      type: "BA_ADD_ALLOWED_SELLER",
      payload: { sellerId: captured.sellerId, sellerNick: captured.sellerNick },
    });
    if (res?.ok) {
      extConfig = res.config;
      renderOwnershipGate();
      setStatus("已绑定为本店卖家！现在可以直接发布进客服知识库。");
    } else {
      setStatus(res?.error || "绑定失败", true);
    }
  });

  $("ba-save-draft").addEventListener("click", async () => {
    if (!captured) return;
    const title = $("ba-title").value.trim();
    if (title.length < 2) {
      setStatus("请填写至少 2 个字的商品标题。", true);
      return;
    }
    $("ba-save-draft").disabled = true;
    setStatus("正在保存到待上架草稿箱…");
    const draftSkus = (captured.skus || []).map((s, idx) => ({
      sku_id: String(s.sku_id || `sku_${idx + 1}`).replace(/[^\w-]+/g, "_").slice(0, 64) || `sku_${idx + 1}`,
      name: String(s.name || `规格${idx + 1}`).slice(0, 60),
      cost_fen: typeof s.cost_fen === "number" ? s.cost_fen : null,
      price_fen: typeof s.price_fen === "number" ? s.price_fen : null,
      quantity: typeof s.quantity === "number" ? s.quantity : null,
    }));
    const payload = {
      source_platform: captured.sourcePlatform || "other",
      source_url: captured.sourceUrl,
      seller_id: captured.sellerId || null,
      seller_nick: captured.sellerNick || null,
      title,
      description: $("ba-desc").value.trim(),
      cost_fen: typeof captured.costFen === "number" ? captured.costFen : null,
      price_fen: typeof captured.priceFen === "number" ? captured.priceFen : null,
      image_urls: captured.imageUrls.slice(0, 9),
      skus: draftSkus,
    };
    const res = await chrome.runtime.sendMessage({ type: "BA_SAVE_DRAFT", payload });
    $("ba-save-draft").disabled = false;
    if (res?.ok) {
      setStatus("已存入「待上架草稿箱」！打开闲鱼网页版发布页即可一键回填图片、文案和价格。");
    } else {
      setStatus(res?.error || "保存草稿失败，请先在插件弹窗登录本地服务。", true);
    }
  });

  $("ba-open-publish").addEventListener("click", () => {
    window.open("https://www.goofish.com/publish", "_blank", "noopener");
  });

  $("ba-open-desk").addEventListener("click", () => {
    void chrome.runtime.sendMessage({ type: "BA_OPEN_DESK" });
  });

  $("ba-vision-btn").addEventListener("click", async () => {
    if (!captured || !captured.isOwnShop) return;
    $("ba-vision-btn").disabled = true;
    setStatus("正在调用视觉模型解析商品主图/详情图…");
    const res = await chrome.runtime.sendMessage({
      type: "BA_CAPTURE_PRODUCT",
      payload: {
        title: $("ba-title").value.trim(),
        sourceUrl: captured.sourceUrl,
        description: $("ba-desc").value.trim(),
        imageUrls: captured.imageUrls.slice(0, 4),
      },
    });
    $("ba-vision-btn").disabled = false;
    if (!res?.ok) {
      setStatus(res?.error || "识图草稿生成失败，可点击「快速发布进客服库」或去工作台补充。", true);
      return;
    }
    visionResult = res.result;
    const mergedSkus = Parser.mergeCatalogSkus(visionResult.draft.skus, captured.skus);
    const box = $("ba-draft-box");
    const skuCount = mergedSkus.length;
    const faqCount = visionResult.draft.facts?.length || 0;
    box.textContent = `提取完成：${skuCount} 个 SKU（已合并页面规格），${faqCount} 条 FAQ。\n${(visionResult.warnings || []).join("\n")}`;
    box.hidden = false;
    $("ba-publish-vision").hidden = faqCount === 0;
    setStatus("请核对草稿后点击「确认发布识图草稿」，或到工作台继续编辑。");
  });

  $("ba-publish-vision").addEventListener("click", async () => {
    if (!visionResult || !captured?.isOwnShop) return;
    $("ba-publish-vision").disabled = true;
    setStatus("正在发布到本店客服知识库…");
    const mergedSkus = Parser.mergeCatalogSkus(visionResult.draft.skus, captured?.skus);
    const publishPayload = {
      source_url: visionResult.draft.source_url,
      seller_id: captured?.sellerId || null,
      title: $("ba-title").value.trim() || visionResult.draft.title,
      source_text: $("ba-desc").value.trim(),
      facts: visionResult.draft.facts,
      skus: mergedSkus,
      expected_version: visionResult.expected_version,
    };
    const res = await chrome.runtime.sendMessage({ type: "BA_PUBLISH_PRODUCT", payload: publishPayload });
    $("ba-publish-vision").disabled = false;
    if (res?.ok) {
      setStatus(`发布成功！版本 v${res.data.version}，共保存 ${mergedSkus.length} 个 SKU，已可用于 IM Copilot 导购。`);
    } else {
      setStatus(res?.error || "发布失败，请检查登录状态或版本号。", true);
    }
  });

  $("ba-quick-publish").addEventListener("click", async () => {
    if (!captured || !captured.isOwnShop) return;
    const title = $("ba-title").value.trim();
    const desc = $("ba-desc").value.trim() || `${title}（来自闲鱼商品页）`;
    const catalogSkus = Parser.toCatalogSkus(captured.skus);
    const facts = Parser.buildQuickPublishFacts(title, desc, captured.skus);
    $("ba-quick-publish").disabled = true;
    setStatus("正在快速发布到本店客服知识库…");
    const res = await chrome.runtime.sendMessage({
      type: "BA_PUBLISH_PRODUCT",
      payload: {
        source_url: captured.sourceUrl,
        seller_id: captured.sellerId || null,
        title,
        source_text: desc,
        facts,
        skus: catalogSkus,
        expected_version: 0,
      },
    });
    $("ba-quick-publish").disabled = false;
    if (res?.ok) {
      setStatus(`已发布 v${res.data.version}（含 ${catalogSkus.length} 个规格）！可在工作台继续补充参数和议价规则。`);
    } else {
      setStatus(res?.error || "发布失败（若商品已存在，请到工作台更新版本）。", true);
    }
  });
})();
