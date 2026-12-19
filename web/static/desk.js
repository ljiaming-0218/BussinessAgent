"use strict";

const byId = (id) => document.getElementById(id);
const modeLabels = {auto: "自动", human: "人工", waiting_human: "待人工"};
const deliveryLabels = {pending: "待发送", dispatching: "发送中", sent: "已发送", failed: "发送失败", unknown: "结果未知", canceled: "已取消"};
const sourceLabels = {customer: "顾客", assistant: "自动客服", human: "人工客服"};
const reasonLabels = {human_takeover: "已暂停自动接待", shop_auto_reply_disabled: "店铺已关闭自动接待", expired: "发送任务已超时", dispatch_timeout: "渠道回执超时", channel_error: "渠道处理异常", catalog_version_changed: "商品资料已更新，请核对后回复"};
const time = new Intl.DateTimeFormat("zh-CN", {hour: "2-digit", minute: "2-digit"});
const dateTime = new Intl.DateTimeFormat("zh-CN", {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"});
const pageSize = 30;
const filters = [...document.querySelectorAll("[data-mode]")];
const deskViews = {overview: "运营总览", catalog: "商品知识库", inbox: "会话与日志", settings: "店铺设置"};

let token = "";
let session = 0;
let settings = null;
let mode = "";
let offset = 0;
let selectedId = null;
let selected = null;
let replyAttempt = null;
let actionBusy = false;
let polling = false;
let listRequest = 0;
let detailRequest = 0;
let policyBase = null;
let deskView = "overview";

function element(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = value;
    return node;
}

function badge(key, labels) {
    return element("span", `badge ${key}`, labels[key] || key);
}

function showStatus(id, message = "", error = false) {
    const node = byId(id);
    node.textContent = message;
    node.classList.toggle("error", error);
    if (id === "desk-alert") node.hidden = !message;
}

function errorText(error) {
    if (error.status === 404) return "演示坐席或所选会话不可用。";
    if (error.status === 409) return "接待状态已变化，请刷新后重试。";
    if (error.status === 422) return "请检查输入内容。";
    return "请求失败，请稍后重试。";
}

async function api(path, method = "GET", body, timeout = 8000) {
    const requestSession = session;
    const headers = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch(`/api/v1${path}`, {
        method, headers, credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(timeout),
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (requestSession !== session) throw new Error("Session changed");
    if (response.status === 401) logout("登录已过期，请重新登录。", {notifyServer: false});
    if (!response.ok) {
        const detail = (await response.json().catch(() => null))?.detail;
        throw Object.assign(new Error("Request failed"), {status: response.status, detail});
    }
    const result = await response.json();
    if (requestSession !== session) throw new Error("Session changed");
    return result;
}

function setPolicy(current) {
    policyBase = {version: current.policy_version ?? 0, text: current.return_policy ?? ""};
    byId("policy-text").value = policyBase.text;
    byId("policy-version").textContent = policyBase.version ? `版本 ${policyBase.version}` : "未配置";
    byId("load-policy").hidden = true;
}

function displayDeskView(view) {
    deskView = view;
    for (const name of Object.keys(deskViews)) byId(`${name}-view`).hidden = name !== view;
    for (const button of document.querySelectorAll(".desk-navigation [data-desk-view]")) {
        if (button.dataset.deskView === view) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
    }
    byId("desk-current-page").textContent = deskViews[view];
}

async function loadOverview() {
    const requestSession = session;
    byId("metric-auto-reply").textContent = settings.auto_reply ? "已开启" : "已关闭";
    try {
        const counts = await api("/desk/overview");
        byId("metric-conversations").textContent = counts.conversation_count;
        byId("metric-waiting").textContent = counts.waiting_count;
        byId("metric-products").textContent = counts.product_count;
    } catch (error) {
        if (requestSession === session && deskView === "overview") showStatus("desk-alert", errorText(error), true);
    }
}

for (const button of document.querySelectorAll("[data-desk-view]")) {
    button.addEventListener("click", () => {
        if (!settings) return;
        const view = button.dataset.deskView;
        displayDeskView(view);
        showStatus("desk-alert");
        if (view === "overview") void loadOverview();
        if (view === "catalog") void loadCatalog();
        if (view === "inbox") {
            if (button.hasAttribute("data-waiting-only")) filters.find((filter) => filter.dataset.mode === "waiting_human").click();
            else void refresh();
        }
    });
}

function logout(message = "", {notifyServer = false} = {}) {
    session += 1;
    token = "";
    settings = null;
    policyBase = null;
    if (notifyServer) {
        void fetch("/api/v1/auth/logout", {method: "POST", credentials: "same-origin", cache: "no-store"}).catch(() => {});
    }
    resetCatalog();
    mode = "";
    offset = 0;
    actionBusy = false;
    polling = false;
    for (const button of filters) button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    selectConversation(null);
    byId("workspace").hidden = true;
    byId("desk-rail").hidden = true;
    byId("desk-breadcrumb").hidden = true;
    byId("login-brand").hidden = false;
    for (const id of ["metric-products", "metric-conversations", "metric-waiting", "metric-auto-reply"]) byId(id).textContent = "—";
    byId("session").hidden = true;
    byId("login-panel").hidden = false;
    for (const id of ["conversation-list", "messages", "deliveries"]) byId(id).replaceChildren();
    delete byId("conversation-list").dataset.content;
    for (const id of ["shop-name", "staff-name", "customer-name", "conversation-id", "handoff-reason", "detail-agent"]) {
        const node = byId(id);
        if (node) node.textContent = "";
    }
    byId("policy-text").value = "";
    byId("policy-text").readOnly = false;
    byId("policy-version").textContent = "";
    for (const id of ["desk-alert", "policy-status", "toggle-status"]) showStatus(id);
    for (const id of ["login-button", "token-login-button", "save-policy", "auto-reply", "load-policy"]) {
        const node = byId(id);
        if (node) node.disabled = false;
    }
    showStatus("login-status", message, Boolean(message));
    const usernameInput = byId("staff-username");
    if (usernameInput) usernameInput.focus();
}

async function enterWorkspace(profile = null) {
    settings = await api("/desk/settings");
    byId("shop-name").textContent = settings.shop_id;
    const staffName = byId("staff-name");
    if (staffName) staffName.textContent = profile?.display_name || settings.agent_id;
    byId("auto-reply").checked = settings.auto_reply;
    renderAllowedSellers(settings.allowed_sellers || []);
    setPolicy(settings);
    byId("login-panel").hidden = true;
    byId("session").hidden = false;
    byId("desk-rail").hidden = false;
    byId("desk-breadcrumb").hidden = false;
    byId("login-brand").hidden = true;
    byId("workspace").hidden = false;
    displayDeskView("overview");
    byId("open-overview").focus();
    await loadOverview();
}

byId("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const username = byId("staff-username").value.trim();
    const password = byId("staff-password").value;
    const remember = byId("staff-remember").checked;
    if (!username || !password) return;
    const requestSession = ++session;
    token = "";
    byId("login-button").disabled = true;
    showStatus("login-status", "正在登录…");
    try {
        const response = await fetch("/api/v1/auth/login", {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({username, password, remember}),
        });
        if (requestSession !== session) return;
        if (!response.ok) {
            const detail = (await response.json().catch(() => null))?.detail;
            throw Object.assign(new Error("Login failed"), {status: response.status, detail});
        }
        const profile = await response.json();
        byId("staff-password").value = "";
        await enterWorkspace(profile);
    } catch (error) {
        if (requestSession === session) {
            showStatus("login-status", error.detail || "账号或密码不正确，请重试。", true);
        }
    } finally {
        if (requestSession === session) byId("login-button").disabled = false;
    }
});

const tokenLoginForm = byId("token-login-form");
if (tokenLoginForm) {
    tokenLoginForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        token = byId("staff-token").value.trim();
        if (!token) return;
        const requestSession = ++session;
        byId("staff-token").value = "";
        byId("token-login-button").disabled = true;
        showStatus("login-status", "正在校验令牌…");
        try {
            await enterWorkspace();
        } catch (error) {
            if (requestSession === session) logout(errorText(error));
        } finally {
            if (requestSession === session) byId("token-login-button").disabled = false;
        }
    });
}

byId("logout").addEventListener("click", () => logout("", {notifyServer: true}));

(async function restoreSession() {
    const requestSession = ++session;
    try {
        const response = await fetch("/api/v1/auth/me", {credentials: "same-origin", cache: "no-store"});
        if (requestSession !== session || !response.ok) return;
        const profile = await response.json();
        await enterWorkspace(profile);
    } catch {
        // Ignore network errors on initial silent session check.
    }
})();

function selectConversation(id) {
    if (id === selectedId) return;
    selectedId = id;
    selected = null;
    replyAttempt = null;
    byId("reply-text").value = "";
    showStatus("reply-status");
    byId("conversation-active").hidden = true;
    byId("conversation-empty").hidden = false;
    byId("conversation-empty").textContent = id ? "正在加载会话…" : "选择一个会话查看消息";
    byId("details").hidden = true;
    byId("details-empty").hidden = false;
    for (const button of byId("conversation-list").querySelectorAll("button")) {
        button.setAttribute("aria-current", String(button.dataset.conversationId === id));
    }
}

function renderList(data) {
    const list = byId("conversation-list");
    const content = JSON.stringify(data.items);
    if (list.dataset.content !== content) {
        const focusedId = document.activeElement?.dataset.conversationId;
        const rows = data.items.map((item) => {
            const entry = element("li");
            const button = element("button", "conversation-item");
            button.dataset.conversationId = item.conversation_id;
            button.setAttribute("aria-current", String(item.conversation_id === selectedId));
            button.append(element("span", "item-name", item.customer_id), badge(item.desk_mode, modeLabels),
                element("span", "preview", item.latest_text || "暂无消息"),
                element("span", "item-time", item.latest_at ? dateTime.format(new Date(item.latest_at)) : ""));
            entry.append(button);
            return entry;
        });
        list.replaceChildren(...rows);
        list.dataset.content = content;
        if (focusedId) rows.find((row) => row.firstElementChild.dataset.conversationId === focusedId)?.firstElementChild.focus();
    }
    byId("list-empty").hidden = data.items.length > 0;
    byId("pager").hidden = !offset && !data.has_more;
    byId("previous-page").disabled = offset === 0;
    byId("next-page").disabled = !data.has_more;
}

async function loadList() {
    const request = ++listRequest;
    const query = new URLSearchParams({limit: pageSize, offset});
    if (mode) query.set("mode", mode);
    const data = await api(`/desk/conversations?${query}`);
    if (request !== listRequest) return;
    renderList(data);
}

function canReply() {
    return selected?.reception_mode === "human" && selected.assigned_agent_id === settings?.agent_id;
}

function updateComposer() {
    const editable = canReply() && !actionBusy;
    byId("reply-text").disabled = !editable;
    byId("reply-text").placeholder = canReply() ? "输入回复内容" : "接管会话后可回复顾客";
    byId("send-reply").disabled = !editable || !byId("reply-text").value.trim();
    byId("reception-action").disabled = actionBusy;
}

function renderConversation(item, prior) {
    byId("conversation-active").hidden = false;
    byId("conversation-empty").hidden = true;
    byId("details").hidden = false;
    byId("details-empty").hidden = true;
    byId("customer-name").textContent = item.customer_id;
    byId("conversation-id").textContent = item.conversation_id;
    byId("conversation-mode").className = `badge ${item.desk_mode}`;
    byId("conversation-mode").textContent = modeLabels[item.desk_mode];
    byId("detail-mode").textContent = modeLabels[item.desk_mode];
    byId("detail-agent").textContent = item.assigned_agent_id || "待分配";
    byId("handoff").hidden = !item.handoff_reason;
    byId("handoff-reason").textContent = item.handoff_reason || "";
    byId("reception-action").hidden = item.reception_mode === "human" && !canReply();
    byId("reception-action").textContent = canReply() ? "恢复自动" : "接管";
    updateComposer();

    if (JSON.stringify(prior?.messages) !== JSON.stringify(item.messages)) {
        const transcript = byId("transcript");
        const nearBottom = transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 60;
        const messages = item.messages.map((message) => {
            const node = element("li", message.source === "customer" ? "message" : "message outbound");
            const meta = element("div", "message-meta");
            meta.append(element("span", "", sourceLabels[message.source]),
                element("time", "", time.format(new Date(message.created_at))));
            if (message.delivery_status) meta.append(badge(message.delivery_status, deliveryLabels));
            node.append(meta, element("p", "bubble", message.text));
            return node;
        });
        byId("messages").replaceChildren(...messages);
        byId("older-messages").hidden = !item.has_older_messages;
        byId("messages-empty").hidden = messages.length > 0;
        if (!prior || nearBottom) transcript.scrollTop = transcript.scrollHeight;
    }

    if (JSON.stringify(prior?.deliveries) !== JSON.stringify(item.deliveries)) {
        const records = item.deliveries.map((delivery) => {
            const node = element("li", "delivery");
            const meta = element("div", "delivery-meta");
            meta.append(element("span", "", delivery.purpose === "human_reply" ? "人工" : "自动"),
                badge(delivery.status, deliveryLabels),
                element("time", "subtle", time.format(new Date(delivery.finished_at || delivery.created_at))));
            node.append(meta, element("p", "delivery-text", delivery.text));
            if (delivery.evidence_ids?.length) {
                node.append(element("p", "subtle", `引用 ${delivery.evidence_ids.join("、")}`));
            }
            if (delivery.last_error) node.append(element("p", "subtle", reasonLabels[delivery.last_error] || delivery.last_error));
            return node;
        });
        byId("deliveries").replaceChildren(...records);
        byId("deliveries-empty").hidden = records.length > 0;
    }
}

async function loadDetail() {
    if (!selectedId) return;
    const id = selectedId;
    const request = ++detailRequest;
    const requestSession = session;
    try {
        const item = await api(`/desk/conversations/${id}`);
        if (selectedId !== id || request !== detailRequest) return;
        const prior = selected;
        selected = item;
        renderConversation(item, prior);
    } catch (error) {
        if (requestSession !== session || selectedId !== id || request !== detailRequest) return;
        if (error.status === 404) selectConversation(null);
        if (!selected) byId("conversation-empty").textContent = "无法加载会话，请刷新";
        throw error;
    }
}

async function refresh() {
    if (!settings || polling) return;
    const requestSession = session;
    polling = true;
    try {
        await Promise.all([loadList(), loadDetail()]);
        if (requestSession === session) showStatus("desk-alert");
    } catch (error) {
        if (requestSession === session) showStatus("desk-alert", errorText(error), true);
    } finally {
        if (requestSession === session) polling = false;
    }
}

async function loadListAfterNavigation() {
    const requestSession = session;
    try {
        await loadList();
    } catch (error) {
        if (requestSession === session) showStatus("desk-alert", errorText(error), true);
    }
}

byId("conversation-list").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-conversation-id]");
    if (!button || actionBusy) return;
    selectConversation(button.dataset.conversationId);
    const requestSession = session;
    try {
        await loadDetail();
        if (requestSession === session && window.matchMedia("(max-width: 560px)").matches) {
            byId("conversation-panel").scrollIntoView({block: "start"});
        }
    } catch (error) {
        if (requestSession === session) showStatus("desk-alert", errorText(error), true);
    }
});
for (const button of filters) button.addEventListener("click", () => {
    mode = button.dataset.mode;
    offset = 0;
    for (const filter of filters) filter.setAttribute("aria-pressed", String(filter === button));
    void loadListAfterNavigation();
});
byId("previous-page").addEventListener("click", () => {
    offset = Math.max(0, offset - pageSize);
    void loadListAfterNavigation();
});
byId("next-page").addEventListener("click", () => {
    offset += pageSize;
    void loadListAfterNavigation();
});
byId("refresh").addEventListener("click", async () => {
    const requestSession = session;
    await refresh();
    if (!settings || requestSession !== session) return;
    try {
        const current = await api("/desk/settings");
        if (!byId("auto-reply").disabled) {
            byId("auto-reply").checked = current.auto_reply;
            settings.auto_reply = current.auto_reply;
        }
        if (!byId("policy-text").readOnly && byId("policy-text").value === policyBase.text) setPolicy(current);
    } catch (error) {
        if (requestSession === session) showStatus("desk-alert", errorText(error), true);
    }
});
window.setInterval(() => {
    if (!document.hidden && !actionBusy && deskView === "inbox") void refresh();
}, 4000);

