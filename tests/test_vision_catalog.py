import asyncio
from copy import deepcopy
from io import BytesIO
import json

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from pydantic import ValidationError

from agent.graph import AgentLimits, ModelResult
from agent.model_client import ModelConfigurationError
from agent.vision_catalog import VisionBudgetError, VisionCatalogError, generate_vision_catalog
from schemas.catalog_vision import CatalogVisionRequest, VisionImageSource
from server.main import app
from server.vision_images import MAX_IMAGE_BYTES, VisionImageError, prepare_image_urls, prepare_uploaded_image


def png():
    image = BytesIO()
    Image.new("RGB", (12, 8), "white").save(image, "PNG")
    return image.getvalue()


def extraction():
    return {
        "skus": [{"sku": {"sku_id": "large", "name": "大号", "material": "PET", "outer_cm": {"length": "35"}},
                  "sources": [{"image_id": 1, "excerpt": "大号 长35cm PET", "region": "参数表"}]}],
        "facts": [{"question": "是什么材质？", "aliases": ["材质"], "image_id": 1, "excerpt": "PET材质"}],
        "warnings": [],
    }


class VisionModel:
    def __init__(self, payload=None, *, input_tokens=500, output_tokens=200, error=None):
        self.payload = extraction() if payload is None else payload
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.error = error
        self.calls = []
        self.closed = 0

    def count_input_tokens(self, request):
        return 500

    async def generate_with_images(self, prompt, text, image_urls, *, max_output_tokens):
        self.calls.append((json.loads(text), image_urls, max_output_tokens))
        if self.error:
            raise self.error
        return ModelResult(self.payload, self.output_tokens, self.input_tokens)

    async def aclose(self):
        self.closed += 1


def request_payload():
    return {"title": "收纳盒", "source_url": "https://shop.example/p1-vision",
            "image_urls": ["https://img.alicdn.com/example.png"]}


def run_model(model, limits=AgentLimits()):
    return asyncio.run(generate_vision_catalog(
        model, "收纳盒", ["data:image/png;base64,fixture"],
        [VisionImageSource(image_id=1, image_sha256="a" * 64)], limits,
    ))


def test_vision_sources_are_bound_by_server_and_faq_uses_excerpt():
    skus, facts, warnings = run_model(VisionModel())
    assert facts[0].text == "PET材质"
    assert facts[0].image_evidence[0].image_sha256 == "a" * 64
    assert skus[0].image_evidence[0].region == "参数表"
    assert skus[0].pack_count is None
    assert warnings == []


@pytest.mark.parametrize("case", ["missing_image", "duplicate_sku", "invalid_dimensions", "bad_json",
                                 "unknown_field", "fabricated_metadata"])
def test_vision_rejects_invalid_or_ungrounded_structures(case):
    payload = extraction()
    if case == "missing_image":
        payload["facts"][0]["image_id"] = 2
    elif case == "duplicate_sku":
        payload["skus"].append(deepcopy(payload["skus"][0]))
    elif case == "invalid_dimensions":
        payload["skus"][0]["sku"]["outer_cm"]["length"] = "-5"
    elif case == "bad_json":
        payload = "not json"
    elif case == "unknown_field":
        payload["trade_rules"] = {"bargain": {"mode": "fixed_price"}}
    elif case == "fabricated_metadata":
        payload["skus"][0]["sku"]["image_evidence"] = [
            {"image_id": 1, "image_url": "https://unrelated.example/1.png", "excerpt": "伪造"},
        ]
    with pytest.raises(VisionCatalogError):
        run_model(VisionModel(payload))


@pytest.mark.parametrize(("input_tokens", "output_tokens"), [(9000, 100), (None, 100), (-1, 100), (100, 1001), (100, -1)])
def test_vision_rejects_invalid_actual_usage(input_tokens, output_tokens):
    with pytest.raises(VisionCatalogError):
        run_model(VisionModel(input_tokens=input_tokens, output_tokens=output_tokens))


def test_vision_preflight_budget_stops_model_call():
    model = VisionModel()
    with pytest.raises(VisionBudgetError):
        run_model(model, AgentLimits(input_tokens=1000))
    assert model.calls == []


