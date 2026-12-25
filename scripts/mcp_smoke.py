"""Smoke test the MCP server with the official Python MCP client.

Usage: uv run python scripts/mcp_smoke.py [base_url]
"""

import asyncio
import json
import sys

import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

sys.stdout.reconfigure(encoding="utf-8")  # Windows can't print "₹" to a file or pipe otherwise
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8077"


async def main() -> None:
    profile = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    token = httpx.post(f"{BASE}/api/eval/token", json=profile).json()["token"]
    print("no-token status:", httpx.post(f"{BASE}/mcp", json={}).status_code)

    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)
    async with streamable_http_client(f"{BASE}/mcp", http_client=http) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", [t.name for t in tools.tools])
            print("has output schema:", all(t.output_schema for t in tools.tools))

            async def call(name, args=None):
                r = await s.call_tool(name, args or {})
                data = r.structured_content
                if r.is_error:
                    return {"ERROR": r.content[0].text}
                return data

            res = await call("search_restaurants", {"min_spice": 4, "max_price": 300, "max_eta_minutes": 30})
            print("search:", res["total_matches"], "first:", res["results"][0]["id"])
            print("menu R001 dishes:", len((await call("get_menu", {"restaurant_id": "R001"}))["dishes"]))
            print("add D0001:", (await call("add_to_cart", {"dish_id": "D0001"})).get("subtotal"))
            print("peanut dish:", await call("add_to_cart", {"dish_id": "D0156"}))
            print("place w/o preview:", await call("place_order", {"confirmation_id": "cnf_made_up"}))
            p = await call("preview_order")
            print("preview:", p["total"], p["confirmation_id"][:10])
            await call("update_cart_item", {"dish_id": "D0001", "quantity": 2})
            print("after cart edit:", await call("place_order", {"confirmation_id": p["confirmation_id"]}))
            p = await call("preview_order")
            print("over budget, no ack:", await call("place_order", {"confirmation_id": p["confirmation_id"]}))
            o = await call("place_order", {"confirmation_id": p["confirmation_id"],
                                           "budget_ack": p["requires_budget_ack"]})
            print("placed:", o["order_id"], o["status"], o["total"])
            print("track:", (await call("track_order", {"order_id": o["order_id"]}))["status"])
    await http.aclose()


asyncio.run(main())