async function conversationAction(path, body, onSuccess) {
    if (!selected || actionBusy) return;
    const requestSession = session;
    actionBusy = true;
    updateComposer();
    showStatus("reply-status");
    try {
        await api(`/conversations/${selectedId}/${path}`, "POST", body);
        onSuccess();
    } catch (error) {
        if (requestSession === session) showStatus("reply-status", errorText(error), true);
    } finally {
        if (requestSession === session) {
            try {
                await Promise.all([loadDetail(), loadList()]);
            } catch (error) {
                if (requestSession === session) showStatus("desk-alert", errorText(error), true);
            } finally {
                if (requestSession === session) {
                    actionBusy = false;
                    updateComposer();
                }
            }
        }
    }
}

byId("reception-action").addEventListener("click", () => {
    if (canReply()) {
        void conversationAction("resume-auto", {reception_version: selected.reception_version},
            () => showStatus("reply-status", byId("auto-reply").checked ? "已恢复自动接待。" : "已交回会话，店铺自动接待仍关闭。"));
    } else {
        void conversationAction("takeover", undefined, () => showStatus("reply-status", "已接管，可以回复顾客。"));
    }
});
byId("reply-text").addEventListener("input", updateComposer);
byId("reply-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = byId("reply-text").value.trim();
    if (!canReply() || actionBusy || !text) return;
    if (replyAttempt?.text !== text || replyAttempt?.reception_version !== selected.reception_version) {
        const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
        replyAttempt = {client_message_id: id, text, reception_version: selected.reception_version};
    }
    void conversationAction("human-messages", replyAttempt, () => {
        replyAttempt = null;
        byId("reply-text").value = "";
        showStatus("reply-status", "已提交，发送结果见右侧记录。");
    });
});

