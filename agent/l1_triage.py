from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Literal

from memory.context import requests_human
from schemas.catalog import CatalogProduct


TriageTag = Literal[
    "pre_sale_auto_safe",
    "bargain_policy",
    "bargain_handoff",
    "order_or_address",
    "after_sale_damage",
    "emotion_escalation",
    "knowledge_gap",
    "safety_blocked",
    "human_requested",
]
TriagePriority = Literal["normal", "high", "urgent"]

_OFF_PLATFORM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("off_platform_wechat", re.compile(r"(?:加\s*(?:我\s*)?(?:微|v|wx|威信)|微信(?:号|聊|联系|转账)|vx\s*[:：]?\s*[a-z0-9_-]{4,}|wx\s*[:：]?\s*[a-z0-9_-]{4,})", re.IGNORECASE)),
    ("off_platform_qq", re.compile(r"(?:(?:加|联系)\s*(?:qq|扣扣)|qq\s*(?:号)?\s*[:：]?\s*[1-9][0-9]{4,11})", re.IGNORECASE)),
    ("off_platform_phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("off_platform_payment", re.compile(r"(?:线下交易|私下转账|支付宝转账|微信发红包|扫(?:码)?付款)")),
    ("off_platform_link", re.compile(r"https?://[^\s]+", re.IGNORECASE)),
)

_UNVERIFIED_PROMISE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("unverified_compensation", re.compile(r"(?:赔(?:付|偿|你)?|补偿(?:你)?)\s*\d+(?:\.\d+)?\s*(?:元|块|毛)")),
    ("unverified_refund_promise", re.compile(r"(?:直接全额退款|仅退款不用退货|无条件(?:全额)?退款|免费补发一个新的)")),
)

_EMOTION_TERMS = (
    "投诉", "举报", "小法庭", "平台介入", "客服介入", "差评", "骗子", "假货",
    "太垃圾", "垃圾东西", "气死了", "什么破", "工商", "12315", "消协", "维权",
)
_DAMAGE_TERMS = (
    "破损", "碎了", "裂了", "裂纹", "摔坏", "压坏", "少件", "漏发", "缺件",
    "发错", "发错了", "坏了", "质量问题", "有瑕疵", "变形了", "漏水", "磕碰",
)
_ADDRESS_OR_ORDER_CHANGE_TERMS = ("改地址", "修改地址", "换地址", "取消订单", "退单", "拦截快递")
_BARGAIN_TERMS = (
    "便宜点", "便宜些", "能便宜", "少点", "能少", "小刀", "大刀", "砍价", "议价",
    "最低多少", "底价", "抹零", "优惠点", "包邮价", "出吗", "行不行", "割爱",
)
_ASK_FLOOR_TERMS = ("最低多少", "底价", "最低价", "最少多少")

