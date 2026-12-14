export const DEFAULT_CONFIG = {
  apiBase: "http://127.0.0.1:8001",
  bearerToken: "",
  operationMode: "copilot", // "copilot" | "auto" | "shadow"
  autoAllowBargainPolicy: false,
  autoNightOnly: false,
  autoNightStartHour: 22,
  autoNightEndHour: 9,
  autoDelayMinMs: 2000,
  autoDelayMaxMs: 5000,
  buyerCooldownMs: 8000,
  debounceMs: 2000,
  allowedSellers: [], // [{ sellerId: string, sellerNick: string }]
  defaultMarkupMode: "none", // "none" | "ratio" | "add"
  defaultMarkupValue: "",
};

export async function loadConfig() {
  const stored = await chrome.storage.local.get("ba_config");
  const merged = { ...DEFAULT_CONFIG, ...(stored.ba_config || {}) };
  if (!Array.isArray(merged.allowedSellers)) merged.allowedSellers = [];
  return merged;
}

export async function saveConfig(partial) {
  const current = await loadConfig();
  const next = { ...current, ...partial };
  if (typeof next.apiBase === "string") {
    next.apiBase = next.apiBase.trim().replace(/\/+$/, "") || DEFAULT_CONFIG.apiBase;
  }
  if (!Array.isArray(next.allowedSellers)) {
    next.allowedSellers = [];
  }
  await chrome.storage.local.set({ ba_config: next });
  return next;
}
