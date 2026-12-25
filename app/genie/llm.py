"""LLM access through the OpenAI-compatible chat API, which Gemini, Groq and OpenRouter all
offer. Switching provider is configuration only (LLM_PROVIDER, LLM_MODEL, key), and
LLM_FALLBACK_PROVIDER names a backup used while the main provider is rate-limited or down."""

import json
import logging
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

PROVIDERS = {
    # provider: (base_url, env var holding the key, default model)
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY", "gemini-3.5-flash-lite"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "google/gemini-2.5-flash"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", "gpt-4.1-mini"),
    "nvidia": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "nvidia/nemotron-3-ultra-550b-a55b"),
}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Provider-specific data that must be sent back with this call, e.g. Gemini 3's thought_signature.
    extra_content: dict | None = None


@dataclass
class LLMResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    usage_estimated: bool = False
    # The model tried to call a tool in a round where none were offered, and the provider refused it.
    stray_tool_call: bool = False


@dataclass
class LLMEvent:
    """Streamed out of the model: either a text delta or, at the end, the full result."""

    text: str = ""
    result: LLMResult | None = None


log = logging.getLogger("twiggy.llm")


class ChatLLM(Protocol):
    model: str

    def stream(self, messages: list[dict], tools: list[dict], allow_tools: bool) -> AsyncIterator[LLMEvent]: ...


def _estimate_tokens(obj: Any) -> int:
    return max(1, len(json.dumps(obj, ensure_ascii=False)) // 4)


class OpenAICompatLLM:
    def __init__(self, provider: str | None = None, model: str | None = None, api_key: str | None = None,
                 max_retries: int = 2):
        from openai import AsyncOpenAI

        self.provider = (provider or (os.getenv("LLM_PROVIDER") or "gemini")).lower()
        if self.provider not in PROVIDERS:
            raise ValueError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}")
        base_url, key_env, default_model = PROVIDERS[self.provider]
        key = api_key or os.getenv(key_env) or os.getenv("LLM_API_KEY")
        if not key:
            raise RuntimeError(f"Set {key_env} (or LLM_API_KEY) to use Genie with provider '{self.provider}'")
        # LLM_MODEL and LLM_BASE_URL configure the main provider only, never an explicitly named one
        # (the backup), which would otherwise be sent the main provider's model name.
        self.model = model or (os.getenv("LLM_MODEL") if provider is None else None) or default_model
        if provider is None:
            base_url = os.getenv("LLM_BASE_URL") or base_url
        self.client = AsyncOpenAI(api_key=key, base_url=base_url, timeout=60,
                                  max_retries=max_retries)

    async def stream(self, messages: list[dict], tools: list[dict], allow_tools: bool) -> AsyncIterator[LLMEvent]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0.2,
        }
        if tools and allow_tools:
            # Gemini's OpenAI-compatible endpoint is pickier about type unions, so it gets plain types.
            kwargs["tools"] = strip_nullable(tools) if self.provider == "gemini" else tools
            kwargs["tool_choice"] = "auto"
        kwargs["messages"] = _fit_history(messages, self.provider)
        result = LLMResult()
        partial: dict[int, dict] = {}  # tool-call fragments arrive in pieces, keyed by index
        async for chunk in self._chunks(kwargs, result):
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
                if tc.index is not None:
                    key = tc.index
                elif tc.id and not any(s["id"] == tc.id for s in partial.values()):
                    key = len(partial)  # Gemini sends whole calls with index=null: one slot per id
                else:
                    key = max(partial, default=0)
                slot = partial.setdefault(key, {"id": "", "name": "", "args": "", "extra": None})
                extra = (tc.model_extra or {}).get("extra_content")
                if extra:
                    slot["extra"] = extra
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
            result.tool_calls.append(ToolCall(id=slot["id"] or f"call_{i}", name=slot["name"], arguments=args,
                                              extra_content=slot["extra"]))

        if not result.input_tokens:  # some providers omit usage when streaming
            result.input_tokens = _estimate_tokens(messages) + _estimate_tokens(tools)
            result.output_tokens = _estimate_tokens(result.text) + _estimate_tokens([t.arguments for t in result.tool_calls])
            result.usage_estimated = True
        yield LLMEvent(result=result)

    async def _chunks(self, kwargs: dict[str, Any], result: LLMResult) -> AsyncIterator[Any]:
        """The raw stream. Groq answers with an error when the model calls a tool in a round that
        offered none; that ends the round (flagged on the result) instead of failing the turn."""
        from openai import APIError

        try:
            async for chunk in await self.client.chat.completions.create(**kwargs):
                yield chunk
        except APIError as exc:
            if "tools" in kwargs or not _is_stray_tool_call(exc):
                raise
            log.info("%s called a tool in a round without tools; ending the round", self.model)
            result.stray_tool_call = True


