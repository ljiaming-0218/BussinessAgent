(() => {
  "use strict";

  if (window.__baNetworkHookInstalled) return;
  window.__baNetworkHookInstalled = true;

  const MAX_BUFFER_SIZE = 40;
  const recentEvents = [];

  function postPayload(kind, url, data) {
    try {
      window.postMessage(
        { source: "ba-xianyu-net", kind, url: String(url || ""), data },
        window.location.origin,
      );
    } catch {
      // Never interfere with host page execution.
    }
  }

  function emit(kind, url, data) {
    const entry = { kind, url: String(url || ""), data };
    recentEvents.push(entry);
    if (recentEvents.length > MAX_BUFFER_SIZE) {
      recentEvents.shift();
    }
    postPayload(entry.kind, entry.url, entry.data);
  }

  // Allow content scripts mounted at document_idle to replay earlier responses (e.g. mtop.taobao.idle.pc.detail).
  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin) return;
    if (event.data?.source !== "ba-xianyu-net-control" || event.data?.action !== "replay") return;
    for (const entry of recentEvents) {
      postPayload(entry.kind, entry.url, entry.data);
    }
    try {
      if (window.__INIT_DATA && typeof window.__INIT_DATA === "object") {
        postPayload("ssr", window.location.href, { __baSsrType: "1688_init_data", payload: window.__INIT_DATA });
      }
    } catch {
      // Ignore inaccessible host globals.
    }
  });

  function looksRelevant(url) {
    const text = String(url || "").toLowerCase();
    return (
      text.includes("mtop") ||
      text.includes("im") ||
      text.includes("message") ||
      text.includes("chat") ||
      text.includes("session") ||
      text.includes("item") ||
      text.includes("detail") ||
      text.includes("offer") ||
      text.includes("pcdetail") ||
      text.includes("1688") ||
      text.includes("taobao") ||
      text.includes("tmall") ||
      text.includes("goofish")
    );
  }

  function safeParseJson(text) {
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

  function wrapJsonpCallbackIfPresent(scriptUrl) {
    try {
      if (!looksRelevant(scriptUrl)) return;
      const parsedUrl = new URL(scriptUrl, window.location.href);
      const cbName = parsedUrl.searchParams.get("callback") || parsedUrl.searchParams.get("jsonp");
      if (!cbName || !/^[\w$]+$/.test(cbName)) return;
      const original = window[cbName];
      if (typeof original !== "function" || original.__baWrapped) return;
      const wrapped = function baJsonpWrapper(payload) {
        try {
          if (payload && typeof payload === "object") {
            emit("jsonp", scriptUrl, payload);
          }
        } catch {
          // Never interfere with host callback.
        }
        return original.apply(this, arguments);
      };
      wrapped.__baWrapped = true;
      window[cbName] = wrapped;
    } catch {
      // Ignore invalid URLs or non-configurable properties.
    }
  }

  // 1. Hook window.fetch
  const origFetch = window.fetch;
  if (typeof origFetch === "function") {
    window.fetch = async function wrappedFetch(input, init) {
      const response = await origFetch.apply(this, arguments);
      try {
        const url = typeof input === "string" ? input : input?.url || "";
        if (looksRelevant(url)) {
          const clone = response.clone();
          clone
            .text()
            .then((body) => {
              const parsed = safeParseJson(body);
              if (parsed) emit("fetch", url, parsed);
            })
            .catch(() => {});
        }
      } catch {
        // Ignore hook failures.
      }
      return response;
    };
  }

  // 2. Hook XMLHttpRequest
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function wrappedOpen(method, url) {
    this.__baUrl = url;
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function wrappedSend() {
    this.addEventListener("load", () => {
      try {
        if (!looksRelevant(this.__baUrl)) return;
        let parsed = null;
        if (this.responseType === "json" && this.response && typeof this.response === "object") {
          parsed = this.response;
        } else if (this.responseType === "" || this.responseType === "text") {
          parsed = safeParseJson(this.responseText);
        }
        if (parsed) emit("xhr", this.__baUrl, parsed);
      } catch {
        // Ignore hook failures.
      }
    });
    return origSend.apply(this, arguments);
  };

  // 3. Hook JSONP <script> injection for MTOP endpoints
  for (const methodName of ["appendChild", "insertBefore"]) {
    const origMethod = Node.prototype[methodName];
    if (typeof origMethod !== "function") continue;
    Node.prototype[methodName] = function wrappedDomInsert(node) {
      try {
        if (node && node.tagName === "SCRIPT" && node.src) {
          wrapJsonpCallbackIfPresent(node.src);
        }
      } catch {
        // Never interfere with DOM insertion.
      }
      return origMethod.apply(this, arguments);
    };
  }

  // 4. Hook WebSocket
  const OrigWebSocket = window.WebSocket;
  if (typeof OrigWebSocket === "function") {
    window.WebSocket = function WrappedWebSocket(url, protocols) {
      const ws = protocols !== undefined ? new OrigWebSocket(url, protocols) : new OrigWebSocket(url);
      ws.addEventListener("message", (event) => {
        try {
          if (typeof event.data === "string") {
            const parsed = safeParseJson(event.data);
            if (parsed) emit("ws", url, parsed);
          }
        } catch {
          // Ignore binary/non-JSON frames.
        }
      });
      return ws;
    };
    window.WebSocket.prototype = OrigWebSocket.prototype;
    Object.assign(window.WebSocket, OrigWebSocket);
  }
})();