def test_vision_enforces_wall_clock_timeout():
    class SlowModel(VisionModel):
        async def generate_with_images(self, *args, **kwargs):
            await asyncio.sleep(1)

    with pytest.raises(TimeoutError):
        run_model(SlowModel(), AgentLimits(model_seconds=0.01))


@pytest.mark.parametrize("url", ["http://img.alicdn.com/a.png", "https://127.0.0.1/a.png", "https://[::1]/a.png",
                                "https://user:pass@img.alicdn.com/a.png", "https://localhost/a.png",
                                "https://img.alicdn.com:444/a.png"])
def test_rejects_nonpublic_or_credentialed_urls(url):
    with pytest.raises(ValidationError):
        CatalogVisionRequest(**{**request_payload(), "image_urls": [url]})


def test_url_allowlist_is_exact_and_uploads_are_validated(monkeypatch):
    payload = request_payload()
    payload["image_urls"] = ["https://img.alicdn.com.attacker.example/a.png"]
    with pytest.raises(VisionImageError):
        prepare_image_urls(CatalogVisionRequest(**payload))
    image = prepare_uploaded_image(png(), "image/png", 1)
    assert image.model_url.startswith("data:image/png;base64,")
    assert len(image.source.image_sha256) == 64
    assert image.source.image_url is None
    with pytest.raises(VisionImageError):
        prepare_uploaded_image(png(), "image/jpeg", 1)
    with pytest.raises(VisionImageError):
        prepare_uploaded_image(b"<svg>not a raster</svg>", "image/png", 1)
    with pytest.raises(VisionImageError):
        prepare_uploaded_image(b"x" * (MAX_IMAGE_BYTES + 1), "image/png", 1)
    monkeypatch.setattr("server.vision_images.MAX_IMAGE_PIXELS", 10)
    with pytest.raises(VisionImageError):
        prepare_uploaded_image(png(), "image/png", 1)


@pytest.fixture
def vision_client(configure_test_database, monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "vision-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_IMAGE_HOSTS", "img.alicdn.com")
    model = VisionModel()
    monkeypatch.setattr("routes.catalog_vision.OpenAICompatibleModel.from_vision_env", lambda **_: model)
    with TestClient(app) as client:
        yield client, {"Authorization": "Bearer vision-test"}, model


def test_url_draft_does_not_publish_and_manual_publish_persists_image_evidence(vision_client):
    client, headers, model = vision_client
    url = "/api/v1/desk/products"
    assert client.post(f"{url}/vision-draft", json=request_payload()).status_code == 401
    assert model.calls == []
    response = client.post(f"{url}/vision-draft", headers=headers, json=request_payload())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["requires_review"] is True and result["expected_version"] == 0
    assert "trade_rules" not in result["draft"]
    assert client.get(url, headers=headers).json()["items"] == []
    assert model.closed == 1
    assert model.calls[0][1] == request_payload()["image_urls"]
    saved = client.post(url, headers=headers, json={**result["draft"], "expected_version": 0})
    assert saved.status_code == 200
    listed = client.get(url, headers=headers).json()["items"][0]
    assert listed["facts"][0]["image_evidence"][0]["image_url"] == request_payload()["image_urls"][0]
    assert listed["skus"][0]["image_evidence"][0]["excerpt"] == "大号 长35cm PET"
    another = client.post(f"{url}/vision-draft", headers=headers, json=request_payload()).json()
    assert another["expected_version"] == 1
    assert client.get(url, headers=headers).json()["items"][0]["version"] == 1


def test_multipart_upload_is_hashed_not_stored_in_draft(vision_client):
    client, headers, model = vision_client
    url = "/api/v1/desk/products/vision-draft/upload"
    files = {"images": ("detail.png", png(), "image/png")}
    fields = {"title": "收纳盒", "source_url": "https://shop.example/p1-upload"}
    assert client.post(url, data=fields, files=files).status_code == 401
    response = client.post(url, headers=headers, data=fields, files=files)
    assert response.status_code == 200, response.text
    assert response.json()["sources"][0]["image_sha256"]
    assert "base64" not in response.text
    assert model.calls[0][1][0].startswith("data:image/png;base64,")
    assert model.closed == 1


