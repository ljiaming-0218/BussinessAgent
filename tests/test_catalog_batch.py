import csv
from io import BytesIO, StringIO

from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

from database.repository import ConversationRepository
from schemas.catalog import CatalogPublish
from server.catalog_batch import BatchInputError, build_preview, read_table, template_csv
from server.main import app


def table(headers, rows):
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(headers)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def workbook(headers, rows, extra_sheet=False):
    book = Workbook()
    sheet = book.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    if extra_sheet:
        book.create_sheet("其他")
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


def test_csv_and_xlsx_read_same_unicode_rows():
    headers = ["source_url", "sku_id", "sku_name", "price_fen"]
    rows = [["https://shop.example/box", "s", "小号", 1990]]
    csv_headers, csv_rows = read_table(table(headers, rows), "商品.csv")
    xlsx_headers, xlsx_rows = read_table(workbook(headers, rows), "商品.xlsx")
    assert csv_headers == xlsx_headers
    assert csv_rows[0][0] == xlsx_rows[0][0] == 2
    assert csv_rows[0][1]["sku_name"] == xlsx_rows[0][1]["sku_name"] == "小号"
    assert xlsx_rows[0][1]["price_fen"] == 1990


@pytest.mark.parametrize("case", ["duplicate_header", "unknown_header", "missing_header", "excess_cells", "too_many_rows",
                                 "bad_encoding", "wrong_extension", "formula", "multi_sheet", "broken_excel", "broken_xml"])
def test_rejects_invalid_tables(case):
    headers, rows = ["source_url", "sku_id", "sku_name"], [["https://shop.example/a", "s", "小号"]]
    filename = "test.csv"
    if case == "duplicate_header":
        headers.append("sku_id")
    elif case == "unknown_header":
        headers.append("shop_id")
    elif case == "missing_header":
        headers.remove("sku_id")
    elif case == "excess_cells":
        rows[0].append("多余")
    elif case == "too_many_rows":
        rows *= 501
    data = table(headers, rows)
    if case == "bad_encoding":
        data = b"\xff\xfeinvalid"
    elif case == "wrong_extension":
        filename = "data.xls"
    elif case == "formula":
        filename, data = "data.xlsx", workbook(headers, [["=HYPERLINK(\"http://example.test\")", "s", "小号"]])
    elif case == "multi_sheet":
        filename, data = "data.xlsx", workbook(headers, rows, extra_sheet=True)
    elif case == "broken_excel":
        filename, data = "data.xlsx", b"broken"
    elif case == "broken_xml":
        from zipfile import ZipFile
        original = workbook(headers, rows)
        stream = BytesIO()
        with ZipFile(BytesIO(original)) as source, ZipFile(stream, "w") as target:
            for name in source.namelist():
                target.writestr(name, b"<broken" if name == "xl/workbook.xml" else source.read(name))
        filename, data = "data.xlsx", stream.getvalue()
    with pytest.raises(BatchInputError):
        read_table(data, filename)


