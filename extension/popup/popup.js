const byId = (id) => document.getElementById(id);
let currentShopId = null;

function send(type, payload) {
  return chrome.runtime.sendMessage({ type, payload });
}

function setFeedback(id, text, isError = false) {
  const el = byId(id);
  el.textContent = text || "";
  el.classList.toggle("error", isError);
}

async function refreshStatus() {
  const { config } = await send("BA_GET_CONFIG");
  byId("api-base").value = config.apiBase;
  byId("bearer-token").value = config.bearerToken || "";
  const modeRadio = document.querySelector(`input[name="mode"][value="${config.operationMode}"]`);
  if (modeRadio) modeRadio.checked = true;
  byId("auto-night-only").checked = Boolean(config.autoNightOnly);
  byId("auto-allow-bargain").checked = Boolean(config.autoAllowBargainPolicy);
  renderAllowedSellers(config.allowedSellers || []);

  const auth = await send("BA_CHECK_AUTH");
  if (auth.ok) {
    currentShopId = auth.profile.shop_id;
    byId("conn-status").textContent = "已连接本地服务";
    byId("staff-name").textContent = auth.profile.display_name || auth.profile.username;
    byId("shop-id").textContent = `当前店铺 · ${auth.profile.shop_id}`;
    byId("auth-logged-out").hidden = true;
    byId("auth-logged-in").hidden = false;
  } else {
    currentShopId = null;
    byId("conn-status").textContent = auth.status === 401 ? "服务在线（未登录）" : (auth.error || "服务未连接");
    byId("auth-logged-out").hidden = false;
    byId("auth-logged-in").hidden = true;
  }
}

byId("save-base").addEventListener("click", async () => {
  await send("BA_SAVE_CONFIG", { apiBase: byId("api-base").value });
  await refreshStatus();
});

byId("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  setFeedback("auth-feedback", "正在登录…");
  const result = await send("BA_LOGIN", {
    username: byId("username").value.trim(),
    password: byId("password").value,
    remember: true,
  });
  if (result.ok) {
    byId("password").value = "";
    setFeedback("auth-feedback", "");
    await refreshStatus();
  } else {
    setFeedback("auth-feedback", result.error || "登录失败", true);
  }
});

byId("save-token").addEventListener("click", async () => {
  await send("BA_SAVE_CONFIG", { bearerToken: byId("bearer-token").value.trim() });
  await refreshStatus();
});

byId("logout-btn").addEventListener("click", async () => {
  await send("BA_LOGOUT");
  await send("BA_SAVE_CONFIG", { bearerToken: "" });
  await refreshStatus();
});

for (const radio of document.querySelectorAll('input[name="mode"]')) {
  radio.addEventListener("change", async (event) => {
    const mode = event.target.value;
    const res = await send("BA_SET_OPERATION_MODE", { shopId: currentShopId, mode });
    setFeedback("mode-feedback", res.ok ? `已切换为 ${mode} 模式` : (res.error || "切换失败"), !res.ok);
  });
}

byId("auto-night-only").addEventListener("change", async (event) => {
  await send("BA_SAVE_CONFIG", { autoNightOnly: event.target.checked });
  setFeedback("mode-feedback", "已更新夜间托管策略");
});

byId("auto-allow-bargain").addEventListener("change", async (event) => {
  await send("BA_SAVE_CONFIG", { autoAllowBargainPolicy: event.target.checked });
  setFeedback("mode-feedback", "已更新议价托管策略");
});

byId("open-desk").addEventListener("click", () => {
  void send("BA_OPEN_DESK");
});

function renderAllowedSellers(sellers) {
  const container = byId("seller-list");
  if (!container) return;
  container.replaceChildren();
  if (!sellers.length) {
    const empty = document.createElement("div");
    empty.className = "muted";
    empty.textContent = "尚未绑定本店卖家。打开自己家的闲鱼商品页，在抓取面板点「设为本店卖家」即可。";
    container.appendChild(empty);
    return;
  }
  for (const seller of sellers) {
    const row = document.createElement("div");
    row.className = "row between";
    const label = document.createElement("span");
    label.textContent = seller.sellerNick && seller.sellerNick !== seller.sellerId
      ? `${seller.sellerNick} (${seller.sellerId || "昵称匹配"})`
      : (seller.sellerId || seller.sellerNick);
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "link-btn";
    removeBtn.textContent = "移除";
    removeBtn.addEventListener("click", async () => {
      await send("BA_REMOVE_ALLOWED_SELLER", seller);
      await refreshStatus();
    });
    row.append(label, removeBtn);
    container.appendChild(row);
  }
}

void refreshStatus();
