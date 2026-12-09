import argparse
import asyncio
import logging
from collections.abc import Sequence
from hashlib import sha256
from math import ceil
from os import getenv
from pathlib import Path
from time import perf_counter
from typing import Self
from urllib.parse import urlsplit
from urllib.request import proxy_bypass_environment
from uuid import uuid4

from dotenv import load_dotenv
from openai import APITimeoutError, AsyncOpenAI, DefaultAsyncHttpxClient
from pydantic import ValidationError

from schemas.agent_decision import AgentDecision

from .graph import AgentLimits, AgentTurn, ModelRequest, ModelResult, build_agent_graph


logger = logging.getLogger(__name__)


class ModelConfigurationError(RuntimeError):
    pass


class ModelResponseError(RuntimeError):
    pass


class OpenAICompatibleModel:
    """Chat Completions adapter for an endpoint that supports JSON mode and token usage."""

    def __init__(self, client: AsyncOpenAI, model_name: str) -> None:
        self._client = client
        self._model_name = model_name

    @classmethod
    def _build_client(cls, api_key: str, model_name: str, base_url: str, limits: AgentLimits) -> Self:
        host = urlsplit(base_url).hostname
        no_proxy_lists = (getenv("BUSSINESS_AGENT_MODEL_NO_PROXY", ""), getenv("no_proxy", getenv("NO_PROXY", "")))
        http_client = None
        if host and any(proxy_bypass_environment(host, {"no": no_proxy}) for no_proxy in no_proxy_lists):
            http_client = DefaultAsyncHttpxClient(trust_env=False)
        client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=limits.model_seconds,
            max_retries=0,
            http_client=http_client,
        )
        return cls(client, model_name)

    @classmethod
    def from_env(cls, *, limits: AgentLimits | None = None) -> Self:
        api_key = getenv("BUSSINESS_AGENT_MODEL_API_KEY", "").strip()
        if not api_key or api_key == "<api-key>":
            raise ModelConfigurationError("请在 .env 中配置 BUSSINESS_AGENT_MODEL_API_KEY。")
        model_name = getenv("BUSSINESS_AGENT_MODEL_NAME", "gpt-4.1-mini").strip()
        if not model_name:
            raise ModelConfigurationError("请在 .env 中配置 BUSSINESS_AGENT_MODEL_NAME。")
        base_url = getenv("BUSSINESS_AGENT_MODEL_BASE_URL", "").strip() or "https://api.openai.com/v1"
        limits = limits or AgentLimits.from_env()
        return cls._build_client(api_key, model_name, base_url, limits)

    @classmethod
    def from_vision_env(cls, *, limits: AgentLimits | None = None) -> Self:
        api_key = (
            getenv("BUSSINESS_AGENT_VISION_MODEL_API_KEY", "").strip()
            or getenv("BUSSINESS_AGENT_MODEL_API_KEY", "").strip()
        )
        if not api_key or api_key == "<api-key>":
            raise ModelConfigurationError("请在 .env 中配置 BUSSINESS_AGENT_VISION_MODEL_API_KEY 或 BUSSINESS_AGENT_MODEL_API_KEY。")
        model_name = getenv("BUSSINESS_AGENT_VISION_MODEL_NAME", "").strip()
        if not model_name:
            raise ModelConfigurationError("请在 .env 中配置 BUSSINESS_AGENT_VISION_MODEL_NAME。")
        base_url = (
            getenv("BUSSINESS_AGENT_VISION_MODEL_BASE_URL", "").strip()
            or getenv("BUSSINESS_AGENT_MODEL_BASE_URL", "").strip()
            or "https://api.openai.com/v1"
        )
        limits = limits or AgentLimits.from_env()
        return cls._build_client(api_key, model_name, base_url, limits)

    @staticmethod
    def count_input_tokens(request: ModelRequest) -> int:
        """Conservatively estimate chat tokens across CJK and ASCII characters."""
        text = request.system_prompt + request.user_content
        estimated = sum(1.2 if ord(ch) > 127 else 0.35 for ch in text)
        return ceil(estimated) + 64

    async def generate(self, request: ModelRequest) -> ModelResult:
        return await self._complete_json(
            request.system_prompt,
            request.user_content,
            max_output_tokens=request.max_output_tokens,
        )

    async def generate_with_images(
        self,
        system_prompt: str,
        user_text: str,
        image_urls: Sequence[str],
        *,
        max_output_tokens: int,
    ) -> ModelResult:
        content: list[dict[str, object]] = [{"type": "text", "text": user_text}]
        for url in image_urls:
            content.append({"type": "image_url", "image_url": {"url": url}})
        return await self._complete_json(
            system_prompt,
            content,
            max_output_tokens=max_output_tokens,
        )

    async def _complete_json(
        self,
        system_prompt: str,
        user_content: str | list[dict[str, object]],
        *,
        max_output_tokens: int,
    ) -> ModelResult:
        start = perf_counter()
        prompt_version = sha256(system_prompt.encode("utf-8")).hexdigest()[:12]
        outcome = "ok"
        input_tokens = None
        output_tokens = None

        try:
            completion = await self._client.chat.completions.create(
                model=self._model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                max_completion_tokens=max_output_tokens,
            )
            if not completion.choices:
                raise ModelResponseError("empty_choices")

            choice = completion.choices[0]
            content = choice.message.content
            if choice.finish_reason != "stop" or choice.message.refusal or not content or not content.strip():
                raise ModelResponseError("incomplete_decision")

            usage = completion.usage
            if usage is None or usage.prompt_tokens is None or usage.completion_tokens is None:
                raise ModelResponseError("missing_token_usage")
            input_tokens = usage.prompt_tokens
            output_tokens = usage.completion_tokens
            return ModelResult(payload=content, input_tokens=input_tokens, output_tokens=output_tokens)
        except APITimeoutError as error:
            outcome = "timeout"
            raise TimeoutError("Model request timed out") from error
        except asyncio.CancelledError:
            outcome = "canceled"
            raise
        except ModelResponseError as error:
            outcome = str(error)
            raise
        except Exception as error:
            outcome = type(error).__name__
            raise
        finally:
            logger.log(
                logging.INFO if outcome == "ok" else logging.WARNING,
                "Agent model=%s prompt_version=%s outcome=%s elapsed_ms=%.0f input_tokens=%s output_tokens=%s",
                self._model_name,
                prompt_version,
                outcome,
                (perf_counter() - start) * 1000,
                input_tokens,
                output_tokens,
            )

    async def aclose(self) -> None:
        await self._client.close()