_DIMENSION_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:cm|厘米|公分)", re.IGNORECASE)
_PRICE_OFFER_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*(?:元|块|米|包邮|出吗|行吗|可以吗|行不行)")
_QUANTITY_RE = re.compile(r"(?:买|拍|要|来)\s*(\d+|[两二三四五六七八九十])\s*(?:个|件|套|组|箱)")
_REGIONS = ("新疆", "西藏", "青海", "宁夏", "甘肃", "内蒙古", "内蒙", "海南", "香港", "澳门", "台湾")
_CN_NUM = {"两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


@dataclass(frozen=True)
class SafetyCheckResult:
    blocked: bool
    category: str | None = None
    reason: str | None = None
    matched_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class TriageDecision:
    triage_tag: TriageTag
    priority: TriagePriority
    requires_handoff: bool
    summary: str
    handoff_reason: str | None = None
    draft_text: str | None = None
    image_summary: str | None = None
    evidence_ids: tuple[str, ...] = ()


def check_outbound_safety(text: str) -> SafetyCheckResult:
    """Deterministic outbound filter blocking off-platform solicitation and unverified promises."""
    if not text:
        return SafetyCheckResult(blocked=False)
    for category, pattern in _OFF_PLATFORM_PATTERNS:
        match = pattern.search(text)
        if match:
            return SafetyCheckResult(
                blocked=True,
                category=category,
                reason="出站内容命中站外引流或联系方式红线，已自动拦截并转人工处理",
                matched_terms=(match.group(0),),
            )
    for category, pattern in _UNVERIFIED_PROMISE_PATTERNS:
        match = pattern.search(text)
        if match:
            return SafetyCheckResult(
                blocked=True,
                category=category,
                reason="出站内容包含未经资料证实的赔付或退款承诺，已自动拦截并转人工处理",
                matched_terms=(match.group(0),),
            )
    return SafetyCheckResult(blocked=False)


def extract_buyer_slots(text: str) -> dict[str, str]:
    """Extract explicit buyer constraints (dimensions, region, price offer, quantity) for context."""
    slots: dict[str, str] = {}
    dims = _DIMENSION_RE.findall(text)
    if dims:
        slots["dimension_cm"] = ",".join(dict.fromkeys(dims[:3]))
    for region in _REGIONS:
        if region in text:
            slots["region"] = "内蒙古" if region == "内蒙" else region
            break
    price_match = _PRICE_OFFER_RE.search(text)
    if price_match and any(term in text for term in (*_BARGAIN_TERMS, "包邮", "出吗", "块", "元")):
        slots["offered_price_yuan"] = price_match.group(1)
    qty_match = _QUANTITY_RE.search(text)
    if qty_match:
        raw_qty = qty_match.group(1)
        slots["quantity"] = str(_CN_NUM.get(raw_qty, raw_qty))
    return slots


def _parse_offered_price_fen(text: str) -> int | None:
    match = _PRICE_OFFER_RE.search(text)
    if not match:
        return None
    try:
        yuan = float(match.group(1))
    except ValueError:
        return None
    if yuan <= 0 or yuan > 1000000:
        return None
    return round(yuan * 100)


def _format_fen(fen: int) -> str:
    yuan, cents = divmod(fen, 100)
    return f"{yuan}元" if cents == 0 else f"{yuan}.{cents:02d}".rstrip("0") + "元"


def triage_inbound_message(
    text: str,
    *,
    products: Sequence[CatalogProduct] = (),
    image_summary: str | None = None,
) -> TriageDecision | None:
    """L1 deterministic triage for escalation, damage/after-sale, bargain floors, and handoff cards."""
    cleaned = text.strip()
    primary = products[0] if products else None
    product_label = f"（关联商品：{primary.title}）" if primary else ""

    if any(term in cleaned for term in _EMOTION_TERMS):
        img_note = f"；买家图片摘要：{image_summary}" if image_summary else ""
        return TriageDecision(
            triage_tag="emotion_escalation",
            priority="urgent",
            requires_handoff=True,
            summary=f"买家情绪升级/投诉风险{product_label}{img_note}，原话：{cleaned[:120]}",
            handoff_reason="检测到买家情绪升级或投诉/平台介入倾向，已标红置顶请人工优先处理",
            draft_text="非常理解您的心情，让您体验不好了实在抱歉！我马上为您核实具体情况并尽快给您一个妥善的处理方案，请稍等一下。",
            image_summary=image_summary,
        )

    if any(term in cleaned for term in _DAMAGE_TERMS):
        img_note = f"；图片识图：{image_summary}" if image_summary else ""
        return TriageDecision(
            triage_tag="after_sale_damage",
            priority="high",
            requires_handoff=True,
            summary=f"售后破损/少件/质量反馈{product_label}{img_note}，原话：{cleaned[:120]}",
            handoff_reason=f"买家反馈商品破损、少件或质量问题，请人工核实售后方案{img_note}",
            draft_text="收到您的反馈了，非常抱歉给您带来不便！麻烦您确认下订单和外包装情况，我马上为您登记核实并跟进处理。",
            image_summary=image_summary,
        )

    if any(term in cleaned for term in _ADDRESS_OR_ORDER_CHANGE_TERMS):
        return TriageDecision(
            triage_tag="order_or_address",
            priority="high",
            requires_handoff=True,
            summary=f"买家请求修改地址或变更订单{product_label}，原话：{cleaned[:120]}",
            handoff_reason="买家申请改地址、取消订单或拦截快递，需人工在后台核实发货状态后处理",
            draft_text="收到，我马上帮您核实这笔订单的发货状态，看看是否来得及为您修改或处理，请稍等。",
            image_summary=image_summary,
        )

    if requests_human(cleaned):
        return TriageDecision(
            triage_tag="human_requested",
            priority="high",
            requires_handoff=True,
            summary=f"买家明确要求人工或退款操作{product_label}，原话：{cleaned[:120]}",
            handoff_reason="顾客要求人工处理，请核对本轮消息中的具体诉求",
            draft_text="好的，我已为您转接人工客服，马上为您跟进处理，请稍等。",
            image_summary=image_summary,
        )

    is_bargain = any(term in cleaned for term in _BARGAIN_TERMS)
    if is_bargain and primary is not None:
        bargain = primary.trade_rules.bargain
        rule_evidence = (f"catalog:{primary.product_id}:rule:bargain:v{primary.version}",)
        if bargain.mode == "fixed_price":
            return TriageDecision(
                triage_tag="bargain_policy",
                priority="normal",
                requires_handoff=False,
                summary=f"买家咨询议价，商品设置为一口价{product_label}",
                draft_text="不好意思亲，这款已经是实价一口价了，不再议价哦，喜欢的可以直接拍下~",
                evidence_ids=rule_evidence,
            )
        if bargain.mode == "human_only":
            return TriageDecision(
                triage_tag="bargain_handoff",
                priority="normal",
                requires_handoff=True,
                summary=f"买家砍价且商品未开放自动议价{product_label}，原话：{cleaned[:120]}",
                handoff_reason="买家发起议价，当前商品议价策略为人工处理，请坐席决定是否让利",
                draft_text="亲，这款目前价格已经很实在了，您看需要几件呢？我帮您看下能不能申请小幅优惠。",
                image_summary=image_summary,
            )
        # mode == "rules": check quantity discounts vs floor prices (never leak floor!)
        if any(term in cleaned for term in _ASK_FLOOR_TERMS):
            return TriageDecision(
                triage_tag="bargain_handoff",
                priority="normal",
                requires_handoff=True,
                summary=f"买家直接询问最低底价{product_label}，已拦截防泄露底线",
                handoff_reason="买家询问最低底价，系统不暴露内部底线，请人工决定报价",
                draft_text="亲，标价已经很优惠啦，您看中哪个规格、打算拍几件呢？我帮您算下合适价格。",
            )
        offered_fen = _parse_offered_price_fen(cleaned)
        if offered_fen is not None and bargain.minimum_prices:
            min_floor = min(item.minimum_price_fen for item in bargain.minimum_prices)
            if offered_fen < min_floor:
                return TriageDecision(
                    triage_tag="bargain_handoff",
                    priority="normal",
                    requires_handoff=True,
                    summary=f"买家出价 {_format_fen(offered_fen)} 低于内部底线{product_label}",
                    handoff_reason=f"买家出价 {_format_fen(offered_fen)} 低于配置的 SKU 议价底线，已转人工处理（未向买家透露底线）",
                    draft_text="不好意思亲，这个价格实在太低了做不到呢，这款品质很好的，您看能再加一点吗？",
                )
            return TriageDecision(
                triage_tag="bargain_handoff",
                priority="normal",
                requires_handoff=True,
                summary=f"买家出价 {_format_fen(offered_fen)} 在议价底线范围内{product_label}",
                handoff_reason=f"买家出价 {_format_fen(offered_fen)} 未低于内部底线，请坐席确认规格并决定是否改价成交",
                draft_text=f"亲，看您挺有诚意的，这个价格我可以帮您申请一下，您确认下需要哪个规格我给您改价哦~",
            )
        if bargain.quantity_discounts:
            return None  # Let catalog retrieval answer with rule:bargain
        return TriageDecision(
            triage_tag="bargain_handoff",
            priority="normal",
            requires_handoff=True,
            summary=f"买家议价未命中公开多件优惠{product_label}，原话：{cleaned[:120]}",
            handoff_reason="买家发起议价，请人工核对底线规则并回复",
            draft_text="亲，您看中哪款规格、需要几件呢？我帮您看下能给到什么优惠。",
        )

    return None
