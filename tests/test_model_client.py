import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import APITimeoutError

from agent.graph import ModelRequest
from agent.model_client import ModelConfigurationError, ModelResponseError, OpenAICompatibleModel


def _completion(*, content='{"action":"reply"}', finish_reason="stop", refusal=None, include_usage=True):
    message = SimpleNamespace(content=content, refusal=refusal)
    usage = SimpleNamespace(prompt_tokens=500, completion_tokens=75) if include_usage else None
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)], usage=usage)


def _client(completion):
    create = AsyncMock(return_value=completion)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return OpenAICompatibleModel(client, "demo-model"), create


def test_model_client_uses_json_and_passes_actual_usage_without_logging_input(caplog):
    model, create = _client(_completion())
    request = ModelRequest(system_prompt="样例系统提示 JSON", user_content="样例顾客内容", max_output_tokens=400)

    with caplog.at_level(logging.INFO, logger="agent.model_client"):
        result = asyncio.run(model.generate(request))

    assert json.loads(result.payload) == {"action": "reply"}
    assert result.input_tokens == 500
    assert result.output_tokens == 75
    create.assert_awaited_once_with(
        model="demo-model",
        messages=[
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": request.user_content},
        ],
        response_format={"type": "json_object"},
        max_completion_tokens=400,
    )
    assert "model=demo-model" in caplog.text
    assert "prompt_version=" in caplog.text and "output_tokens=75" in caplog.text
    assert request.system_prompt not in caplog.text and request.user_content not in caplog.text


@pytest.mark.parametrize(
    ("completion", "outcome"),
    [
        (SimpleNamespace(choices=[]), "empty_choices"),
        (_completion(finish_reason="length"), "incomplete_decision"),
        (_completion(content=" "), "incomplete_decision"),
        (_completion(refusal="refused"), "incomplete_decision"),
        (_completion(include_usage=False), "missing_token_usage"),
    ],
)
def test_model_client_rejects_incomplete_provider_responses(completion, outcome):
    model, _ = _client(completion)
    with pytest.raises(ModelResponseError, match=outcome):
        asyncio.run(model.generate(ModelRequest("JSON", "demo", 400)))


def test_model_client_maps_sdk_timeout_for_the_graph(caplog):
    model, create = _client(_completion())
    create.side_effect = APITimeoutError(httpx.Request("POST", "https://example.test/v1/chat/completions"))
    with pytest.raises(TimeoutError):
        asyncio.run(model.generate(ModelRequest("JSON", "demo", 400)))
    assert "outcome=timeout" in caplog.text


def test_model_client_reads_configuration_and_disables_sdk_retries(monkeypatch):
    constructor = Mock()
    monkeypatch.setattr("agent.model_client.AsyncOpenAI", constructor)
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_API_KEY", "demo-key")
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_NAME", "configured-model")
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_TIMEOUT_SECONDS", "90")
    monkeypatch.setenv("BUSSINESS_AGENT_TURN_TIMEOUT_SECONDS", "120")
    monkeypatch.delenv("BUSSINESS_AGENT_MODEL_NO_PROXY", raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")

    OpenAICompatibleModel.from_env()

    constructor.assert_called_once_with(
        api_key="demo-key", base_url="https://example.test/v1", timeout=90.0, max_retries=0, http_client=None
    )


@pytest.mark.parametrize(
    ("base_url", "direct"),
    [
        ("https://api-inference.modelscope.cn/v1", True),
        ("http://[::1]:8000/v1", True),
        ("https://direct.example.test/v1", True),
        ("https://api-inference.modelscope.cn.example.test/v1", False),
        ("https://api.openai.com/v1", False),
    ],
)
def test_model_client_bypasses_proxy_for_configured_hosts(base_url, direct, monkeypatch):
    constructor = Mock()
    transport = Mock()
    monkeypatch.setattr("agent.model_client.AsyncOpenAI", constructor)
    monkeypatch.setattr("agent.model_client.DefaultAsyncHttpxClient", transport)
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_API_KEY", "demo-key")
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_BASE_URL", base_url)
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_NO_PROXY", "api-inference.modelscope.cn,localhost,127.0.0.1,::1")
    monkeypatch.setenv("NO_PROXY", "direct.example.test")
    monkeypatch.setenv("no_proxy", "direct.example.test")

    OpenAICompatibleModel.from_env()

    if direct:
        transport.assert_called_once_with(trust_env=False)
        assert constructor.call_args.kwargs["http_client"] is transport.return_value
    else:
        transport.assert_not_called()
        assert constructor.call_args.kwargs["http_client"] is None


def test_model_client_requires_a_configured_api_key(monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_API_KEY", "<api-key>")
    with pytest.raises(ModelConfigurationError, match="BUSSINESS_AGENT_MODEL_API_KEY"):
        OpenAICompatibleModel.from_env()


def test_token_estimate_handles_chinese_without_byte_inflation():
    chinese = OpenAICompatibleModel.count_input_tokens(ModelRequest("", "中" * 3000, 400))
    ascii_count = OpenAICompatibleModel.count_input_tokens(ModelRequest("", "a" * 3000, 400))
    assert 3000 < chinese < 8000
    assert 750 < ascii_count < chinese


def test_vision_configuration_uses_separate_model_and_fallback_credentials(monkeypatch):
    constructor = Mock()
    monkeypatch.setattr("agent.model_client.AsyncOpenAI", constructor)
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_API_KEY", "text-key")
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_BASE_URL", "https://text.example/v1")
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_MODEL_API_KEY", "")
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_MODEL_BASE_URL", "")
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_MODEL_NAME", "vision-model")
    model = OpenAICompatibleModel.from_vision_env()
    assert model._model_name == "vision-model"
    assert constructor.call_args.kwargs["api_key"] == "text-key"
    assert constructor.call_args.kwargs["base_url"] == "https://text.example/v1"
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_MODEL_API_KEY", "vision-key")
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_MODEL_BASE_URL", "https://vision.example/v1")
    OpenAICompatibleModel.from_vision_env()
    assert constructor.call_args.kwargs["api_key"] == "vision-key"
    assert constructor.call_args.kwargs["base_url"] == "https://vision.example/v1"


def test_vision_request_assembles_images_and_preserves_usage():
    model, create = _client(_completion())
    result = asyncio.run(model.generate_with_images(
        "Return JSON", "提取尺寸", ["https://example.test/size.png"], max_output_tokens=200,
    ))
    assert create.call_args.kwargs["messages"][1]["content"] == [
        {"type": "text", "text": "提取尺寸"},
        {"type": "image_url", "image_url": {"url": "https://example.test/size.png"}},
    ]
    assert create.call_args.kwargs["max_completion_tokens"] == 200
    assert result.input_tokens == 500 and result.output_tokens == 75


def test_vision_requires_explicit_model_name(monkeypatch):
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_API_KEY", "text-key")
    monkeypatch.setenv("BUSSINESS_AGENT_MODEL_NAME", "text-only-model")
    monkeypatch.setenv("BUSSINESS_AGENT_VISION_MODEL_NAME", "")
    with pytest.raises(ModelConfigurationError, match="VISION_MODEL_NAME"):
        OpenAICompatibleModel.from_vision_env()


def test_vision_timeout_is_reported_without_retry():
    model, create = _client(_completion())
    create.side_effect = APITimeoutError(httpx.Request("POST", "https://example.test/v1/chat/completions"))
    with pytest.raises(TimeoutError):
        asyncio.run(model.generate_with_images("JSON", "尺寸", ["https://example.test/a.png"], max_output_tokens=100))
    assert create.await_count == 1