async def _run_demo(text: str, product_id: str) -> AgentDecision:
    from database.repository import DEMO_SHOP_ID

    from .demo_knowledge import DEMO_KNOWLEDGE

    turn = AgentTurn(text=text, conversation_id=uuid4(), shop_id=DEMO_SHOP_ID, product_id=product_id)
    limits = AgentLimits.from_env()
    model = OpenAICompatibleModel.from_env(limits=limits)
    try:
        graph = build_agent_graph(
            model.generate, count_input_tokens=model.count_input_tokens, knowledge=DEMO_KNOWLEDGE, limits=limits
        )
        result = await graph.ainvoke({"turn": turn})
        return result["decision"]
    finally:
        await model.aclose()


def main() -> None:
    from database.repository import DEFAULT_DEMO_PRODUCT_ID, DEMO_PRODUCT_SPECS

    parser = argparse.ArgumentParser(description="用演示知识调用模型并查看客服决策。")
    parser.add_argument("text", help="使用演示顾客问题，例如「大号多大」")
    parser.add_argument(
        "--product-id", choices=[spec[0] for spec in DEMO_PRODUCT_SPECS], default=DEFAULT_DEMO_PRODUCT_ID
    )
    args = parser.parse_args()
    load_dotenv(Path.cwd() / ".env")
    logging.basicConfig(level=logging.WARNING)
    logger.setLevel(logging.INFO)
    try:
        decision = asyncio.run(_run_demo(args.text, args.product_id))
    except ModelConfigurationError as error:
        parser.exit(2, f"{error}\n")
    except ValidationError:
        parser.exit(2, "演示问题应为 1 至 2,000 个字符。\n")
    print(decision.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
