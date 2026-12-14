"""Bounded CSV/XLSX reader. No formulas, downloads, database writes or model calls."""
import csv
from copy import deepcopy
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from schemas.catalog import CatalogPublish, CatalogSource


MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 500
MAX_PRODUCTS = 50
SKU_COLUMNS = {
    "sku_id": "sku_id", "sku_name": "name", "color": "color", "price_fen": "price_fen",
    "pack_count": "pack_count", "capacity_ml": "capacity_ml", "load_kg": "load_kg", "material": "material",
    "temperature_min_c": "temperature_min_c", "temperature_max_c": "temperature_max_c",
    "machine_washable": "machine_washable", "microwave_safe": "microwave_safe", "dishwasher_safe": "dishwasher_safe",
    "installation_notes": "installation_notes",
}
DIM_COLUMNS = {f"{prefix}{axis}_cm": (kind, axis) for prefix, kind in (
    ("", "outer_cm"), ("inner_", "inner_cm"), ("folded_", "folded_cm"),
) for axis in ("length", "width", "height", "diameter")}
RULE_COLUMNS = {"condition", "condition_notes", "free_shipping", "base_shipping_fen", "courier", "dispatch_cutoff",
                "region", "region_action", "region_surcharge_fen", "bargain_mode", "minimum_price_fen",
                "discount_min_quantity", "discount_unit_price_fen"}
PRODUCT_COLUMNS = {"source_url", "title", "source_text", "faq_question", "faq_aliases", "faq_text"}
ALL_COLUMNS = PRODUCT_COLUMNS | set(SKU_COLUMNS) | set(DIM_COLUMNS) | RULE_COLUMNS | {"usage_scenarios"}
INT_COLUMNS = {"price_fen", "pack_count", "base_shipping_fen", "region_surcharge_fen", "minimum_price_fen",
               "discount_min_quantity", "discount_unit_price_fen"}
BOOL_COLUMNS = {"free_shipping", "machine_washable", "microwave_safe", "dishwasher_safe"}
TEMPLATE_COLUMNS = ["source_url", "title", "sku_id", "sku_name", "price_fen", "length_cm", "width_cm", "height_cm",
                    "material", "faq_aliases", "faq_text", "condition", "free_shipping", "courier", "dispatch_cutoff",
                    "bargain_mode", "minimum_price_fen", "region", "region_action", "region_surcharge_fen"]


class BatchInputError(ValueError):
    pass


def template_csv() -> bytes:
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(TEMPLATE_COLUMNS)
    writer.writerow(["https://shop.example/batch-demo", "演示收纳盒", "small", "小号", 1990, 25, 18, 12,
                     "PET", "材质", "PET材质（演示资料）", "new_unopened", "true", "中通", "16:30",
                     "human_only", "", "新疆", "surcharge", 1000])
    writer.writerow(["https://shop.example/batch-demo", "演示收纳盒", "large", "大号", 2990, 35, 22, 18,
                     "PET", "", "", "new_unopened", "true", "中通", "16:30", "human_only", "", "西藏", "no_delivery", ""])
    return stream.getvalue().encode("utf-8-sig")


