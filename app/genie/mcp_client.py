"""Genie talks to the Twiggy MCP server with the official MCP client, using the signed-in
user's bearer token, exactly like any external MCP client would. The transport is in-process
ASGI (no network hop), but it is the same /mcp endpoint, auth check and tool code.
Set GENIE_MCP_URL to point Genie at a remote MCP server instead."""

import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@dataclass
class ToolOutcome:
    ok: bool
    data: dict | None
    error: str | None


class TwiggyMCP:
    def __init__(self, session: ClientSession):
        self.session = session
        self.tools: list[Any] = []

    async def load_tools(self) -> list[Any]:
        self.tools = (await self.session.list_tools()).tools
        return self.tools

    async def call(self, name: str, arguments: dict) -> ToolOutcome:
        result = await self.session.call_tool(name, arguments)
        text = result.content[0].text if result.content and hasattr(result.content[0], "text") else ""
        if result.is_error:
            return ToolOutcome(ok=False, data=None, error=text.replace(f"Error executing tool {name}: ", ""))
        return ToolOutcome(ok=True, data=result.structured_content, error=None)


@asynccontextmanager
async def connect(token: str, asgi_app=None):
    remote = os.getenv("GENIE_MCP_URL")
    if remote:
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)
        url = remote
    else:
        transport = httpx2.ASGITransport(app=asgi_app)
        http = httpx2.AsyncClient(
            transport=transport, base_url="http://twiggy.internal", headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        url = "http://twiggy.internal/mcp"
    try:
        async with streamable_http_client(url, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                client = TwiggyMCP(session)
                await client.load_tools()
                yield client
    finally:
        await http.aclose()


def _simplify_schema(schema: Any) -> Any:
    """Make Pydantic JSON schemas palatable to every provider's function-calling: drop titles and
    defaults, and flatten Optional[X] (anyOf X|null) to X."""
    if isinstance(schema, dict):
        if "anyOf" in schema:
            options = [o for o in schema["anyOf"] if o.get("type") != "null"]
            if len(options) == 1:
                return _simplify_schema({**{k: v for k, v in schema.items() if k != "anyOf"}, **options[0]})
        return {k: _simplify_schema(v) for k, v in schema.items() if k not in {"title", "default"}}
    if isinstance(schema, list):
        return [_simplify_schema(s) for s in schema]
    return schema


def _accept_null(prop: dict) -> dict:
    """Models often send null for an argument they don't need, and Groq rejects the whole call unless
    the schema allows it. Genie drops the nulls before it calls the tool."""
    if isinstance(prop.get("type"), str):
        prop = {**prop, "type": [prop["type"], "null"]}
    if "enum" in prop:
        prop = {**prop, "enum": [*prop["enum"], None]}
    return prop


def to_llm_tools(tools: list[Any], exclude: set[str]) -> list[dict]:
    out = []
    for t in tools:
        if t.name in exclude:
            continue
        params = _simplify_schema(t.input_schema or {"type": "object"})
        required = params.get("required", [])
        params["properties"] = {name: prop if name in required else _accept_null(prop)
                                for name, prop in params.get("properties", {}).items()}
        out.append({"type": "function", "function": {"name": t.name, "description": t.description or "", "parameters": params}})
    return out
