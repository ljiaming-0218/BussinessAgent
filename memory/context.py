import re
from dataclasses import dataclass
from unicodedata import normalize

from schemas.conversations import OrderLookupRequest


_MANUAL_REQUESTS = ("转人工", "我要人工", "找人工", "给我退款", "帮我退款", "帮我取消订单", "帮我改地址")
_PRODUCT_SELECTION = re.compile(
    r"(?:切换(?:到|为)|改问|换到|换成)\s*(?:商品\s*)?(?:demo-)?([ab])\s*[。.!]?",
    re.IGNORECASE,
)
_ORDER_CHOICE = re.compile(r"(?:尾号\s*)?([0-9]{4})")
_EXPLICIT_ORDER_SUFFIX = re.compile(
    r"(?:请|帮我|我想|我要)?\s*(?:切换到|改查|换查|查询|查(?:一下)?|看看|看)?\s*"
    r"(?:订单\s*)?尾号\s*([0-9]{4})(?:\s*的?\s*(?:订单|物流|快递))?"
    r"(?:\s*(?:的进度|进度|发货了吗|到哪了|到了吗|签收了吗|什么时候到|怎么样了))?"
)
_ORDER_REFERENCE = re.compile(r"(?<!不是)(?<!不要)(?:那|这)一?(?:笔(?:订单)?|单(?:订单)?)")
_PREVIOUS_PRODUCT_SIZE = re.compile(
    r"(?:请问|我想问(?:一下)?)?\s*上次(?:问的|的)?那个(?:商品)?(?:的)?\s*"
    r"(?:大号(?:有)?多大|大号呢|(?:大号)?(?:尺寸|长宽)(?:是多少|多大)?)\s*[。.!?]?"
)


@dataclass(frozen=True)
class ProductSelection:
    product_id: str
    label: str


def requests_human(text: str) -> bool:
    return any(term in text for term in _MANUAL_REQUESTS)


def parse_product_selection(text: str) -> ProductSelection | None:
    """Recognize an explicit selection from the two demo products."""
    match = _PRODUCT_SELECTION.fullmatch(normalize("NFKC", text).strip())
    if match is None:
        return None
    code = match[1]
    return ProductSelection(f"demo-{code.lower()}", f"商品 {code.upper()}")


def asks_previous_product_size(text: str) -> bool:
    return _PREVIOUS_PRODUCT_SIZE.fullmatch(normalize("NFKC", text).strip()) is not None


def parse_order_suffix(text: str) -> str | None:
    match = _ORDER_CHOICE.fullmatch(text.strip())
    return match[1] if match else None


def parse_order_lookup(text: str, *, allow_bare_suffix: bool = False) -> OrderLookupRequest:
    """Read explicit suffixes and singular references without assuming a four-digit number is an order."""
    text = normalize("NFKC", text).strip().rstrip("。.!?").rstrip()
    explicit = _EXPLICIT_ORDER_SUFFIX.fullmatch(text)
    if explicit:
        return OrderLookupRequest(suffix=explicit[1], explicit_suffix=True)
    if allow_bare_suffix and (suffix := parse_order_suffix(text)) is not None:
        return OrderLookupRequest(suffix=suffix)
    use_current_order = _ORDER_REFERENCE.search(text) is not None and not re.search(r"[0-9]{4,}", text)
    return OrderLookupRequest(use_current_order=use_current_order)