byId("auto-reply").addEventListener("change", async (event) => {
    const control = event.currentTarget;
    const requestSession = session;
    control.disabled = true;
    showStatus("toggle-status", "正在保存…");
    try {
        const saved = await api(`/shops/${encodeURIComponent(settings.shop_id)}/auto-reply`, "PATCH", {enabled: control.checked});
        settings.auto_reply = saved.enabled;
        showStatus("toggle-status", saved.enabled ? "自动接待已开启。" : "自动接待已关闭。");
        await refresh();
    } catch (error) {
        if (requestSession === session) {
            control.checked = settings.auto_reply;
            showStatus("toggle-status", errorText(error), true);
        }
    } finally {
        if (requestSession === session) control.disabled = false;
    }
});

byId("policy-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = byId("policy-text");
    const draft = input.value.trim();
    if (!draft) return showStatus("policy-status", "请输入退货政策。", true);
    const requestSession = session;
    byId("save-policy").disabled = true;
    input.readOnly = true;
    showStatus("policy-status", "正在保存…");
    try {
        const saved = await api("/knowledge", "POST", {text: draft, expected_version: policyBase.version});
        setPolicy({return_policy: saved.text, policy_version: saved.version});
        showStatus("policy-status", `版本 ${saved.version} 已保存。`);
    } catch (error) {
        if (requestSession !== session) return;
        if (error.status === 409) {
            byId("load-policy").hidden = false;
            showStatus("policy-status", "政策已被更新。可先复制草稿，再载入当前版本。", true);
        } else {
            showStatus("policy-status", errorText(error), true);
        }
    } finally {
        if (requestSession === session) {
            byId("save-policy").disabled = false;
            input.readOnly = false;
        }
    }
});

