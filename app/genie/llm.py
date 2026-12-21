"""LLM access through the OpenAI-compatible chat API, which Gemini, Groq and OpenRouter all
offer. Switching provider is configuration only (LLM_PROVIDER, LLM_MODEL, key)."""

import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

PROVIDERS = {
    # provider: (base_url, env var holding the key, default model)
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY", "gemini-2.5-flash"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "google/gemini-2.5-flash"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", "gpt-4.1-mini"),
}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    usage_estimated: bool = False


@dataclass
class LLMEvent:
    """Streamed out of the model: either a text delta or, at the end, the full result."""

    text: str = ""
    result: LLMResult | None = None


class ChatLLM(Protocol):
    model: str

    def stream(self, messages: list[dict], tools: list[dict], allow_tools: bool) -> AsyncIterator[LLMEvent]: ...


def _estimate_tokens(obj: Any) -> int:
    return max(1, len(json.dumps(obj, ensure_ascii=False)) // 4)


class OpenAICompatLLM:
    def __init__(self, provider: str | None = None, model: str | None = None, api_key: str | None = None):
        from openai import AsyncOpenAI

        self.provider = (provider or (os.getenv("LLM_PROVIDER") or "gemini")).lower()
        if self.provider not in PROVIDERS:
            raise ValueError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}")
        base_url, key_env, default_model = PROVIDERS[self.provider]
        key = api_key or os.getenv(key_env) or os.getenv("LLM_API_KEY")
        if not key:
            raise RuntimeError(f"Set {key_env} (or LLM_API_KEY) to use Genie with provider '{self.provider}'")
        self.model = model or os.getenv("LLM_MODEL") or default_model
        self.client = AsyncOpenAI(api_key=key, base_url=os.getenv("LLM_BASE_URL") or base_url, timeout=60, max_retries=2)

    async def stream(self, messages: list[dict], tools: list[dict], allow_tools: bool) -> AsyncIterator[LLMEvent]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0.2,
        }
        if tools and allow_tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        stream = await self.client.chat.completions.create(**kwargs)

        result = LLMResult()
        partial: dict[int, dict] = {}  # tool-call fragments arrive in pieces, keyed by index
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                result.input_tokens = chunk.usage.prompt_tokens or 0
                result.output_tokens = chunk.usage.completion_tokens or 0
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                result.text += delta.content
                yield LLMEvent(text=delta.content)
            for tc in delta.tool_calls or []:
                slot = partial.setdefault(tc.index or 0, {"id": "", "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments

        for i, slot in sorted(partial.items()):
            try:
                args = json.loads(slot["args"]) if slot["args"].strip() else {}
            except json.JSONDecodeError:
                args = {"_unparseable_arguments": slot["args"]}
            result.tool_calls.append(ToolCall(id=slot["id"] or f"call_{i}", name=slot["name"], arguments=args))

        if not result.input_tokens:  # some providers omit usage when streaming
            result.input_tokens = _estimate_tokens(messages) + _estimate_tokens(tools)
            result.output_tokens = _estimate_tokens(result.text) + _estimate_tokens([t.arguments for t in result.tool_calls])
            result.usage_estimated = True
        yield LLMEvent(result=result)


def price_per_million() -> tuple[float, float]:
    """USD per 1M input/output tokens, for the cost column of the evals. Set to your model's list price."""
    return float(os.getenv("LLM_PRICE_INPUT_PER_M") or 0.30), float(os.getenv("LLM_PRICE_OUTPUT_PER_M") or 2.50)


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    pin, pout = price_per_million()
    return input_tokens / 1e6 * pin + output_tokens / 1e6 * pout