# Gemini's documented placeholder for tool calls it did not make itself (e.g. made by the main
# model before a switch to the Gemini backup), which carry no thought_signature.
GEMINI_FOREIGN_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _fit_history(messages: list[dict], provider: str) -> list[dict]:
    """Gemini needs every earlier tool call to carry extra_content (its thought_signature); other
    providers must not get that Gemini-only field."""
    out = []
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                c = {k: v for k, v in c.items() if k != "extra_content"} | (
                    {"extra_content": c.get("extra_content") or GEMINI_FOREIGN_SIGNATURE} if provider == "gemini" else {})
                calls.append(c)
            m = {**m, "tool_calls": calls}
        out.append(m)
    return out


def strip_nullable(schema: Any) -> Any:
    """Turn {"type": [X, "null"]} back into {"type": X} (and drop None from enums)."""
    if isinstance(schema, dict):
        out = {k: strip_nullable(v) for k, v in schema.items()}
        t = out.get("type")
        if isinstance(t, list) and "null" in t:
            rest = [x for x in t if x != "null"]
            out["type"] = rest[0] if len(rest) == 1 else rest
            if "enum" in out:
                out["enum"] = [e for e in out["enum"] if e is not None]
        return out
    if isinstance(schema, list):
        return [strip_nullable(s) for s in schema]
    return schema


def _is_stray_tool_call(exc: Exception) -> bool:
    """Groq's "Tool choice is none, but model called a tool"."""
    return "model called a tool" in str(exc).lower()


def _is_rejected_tool_call(exc: Exception) -> bool:
    """Groq checks its own model's tool calls against the schema and fails the request if one doesn't fit."""
    return getattr(exc, "code", None) == "tool_use_failed" or "tool call validation failed" in str(exc).lower()


def _is_outage(exc: Exception) -> bool:
    """Rate limited, unreachable, timed out or a 5xx: worth trying the backup. A 400 is not."""
    import openai

    return isinstance(exc, (openai.RateLimitError, openai.APIConnectionError, openai.APITimeoutError,
                            openai.InternalServerError))


class FallbackLLM:
    """Main provider first; on a rate limit or outage, the same call goes to the backup. A switch
    only happens before any text was streamed, so a reply is never half one model, half another.
    After an outage the backup is used for COOLDOWN_SECONDS without asking the main one again, so a
    slow failure (a timeout) is not paid on every round. A malformed tool call from the main model
    also goes to the backup, but only for that call."""

    COOLDOWN_SECONDS = 60

    def __init__(self, primary: ChatLLM, backup: ChatLLM):
        self.primary, self.backup = primary, backup
        self.provider = getattr(primary, "provider", "")
        self.model = primary.model
        self._primary_down_until = 0.0
        self.last_used = self.primary

    async def stream(self, messages: list[dict], tools: list[dict], allow_tools: bool) -> AsyncIterator[LLMEvent]:
        if time.monotonic() >= self._primary_down_until:
            sent_text = False
            try:
                self.last_used = self.primary
                async for ev in self.primary.stream(messages, tools, allow_tools):
                    sent_text |= bool(ev.text)
                    yield ev
                return
            except Exception as exc:
                outage = _is_outage(exc)
                if sent_text or not (outage or _is_rejected_tool_call(exc)):
                    raise
                if outage:
                    self._primary_down_until = time.monotonic() + self.COOLDOWN_SECONDS
                log.warning("%s unavailable (%s); using backup %s", self.primary.model, type(exc).__name__,
                            self.backup.model)
        self.last_used = self.backup
        async for ev in self.backup.stream(messages, tools, allow_tools):
            yield ev


def build_llm() -> ChatLLM:
    """The configured provider, wrapped with LLM_FALLBACK_PROVIDER as a backup when that is set."""
    backup_name = (os.getenv("LLM_FALLBACK_PROVIDER") or "").strip().lower()
    if not backup_name:
        return OpenAICompatLLM()
    # With a backup, a 429 goes straight to it instead of waiting out the retries.
    primary = OpenAICompatLLM(max_retries=0)
    _, key_env, default_model = PROVIDERS[backup_name]
    backup_key = os.getenv(key_env)
    if not backup_key or backup_key.startswith("paste-"):
        log.warning("LLM_FALLBACK_PROVIDER=%s but %s is not set; running without a backup", backup_name, key_env)
        return OpenAICompatLLM()
    backup = OpenAICompatLLM(provider=backup_name, model=os.getenv("LLM_FALLBACK_MODEL") or default_model,
                             api_key=backup_key)
    return FallbackLLM(primary, backup)


def price_per_million() -> tuple[float, float]:
    """USD per 1M input/output tokens, for the cost column of the evals. Set to your model's list price."""
    return float(os.getenv("LLM_PRICE_INPUT_PER_M") or 0.30), float(os.getenv("LLM_PRICE_OUTPUT_PER_M") or 2.50)


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    pin, pout = price_per_million()
    return input_tokens / 1e6 * pin + output_tokens / 1e6 * pout
