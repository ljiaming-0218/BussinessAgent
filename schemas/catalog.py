from hashlib import sha256
from decimal import Decimal
from typing import Annotated, Literal, Self
from urllib.parse import parse_qs
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StrictBool, StringConstraints, model_validator


CatalogAlias = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[^\x00]+$")]
PlatformProductID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,19}$")]
ProductTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100, pattern=r"^[^\x00]+$")]
ProductSourceText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=r"^[^\x00]*$")]
CatalogQuestion = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120, pattern=r"^[^\x00]+$")]
CatalogNote = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=480, pattern=r"^[^\x00]+$")]
SkuID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[\w-]+$")]
MoneyFen = Annotated[int, Field(strict=True, ge=0, le=100000000)]
PositiveMeasure = Annotated[Decimal, Field(gt=0, le=1000000, max_digits=12, decimal_places=4, allow_inf_nan=False)]
Temperature = Annotated[Decimal, Field(ge=-273.15, le=3000, max_digits=8, decimal_places=2, allow_inf_nan=False)]


class CatalogImageEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image_id: Annotated[int, Field(strict=True, ge=1, le=4)]
    image_url: HttpUrl | None = None
    image_sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = None
    excerpt: CatalogNote
    region: CatalogAlias | None = None

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if (self.image_url is None) == (self.image_sha256 is None):
            raise ValueError("Image evidence requires exactly one URL or upload hash")
        return self


class SkuDimensions(BaseModel):
    """All lengths are centimetres; absent values mean unknown."""

    model_config = ConfigDict(extra="forbid")
    length: PositiveMeasure | None = None
    width: PositiveMeasure | None = None
    height: PositiveMeasure | None = None
    diameter: PositiveMeasure | None = None