def read_table(data: bytes, filename: str) -> tuple[list[str], list[tuple[int, dict]]]:
    if not data or len(data) > MAX_FILE_BYTES:
        raise BatchInputError("文件须为 1 字节至 5 MiB。")
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise BatchInputError("CSV 请使用 UTF-8 编码保存。") from error
        try:
            rows = []
            for row in csv.reader(StringIO(text, newline=""), strict=True):
                rows.append(row)
                if len(rows) > MAX_ROWS + 1:
                    raise BatchInputError("最多导入 500 行数据。")
        except csv.Error as error:
            raise BatchInputError("CSV 格式不正确。") from error
    elif suffix == ".xlsx":
        try:
            with ZipFile(BytesIO(data)) as archive:
                if len(archive.infolist()) > 2000 or sum(item.file_size for item in archive.infolist()) > 20 * 1024 * 1024:
                    raise BatchInputError("Excel 解压后体积过大。")
            workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
            try:
                if len(workbook.worksheets) != 1:
                    raise BatchInputError("Excel 请只保留一个数据工作表。")
                sheet = workbook.active
                if sheet.max_row is None or sheet.max_row > MAX_ROWS + 1 or sheet.max_column > len(ALL_COLUMNS):
                    raise BatchInputError("Excel 超过 500 行或列数超限。")
                rows = []
                for cells in sheet.iter_rows():
                    if any(cell.data_type == "f" for cell in cells):
                        raise BatchInputError("Excel 不接受公式，请粘贴为值后导入。")
                    rows.append([cell.value for cell in cells])
            finally:
                workbook.close()
        except BatchInputError:
            raise
        except (BadZipFile, InvalidFileException, OSError, ValueError, KeyError, TypeError, SyntaxError, RuntimeError) as error:
            raise BatchInputError("Excel 文件损坏或不是有效的 .xlsx。") from error
    else:
        raise BatchInputError("仅支持 .csv 与 .xlsx，不支持 .xls。")
    if len(rows) < 2:
        raise BatchInputError("文件需要表头和至少一行数据。")
    headers = [str(value or "").strip() for value in rows[0]]
    if len(set(headers)) != len(headers) or any(header not in ALL_COLUMNS for header in headers):
        raise BatchInputError("表头有重复、空白或未知列，请参考模板。")
    if not {"source_url", "sku_id", "sku_name"} <= set(headers):
        raise BatchInputError("缺少 source_url、sku_id 或 sku_name 列。")
    result = []
    for number, values in enumerate(rows[1:], start=2):
        if not any(value is not None and str(value).strip() for value in values):
            continue
        if len(values) > len(headers):
            raise BatchInputError(f"第 {number} 行超过表头列数。")
        result.append((number, dict(zip(headers, values))))
    if not result:
        raise BatchInputError("没有可导入的数据行。")
    return headers, result


def _value(column, value):
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if len(text) > 2083 or text.startswith("="):
        raise ValueError("内容过长或包含公式")
    if column in BOOL_COLUMNS:
        if text.lower() in ("true", "是", "1"):
            return True
        if text.lower() in ("false", "否", "0"):
            return False
        raise ValueError("请填 true/false、是/否或留空")
    if column in INT_COLUMNS:
        if isinstance(value, bool) or not text.isascii() or not text.isdecimal():
            raise ValueError("请填非负整数，金额单位为分")
        return int(text)
    return text


