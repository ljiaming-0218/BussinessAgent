import ipaddress
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from .catalog import CatalogFact, CatalogSKU, CatalogSource, ProductTitle


class VisionImageSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image_id: Annotated[int, Field(strict=True, ge=1, le=4)]
    image_url: HttpUrl | None = None
    image_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class CatalogVisionRequest(CatalogSource):
    title: ProductTitle
    image_urls: Annotated[list[HttpUrl], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def validate_images(self) -> Self:
        if len(set(map(str, self.image_urls))) != len(self.image_urls):
            raise ValueError("Duplicate image URL")
        for url in self.image_urls:
            host = (url.host or "").strip("[]").lower()
            if (url.scheme != "https" or url.username is not None or url.password is not None
                    or url.port not in (None, 443) or len(str(url)) > 2048
                    or host == "localhost" or host.endswith((".localhost", ".local", ".internal"))):
                raise ValueError("Images require public HTTPS URLs without credentials")
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise ValueError("Image URLs must use an allowed DNS hostname")
        return self


class VisionCatalogDraft(CatalogSource):
    """No trade_rules field: image extraction must never reset negotiation settings."""
    title: ProductTitle
    facts: Annotated[list[CatalogFact], Field(max_length=8)]
    skus: Annotated[list[CatalogSKU], Field(max_length=8)]


class CatalogVisionResult(BaseModel):
    draft: VisionCatalogDraft
    expected_version: int
    sources: list[VisionImageSource]
    warnings: list[str]
    requires_review: Literal[True] = True
