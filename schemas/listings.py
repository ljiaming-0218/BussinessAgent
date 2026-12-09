from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator

from .catalog import CatalogSource, PlatformProductID


ListingStatus = Literal["queued", "creating", "ready", "publishing", "pending", "published", "failed", "unknown"]
Price = Annotated[int, Field(strict=True, gt=0, le=100_000_000)]


class ListingSource(CatalogSource):
    wechat_product_id: PlatformProductID


class SourceSku(BaseModel):
    sku_id: str
    label: str
    price_fen: int | None = None


class ListingPreview(ListingSource):
    title: str
    description: str
    images: list[HttpUrl]
    skus: list[SourceSku]


class ListingSubmit(ListingSource):
    sku_id: PlatformProductID
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=5000)]
    images: Annotated[list[HttpUrl], Field(min_length=1, max_length=9)]
    price_fen: Price
    freight_fen: Annotated[int, Field(strict=True, ge=0, le=100_000_000)]
    stock: Annotated[int, Field(strict=True, ge=1, le=399960)]

    @field_validator("title", "description")
    @classmethod
    def validate_text(cls, value: str, info) -> str:
        maximum = 60 if info.field_name == "title" else 5000
        if "\x00" in value or sum(1 if character.isascii() else 2 for character in value) > maximum:
            raise ValueError("The text exceeds the platform field length")
        return value

    @field_validator("images")
    @classmethod
    def validate_images(cls, images: list[HttpUrl]) -> list[HttpUrl]:
        if any(url.scheme != "https" or url.username is not None or url.password is not None for url in images):
            raise ValueError("Image links must use HTTPS and contain no credentials")
        return images


class ListingSummary(BaseModel):
    listing_id: UUID
    title: str
    target_user: str
    status: ListingStatus
    product_id: str | None = None
    item_id: str | None = None
    error: str | None = None
    updated_at: datetime


class CategoryProperty(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    property_name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    value_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    value_name: Annotated[str, StringConstraints(min_length=1, max_length=128)]


class ListingTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_name: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    channel_cat_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    sp_biz_type: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    stuff_status: Annotated[int, Field(strict=True, ge=0, le=100)]
    province: Annotated[int, Field(strict=True, ge=1, le=999999)]
    city: Annotated[int, Field(strict=True, ge=1, le=999999)]
    district: Annotated[int, Field(strict=True, ge=1, le=999999)]
    channel_pv: Annotated[list[CategoryProperty], Field(max_length=50)] = Field(default_factory=list)


class ListingCallback(BaseModel):
    product_id: Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]
    user_name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    item_id: Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)] = 0
    task_type: Annotated[int, Field(strict=True)]
    task_result: Literal[1, 2]
    publish_status: Annotated[int, Field(strict=True)]
    err_code: str | None = None
    err_msg: str | None = None