def test_template_preview_is_draft_only_and_roundtrips_rules(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    result = build_preview(repository, "demo-shop", template_csv(), "template.csv")
    assert result["can_publish"] and result["row_count"] == 2
    assert repository.list_catalog_products("demo-shop") == []
    draft = result["items"][0]
    assert len(draft["skus"]) == 2 and draft["skus"][0]["price_fen"] == 1990
    assert draft["trade_rules"]["regional_shipping"][1]["action"] == "no_delivery"
    assert draft["trade_rules"]["bargain"]["mode"] == "human_only"


def test_error_points_to_invalid_sku_row_and_blocks_whole_preview(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    headers = ["source_url", "title", "sku_id", "sku_name", "length_cm", "faq_aliases", "faq_text"]
    rows = [["https://shop.example/a", "收纳盒", "s", "小号", "25", "材质", "PET"],
            ["https://shop.example/a", "收纳盒", "l", "大号", "-1", "", ""]]
    result = build_preview(repository, "demo-shop", table(headers, rows), "test.csv")
    assert not result["can_publish"]
    assert any(error["row"] == 3 and "skus.1.outer_cm.length" == error["field"] for error in result["errors"])
    assert repository.list_catalog_products("demo-shop") == []
    money_headers = ["source_url", "sku_id", "sku_name", "price_fen"]
    money = build_preview(repository, "demo-shop", table(money_headers, [["https://shop.example/a", "s", "小号", "19.90"]]), "test.csv")
    assert money["errors"][0]["row"] == 2 and money["errors"][0]["field"] == "price_fen"


def test_courier_only_import_preserves_other_rules_and_faq(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    seed = CatalogPublish(source_url="https://shop.example/a", title="收纳盒", expected_version=0,
        facts=[{"aliases": ["材质"], "text": "PET"}], skus=[{"sku_id": "s", "name": "小号", "price_fen": 1990}],
        trade_rules={"free_shipping": True, "courier": "旧快递", "bargain": {"mode": "rules",
                     "minimum_prices": [{"sku_id": "s", "minimum_price_fen": 1700}]}})
    repository.publish_catalog_product("demo-shop", "staff", seed)
    headers = ["source_url", "sku_id", "sku_name", "price_fen", "courier"]
    result = build_preview(repository, "demo-shop", table(headers, [[str(seed.source_url), "s", "小号", 2090, "中通"]]), "update.csv")
    assert result["can_publish"], result["errors"]
    draft = result["items"][0]
    assert draft["expected_version"] == 1 and draft["facts"][0]["text"] == "PET"
    assert draft["trade_rules"]["courier"] == "中通" and draft["trade_rules"]["free_shipping"] is True
    assert draft["trade_rules"]["bargain"]["minimum_prices"][0]["minimum_price_fen"] == 1700
    isolated = build_preview(repository, "demo-shop-b", table(headers, [[str(seed.source_url), "s", "小号", 2090, "中通"]]), "update.csv")
    assert not isolated["can_publish"]  # No other-shop title/FAQ is used as a fallback.


def test_rule_columns_reject_prices_without_rules_mode(test_database_url):
    repository = ConversationRepository(test_database_url)
    repository.initialize()
    headers = ["source_url", "title", "sku_id", "sku_name", "price_fen", "faq_aliases", "faq_text", "minimum_price_fen"]
    result = build_preview(repository, "demo-shop", table(headers, [["https://shop.example/a", "收纳盒", "s", "小号", 1990, "材质", "PET", 1700]]), "test.csv")
    assert not result["can_publish"]


@pytest.fixture
def batch_client(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "batch-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    with TestClient(app) as client:
        yield client, {"Authorization": "Bearer batch-test"}


def test_import_preview_auth_and_explicit_publish(batch_client):
    client, headers = batch_client
    path = "/api/v1/desk/products"
    assert client.get(f"{path}/import-template").status_code == 401
    assert client.post(f"{path}/import-preview", files={"file": ("test.csv", template_csv())}).status_code == 401
    download = client.get(f"{path}/import-template", headers=headers)
    assert download.status_code == 200 and download.content.startswith(b"\xef\xbb\xbf")
    preview = client.post(f"{path}/import-preview", headers=headers, files={"file": ("test.csv", download.content)})
    assert preview.status_code == 200 and preview.json()["can_publish"]
    assert client.get(path, headers=headers).json()["items"] == []
    saved = client.post(f"{path}/batch-publish", headers=headers, json={"items": preview.json()["items"]})
    assert saved.status_code == 200 and len(saved.json()) == 1
    assert client.post(f"{path}/batch-publish", headers=headers, json={"items": saved.json()}).status_code == 422
    assert client.post(f"{path}/batch-publish", headers=headers, json={"items": preview.json()["items"] * 2}).status_code == 422


def test_batch_conflict_rolls_back_earlier_insert(batch_client):
    client, headers = batch_client
    path = "/api/v1/desk/products"
    initial = {"source_url": "https://shop.example/existing", "title": "现有商品",
               "facts": [{"aliases": ["材质"], "text": "PET"}], "expected_version": 0}
    assert client.post(path, headers=headers, json=initial).status_code == 200
    # Force the new product to sort before the stale update, exercising rollback after a write.
    from schemas.catalog import CatalogSource
    old_key = CatalogSource(source_url=initial["source_url"]).product_key
    new_url = next(f"https://shop.example/new-{i}" for i in range(100)
                   if CatalogSource(source_url=f"https://shop.example/new-{i}").product_key < old_key)
    new = {**initial, "source_url": new_url, "title": "新商品"}
    stale = {**initial, "title": "错误的旧版本更新"}
    response = client.post(f"{path}/batch-publish", headers=headers, json={"items": [new, stale]})
    assert response.status_code == 409
    listed = client.get(path, headers=headers).json()["items"]
    assert len(listed) == 1 and listed[0]["title"] == "现有商品"


def test_validate_checks_full_form_without_publishing(batch_client):
    client, headers = batch_client
    payload = {"source_url": "https://shop.example/a", "title": "收纳盒", "expected_version": 0,
               "facts": [{"aliases": ["材质"], "text": "PET"}], "skus": [{"sku_id": "s", "name": "小号", "price_fen": 1990}]}
    assert client.post("/api/v1/desk/products/validate", headers=headers, json=payload).status_code == 200
    payload["skus"][0]["price_fen"] = -1
    assert client.post("/api/v1/desk/products/validate", headers=headers, json=payload).status_code == 422
    assert client.get("/api/v1/desk/products", headers=headers).json()["items"] == []


@pytest.mark.parametrize("case", ["wrong_media", "oversized_file", "extra_file"])
def test_import_upload_limits(batch_client, case):
    client, headers = batch_client
    url = "/api/v1/desk/products/import-preview"
    if case == "wrong_media":
        response = client.post(url, headers=headers, json={})
        expected = 415
    elif case == "oversized_file":
        response = client.post(url, headers=headers, files={"file": ("a.csv", b"x" * (5 * 1024 * 1024 + 1))})
        expected = 413
    else:
        response = client.post(url, headers=headers, files=[("file", ("a.csv", template_csv())), ("file", ("b.csv", template_csv()))])
        expected = 400
    assert response.status_code == expected
    assert client.get("/api/v1/desk/products", headers=headers).json()["items"] == []
