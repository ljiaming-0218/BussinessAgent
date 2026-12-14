from typing import Annotated, Self

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from database.catalog import CatalogVersionConflictError
from schemas.catalog import CatalogProduct, CatalogPublish
from server.catalog_batch import BatchInputError, MAX_FILE_BYTES, build_preview, template_csv
from server.staff import DemoStaff, require_demo_staff
from .desk import prevent_caching


router = APIRouter(prefix="/api/v1/desk/products", dependencies=[Depends(prevent_caching)])
Staff = Annotated[DemoStaff, Depends(require_demo_staff)]
_TOO_LARGE = "Batch upload exceeds limit"


class BatchPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: Annotated[list[CatalogPublish], Field(min_length=1, max_length=50)]

    @model_validator(mode="after")
    def unique_products(self) -> Self:
        if len({item.product_key for item in self.items}) != len(self.items):
            raise ValueError("Duplicate product in batch")
        return self


@router.post("/validate")
def validate_product(payload: CatalogPublish, staff: Staff) -> CatalogPublish:
    return payload


@router.get("/import-template")
def download_template(staff: Staff):
    return Response(template_csv(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="catalog-template.csv"', "Cache-Control": "no-store"})


@router.post("/import-preview", openapi_extra={"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "required": ["file"],
        "properties": {"file": {"type": "string", "format": "binary"}}}}}}})
async def preview_import(request: Request, staff: Staff):
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="请上传 CSV 或 XLSX 文件。")
    total = 0

    async def receive():
        nonlocal total
        message = await request.receive()
        total += len(message.get("body", b""))
        if total > MAX_FILE_BYTES + 65536:
            raise MultiPartException(_TOO_LARGE)
        return message

    bounded = Request(request.scope, receive=receive)
    try:
        async with bounded.form(max_files=1, max_fields=0) as form:
            files = form.getlist("file")
            if set(form.keys()) != {"file"} or len(files) != 1 or not isinstance(files[0], UploadFile):
                raise HTTPException(status_code=422, detail="请通过 file 字段上传一个文件。")
            upload = files[0]
            data = await upload.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise HTTPException(status_code=413, detail="文件不得超过 5 MiB。")
            return await run_in_threadpool(build_preview, request.app.state.conversation_repository,
                                          staff.shop_id, data, upload.filename or "")
    except StarletteHTTPException as error:
        if error.detail == _TOO_LARGE:
            raise HTTPException(status_code=413, detail="上传体积超限。") from error
        raise
    except BatchInputError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/batch-publish")
def publish_batch(payload: BatchPublishRequest, request: Request, staff: Staff) -> list[CatalogProduct]:
    try:
        return request.app.state.conversation_repository.publish_catalog_batch(staff.shop_id, staff.agent_id, payload.items)
    except CatalogVersionConflictError as error:
        raise HTTPException(status_code=409, detail="有商品版本已变化，本批次未发布，请重新预览。") from error
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="规格与保留的交易规则不一致，本批次未发布。") from error
