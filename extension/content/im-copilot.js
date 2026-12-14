(() => {
  "use strict";

  if (window.__baImCopilotMounted) return;
  window.__baImCopilotMounted = true;

  const Guardrails = window.BussinessAgentGuardrails;
  const TAG_LABELS = {
    pre_sale_auto_safe: "售前 · 可自动",
    bargain_policy: "议价 · 规则内",
    order_lookup: "查单 · 转人工",
    after_sale: "售后 · 转人工",
    emotion_risk: "情绪 · 高优人工",
    knowledge_gap: "缺资料 · 待补充",
  };

  let config = { operationMode: "copilot", debounceMs: 2000 };
  let activeThreadKey = null;
  let activeItemCard = null;
  let currentCopilot = null;
  let lastHumanActivityAt = 0;
  let lastAutoSentByThread = new Map();
  let autoTimer = null;
  let debounceTimer = null;
  let pendingTexts = [];
  let pendingImages = [];
  let seenMessageKeys = new Set();
  let lastManualReplyText = "";
  let lastBuyerQuestion = "";

  // --- Shadow DOM Copilot Drawer ---
  const host = document.createElement("div");
  host.id = "ba-im-copilot-host";
  host.style.cssText = "position:fixed;top:64px;right:14px;z-index:2147483640;";
  const shadow = host.attachShadow({ mode: "open" });

  shadow.innerHTML = `
    <style>
      :host { font: 13px/1.5 "PingFang SC", "Microsoft YaHei", system-ui, sans-serif; color: #0f172a; }
      * { box-sizing: border-box; }
      [hidden] { display: none !important; }
      .toggle-pill {
        border: 0; border-radius: 999px; padding: 8px 14px;
        background: #0f172a; color: #fff; font-weight: 600; cursor: pointer;
        box-shadow: 0 6px 20px rgba(15, 23, 42, .22);
      }
      .drawer {
        width: 356px; max-height: calc(100vh - 88px); overflow: auto;
        background: #fff; border: 1px solid #e2e8f0; border-radius: 12px;
        box-shadow: 0 16px 40px rgba(15, 23, 42, .16); display: grid; gap: 10px; padding: 14px;
      }
      .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 10px; }
      .brand { display: flex; align-items: center; gap: 8px; font-weight: 700; }
      .mark { width: 24px; height: 24px; border-radius: 6px; background: #0f766e; color: #fff; display: grid; place-items: center; font-size: 11px; }
      .badge { font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 6px; background: #ecfdf5; color: #047857; white-space: nowrap; }
      .badge.warn { background: #fffbeb; color: #b45309; }
      .badge.danger { background: #fef2f2; color: #b91c1c; }
      .card { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 9px; padding: 10px; display: grid; gap: 6px; }
      .meta { font-size: 12px; color: #475569; }
      textarea, input {
        width: 100%; border: 1px solid #cbd5e1; border-radius: 7px; padding: 8px;
        font: inherit; background: #fff; color: #0f172a;
      }
      .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
      .btn {
        border: 1px solid #cbd5e1; background: #fff; color: #0f172a;
        border-radius: 7px; padding: 6px 11px; font: inherit; font-weight: 600; cursor: pointer;
      }
      .btn.primary { background: #0f766e; border-color: #0f766e; color: #fff; }
      .btn.danger { background: #fef2f2; border-color: #fecaca; color: #b91c1c; }
      .btn.ghost { border: 0; background: transparent; color: #475569; padding: 4px 6px; }
      .auto-banner { background: #ecfdf5; border: 1px solid #99f6e4; border-radius: 8px; padding: 8px 10px; font-size: 12px; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
      .status { font-size: 12px; color: #475569; min-height: 16px; }
      .status.error { color: #b91c1c; }
    </style>
    <button class="toggle-pill" id="ba-open" type="button" hidden>BA Copilot</button>
    <aside class="drawer" id="ba-drawer">
      <header class="head">
        <div class="brand"><span class="mark">BA</span><span>闲鱼 Copilot</span><span class="badge" id="ba-mode">Copilot</span></div>
        <button class="btn ghost" id="ba-minimize" type="button">收起</button>
      </header>

      <section class="card">
        <div class="meta">当前会话：<strong id="ba-thread">等待进入聊天窗口</strong></div>
        <div class="meta">绑定商品：<strong id="ba-product">未识别</strong></div>
      </section>

      <div class="auto-banner" id="ba-auto-banner" hidden>
        <span id="ba-auto-text">即将自动发送…</span>
        <button class="btn danger" id="ba-cancel-auto" type="button">立即取消</button>
      </div>

      <section class="card" id="ba-suggestion-card">
        <div class="row">
          <span class="badge" id="ba-triage">待机</span>
          <span class="meta" id="ba-evidence"></span>
        </div>
        <div class="meta" id="ba-summary">当买家发来消息时，这里会实时生成推荐草稿与转人工摘要。</div>
        <div class="meta" id="ba-image-summary" hidden></div>
        <textarea id="ba-draft" rows="4" placeholder="AI 草稿将显示在此，可直接修改后填入或发送"></textarea>
        <div class="row">
          <button class="btn" id="ba-fill" type="button">填入输入框</button>
          <button class="btn primary" id="ba-send" type="button">安全发送</button>
          <button class="btn ghost" id="ba-dismiss" type="button">忽略</button>
        </div>
      </section>

      <section class="card" id="ba-promote-card" hidden>
        <div class="meta"><strong>知识沉淀</strong> · 把刚发的人工回复存为该商品新 FAQ？</div>
        <input id="ba-faq-aliases" type="text" placeholder="触发关键词（逗号分隔，如：重量,克重）">
        <textarea id="ba-faq-answer" rows="2"></textarea>
        <div class="row">
          <button class="btn primary" id="ba-promote-btn" type="button">一键沉淀 FAQ</button>
          <button class="btn ghost" id="ba-promote-close" type="button">暂不</button>
        </div>
      </section>

      <div class="row">
        <button class="btn" id="ba-manual-sync" type="button">手动抓取本轮</button>
        <button class="btn ghost" id="ba-open-desk" type="button">打开工作台</button>
      </div>
      <div class="status" id="ba-status"></div>
    </aside>
  `;

  document.documentElement.appendChild(host);
  const $ = (id) => shadow.getElementById(id);

  function setStatus(text, isError = false) {
    const el = $("ba-status");
    el.textContent = text || "";
    el.classList.toggle("error", isError);
  }

  function cancelPendingAuto(reason = "") {
    if (autoTimer) {
      clearTimeout(autoTimer);
      autoTimer = null;
    }
    $("ba-auto-banner").hidden = true;
    if (reason) setStatus(reason);
  }

  // --- Xianyu IM Input & Send Helpers ---
  function findChatInput() {
    return (
      document.querySelector('textarea[placeholder*="输入"], textarea[class*="input"], textarea') ||
      document.querySelector('[contenteditable="true"][role="textbox"], [contenteditable="true"]')
    );
  }

  function findSendButton() {
    const buttons = [...document.querySelectorAll("button")];
    return buttons.find((btn) => /^\s*发送\s*$/.test(btn.textContent || "") && !btn.disabled) || null;
  }

  function fillXianyuInput(text) {
    const input = findChatInput();
    if (!input) {
      setStatus("未找到闲鱼聊天输入框，请先点击选中一个会话。", true);
      return false;
    }
    input.focus();
    if (input.tagName === "TEXTAREA" || input.tagName === "INPUT") {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set;
      if (setter) setter.call(input, text);
      else input.value = text;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    } else {
      input.textContent = text;
      input.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
    }
    return true;
  }

  function sendViaXianyu(text) {
    const safety = Guardrails.checkOutboundSafety(text);
    if (!safety.ok) {
      setStatus(safety.reason, true);
      return false;
    }
    if (!fillXianyuInput(text)) return false;
    const sendBtn = findSendButton();
    if (sendBtn) {
      sendBtn.click();
      return true;
    }
    const input = findChatInput();
    if (input) {
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", bubbles: true }));
      return true;
    }
    return false;
  }

  // --- Human Typing Conflict Detection & Manual Reply Capture ---
  function attachHumanActivityListeners() {
    document.addEventListener("keydown", (event) => {
      if (host.contains(event.target)) return;
      const input = findChatInput();
      if (input && (event.target === input || input.contains(event.target))) {
        lastHumanActivityAt = Date.now();
        cancelPendingAuto("检测到人工正在输入，已暂停本次自动发送。");
        if (event.key === "Enter" && !event.shiftKey) {
          const typed = (input.value ?? input.textContent ?? "").trim();
          if (typed) maybeOfferPromoteFaq(typed);
        }
      }
    }, true);

    document.addEventListener("compositionstart", () => {
      lastHumanActivityAt = Date.now();
      cancelPendingAuto("检测到人工输入法打字，已暂停自动发送。");
    }, true);
  }

  function maybeOfferPromoteFaq(manualText) {
    lastManualReplyText = manualText;
    const bound = currentCopilot?.bound_products?.[0];
    if (!bound) return;
    const suggestion = currentCopilot?.latest;
    if (suggestion && suggestion.draft_text && suggestion.draft_text.trim() === manualText) return;
    $("ba-faq-answer").value = manualText.slice(0, 480);
    $("ba-faq-aliases").value = lastBuyerQuestion ? lastBuyerQuestion.replace(/[？?。！!，,]/g, " ").trim().slice(0, 30) : "";
    $("ba-promote-card").hidden = false;
  }

  // --- Render Copilot State ---
  function renderCopilot(data) {
    currentCopilot = data;
    const bound = data?.bound_products || [];
    if (bound.length > 0) {
      $("ba-product").textContent = bound.map((p) => `${p.title} (v${p.version})`).join("、");
    } else if (activeItemCard?.title) {
      $("ba-product").textContent = `${activeItemCard.title}（未入库）`;
    }

    const latest = data?.latest;
    if (!latest) return;

    const tagEl = $("ba-triage");
    tagEl.textContent = TAG_LABELS[latest.triage_tag] || latest.triage_tag;
    tagEl.className = "badge";
    if (latest.priority === "urgent" || latest.safety_blocked) tagEl.classList.add("danger");
    else if (latest.action === "handoff") tagEl.classList.add("warn");

    $("ba-evidence").textContent = latest.evidence_ids?.length ? `证据 ${latest.evidence_ids.length} 条` : "";
    $("ba-summary").textContent = latest.handoff_reason ? `${latest.summary}｜原因：${latest.handoff_reason}` : latest.summary;
    const imgEl = $("ba-image-summary");
    if (latest.image_summary) {
      imgEl.textContent = `买家图片识别：${latest.image_summary}`;
      imgEl.hidden = false;
    } else {
      imgEl.hidden = true;
    }
    $("ba-draft").value = latest.draft_text || "";

    maybeScheduleAutoSend(latest);
  }

  function maybeScheduleAutoSend(suggestion) {
    cancelPendingAuto();
    const lastAutoAt = lastAutoSentByThread.get(activeThreadKey) || 0;
    const decision = Guardrails.evaluateAutoSend({
      config,
      suggestion,
      now: new Date(),
      lastHumanActivityAt,
      lastAutoSentAt: lastAutoAt,
    });
    if (!decision.allowed) {
      if (config.operationMode === "auto") {
        setStatus(`Auto 未触发：${decision.reason}`);
      }
      return;
    }

    const delayMs = Guardrails.computeHumanDelayMs(config);
    $("ba-auto-text").textContent = `纯参数安全托管：${(delayMs / 1000).toFixed(1)}s 后自动发送`;
    $("ba-auto-banner").hidden = false;
    autoTimer = setTimeout(async () => {
      autoTimer = null;
      $("ba-auto-banner").hidden = true;
      const recheck = Guardrails.evaluateAutoSend({
        config,
        suggestion,
        now: new Date(),
        lastHumanActivityAt,
        lastAutoSentAt: lastAutoSentByThread.get(activeThreadKey) || 0,
      });
      if (!recheck.allowed) {
        setStatus(`发送前复核已取消：${recheck.reason}`);
        return;
      }
      if (sendViaXianyu(suggestion.draft_text)) {
        lastAutoSentByThread.set(activeThreadKey, Date.now());
        setStatus("已通过安全护栏自动发送。");
        await chrome.runtime.sendMessage({
          type: "BA_ADOPT_SUGGESTION",
          payload: { suggestionId: suggestion.suggestion_id, action: "adopted", finalText: suggestion.draft_text },
        });
      }
    }, delayMs);
  }

  // --- Debounced Inbound Sync ---
  function queueInboundMessage({ threadKey, text, itemCard, imageUrls, messageKey }) {
    if (messageKey && seenMessageKeys.has(messageKey)) return;
    if (messageKey) seenMessageKeys.add(messageKey);
    if (threadKey) {
      activeThreadKey = threadKey;
      $("ba-thread").textContent = threadKey.slice(0, 32);
    }
    if (itemCard && (itemCard.title || itemCard.source_url)) {
      activeItemCard = itemCard;
      $("ba-product").textContent = itemCard.title || itemCard.source_url;
    }
    if (!activeThreadKey || !text) return;

    lastBuyerQuestion = text;
    pendingTexts.push(text);
    for (const url of imageUrls || []) {
      if (/^https:\/\//i.test(url) && !pendingImages.includes(url)) pendingImages.push(url);
    }
    if (debounceTimer) clearTimeout(debounceTimer);
    setStatus(`防抖聚合中（${pendingTexts.length} 条消息）…`);
    debounceTimer = setTimeout(flushInboundBatch, Math.max(800, Number(config.debounceMs || 2000)));
  }

  async function flushInboundBatch() {
    debounceTimer = null;
    if (!activeThreadKey || pendingTexts.length === 0) return;
    const mergedText = pendingTexts.join("\n").slice(0, 2000);
    const images = pendingImages.slice(0, 4);
    pendingTexts = [];
    pendingImages = [];

    const clientMessageId = `xy-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
    setStatus("正在生成 Copilot 建议…");
    const res = await chrome.runtime.sendMessage({
      type: "BA_SYNC_INBOUND",
      payload: {
        threadKey: activeThreadKey,
        clientMessageId,
        text: mergedText,
        itemCard: activeItemCard,
        imageUrls: images,
      },
    });
    if (!res?.ok) {
      setStatus(res?.error || "同步失败，请检查插件登录状态。", true);
      return;
    }
    setStatus("建议已更新");
    renderCopilot(res.copilot);
  }

  // --- Network Hook & DOM Fallback Parsers ---
  function extractFromNetworkPayload(data) {
    if (!data || typeof data !== "object") return;
    const stack = [data];
    let visited = 0;
    while (stack.length > 0 && visited < 200) {
      visited += 1;
      const node = stack.pop();
      if (!node || typeof node !== "object") continue;
      if (Array.isArray(node)) {
        for (const item of node) stack.push(item);
        continue;
      }

      const itemTitle = node.itemTitle || node.auctionTitle || (node.item && node.item.title);
      const itemId = node.itemId || node.auctionId || (node.item && node.item.itemId);
      if (itemTitle || itemId) {
        activeItemCard = {
          title: itemTitle ? String(itemTitle).slice(0, 120) : activeItemCard?.title,
          source_url: itemId ? `https://www.goofish.com/item?id=${itemId}` : activeItemCard?.source_url,
        };
      }

      const cid = node.cid || node.sessionId || node.conversationId || node.chatId;
      const content = typeof node.text === "string" ? node.text : (typeof node.content === "string" ? node.content : null);
      const isOutgoing = node.isSelf === true || node.direction === "out" || node.senderRole === "seller";
      if (cid && content && content.trim() && !isOutgoing) {
        const msgKey = String(node.messageId || node.mid || `${cid}:${content}`);
        queueInboundMessage({
          threadKey: `xianyu:${cid}`,
          text: content.trim(),
          itemCard: activeItemCard,
          imageUrls: typeof node.picUrl === "string" ? [node.picUrl] : [],
          messageKey: msgKey,
        });
      }

      for (const value of Object.values(node)) {
        if (value && typeof value === "object") stack.push(value);
      }
    }
  }

  function snapshotFromDom() {
    const itemLink = document.querySelector('a[href*="goofish.com/item"], a[href*="/item?id="]');
    const headerName = document.querySelector("header, [class*='header'], [class*='nick']")?.textContent?.trim();
    const threadKey = activeThreadKey || `xianyu:dom:${(headerName || "active").slice(0, 32)}`;
    const itemCard = itemLink
      ? { title: (itemLink.textContent || "").trim().slice(0, 120) || undefined, source_url: itemLink.href }
      : activeItemCard;

    const bubbles = [...document.querySelectorAll("[class*='msg'], [class*='message'], [class*='bubble']")]
      .filter((el) => !host.contains(el) && el.children.length <= 2)
      .map((el) => (el.textContent || "").trim())
      .filter((t) => t.length >= 1 && t.length <= 500);
    const latestText = bubbles[bubbles.length - 1];
    if (latestText) {
      queueInboundMessage({
        threadKey,
        text: latestText,
        itemCard,
        imageUrls: [],
        messageKey: `dom:${threadKey}:${latestText}`,
      });
    } else {
      setStatus("当前页面未检测到新的买家气泡文本。");
    }
  }

  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin) return;
    if (event.data?.source === "ba-xianyu-net") {
      extractFromNetworkPayload(event.data.data);
    }
  });

  // --- Drawer Button Wiring ---
  $("ba-minimize").addEventListener("click", () => {
    $("ba-drawer").hidden = true;
    $("ba-open").hidden = false;
  });
  $("ba-open").addEventListener("click", () => {
    $("ba-open").hidden = true;
    $("ba-drawer").hidden = false;
  });
  $("ba-cancel-auto").addEventListener("click", () => cancelPendingAuto("已手动取消自动发送。"));
  $("ba-open-desk").addEventListener("click", () => void chrome.runtime.sendMessage({ type: "BA_OPEN_DESK" }));
  $("ba-manual-sync").addEventListener("click", () => snapshotFromDom());

  $("ba-fill").addEventListener("click", () => {
    const text = $("ba-draft").value.trim();
    if (!text) return;
    if (fillXianyuInput(text)) setStatus("已填入闲鱼输入框，确认后按回车发送。");
  });

  $("ba-send").addEventListener("click", async () => {
    const text = $("ba-draft").value.trim();
    if (!text) return;
    if (!sendViaXianyu(text)) return;
    setStatus("已发送给买家。");
    const latest = currentCopilot?.latest;
    if (latest) {
      const edited = text !== (latest.draft_text || "").trim();
      await chrome.runtime.sendMessage({
        type: "BA_ADOPT_SUGGESTION",
        payload: { suggestionId: latest.suggestion_id, action: edited ? "edited" : "adopted", finalText: text },
      });
    }
  });

  $("ba-dismiss").addEventListener("click", async () => {
    const latest = currentCopilot?.latest;
    $("ba-draft").value = "";
    cancelPendingAuto();
    if (latest) {
      await chrome.runtime.sendMessage({
        type: "BA_ADOPT_SUGGESTION",
        payload: { suggestionId: latest.suggestion_id, action: "dismissed" },
      });
    }
    setStatus("已忽略本条建议。");
  });

  $("ba-promote-btn").addEventListener("click", async () => {
    const bound = currentCopilot?.bound_products?.[0];
    if (!bound) return;
    const aliases = $("ba-faq-aliases").value.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean).slice(0, 10);
    const answerText = $("ba-faq-answer").value.trim();
    if (!aliases.length || !answerText) {
      setStatus("请填写至少一个关键词和回复内容。", true);
      return;
    }
    const res = await chrome.runtime.sendMessage({
      type: "BA_PROMOTE_FAQ",
      payload: {
        productId: bound.product_id,
        question: lastBuyerQuestion ? lastBuyerQuestion.slice(0, 120) : undefined,
        aliases,
        answerText,
        expectedVersion: bound.version,
      },
    });
    if (res?.ok) {
      $("ba-promote-card").hidden = true;
      setStatus(`已沉淀到「${bound.title}」新版本 v${res.data.version}！`);
    } else {
      setStatus(res?.error || "沉淀 FAQ 失败。", true);
    }
  });

  $("ba-promote-close").addEventListener("click", () => {
    $("ba-promote-card").hidden = true;
  });

  // --- Bootstrap Config ---
  async function bootstrap() {
    const res = await chrome.runtime.sendMessage({ type: "BA_GET_CONFIG" }).catch(() => null);
    if (res?.ok) {
      config = res.config;
      const modeBadge = $("ba-mode");
      modeBadge.textContent = config.operationMode === "auto" ? "Auto 托管" : config.operationMode === "shadow" ? "Shadow" : "Copilot";
    }
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.ba_config?.newValue) {
        config = changes.ba_config.newValue;
        $("ba-mode").textContent = config.operationMode === "auto" ? "Auto 托管" : config.operationMode === "shadow" ? "Shadow" : "Copilot";
      }
    });
    attachHumanActivityListeners();
  }

  void bootstrap();
})();
