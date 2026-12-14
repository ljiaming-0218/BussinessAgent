import json
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.model_client import OpenAICompatibleModel


_BUYER_VISION_PROMPT = """你是电商客服视觉分析助手。请客观描述买家发来的图片内容，用于辅助人工客服快速核实。
严格要求：
1. 只陈述图片中清晰可见的事实（如商品破损位置、裂纹、缺件、尺子刻度数值、外包装状况），绝不猜测原因，绝不承诺退款或赔付。
2. 只输出一个 JSON 对象，字段如下：
   - summary: 不超过 120 字的客观图片摘要（必填）
   - detected_issue: 若有明显破损/裂纹/少件/污渍等写简短描述，否则 null
   - measured_cm: 若图片中有量尺测量尺寸写数值描述（如 "32cm"），否则 null
"""


class BuyerImageAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=240)
    detected_issue: str | None = Field(default=None, max_length=120)
    measured_cm: str | None = Field(default=None, max_length=60)


async def analyze_buyer_images(
    vision_model: OpenAICompatibleModel | None,
    image_urls: Sequence[str],
    *,
    buyer_text: str = "",
    max_output_tokens: int = 300,
) -> BuyerImageAnalysis | None:
    """Summarize buyer-sent images (damage or measurements); degrade safely if unavailable."""
    urls = [url.strip() for url in image_urls if url and url.strip()][:4]
    if not urls:
        return None
    if vision_model is None:
        return BuyerImageAnalysis(
            summary=f"买家发送了 {len(urls)} 张图片（视觉模型未配置，请人工查看原图核实）。"
        )
    user_text = json.dumps(
        {"buyer_message": buyer_text[:500], "image_count": len(urls)},
        ensure_ascii=False,
    )
    try:
        result = await vision_model.generate_with_images(
            _BUYER_VISION_PROMPT,
            user_text,
            urls,
            max_output_tokens=max_output_tokens,
        )
        if isinstance(result.payload, str):
            return BuyerImageAnalysis.model_validate_json(result.payload)
        return BuyerImageAnalysis.model_validate(result.payload)
    except (TimeoutError, ValidationError, Exception):
        return BuyerImageAnalysis(
            summary=f"买家发送了 {len(urls)} 张图片（自动识图暂不可用或超时，请人工查看原图核实）。"
        )
