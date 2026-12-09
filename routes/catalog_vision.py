from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import TypeAdapter, ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from agent.model_client import ModelConfigurationError, OpenAICompatibleModel
from agent.vision_catalog import VisionBudgetError, VisionCatalogError, generate_vision_catalog, vision_limits_from_env
from schemas.catalog import CatalogSource, ProductTitle
from schemas.catalog_vision import CatalogVisionRequest, CatalogVisionResult, VisionCatalogDraft
from server.staff import DemoStaff, require_demo_staff
from server.vision_images import (
    MAX_IMAGE_BYTES, MAX_UPLOAD_BYTES, PreparedVisionImage, VisionImageError,
    prepare_image_urls, prepare_uploaded_image,
)
from .desk import prevent_caching


router = APIRouter(prefix="/api/v1/desk/products", dependencies=[Depends(prevent_caching)])
Staff = Annotated[DemoStaff, Depends(require_demo_staff)]
_TOO_LARGE = "Image upload body exceeds limit"


async def _draft(
    title: str, source: CatalogSource, images: list[PreparedVisionImage], request: Request, staff: DemoStaff,
) -> CatalogVisionResult:
    repository = request.app.state.conversation_repository
    current = await run_in_threadpool(repository.find_catalog_product, staff.shop_id, source)
    expected_version = current.version if current else 0
    try:
        limits = vision_limits_from_env()
        model = OpenAICompatibleModel.from_vision_env(limits=limits)
    except (ModelConfigurationError, ValueError) as error:
        raise HTTPException(status_code=503, detail="请配置独立视觉模型名称、密钥/地址和预算。") from error
    try:
        skus, facts, warnings = await generate_vision_catalog(
            model, title, [image.model_url for image in images], [image.source for image in images], limits,
        )
    except VisionBudgetError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail="图片解析超时，请减少图片后重试。") from error
    except VisionCatalogError as error:
        raise HTTPException(status_code=502, detail="识图结果未通过结构、来源或预算校验，请重试。") from error
    except Exception as error:
        raise HTTPException(status_code=502, detail="视觉模型调用失败，请检查配置与网络。") from error
    finally:
        await model.aclose()
    warnings = ["识图内容尚未核验，请逐项对照原图，确认后再发布。", *warnings]
    if current:
        warnings.append("已有商品：请合并人工资料，核对 SKU 编号与现有议价规则；发布时会检查版本。")
    if not facts:
        warnings.append("未提取到可用 FAQ，现有发布接口至少需要一条经人工确认的 FAQ。")
    return CatalogVisionResult(
        draft=VisionCatalogDraft(**source.model_dump(), title=title, skus=skus, facts=facts),
        expected_version=expected_version, sources=[image.source for image in images], warnings=warnings,
    )


@router.post("/vision-draft")
async def draft_from_urls(payload: CatalogVisionRequest, request: Request, staff: Staff) -> CatalogVisionResult:
    try:
        images = prepare_image_urls(payload)
    except VisionImageError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    source = CatalogSource(source_url=payload.source_url, wechat_product_id=payload.wechat_product_id)
    return await _draft(payload.title, source, images, request, staff)


@router.post("/vision-draft/upload", openapi_extra={"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "required": ["title", "source_url", "images"],
        "properties": {"title": {"type": "string"}, "source_url": {"type": "string"},
            "wechat_product_id": {"type": "string"},
            "images": {"type": "array", "minItems": 1, "maxItems": 4,
                       "items": {"type": "string", "format": "binary"}}}}}}}})
async def draft_from_upload(request: Request, staff: Staff) -> CatalogVisionResult:
    # Authentication runs before parsing/spooling multipart contents.
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="请使用 multipart/form-data 上传。")
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid Content-Length") from error
    if declared < 0 or declared > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="上传总量不得超过 17 MiB。")
    received = 0

    async def bounded_receive():
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > MAX_UPLOAD_BYTES:
            # Multipart parser closes any spooled temporary files on this exception.
            raise MultiPartException(_TOO_LARGE)
        return message

    bounded = Request(request.scope, receive=bounded_receive)
    try:
        async with bounded.form(max_files=4, max_fields=3, max_part_size=8192) as form:
            if set(form.keys()) - {"title", "source_url", "wechat_product_id", "images"}:
                raise HTTPException(status_code=422, detail="未知上传字段。")
            fields = {}
            for key in ("title", "source_url", "wechat_product_id"):
                values = form.getlist(key)
                if len(values) > 1 or any(not isinstance(value, str) for value in values):
                    raise HTTPException(status_code=422, detail="商品字段必须为单个文本值。")
                if values and values[0]:
                    fields[key] = values[0]
            title = TypeAdapter(ProductTitle).validate_python(fields.pop("title", None))
            source = CatalogSource.model_validate(fields)
            files = form.getlist("images")
            if not 1 <= len(files) <= 4 or any(not isinstance(file, UploadFile) for file in files):
                raise HTTPException(status_code=422, detail="请上传 1 至 4 张图片。")
            images = []
            for image_id, file in enumerate(files, start=1):
                data = await file.read(MAX_IMAGE_BYTES + 1)
                if len(data) > MAX_IMAGE_BYTES:
                    raise HTTPException(status_code=413, detail="单张图片不得超过 4 MiB。")
                images.append(await run_in_threadpool(prepare_uploaded_image, data, file.content_type, image_id))
    except StarletteHTTPException as error:
        if error.detail == _TOO_LARGE:
            raise HTTPException(status_code=413, detail="上传总量不得超过 17 MiB。") from error
        raise
    except (ValidationError, VisionImageError) as error:
        raise HTTPException(status_code=422, detail="请检查商品字段、图片格式与像素大小。") from error
    return await _draft(title, source, images, request, staff)