def build_preview(repository, shop_id: str, data: bytes, filename: str) -> dict:
    headers, rows = read_table(data, filename)
    errors, groups = [], {}
    for number, raw in rows:
        row = {}
        invalid = False
        for column, value in raw.items():
            try:
                row[column] = _value(column, value)
            except ValueError as error:
                errors.append({"row": number, "field": column, "message": str(error)})
                invalid = True
                break
        if invalid:
            continue
        try:
            source = CatalogSource(source_url=row.get("source_url"))
            group = groups.setdefault(source.product_key, {"source": source, "rows": []})
            group["rows"].append((number, row))
        except (ValueError, ValidationError):
            errors.append({"row": number, "field": "row", "message": "商品链接、字段值或金额格式不合法，请核对模板。"})
    if len(groups) > MAX_PRODUCTS:
        raise BatchInputError("每批最多 50 件商品。")
    items = []
    for group in groups.values():
        first_row = group["rows"][0][0]
        source = group["source"]
        current = repository.find_catalog_product(shop_id, source)
        base = current.model_dump(mode="json") if current else {"facts": [], "trade_rules": {}}
        skus, facts, regions, floors, discounts, product_values = [], [], {}, [], [], {}
        try:
            for number, row in group["rows"]:
                for field in ("title", "source_text", "condition", "condition_notes", "free_shipping",
                              "base_shipping_fen", "courier", "dispatch_cutoff", "bargain_mode"):
                    value = row.get(field)
                    if value is not None:
                        if field in product_values and product_values[field] != value:
                            raise ValueError(f"第 {number} 行的 {field} 与同商品其他行不一致")
                        product_values[field] = value
                sku = {target: row[column] for column, target in SKU_COLUMNS.items() if row.get(column) is not None}
                if row.get("pack_count") is None:
                    sku["pack_count"] = None
                for column, (kind, axis) in DIM_COLUMNS.items():
                    if row.get(column) is not None:
                        sku.setdefault(kind, {})[axis] = row[column]
                if row.get("usage_scenarios"):
                    sku["usage_scenarios"] = row["usage_scenarios"].split("|")
                skus.append(sku)
                if row.get("faq_text"):
                    fact = {"aliases": (row.get("faq_aliases") or "").split("|"), "text": row["faq_text"]}
                    if row.get("faq_question"):
                        fact["question"] = row["faq_question"]
                    if fact not in facts:
                        facts.append(fact)
                elif row.get("faq_aliases") or row.get("faq_question"):
                    raise ValueError(f"第 {number} 行的 FAQ 缺少回复内容")
                if row.get("minimum_price_fen") is not None:
                    floors.append({"sku_id": row.get("sku_id"), "minimum_price_fen": row["minimum_price_fen"]})
                if row.get("discount_min_quantity") is not None or row.get("discount_unit_price_fen") is not None:
                    discounts.append({"sku_id": row.get("sku_id"), "min_quantity": row.get("discount_min_quantity"),
                                      "unit_price_fen": row.get("discount_unit_price_fen")})
                if any(row.get(column) is not None for column in ("region", "region_action", "region_surcharge_fen")):
                    rule = {"region": row.get("region"), "action": row.get("region_action"),
                            "surcharge_fen": row.get("region_surcharge_fen")}
                    key = (row.get("region") or "").casefold()
                    if key in regions and regions[key] != rule:
                        raise ValueError(f"第 {number} 行地区规则重复且不一致")
                    regions[key] = rule
            # Only columns explicitly included in the sheet replace existing values.
            # Adding a courier column must not silently erase an internal price floor.
            trade = deepcopy(base["trade_rules"])
            for field in ("condition", "condition_notes", "free_shipping", "base_shipping_fen", "courier", "dispatch_cutoff"):
                if field in headers:
                    trade[field] = product_values.get(field)
            if set(headers) & {"region", "region_action", "region_surcharge_fen"}:
                trade["regional_shipping"] = list(regions.values())
            bargain = trade.setdefault("bargain", {"mode": "human_only"})
            if "bargain_mode" in headers:
                bargain["mode"] = product_values.get("bargain_mode", "human_only")
            if "minimum_price_fen" in headers:
                bargain["minimum_prices"] = floors
            if set(headers) & {"discount_min_quantity", "discount_unit_price_fen"}:
                bargain["quantity_discounts"] = discounts
            if bargain["mode"] != "rules":
                if floors or discounts:
                    raise ValueError("填写议价金额时，bargain_mode 必须为 rules")
                bargain["minimum_prices"], bargain["quantity_discounts"] = [], []
            draft = CatalogPublish(**source.model_dump(), title=product_values.get("title", base.get("title", "")),
                source_text=product_values.get("source_text", base.get("source_text", "")), skus=skus,
                facts=facts if set(headers) & {"faq_text", "faq_aliases", "faq_question"} else base["facts"],
                trade_rules=trade, expected_version=current.version if current else 0)
            items.append(draft.model_dump(mode="json"))
        except ValidationError as error:
            for issue in error.errors(include_input=False)[:10]:
                location = issue["loc"]
                row = (group["rows"][location[1]][0] if len(location) > 1 and location[0] == "skus"
                       and isinstance(location[1], int) and location[1] < len(group["rows"]) else first_row)
                errors.append({"row": row, "field": ".".join(map(str, location)), "message": issue["msg"]})
        except ValueError as error:
            errors.append({"row": first_row, "field": "product", "message": str(error)})
    return {"items": items, "errors": errors, "row_count": len(rows), "can_publish": not errors and bool(items)}
