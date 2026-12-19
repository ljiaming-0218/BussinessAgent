import { loadConfig, saveConfig } from "./shared/config.js";

async function apiRequest(path, { method = "GET", body, configOverride = null, timeoutMs = 20000 } = {}) {
  const config = configOverride || (await loadConfig());
  const headers = {};
  if (config.bearerToken) {
    headers.Authorization = `Bearer ${config.bearerToken}`;
  }
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${config.apiBase}${path}`, {
      method,
      headers,
      credentials: "include",
      cache: "no-store",
      signal: controller.signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      return {
        ok: false,
        status: response.status,
        error: data?.detail || `HTTP ${response.status}`,
        data,
      };
    }
    return { ok: true, status: response.status, data };
  } catch (error) {
    return {
      ok: false,
      status: 0,
      error: error?.name === "AbortError" ? "请求超时，请检查后端服务状态" : `连接失败：${error?.message || "网络异常"}`,
    };
  } finally {
    clearTimeout(timer);
  }
}

async function getThreadMap() {
  const stored = await chrome.storage.local.get("ba_thread_map");
  return stored.ba_thread_map || {};
}

async function ensureConversationForThread(threadKey) {
  const map = await getThreadMap();
  if (map[threadKey]) {
    return { ok: true, conversationId: map[threadKey] };
  }
  const created = await apiRequest("/api/v1/demo/conversations", { method: "POST", body: {} });
  if (!created.ok) return created;
  const conversationId = created.data.conversation_id;
  map[threadKey] = conversationId;
  await chrome.storage.local.set({ ba_thread_map: map });
  return { ok: true, conversationId };
}

async function handleInboundAndFetchCopilot(payload) {
  const threadKey = payload.threadKey;
  if (!threadKey || !payload.text) {
    return { ok: false, error: "缺少会话标识或消息正文" };
  }
  const ensured = await ensureConversationForThread(threadKey);
  if (!ensured.ok) return ensured;
  const conversationId = ensured.conversationId;

  const messageBody = {
    client_message_id: payload.clientMessageId,
    text: payload.text,
  };
  if (payload.itemCard && (payload.itemCard.title || payload.itemCard.source_url)) {
    messageBody.item_card = {};
    if (payload.itemCard.title) messageBody.item_card.title = payload.itemCard.title.slice(0, 120);
    if (payload.itemCard.source_url) messageBody.item_card.source_url = payload.itemCard.source_url;
  }
  if (Array.isArray(payload.imageUrls) && payload.imageUrls.length > 0) {
    messageBody.image_urls = payload.imageUrls.slice(0, 4);
  }

  const posted = await apiRequest(`/api/v1/conversations/${conversationId}/messages`, {
    method: "POST",
    body: messageBody,
  });
  if (!posted.ok && posted.status !== 409) {
    if (posted.status === 404) {
      // Stale local mapping after DB reset; recreate once.
      const map = await getThreadMap();
      delete map[threadKey];
      await chrome.storage.local.set({ ba_thread_map: map });
      return handleInboundAndFetchCopilot(payload);
    }
    return posted;
  }

  const copilot = await apiRequest(`/api/v1/desk/conversations/${conversationId}/copilot`);
  if (!copilot.ok) return copilot;
  return { ok: true, conversationId, copilot: copilot.data };
}

function normalizeAllowedSellers(rawList) {
  if (!Array.isArray(rawList)) return [];
  const out = [];
  const seen = new Set();
  for (const item of rawList) {
    if (!item || typeof item !== "object") continue;
    const sellerId = String(item.sellerId ?? item.seller_id ?? "").trim();
    const sellerNick = String(item.sellerNick ?? item.seller_nick ?? "").trim();
    const key = sellerId || `nick:${sellerNick.toLowerCase()}`;
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push({ sellerId, sellerNick: sellerNick || sellerId });
  }
  return out;
}

function toBackendAllowedSellers(list) {
  return normalizeAllowedSellers(list)
    .filter((entry) => entry.sellerId)
    .map((entry) => ({ seller_id: entry.sellerId, seller_nick: entry.sellerNick || "" }));
}

async function syncAllowedSellersFromServer(serverSettings = null) {
  const settingsData = serverSettings || (await apiRequest("/api/v1/desk/settings"))?.data;
  if (!settingsData || !Array.isArray(settingsData.allowed_sellers)) {
    return loadConfig();
  }
  const normalized = normalizeAllowedSellers(settingsData.allowed_sellers);
  return saveConfig({ allowedSellers: normalized });
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  (async () => {
    switch (message?.type) {
      case "BA_GET_CONFIG": {
        sendResponse({ ok: true, config: await loadConfig() });
        return;
      }
      case "BA_SAVE_CONFIG": {
        const config = await saveConfig(message.payload || {});
        sendResponse({ ok: true, config });
        return;
      }
      case "BA_CHECK_AUTH": {
        const me = await apiRequest("/api/v1/auth/me");
        if (!me.ok) {
          sendResponse(me);
          return;
        }
        const settings = await apiRequest("/api/v1/desk/settings");
        if (settings.ok && settings.data) {
          await syncAllowedSellersFromServer(settings.data);
        }
        sendResponse({ ok: true, profile: me.data, settings: settings.ok ? settings.data : null });
        return;
      }
      case "BA_SYNC_ALLOWED_SELLERS": {
        const config = await syncAllowedSellersFromServer();
        sendResponse({ ok: true, config });
        return;
      }
      case "BA_LOGIN": {
        const result = await apiRequest("/api/v1/auth/login", {
          method: "POST",
          body: message.payload,
        });
        sendResponse(result);
        return;
      }
      case "BA_LOGOUT": {
        const result = await apiRequest("/api/v1/auth/logout", { method: "POST" });
        sendResponse(result);
        return;
      }
      case "BA_SET_OPERATION_MODE": {
        const { shopId, mode } = message.payload || {};
        const saved = await saveConfig({ operationMode: mode });
        if (shopId) {
          const remote = await apiRequest(`/api/v1/shops/${encodeURIComponent(shopId)}/copilot-mode`, {
            method: "PATCH",
            body: { mode },
          });
          sendResponse({ ok: remote.ok, config: saved, error: remote.error });
          return;
        }
        sendResponse({ ok: true, config: saved });
        return;
      }
      case "BA_SYNC_INBOUND": {
        sendResponse(await handleInboundAndFetchCopilot(message.payload || {}));
        return;
      }
      case "BA_FETCH_COPILOT": {
        const { threadKey } = message.payload || {};
        const map = await getThreadMap();
        const conversationId = map[threadKey];
        if (!conversationId) {
          sendResponse({ ok: true, conversationId: null, copilot: null });
          return;
        }
        const copilot = await apiRequest(`/api/v1/desk/conversations/${conversationId}/copilot`);
        sendResponse(copilot.ok ? { ok: true, conversationId, copilot: copilot.data } : copilot);
        return;
      }
      case "BA_ADOPT_SUGGESTION": {
        const { suggestionId, action, finalText } = message.payload || {};
        const body = { action: action || "adopted", send: false };
        if (finalText) body.final_text = finalText;
        sendResponse(await apiRequest(`/api/v1/desk/copilot/${suggestionId}/adopt`, { method: "POST", body }));
        return;
      }
      case "BA_PROMOTE_FAQ": {
        const { productId, question, aliases, answerText, expectedVersion } = message.payload || {};
        const body = { aliases, answer_text: answerText };
        if (question) body.question = question;
        if (expectedVersion) body.expected_version = expectedVersion;
        sendResponse(await apiRequest(`/api/v1/desk/products/${productId}/faqs/from-reply`, { method: "POST", body }));
        return;
      }
      case "BA_CAPTURE_PRODUCT": {
        const { title, sourceUrl, imageUrls, description } = message.payload || {};
        const publicImages = (imageUrls || []).filter((url) => /^https:\/\//i.test(url)).slice(0, 4);
        if (publicImages.length > 0) {
          const vision = await apiRequest("/api/v1/desk/products/vision-draft", {
            method: "POST",
            body: { title, source_url: sourceUrl, image_urls: publicImages },
            timeoutMs: 60000,
          });
          if (vision.ok) {
            sendResponse({ ok: true, mode: "vision", result: vision.data });
            return;
          }
          // Fall back cleanly if vision model is not configured (503) or failed.
          sendResponse({
            ok: false,
            status: vision.status,
            error: vision.error,
            fallbackDraft: { title, sourceUrl, description, imageUrls: publicImages },
          });
          return;
        }
        sendResponse({
          ok: false,
          status: 422,
          error: "当前页面未抓取到公开 HTTPS 商品图片，可前往工作台手动录入。",
          fallbackDraft: { title, sourceUrl, description, imageUrls: [] },
        });
        return;
      }
      case "BA_PUBLISH_PRODUCT": {
        sendResponse(await apiRequest("/api/v1/desk/products", { method: "POST", body: message.payload }));
        return;
      }
      case "BA_AUTO_BIND_SELLER":
      case "BA_ADD_ALLOWED_SELLER": {
        const { sellerId, sellerNick } = message.payload || {};
        const sid = sellerId ? String(sellerId).trim() : "";
        const snick = sellerNick ? String(sellerNick).trim() : "";
        if (!sid && !snick) {
          sendResponse({ ok: false, error: "未能识别卖家 ID 或昵称" });
          return;
        }
        const current = await loadConfig();
        const existing = normalizeAllowedSellers(current.allowedSellers);
        const dup = existing.some(
          (entry) => (sid && entry.sellerId === sid) || (!sid && snick && entry.sellerNick === snick),
        );
        let nextList = dup ? existing : [...existing, { sellerId: sid, sellerNick: snick || sid }];
        if (sid) {
          const remote = await apiRequest("/api/v1/desk/settings/sellers", {
            method: "POST",
            body: { seller_id: sid, seller_nick: snick },
          });
          if (remote.ok && Array.isArray(remote.data?.allowed_sellers)) {
            nextList = normalizeAllowedSellers(remote.data.allowed_sellers);
          }
        }
        const config = await saveConfig({ allowedSellers: nextList });
        sendResponse({ ok: true, config });
        return;
      }
      case "BA_REMOVE_ALLOWED_SELLER": {
        const { sellerId, sellerNick } = message.payload || {};
        const current = await loadConfig();
        const nextList = normalizeAllowedSellers(current.allowedSellers).filter(
          (entry) => !(entry.sellerId === (sellerId || "") && entry.sellerNick === (sellerNick || "")),
        );
        const backendList = toBackendAllowedSellers(nextList);
        const remote = await apiRequest("/api/v1/desk/settings/sellers", {
          method: "PUT",
          body: { sellers: backendList },
        });
        const finalList = remote.ok && Array.isArray(remote.data?.allowed_sellers)
          ? normalizeAllowedSellers(remote.data.allowed_sellers)
          : nextList;
        const config = await saveConfig({ allowedSellers: finalList });
        sendResponse({ ok: true, config });
        return;
      }
      case "BA_SAVE_DRAFT": {
        sendResponse(await apiRequest("/api/v1/desk/drafts", { method: "POST", body: message.payload }));
        return;
      }
      case "BA_LIST_DRAFTS": {
        const status = message.payload?.status;
        const query = status ? `?status=${encodeURIComponent(status)}` : "";
        sendResponse(await apiRequest(`/api/v1/desk/drafts${query}`));
        return;
      }
      case "BA_UPDATE_DRAFT": {
        const { draftId, body } = message.payload || {};
        sendResponse(await apiRequest(`/api/v1/desk/drafts/${encodeURIComponent(draftId)}`, { method: "PATCH", body }));
        return;
      }
      case "BA_DELETE_DRAFT": {
        const { draftId } = message.payload || {};
        sendResponse(await apiRequest(`/api/v1/desk/drafts/${encodeURIComponent(draftId)}`, { method: "DELETE" }));
        return;
      }
      case "BA_PROMOTE_DRAFT": {
        const { draftId, body } = message.payload || {};
        sendResponse(await apiRequest(`/api/v1/desk/drafts/${encodeURIComponent(draftId)}/promote`, { method: "POST", body }));
        return;
      }
      case "BA_FETCH_IMAGE_DATA_URL": {
        const rawUrl = String(message.payload?.url || "").trim();
        if (!/^https:\/\//i.test(rawUrl)) {
          sendResponse({ ok: false, error: "仅支持 HTTPS 图片链接" });
          return;
        }
        try {
          const resp = await fetch(rawUrl, { credentials: "omit", cache: "force-cache" });
          if (!resp.ok) {
            sendResponse({ ok: false, error: `图片拉取失败 HTTP ${resp.status}` });
            return;
          }
          const blob = await resp.blob();
          if (blob.size > 8 * 1024 * 1024) {
            sendResponse({ ok: false, error: "单张图片超过 8 MiB" });
            return;
          }
          const mimeType = blob.type && blob.type.startsWith("image/") ? blob.type : "image/jpeg";
          const bytes = new Uint8Array(await blob.arrayBuffer());
          let binary = "";
          const chunkSize = 0x8000;
          for (let i = 0; i < bytes.length; i += chunkSize) {
            binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
          }
          const dataUrl = `data:${mimeType};base64,${btoa(binary)}`;
          const ext = mimeType.includes("png") ? "png" : mimeType.includes("webp") ? "webp" : "jpg";
          sendResponse({ ok: true, dataUrl, mimeType, filename: `product_${Date.now()}.${ext}` });
        } catch (error) {
          sendResponse({ ok: false, error: `图片下载异常：${error?.message || "网络错误"}` });
        }
        return;
      }
      case "BA_OPEN_DESK": {
        const config = await loadConfig();
        await chrome.tabs.create({ url: `${config.apiBase}/desk` });
        sendResponse({ ok: true });
        return;
      }
      default:
        sendResponse({ ok: false, error: "Unknown message type" });
    }
  })();
  return true;
});
