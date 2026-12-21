# Twiggy Genie

Order food from any AI assistant over MCP. Three pieces:

- **Twiggy Commerce API** (FastAPI): restaurants, menus, carts, orders, order-status simulator.
- **Twiggy MCP server**: Streamable HTTP at `/mcp`, bearer token per user.
- **Genie**: Twiggy's own web agent on the same MCP tools (in progress).

## Run locally

```bash
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

The database (SQLite by default, Postgres via `DATABASE_URL`) is created and seeded from `data/` on startup. Settings are in [.env.example](.env.example).

## Get a test token

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "tw_..."}
```

This creates a fresh user with that profile. Use the token as `Authorization: Bearer <token>` for both `/api/*` and `/mcp`. Regular accounts use `POST /api/auth/signup` and `POST /api/auth/login`.

## Connect an MCP client

MCP Inspector: transport **Streamable HTTP**, URL `http://localhost:8000/mcp`, header `Authorization: Bearer <token>`.

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`, plus `update_cart_item`, `clear_cart`, `get_profile`, `list_orders`.

`place_order` only succeeds with a `confirmation_id` from `preview_order` that belongs to the caller, is unused, has not expired and matches the current cart.

## Tests

```bash
uv run pytest                          # unit + API tests
uv run python scripts/mcp_smoke.py http://localhost:8000   # MCP client end to end, server running
```

## Feature status

| Item | Status |
|---|---|
| M1 Auth and profile | Done (API) |
| M2 Commerce API, ETA, lifecycle, closed restaurants | Done |
| M3 MCP server with schemas, per-user auth, confirmation id | Done |
| M4 Genie agent | In progress |
| M5 Guardrails in code | Done in backend; agent layer in progress |
| M6 Evals | Not started |