class CatalogSKU(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku_id: SkuID
    name: CatalogAlias
    color: CatalogAlias | None = None
    pack_count: Annotated[int, Field(strict=True, ge=1, le=10000)] | None = 1
    price_fen: MoneyFen | None = None
    outer_cm: SkuDimensions | None = None
    inner_cm: SkuDimensions | None = None
    folded_cm: SkuDimensions | None = None
    capacity_ml: PositiveMeasure | None = None
    load_kg: PositiveMeasure | None = None
    material: CatalogAlias | None = None
    temperature_min_c: Temperature | None = None
    temperature_max_c: Temperature | None = None
    machine_washable: StrictBool | None = None
    microwave_safe: StrictBool | None = None
    dishwasher_safe: StrictBool | None = None
    installation_notes: CatalogNote | None = None
    usage_scenarios: Annotated[list[CatalogAlias], Field(max_length=10)] = Field(default_factory=list)
    image_evidence: Annotated[list[CatalogImageEvidence], Field(max_length=4)] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_measurements(self) -> Self:
        if (self.temperature_min_c is not None and self.temperature_max_c is not None
                and self.temperature_min_c > self.temperature_max_c):
            raise ValueError("Minimum temperature must not exceed maximum temperature")
        if self.inner_cm and self.outer_cm:
            for axis in ("length", "width", "height", "diameter"):
                inner, outer = getattr(self.inner_cm, axis), getattr(self.outer_cm, axis)
                if inner is not None and outer is not None and inner > outer:
                    raise ValueError("Inner dimensions must not exceed outer dimensions")
        return self


class RegionalShippingRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: CatalogAlias
    action: Literal["surcharge", "no_delivery"]
    surcharge_fen: MoneyFen | None = None

    @model_validator(mode="after")
    def validate_surcharge(self) -> Self:
        if self.action == "surcharge" and not self.surcharge_fen:
            raise ValueError("Surcharge shipping requires a positive surcharge_fen")
        if self.action == "no_delivery" and self.surcharge_fen is not None:
            raise ValueError("No-delivery regions must not specify a surcharge")
        return self


class SkuMinimumPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku_id: SkuID
    minimum_price_fen: MoneyFen


class QuantityDiscount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku_id: SkuID
    min_quantity: Annotated[int, Field(strict=True, ge=2, le=10000)]
    unit_price_fen: MoneyFen


class BargainPolicy(BaseModel):
    """Staff-only negotiation settings; never convert these floors to buyer evidence."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["human_only", "fixed_price", "rules"] = "human_only"
    minimum_prices: Annotated[list[SkuMinimumPrice], Field(max_length=100)] = Field(default_factory=list)
    quantity_discounts: Annotated[list[QuantityDiscount], Field(max_length=100)] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        if self.mode != "rules" and (self.minimum_prices or self.quantity_discounts):
            raise ValueError("Negotiation amounts require rules mode")
        if self.mode == "rules" and not (self.minimum_prices or self.quantity_discounts):
            raise ValueError("Rules mode requires at least one explicit rule")
        floors = [entry.sku_id.casefold() for entry in self.minimum_prices]
        discounts = [(entry.sku_id.casefold(), entry.min_quantity) for entry in self.quantity_discounts]
        if len(set(floors)) != len(floors) or len(set(discounts)) != len(discounts):
            raise ValueError("Duplicate SKU negotiation rule")
        return self


class CatalogTradeRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition: Literal["new_unopened", "new", "factory_surplus", "minor_defect", "used"] | None = None
    condition_notes: CatalogNote | None = None
    free_shipping: StrictBool | None = None
    base_shipping_fen: MoneyFen | None = None
    regional_shipping: Annotated[list[RegionalShippingRule], Field(max_length=50)] = Field(default_factory=list)
    courier: CatalogAlias | None = None
    dispatch_cutoff: Annotated[str, StringConstraints(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")] | None = None
    bargain: BargainPolicy = Field(default_factory=BargainPolicy)

    @model_validator(mode="after")
    def validate_shipping(self) -> Self:
        regions = [rule.region.casefold() for rule in self.regional_shipping]
        if len(set(regions)) != len(regions):
            raise ValueError("Duplicate regional shipping rule")
        if self.free_shipping is True and self.base_shipping_fen not in (None, 0):
            raise ValueError("Free shipping cannot have a nonzero base fee")
        return self


class CatalogFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliases: Annotated[list[CatalogAlias], Field(min_length=1, max_length=10)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=480, pattern=r"^[^\x00]+$")]
    question: CatalogQuestion | None = None
    imported: StrictBool = False
    image_evidence: Annotated[list[CatalogImageEvidence], Field(max_length=4)] = Field(default_factory=list)


class CatalogSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: HttpUrl
    wechat_product_id: PlatformProductID | None = None

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if self.source_url.username is not None or self.source_url.password is not None:
            raise ValueError("The product link must not contain credentials")
        if self.wechat_product_id is not None:
            host = self.source_url.host or ""
            if self.source_url.scheme != "https" or not (host == "weixin.qq.com" or host.endswith(".weixin.qq.com")):
                raise ValueError("A WeChat Shop product ID requires a WeChat product link")
            link_ids = parse_qs(self.source_url.query or "").get("product_id")
            if link_ids is not None and link_ids != [self.wechat_product_id]:
                raise ValueError("The product ID does not match the link")
        return self

    @property
    def canonical_url(self) -> str:
        return str(self.source_url).partition("#")[0]

    @property
    def product_key(self) -> str:
        if self.wechat_product_id is not None:
            return f"wechat-shop:{self.wechat_product_id}"
        return f"url:{sha256(self.canonical_url.encode()).hexdigest()}"


class CatalogDraft(CatalogSource):
    title: ProductTitle
    source_text: ProductSourceText = ""
    facts: Annotated[list[CatalogFact], Field(max_length=20)]
    skus: Annotated[list[CatalogSKU], Field(max_length=100)] = Field(default_factory=list)
    trade_rules: CatalogTradeRules = Field(default_factory=CatalogTradeRules)

    @model_validator(mode="after")
    def validate_sku_rules(self) -> Self:
        skus = {sku.sku_id.casefold(): sku for sku in self.skus}
        if len(skus) != len(self.skus):
            raise ValueError("SKU IDs must be unique, ignoring case")
        # A legacy/partial editor may omit skus; the repository validates again
        # after merging retained fields under the product's version lock.
        if "skus" not in self.model_fields_set:
            return self
        floors = {rule.sku_id.casefold(): rule.minimum_price_fen for rule in self.trade_rules.bargain.minimum_prices}
        for rule in (*self.trade_rules.bargain.minimum_prices, *self.trade_rules.bargain.quantity_discounts):
            sku = skus.get(rule.sku_id.casefold())
            if sku is None:
                raise ValueError("Negotiation rules must reference an existing SKU")
            price = rule.minimum_price_fen if isinstance(rule, SkuMinimumPrice) else rule.unit_price_fen
            if sku.price_fen is not None and price > sku.price_fen:
                raise ValueError("Negotiation price must not exceed SKU price")
            if isinstance(rule, QuantityDiscount) and price < floors.get(rule.sku_id.casefold(), 0):
                raise ValueError("Quantity discount must not fall below the SKU floor")
        return self


class CatalogPublish(CatalogDraft):
    facts: Annotated[list[CatalogFact], Field(min_length=1, max_length=20)]
    expected_version: Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)]


class CatalogProduct(CatalogDraft):
    product_id: UUID
    version: int


class CatalogFAQRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: ProductTitle
    source_text: Annotated[ProductSourceText, Field(min_length=2)]
