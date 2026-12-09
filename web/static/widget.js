(() => {
  const script = document.currentScript;
  const mount = document.getElementById(script.dataset.target || "shop-chat");
  const siteKey = script.dataset.siteKey;
  if (!mount || !siteKey) return;

  const assertion = script.dataset.customerAssertion;
  delete script.dataset.customerAssertion;
  const widgetOrigin = new URL(script.src).origin;
  const frameUrl = new URL("/widget/chat", widgetOrigin);
  frameUrl.searchParams.set("site_key", siteKey);
  const sessionsUrl = new URL("/api/v1/widget/sessions", widgetOrigin);
  sessionsUrl.searchParams.set("site_key", siteKey);

  const frame = document.createElement("iframe");
  frame.title = "在线客服";
  frame.referrerPolicy = "no-referrer";
  frame.setAttribute("sandbox", "allow-scripts allow-same-origin");
  frame.style.cssText = "display:block;width:100%;height:min(560px,80vh);border:0";

  let creating = false;
  window.addEventListener("message", async (event) => {
    if (event.origin !== widgetOrigin || event.source !== frame.contentWindow) return;
    const message = event.data;
    if (message?.type !== "bussiness-agent:session-request" || typeof message.requestId !== "string" || creating) return;

    creating = true;
    const reply = {type: "bussiness-agent:session-result", requestId: message.requestId};
    try {
      const response = await fetch(sessionsUrl, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        credentials: "omit",
        cache: "no-store",
        signal: AbortSignal.timeout(8000),
        body: JSON.stringify(assertion ? {customer_assertion: assertion} : {}),
      });
      if (response.ok) reply.session = await response.json();
      else if (response.status === 401) reply.error = "顾客身份验证已失效，请刷新商家页面。";
      else reply.error = "在线客服暂时无法创建会话。";
    } catch {
      reply.error = "在线客服连接失败，请稍后重试。";
    } finally {
      creating = false;
      frame.contentWindow?.postMessage(reply, widgetOrigin);
    }
  });

  frame.src = frameUrl.href;
  mount.replaceChildren(frame);
})();
