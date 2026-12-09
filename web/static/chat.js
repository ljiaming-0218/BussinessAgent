(() => {
  const conversationIdEl = document.getElementById("conversation-id");
  const messageListEl = document.getElementById("message-list");
  const chatForm = document.getElementById("chat-form");
  const messageInput = document.getElementById("message-input");
  const sendBtn = document.getElementById("send-btn");
  const newChatBtn = document.getElementById("new-chat-btn");
  const statusBarEl = document.getElementById("status-bar");

  const widgetOrigins = JSON.parse(document.body.dataset.widgetOrigins || "[]");
  const isWidget = widgetOrigins.length > 0;
  const emptyText = isWidget ? "你好，有什么可以帮你？" : "发送「大号多大」测试自动回复闭环";
  let session = null;
  let pollTimer = null;
  let pendingSubmission = null;
  let fallbackCounter = 0;
  let messageRequest = 0;
  let lastMessages = "";

  function generateClientMessageId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    fallbackCounter += 1;
    return `client-${Date.now()}-${fallbackCounter}`;
  }

  function setStatus(text) {
    statusBarEl.textContent = text;
  }

  function renderMessages(items) {
    messageListEl.innerHTML = "";
    if (!items || items.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = emptyText;
      messageListEl.appendChild(empty);
      return;
    }

    for (const item of items) {
      const row = document.createElement("div");
      row.className = `msg-row ${item.direction}`;

      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.textContent = item.text;

      const info = document.createElement("div");
      info.className = "msg-info";
      const roleLabel = item.source === "customer" ? "顾客" : item.source === "human" ? "人工坐席" : "客服机器人";
      const statusLabel = item.delivery_status ? ` · ${item.delivery_status}` : "";
      info.textContent = `${roleLabel}${statusLabel}`;

      row.appendChild(bubble);
      row.appendChild(info);
      messageListEl.appendChild(row);
    }

    messageListEl.scrollTop = messageListEl.scrollHeight;
  }

  function requestWidgetSession() {
    if (window.parent === window) throw new Error("请从商家网站打开在线客服。");
    return new Promise((resolve, reject) => {
      const requestId = generateClientMessageId();
      const timer = setTimeout(() => finish(null, "连接商家页面超时，请重试。"), 10000);
      function finish(result, error) {
        clearTimeout(timer);
        window.removeEventListener("message", receive);
        if (error) reject(new Error(error));
        else resolve(result);
      }
      function receive(event) {
        if (event.source !== window.parent || !widgetOrigins.includes(event.origin)) return;
        const data = event.data;
        if (data?.type !== "bussiness-agent:session-result" || data.requestId !== requestId) return;
        const result = data.session;
        if (result && /^[0-9a-f-]{36}$/i.test(result.conversation_id || "") &&
            /^[A-Za-z0-9_-]{43}$/.test(result.session_token || "")) {
          finish(result);
        } else {
          finish(null, typeof data.error === "string" ? data.error : "在线客服会话创建失败。");
        }
      }
      window.addEventListener("message", receive);
      for (const origin of widgetOrigins) {
        window.parent.postMessage({type: "bussiness-agent:session-request", requestId}, origin);
      }
    });
  }

  async function createDemoSession() {
    const orderScenario = new URLSearchParams(window.location.search).get("order_scenario");
    const request = {method: "POST"};
    if (orderScenario === "multiple") {
      request.headers = {"Content-Type": "application/json"};
      request.body = JSON.stringify({order_scenario: "multiple"});
    }
    const response = await fetch("/api/v1/demo/conversations", request);
    if (!response.ok) throw new Error("创建会话失败，请重试。");
    return response.json();
  }

  function messageUrl(currentSession) {
    return `/api/v1/conversations/${currentSession.conversation_id}/messages`;
  }

  function messageHeaders(currentSession) {
    return currentSession.session_token ? {Authorization: `Bearer ${currentSession.session_token}`} : {};
  }

  function expireSession(currentSession, response) {
    if (!currentSession.session_token || ![401, 404].includes(response.status) || session !== currentSession) return false;
    session = null;
    pendingSubmission = null;
    clearTimeout(pollTimer);
    sendBtn.disabled = true;
    setStatus("会话已失效，请新建会话。");
    return true;
  }

  async function fetchMessages(currentSession) {
    const request = ++messageRequest;
    const response = await fetch(messageUrl(currentSession), {
      headers: messageHeaders(currentSession), cache: "no-store", signal: AbortSignal.timeout(8000),
    });
    if (session !== currentSession || request !== messageRequest) return;
    if (expireSession(currentSession, response)) return;
    if (!response.ok) {
      throw new Error(`查询消息失败 (${response.status})`);
    }
    const data = await response.json();
    if (session !== currentSession || request !== messageRequest) return;
    const content = JSON.stringify(data.items);
    if (content !== lastMessages) {
      renderMessages(data.items);
      lastMessages = content;
    }
  }

  function schedulePoll(currentSession) {
    if (session !== currentSession) return;
    pollTimer = setTimeout(async () => {
      try {
        await fetchMessages(currentSession);
      } catch (error) {
        if (session === currentSession) setStatus(error.message);
      } finally {
        schedulePoll(currentSession);
      }
    }, 1500);
  }

  async function initConversation() {
    if (newChatBtn.disabled) return;
    clearTimeout(pollTimer);
    session = null;
    pendingSubmission = null;
    lastMessages = "";
    renderMessages([]);
    setStatus("正在创建会话...");
    conversationIdEl.textContent = "初始化中...";
    newChatBtn.disabled = true;
    sendBtn.disabled = true;
    try {
      const currentSession = isWidget ? await requestWidgetSession() : await createDemoSession();
      session = currentSession;
      conversationIdEl.textContent = currentSession.conversation_id;
      setStatus("会话已就绪");
      await fetchMessages(currentSession);
    } catch (error) {
      setStatus(error.message);
    } finally {
      newChatBtn.disabled = false;
      if (session) {
        sendBtn.disabled = false;
        schedulePoll(session);
      }
    }
  }

  async function sendMessage() {
    if (!session || sendBtn.disabled) return;
    const currentSession = session;

    const text = messageInput.value.trim();
    if (!text) {
      setStatus("请输入消息内容");
      return;
    }

    if (!pendingSubmission || pendingSubmission.text !== text) {
      pendingSubmission = {
        client_message_id: generateClientMessageId(),
        text,
      };
    }

    sendBtn.disabled = true;
    newChatBtn.disabled = true;
    setStatus("正在发送...");

    try {
      const response = await fetch(messageUrl(currentSession), {
        method: "POST",
        headers: {"Content-Type": "application/json", ...messageHeaders(currentSession)},
        body: JSON.stringify(pendingSubmission),
        signal: AbortSignal.timeout(8000),
      });
      if (session !== currentSession || expireSession(currentSession, response)) return;
      if (!response.ok) {
        const errorBody = await response.json().catch(() => ({}));
        throw new Error(errorBody.detail || `发送失败 (${response.status})`);
      }

      pendingSubmission = null;
      messageInput.value = "";
      setStatus("已发送");
      await fetchMessages(currentSession);
    } catch (err) {
      if (session === currentSession) setStatus(pendingSubmission ? `${err.message}（可点击发送重试）` : err.message);
    } finally {
      newChatBtn.disabled = false;
      if (session === currentSession) {
        sendBtn.disabled = false;
        messageInput.focus();
      }
    }
  }

  if (isWidget) {
    // The sandbox stops form submission before the submit event is dispatched.
    sendBtn.addEventListener("click", sendMessage);
    messageInput.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      sendBtn.click();
    });
  } else {
    chatForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void sendMessage();
    });
  }
  newChatBtn.addEventListener("click", initConversation);

  for (const chip of document.querySelectorAll(".chip[data-text]")) {
    chip.addEventListener("click", () => {
      messageInput.value = chip.getAttribute("data-text") || "";
      messageInput.focus();
    });
  }

  initConversation();
})();
