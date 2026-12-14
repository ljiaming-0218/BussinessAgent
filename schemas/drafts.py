from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints

from .catalog import CatalogAlias, MoneyFen, ProductSourceText, ProductTitle, SkuID


DraftPlatform = Literal["goofish", "1688", "taobao", "tmall", "other"]
DraftStatus = Literal["draft", "published"]
SellerText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]+$")]


class DraftSKU(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku_id: SkuID
    name: CatalogAlias
    cost_fen: MoneyFen | None = None
    price_fen: MoneyFen | None = None
    quantity: Annotated[int, Field(strict=True, ge=0, le=1000000)] | None = None


class ListingDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_platform: DraftPlatform = "other"
    source_url: HttpUrl
    seller_id: SellerText | None = None
    seller_nick: SellerText | None = None
    title: ProductTitle
    description: ProductSourceText = ""
    cost_fen: MoneyFen | None = None
    price_fen: MoneyFen | None = None
    image_urls: Annotated[list[HttpUrl], Field(max_length=9)] = Field(default_factory=list)
    skus: Annotated[list[DraftSKU], Field(max_length=100)] = Field(default_factory=list)


class ListingDraftUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: ProductTitle | None = None
    description: ProductSourceText | None = None
    cost_fen: MoneyFen | None = None
    price_fen: MoneyFen | None = None
    image_urls: Annotated[list[HttpUrl], Field(max_length=9)] | None = None
    skus: Annotated[list[DraftSKU], Field(max_length=100)] | None = None
    status: DraftStatus | None = None
    published_url: HttpUrl | None = None


class ListingDraftPromote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    published_url: HttpUrl
    title: ProductTitle | None = None
    expected_version: Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)] = 0


class ListingDraftItem(BaseModel):
    draft_id: UUID
    shop_id: str
    source_platform: DraftPlatform
    source_url: HttpUrl
    seller_id: str | None = None
    seller_nick: str | None = None
    title: str
    description: str
    cost_fen: int | None = None
    price_fen: int | None = None
    image_urls: list[str] = Field(default_factory=list)
    skus: list[DraftSKU] = Field(default_factory=list)
    status: DraftStatus
    published_url: str | None = None
    created_at: datetime
    updated_at: datetime


class ListingDraftList(BaseModel):
    items: list[ListingDraftItem]
    has_more: bool