byId("load-policy").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const requestSession = session;
    button.disabled = true;
    try {
        setPolicy(await api("/desk/settings"));
        showStatus("policy-status", "已载入当前版本。");
    } catch (error) {
        if (requestSession === session) showStatus("policy-status", errorText(error), true);
    } finally {
        if (requestSession === session) button.disabled = false;
    }
});

function renderAllowedSellers(sellers) {
    const container = byId("allowed-sellers-list");
    if (!container) return;
    container.replaceChildren();
    if (!sellers.length) {
        container.append(element("p", "subtle", "暂未绑定闲鱼号。在浏览器登录闲鱼并打开任意闲鱼页，插件会自动绑定。"));
        return;
    }
    for (const seller of sellers) {
        const chip = element("div", "seller-chip");
        const label = seller.seller_nick ? `${seller.seller_nick} (${seller.seller_id})` : seller.seller_id;
        chip.append(element("span", "", label));
        const removeBtn = element("button", "link-button danger-link", "移除");
        removeBtn.type = "button";
        removeBtn.addEventListener("click", async () => {
            const nextList = (settings?.allowed_sellers || []).filter((s) => s.seller_id !== seller.seller_id);
            removeBtn.disabled = true;
            try {
                const res = await api("/desk/settings/sellers", "PUT", {sellers: nextList});
                settings.allowed_sellers = res.allowed_sellers;
                renderAllowedSellers(settings.allowed_sellers);
                showStatus("seller-status", `已移除卖家 ${label}。`);
            } catch (error) {
                showStatus("seller-status", errorText(error), true);
                removeBtn.disabled = false;
            }
        });
        chip.append(removeBtn);
        container.append(chip);
    }
}

if (byId("add-seller-form")) {
    byId("add-seller-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        const sellerId = byId("seller-id-input").value.trim();
        const sellerNick = byId("seller-nick-input").value.trim();
        if (!sellerId) return;
        byId("add-seller-btn").disabled = true;
        try {
            const res = await api("/desk/settings/sellers", "POST", {seller_id: sellerId, seller_nick: sellerNick});
            settings.allowed_sellers = res.allowed_sellers;
            renderAllowedSellers(settings.allowed_sellers);
            byId("seller-id-input").value = "";
            byId("seller-nick-input").value = "";
            showStatus("seller-status", "已绑定本店卖家。");
        } catch (error) {
            showStatus("seller-status", errorText(error), true);
        } finally {
            byId("add-seller-btn").disabled = false;
        }
    });
}
