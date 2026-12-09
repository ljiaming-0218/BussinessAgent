import base64
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from os import getenv
import warnings

from PIL import Image, UnidentifiedImageError

from schemas.catalog_vision import CatalogVisionRequest, VisionImageSource


MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_UPLOAD_BYTES = 17 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


class VisionImageError(ValueError):
    pass


@dataclass(frozen=True)
class PreparedVisionImage:
    model_url: str
    source: VisionImageSource


def prepare_image_urls(request: CatalogVisionRequest) -> list[PreparedVisionImage]:
    allowed = {host.strip().lower() for host in getenv(
        "BUSSINESS_AGENT_VISION_IMAGE_HOSTS", "img.alicdn.com,gw.alicdn.com,gd.alicdn.com",
    ).split(",") if host.strip()}
    images = []
    for index, url in enumerate(request.image_urls, start=1):
        if (url.host or "").lower() not in allowed:
            raise VisionImageError("图片域名未获允许，请上传本地图片或配置 VISION_IMAGE_HOSTS。")
        # No backend URL fetch and no merchant cookies/headers forwarded to the provider.
        images.append(PreparedVisionImage(str(url), VisionImageSource(image_id=index, image_url=url)))
    return images


def prepare_uploaded_image(data: bytes, content_type: str | None, image_id: int) -> PreparedVisionImage:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise VisionImageError("单张图片须为 1 字节至 4 MiB。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                mime = _FORMATS.get(image.format)
                if mime is None or image.width * image.height > MAX_IMAGE_PIXELS:
                    raise VisionImageError("仅支持不超过 1600 万像素的 PNG、JPEG、WebP 静态图片。")
                if getattr(image, "n_frames", 1) != 1:
                    raise VisionImageError("不支持动画图片。")
                if content_type not in (None, "application/octet-stream", mime):
                    raise VisionImageError("图片内容与声明的文件类型不一致。")
                image.verify()
            with Image.open(BytesIO(data)) as image:
                image.load()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        if isinstance(error, VisionImageError):
            raise
        raise VisionImageError("图片无法解码，请上传完整的 PNG、JPEG 或 WebP 文件。") from error
    source = VisionImageSource(image_id=image_id, image_sha256=sha256(data).hexdigest())
    encoded = base64.b64encode(data).decode("ascii")
    return PreparedVisionImage(f"data:{mime};base64,{encoded}", source)
