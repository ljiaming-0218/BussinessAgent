import json
from os import getenv
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydantic import ValidationError

from schemas.catalog import CatalogDraft, CatalogFact, CatalogSource


class CatalogImportUnavailable(Exception):
    """The current shop has no configured import credential."""


class CatalogImportError(Exception):
    """The platform could not return a usable product."""


def import_wechat_product(shop_id: str, source: CatalogSource) -> CatalogDraft:
    product = load_wechat_product(shop_id, source)
    return _catalog_draft(source, product)


def load_wechat_product(shop_id: str, source: CatalogSource) -> dict:
    shop = getenv("BUSSINESS_AGENT_WECHAT_CATALOG_SHOP_ID", "").strip()
    token = getenv("BUSSINESS_AGENT_WECHAT_CATALOG_ACCESS_TOKEN", "").strip()
    if shop != shop_id or not token:
        raise CatalogImportUnavailable
    if source.wechat_product_id is None:
        raise CatalogImportError

    query = urlencode({"access_token": token})
    request = Request(
        f"https://api.weixin.qq.com/channels/ec/product/get?{query}",
        data=json.dumps({"product_id": source.wechat_product_id, "data_type": 1}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            data = json.loads(response.read(1024 * 1024))
    except (URLError, OSError, ValueError):
        raise CatalogImportError from None
    if not isinstance(data, dict) or data.get("errcode") != 0 or not isinstance(data.get("product"), dict):
        raise CatalogImportError
    product = data["product"]
    title = product.get("title")
    if str(product.get("product_id")) != source.wechat_product_id or not isinstance(title, str):
        raise CatalogImportError
    return product


def _catalog_draft(source: CatalogSource, product: dict) -> CatalogDraft:
    facts = []
    by_attribute: dict[str, list[str]] = {}
    try:
        for sku in product.get("skus") or []:
            for attribute in sku.get("sku_attrs") or []:
                key, value = attribute.get("attr_key"), attribute.get("attr_value")
                if not (isinstance(key, str) and key.strip() and isinstance(value, str) and value.strip()):
                    continue
                values = by_attribute.setdefault(key.strip(), [])
                if value.strip() not in values:
                    values.append(value.strip())
        for key, values in by_attribute.items():
            text = f"{key}可选：{'、'.join(values)}。"
            if len(key) <= 60 and len(text) <= 480:
                facts.append(CatalogFact(aliases=[key], text=text, imported=True))
        source_lines = []
        for fact in facts[:20]:
            if len("\n".join([*source_lines, fact.text])) > 2000:
                break
            source_lines.append(fact.text)
        return CatalogDraft(**source.model_dump(), title=product["title"], source_text="\n".join(source_lines), facts=facts[:20])
    except (AttributeError, TypeError, ValidationError):
        raise CatalogImportError from None
