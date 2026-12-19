(() => {
  "use strict";

  if (window.__baPublishAutofillMounted) return;
  window.__baPublishAutofillMounted = true;

  const Parser = window.BussinessAgentProductParser;
  const PLATFORM_LABELS = {
    goofish: "闲鱼",
    "1688": "1688",
    taobao: "淘宝",
    tmall: "天猫",
    other: "外部",
  };

  function setNativeValue(el, value) {
    if (!el) return false;
    const text = String(value ?? "");
    if (el.isContentEditable) {
      el.focus();
      el.textContent = text;
      el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text, inputType: "insertText" }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    el.focus();
    if (descriptor && typeof descriptor.set === "function") {
      descriptor.set.call(el, text);
    } else {
      el.value = text;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
    return true;
  }

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 10 && rect.height > 10;
  }

  function findDescriptionField() {
    const candidates = [
      ...document.querySelectorAll("textarea, [contenteditable='true']"),
    ].filter((el) => !el.closest("#ba-publish-autofill-host") && isVisible(el));
    if (candidates.length === 0) return null;
    candidates.sort((a, b) => {
      const aPh = (a.getAttribute("placeholder") || "").toLowerCase();
      const bPh = (b.getAttribute("placeholder") || "").toLowerCase();
      const aScore = /(?:描述|宝贝|品牌|型号|转手|成色|介绍)/.test(aPh) ? 1000 : 0;
      const bScore = /(?:描述|宝贝|品牌|型号|转手|成色|介绍)/.test(bPh) ? 1000 : 0;
      const aRect = a.getBoundingClientRect();
      const bRect = b.getBoundingClientRect();
      return (bScore + bRect.width * bRect.height) - (aScore + aRect.width * aRect.height);
    });
    return candidates[0];
  }

  function findPriceInput() {
    const inputs = [...document.querySelectorAll("input")].filter(
      (el) =>
        !el.closest("#ba-publish-autofill-host") &&
        isVisible(el) &&
        !["hidden", "file", "checkbox", "radio", "submit", "button"].includes((el.type || "").toLowerCase()),
    );
    const scored = [];
    for (const input of inputs) {
      const ph = input.getAttribute("placeholder") || "";
      const labelText = Parser.cleanText(input.closest("label, [class*='item' i], [class*='row' i], [class*='field' i]")?.textContent || "");
      let score = 0;
      if (/原价|入手价|邮费|运费/.test(ph) || /原价|入手价|邮费|运费/.test(labelText)) score -= 500;
      if (/0\.00|价格|售价|¥|￥/.test(ph)) score += 300;
      if (/价格|售价|一口价/.test(labelText)) score += 200;
      if (input.inputMode === "decimal" || input.type === "number") score += 50;
      if (score > 0) scored.push({ input, score });
    }
    scored.sort((a, b) => b.score - a.score);
    return scored[0]?.input || null;
  }

  function findImageFileInput() {
    const inputs = [...document.querySelectorAll('input[type="file"]')].filter(
      (el) => !el.closest("#ba-publish-autofill-host"),
    );
    return (
      inputs.find((el) => /image/i.test(el.getAttribute("accept") || "")) ||
      inputs[0] ||
      null
    );
  }

  function dataUrlToFile(dataUrl, filename, mimeType) {
    const parts = dataUrl.split(",");
    const raw = atob(parts[1] || "");
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) {
      bytes[i] = raw.charCodeAt(i);
    }
    return new File([bytes], filename || "product.jpg", { type: mimeType || "image/jpeg" });
  }

  async function injectDraftImages(imageUrls) {
    const fileInput = findImageFileInput();
    if (!fileInput || !Array.isArray(imageUrls) || imageUrls.length === 0) {
      return { uploaded: 0, total: imageUrls?.length || 0, reason: fileInput ? "无草稿图片" : "未找到发布页图片上传框" };
    }
    const dt = new DataTransfer();
    let uploaded = 0;
    for (const url of imageUrls.slice(0, 9)) {
      const res = await chrome.runtime.sendMessage({ type: "BA_FETCH_IMAGE_DATA_URL", payload: { url } });
      if (!res?.ok || !res.dataUrl) continue;
      dt.items.add(dataUrlToFile(res.dataUrl, res.filename, res.mimeType));
      uploaded += 1;
    }
    if (uploaded === 0) {
      return { uploaded: 0, total: imageUrls.length, reason: "图片下载失败，请手动上传" };
    }
    fileInput.files = dt.files;
    fileInput.dispatchEvent(new Event("input", { bubbles: true }));
    fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    return { uploaded, total: Math.min(imageUrls.length, 9), reason: null };
  }

  function buildPublishBodyText(draft) {
    const parts = [];
    if (draft.title) parts.push(draft.title);
    if (draft.description && !draft.description.startsWith(draft.title)) {
      parts.push(draft.description);
    }
    return parts.join("\n\n").slice(0, 1500);
  }

  function resolveDraftPriceYuan(draft) {
    if (typeof draft.price_fen === "number" && draft.price_fen > 0) {
      return Parser.formatFenToYuan(draft.price_fen);
    }
    const skuPrices = (draft.skus || [])
      .map((s) => s.price_fen)
      .filter((v) => typeof v === "number" && v > 0);
    if (skuPrices.length > 0) {
      return Parser.formatFenToYuan(Math.min(...skuPrices));
    }
    return "";
  }

  // --- Shadow DOM Drawer ---
  const host = document.createElement("div");
  host.id = "ba-publish-autofill-host";
  host.style.cssText = "position:fixed;top:72px;right:16px;z-index:2147483640;";
  const shadow = host.attachShadow({ mode: "open" });

  shadow.innerHTML = `
    <style>
      :host { font: 13px/1.5 "PingFang SC", "Microsoft YaHei", system-ui, sans-serif; color: #0f172a; }
      * { box-sizing: border-box; }
      [hidden] { display: none !important; }
      .pill {
        border: 0; border-radius: 999px; padding: 9px 15px;
        background: #1d4ed8; color: #fff; font-weight: 600; cursor: pointer;
        box-shadow: 0 8px 24px rgba(15, 23, 42, .22);
      }
      .drawer {
        width: 368px; max-height: calc(100vh - 96px); overflow: auto;
        background: #fff; border: 1px solid #e2e8f0; border-radius: 12px;
        box-shadow: 0 16px 40px rgba(15, 23, 42, .18); padding: 14px;
        display: grid; gap: 10px;
      }
      .head { display: flex; justify-content: space-between; align-items: center; gap: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 8px; }
      .head strong { font-size: 14px; }
      .row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
      .card { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 9px; padding: 10px; display: grid; gap: 8px; }
      .card-top { display: flex; gap: 10px; align-items: flex-start; }
      .thumb { width: 52px; height: 52px; object-fit: cover; border-radius: 7px; border: 1px solid #e2e8f0; flex: 0 0 auto; background: #fff; }
      .title { font-weight: 600; font-size: 13px; line-height: 1.35; }
      .meta { font-size: 11px; color: #475569; }
      .badge { font-size: 11px; padding: 1px 6px; border-radius: 5px; background: #dbeafe; color: #1d4ed8; font-weight: 600; }
      .badge.done { background: #dcfce7; color: #15803d; }
      .btn {
        border: 1px solid #cbd5e1; background: #fff; color: #0f172a;
        border-radius: 6px; padding: 5px 10px; font: inherit; font-size: 12px; font-weight: 600; cursor: pointer;
      }
      .btn.primary { background: #1d4ed8; border-color: #1d4ed8; color: #fff; }
      .btn.teal { background: #0f766e; border-color: #0f766e; color: #fff; }
      .btn.danger { color: #b91c1c; border-color: #fecaca; background: #fef2f2; }
      .btn:disabled { opacity: .55; cursor: not-allowed; }
      input {
        width: 100%; border: 1px solid #cbd5e1; border-radius: 6px; padding: 5px 8px;
        font: inherit; font-size: 12px; background: #fff;
      }
      .status { font-size: 12px; color: #334155; margin: 0; white-space: pre-wrap; }
      .status.error { color: #b91c1c; }
    </style>
    <button class="pill" id="ba-open" type="button" hidden>待上架草稿箱</button>
    <aside class="drawer" id="ba-drawer">
      <div class="head">
        <strong>待上架草稿箱 · 一键回填</strong>
        <div class="row">
          <button class="btn" id="ba-reload" type="button">刷新</button>
          <button class="btn" id="ba-min" type="button">收起</button>
        </div>
      </div>
      <p class="status" id="ba-status">正在加载待上架草稿…</p>
      <div id="ba-list" style="display:grid;gap:8px;"></div>
    </aside>
  `;

  document.documentElement.appendChild(host);
  const $ = (id) => shadow.getElementById(id);

  function setStatus(text, isError = false) {
    const el = $("ba-status");
    el.textContent = text || "";
    el.classList.toggle("error", isError);
  }

  const targetDraftId = new URLSearchParams(window.location.search).get("ba_draft_id") || "";
  let autoFilledDraftId = null;

  async function fillDraftToPage(draft, btn = null) {
    if (btn) btn.disabled = true;
    setStatus(`正在回填「${draft.title.slice(0, 18)}」到闲鱼发布页…`);
    const descField = findDescriptionField();
    const descOk = setNativeValue(descField, buildPublishBodyText(draft));
    const priceYuan = resolveDraftPriceYuan(draft);
    const priceInput = findPriceInput();
    const priceOk = priceYuan && priceInput ? setNativeValue(priceInput, priceYuan) : false;
    const imgRes = await injectDraftImages(draft.image_urls || []);
    if (btn) btn.disabled = false;

    const parts = [
      `文案${descOk ? " ✓" : "（未定位到描述框，已复制到剪贴板请粘贴）"}`,
      priceYuan ? `价格 ¥${priceYuan}${priceOk ? " ✓" : "（请手动确认价格框）"}` : "无售价",
      imgRes.uploaded > 0
        ? `图片 ${imgRes.uploaded}/${imgRes.total} 张 ✓`
        : `图片（${imgRes.reason || "未上传"}）`,
    ];
    if (!descOk) {
      try {
        await navigator.clipboard.writeText(buildPublishBodyText(draft));
      } catch {
        // Ignore clipboard failure.
      }
    }
    setStatus(`回填完成：${parts.join("，")}。\n请核对分类/发货地/运费后手动点击「发布」，发布后可在下方把新链接转正入客服库。`);
  }

  function scheduleAutoFillForTarget(draft) {
    if (!draft || autoFilledDraftId === draft.draft_id) return;
    let attempts = 0;
    const timer = setInterval(() => {
      attempts += 1;
      const descField = findDescriptionField();
      if (descField || attempts >= 10) {
        clearInterval(timer);
        if (autoFilledDraftId === draft.draft_id) return;
        autoFilledDraftId = draft.draft_id;
        void fillDraftToPage(draft, null);
      }
    }, 300);
  }

  function renderDrafts(items) {
    const list = $("ba-list");
    list.replaceChildren();
    if (!items || items.length === 0) {
      setStatus("暂无待上架草稿。去 1688 / 淘宝 / 闲鱼商品页点击「存为待上架草稿」即可出现在这里。");
      return;
    }
    const ordered = targetDraftId
      ? [...items].sort((a, b) => Number(b.draft_id === targetDraftId) - Number(a.draft_id === targetDraftId))
      : items;
    setStatus(`共 ${ordered.length} 条草稿，点击「一键回填」即可填入当前发布页。`);

    for (const draft of ordered) {
      const card = document.createElement("div");
      card.className = "card";
      if (targetDraftId && draft.draft_id === targetDraftId) {
        card.style.border = "2px solid #1d4ed8";
        card.style.background = "#eff6ff";
        scheduleAutoFillForTarget(draft);
      }

      const top = document.createElement("div");
      top.className = "card-top";
      if (draft.image_urls?.[0]) {
        const img = document.createElement("img");
        img.className = "thumb";
        img.src = draft.image_urls[0];
        img.alt = "封面";
        top.appendChild(img);
      }
      const info = document.createElement("div");
      info.style.flex = "1";
      const title = document.createElement("div");
      title.className = "title";
      title.textContent = draft.title;
      const meta = document.createElement("div");
      meta.className = "meta";
      const priceYuan = resolveDraftPriceYuan(draft);
      const skuCount = draft.skus?.length || 0;
      const imgCount = draft.image_urls?.length || 0;
      meta.textContent = `${priceYuan ? `¥${priceYuan} · ` : ""}${skuCount} 规格 · ${imgCount} 图`;
      const badges = document.createElement("div");
      badges.className = "row";
      const platBadge = document.createElement("span");
      platBadge.className = "badge";
      platBadge.textContent = PLATFORM_LABELS[draft.source_platform] || draft.source_platform;
      badges.appendChild(platBadge);
      if (draft.status === "published") {
        const doneBadge = document.createElement("span");
        doneBadge.className = "badge done";
        doneBadge.textContent = "已上架并入库";
        badges.appendChild(doneBadge);
      }
      info.append(badges, title, meta);
      top.appendChild(info);

      const actions = document.createElement("div");
      actions.className = "row";

      const fillBtn = document.createElement("button");
      fillBtn.type = "button";
      fillBtn.className = "btn primary";
      fillBtn.textContent = "一键回填";
      fillBtn.addEventListener("click", () => void fillDraftToPage(draft, fillBtn));

      const promoteToggle = document.createElement("button");
      promoteToggle.type = "button";
      promoteToggle.className = "btn teal";
      promoteToggle.textContent = "上架后入客服库";

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn danger";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", async () => {
        delBtn.disabled = true;
        const res = await chrome.runtime.sendMessage({ type: "BA_DELETE_DRAFT", payload: { draftId: draft.draft_id } });
        if (res?.ok) {
          void loadDrafts();
        } else {
          delBtn.disabled = false;
          setStatus(res?.error || "删除失败", true);
        }
      });

      const promoteBox = document.createElement("div");
      promoteBox.hidden = true;
      promoteBox.style.cssText = "display:grid;gap:6px;padding-top:4px;border-top:1px dashed #cbd5e1;";
      const urlInput = document.createElement("input");
      urlInput.type = "url";
      urlInput.placeholder = "粘贴刚发布的本店闲鱼商品链接 https://www.goofish.com/item?id=...";
      urlInput.value = draft.published_url || "";
      const confirmPromote = document.createElement("button");
      confirmPromote.type = "button";
      confirmPromote.className = "btn teal";
      confirmPromote.textContent = "确认转正入本店客服知识库";
      confirmPromote.addEventListener("click", async () => {
        const publishedUrl = urlInput.value.trim();
        if (!/^https?:\/\//i.test(publishedUrl)) {
          setStatus("请粘贴有效的本店商品链接（https://...）。", true);
          return;
        }
        confirmPromote.disabled = true;
        const res = await chrome.runtime.sendMessage({
          type: "BA_PROMOTE_DRAFT",
          payload: { draftId: draft.draft_id, body: { published_url: publishedUrl, expected_version: 0 } },
        });
        confirmPromote.disabled = false;
        if (res?.ok) {
          setStatus(`已转正入本店客服知识库（v${res.data.product.version}）！IM Copilot 现在可直接回答该商品。`);
          void loadDrafts();
        } else {
          setStatus(res?.error || "转正入库失败，请检查链接或登录状态。", true);
        }
      });
      promoteBox.append(urlInput, confirmPromote);
      promoteToggle.addEventListener("click", () => {
        promoteBox.hidden = !promoteBox.hidden;
      });

      actions.append(fillBtn, promoteToggle, delBtn);
      card.append(top, actions, promoteBox);
      list.appendChild(card);
    }
  }

  async function loadDrafts() {
    setStatus("正在刷新草稿箱…");
    const res = await chrome.runtime.sendMessage({ type: "BA_LIST_DRAFTS" });
    if (!res?.ok) {
      setStatus(res?.error || "无法加载草稿箱，请先在插件弹窗登录本地服务。", true);
      return;
    }
    renderDrafts(res.data?.items || []);
  }

  $("ba-reload").addEventListener("click", () => void loadDrafts());
  $("ba-min").addEventListener("click", () => {
    $("ba-drawer").hidden = true;
    $("ba-open").hidden = false;
  });
  $("ba-open").addEventListener("click", () => {
    $("ba-open").hidden = true;
    $("ba-drawer").hidden = false;
    void loadDrafts();
  });

  void loadDrafts();
})();
