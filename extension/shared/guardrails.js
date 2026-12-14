(function attachGuardrails(globalScope) {
  "use strict";

  // Hard-block rules for Xianyu anti-ban compliance (off-platform引流, contact info, unverified promises).
  const BLOCKED_PATTERNS = [
    { code: "off_platform_wechat", label: "疑似引导添加微信", regex: /(?:加|扫|发|留)?\s*(?:微信|微信号|v信|vx|wx|威信|卫星号|企微|绿泡泡)/i },
    { code: "off_platform_qq", label: "疑似引导添加QQ", regex: /(?:加|发|留)?\s*(?:qq|扣扣|企鹅号)\s*[:：]?\s*[0-9]{5,}/i },
    { code: "phone_number", label: "包含疑似手机号", regex: /(?<!\d)1[3-9]\d{9}(?!\d)/ },
    { code: "external_trade", label: "疑似引导站外交易", regex: /(?:私下转账|支付宝直接转|微信转账|扫码付款|线下交易|跳出平台|别在闲鱼拍)/i },
    { code: "external_link", label: "包含外部链接", regex: /https?:\/\/(?!(?:www\.)?goofish\.com|2\.taobao\.com)/i },
    { code: "unverified_refund_promise", label: "包含高危赔付承诺", regex: /(?:直接全额退款不用退货|双倍赔偿|赔付\d+元|立刻给你退\d+元)/i },
  ];

  const AUTO_SAFE_TAGS = new Set(["pre_sale_auto_safe"]);

  function checkOutboundSafety(text) {
    const content = String(text || "").trim();
    if (!content) {
      return { ok: false, code: "empty_text", reason: "回复内容为空" };
    }
    if (content.length > 1000) {
      return { ok: false, code: "text_too_long", reason: "回复长度超过安全上限" };
    }
    for (const rule of BLOCKED_PATTERNS) {
      if (rule.regex.test(content)) {
        return { ok: false, code: rule.code, reason: `已拦截：${rule.label}` };
      }
    }
    return { ok: true, code: null, reason: null };
  }

  function isWithinNightWindow(date, startHour, endHour) {
    const hour = date.getHours();
    if (startHour === endHour) return true;
    if (startHour < endHour) {
      return hour >= startHour && hour < endHour;
    }
    return hour >= startHour || hour < endHour;
  }

  function evaluateAutoSend({
    config,
    suggestion,
    now = new Date(),
    lastHumanActivityAt = 0,
    lastAutoSentAt = 0,
    humanPauseWindowMs = 15000,
  }) {
    if (!config || config.operationMode !== "auto") {
      return { allowed: false, reason: "当前非 Auto 自动托管模式" };
    }
    if (!suggestion || suggestion.action === "handoff" || suggestion.safety_blocked) {
      return { allowed: false, reason: "该建议已标记为人工处理或安全拦截" };
    }
    const allowedTags = new Set(AUTO_SAFE_TAGS);
    if (config.autoAllowBargainPolicy) {
      allowedTags.add("bargain_policy");
    }
    if (!allowedTags.has(suggestion.triage_tag)) {
      return { allowed: false, reason: `分流类型 ${suggestion.triage_tag} 需人工确认` };
    }
    if (config.autoNightOnly && !isWithinNightWindow(now, config.autoNightStartHour ?? 22, config.autoNightEndHour ?? 9)) {
      return { allowed: false, reason: "当前不在夜间自动托管时段内" };
    }
    const nowMs = now.getTime();
    if (lastHumanActivityAt && nowMs - lastHumanActivityAt < humanPauseWindowMs) {
      return { allowed: false, reason: "检测到人工正在输入或刚回复，已自动暂停托管" };
    }
    const cooldownMs = Math.max(2000, Number(config.buyerCooldownMs ?? 8000));
    if (lastAutoSentAt && nowMs - lastAutoSentAt < cooldownMs) {
      return { allowed: false, reason: "同买家冷却中，避免高频连续回复" };
    }
    const safety = checkOutboundSafety(suggestion.draft_text);
    if (!safety.ok) {
      return { allowed: false, reason: safety.reason, code: safety.code };
    }
    return { allowed: true, reason: null };
  }

  function computeHumanDelayMs(config, randomFn = Math.random) {
    const minMs = Math.max(1500, Number(config?.autoDelayMinMs ?? 2000));
    const maxMs = Math.max(minMs, Number(config?.autoDelayMaxMs ?? 5000));
    return Math.round(minMs + randomFn() * (maxMs - minMs));
  }

  const api = {
    BLOCKED_PATTERNS,
    checkOutboundSafety,
    isWithinNightWindow,
    evaluateAutoSend,
    computeHumanDelayMs,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    globalScope.BussinessAgentGuardrails = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : self);