@pytest.mark.parametrize(("case", "status"), [("invalid_file", 422), ("too_large", 413), ("wrong_type", 415), ("too_many", 400)])
def test_bad_uploads_never_call_model(vision_client, case, status):
    client, headers, model = vision_client
    url = "/api/v1/desk/products/vision-draft/upload"
    data = {"title": "收纳盒", "source_url": "https://shop.example/upload"}
    if case == "wrong_type":
        response = client.post(url, headers=headers, json=data)
    else:
        content = b"invalid" if case == "invalid_file" else b"x" * (MAX_IMAGE_BYTES + 1) if case == "too_large" else png()
        files = [("images", ("a.png", content, "image/png"))] * (5 if case == "too_many" else 1)
        response = client.post(url, headers=headers, data=data, files=files)
    assert response.status_code == status
    assert model.calls == [] and model.closed == 0


@pytest.mark.parametrize(("failure", "status"), [(TimeoutError(), 504), (RuntimeError("provider failed"), 502)])
def test_provider_failure_closes_client_and_does_not_publish(vision_client, failure, status):
    client, headers, model = vision_client
    model.error = failure
    response = client.post("/api/v1/desk/products/vision-draft", headers=headers, json=request_payload())
    assert response.status_code == status
    assert model.closed == 1
    assert client.get("/api/v1/desk/products", headers=headers).json()["items"] == []


def test_missing_vision_configuration_returns_503(vision_client, monkeypatch):
    client, headers, _ = vision_client

    def unavailable(**kwargs):
        raise ModelConfigurationError("missing vision model")

    monkeypatch.setattr("routes.catalog_vision.OpenAICompatibleModel.from_vision_env", unavailable)
    assert client.post("/api/v1/desk/products/vision-draft", headers=headers, json=request_payload()).status_code == 503


def test_chunked_upload_limit_applies_without_content_length(vision_client, monkeypatch):
    client, headers, model = vision_client
    monkeypatch.setattr("routes.catalog_vision.MAX_UPLOAD_BYTES", 200)

    def chunks():
        yield b'--test-boundary\r\nContent-Disposition: form-data; name="images"; filename="a.png"\r\nContent-Type: image/png\r\n\r\n'
        yield b"x" * 300
        yield b"\r\n--test-boundary--\r\n"

    response = client.post(
        "/api/v1/desk/products/vision-draft/upload", content=chunks(),
        headers={**headers, "Content-Type": "multipart/form-data; boundary=test-boundary"},
    )
    assert response.status_code == 413
    assert model.calls == []


def test_invalid_model_response_never_publishes(vision_client):
    client, headers, model = vision_client
    model.payload["facts"][0]["image_id"] = 2
    response = client.post("/api/v1/desk/products/vision-draft", headers=headers, json=request_payload())
    assert response.status_code == 502
    assert model.closed == 1
    assert client.get("/api/v1/desk/products", headers=headers).json()["items"] == []


def test_vision_keeps_pre_inference_version_for_publish_conflict(vision_client):
    from schemas.catalog import CatalogPublish
    client, headers, model = vision_client
    url = "/api/v1/desk/products"
    seed = {"source_url": request_payload()["source_url"], "title": "收纳盒",
            "facts": [{"aliases": ["材质"], "text": "PET材质"}], "expected_version": 0}
    assert client.post(url, headers=headers, json=seed).status_code == 200
    original_generate = model.generate_with_images

    async def update_during_inference(*args, **kwargs):
        app.state.conversation_repository.publish_catalog_product(
            "demo-shop", "staff", CatalogPublish(**{**seed, "title": "收纳盒新版", "expected_version": 1}),
        )
        return await original_generate(*args, **kwargs)

    model.generate_with_images = update_during_inference
    response = client.post(f"{url}/vision-draft", headers=headers, json=request_payload())
    assert response.status_code == 200
    draft = response.json()
    assert draft["expected_version"] == 1
    assert client.post(url, headers=headers, json={**draft["draft"], "expected_version": 1}).status_code == 409
    assert client.get(url, headers=headers).json()["items"][0]["title"] == "收纳盒新版"
