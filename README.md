# Twiggy Genie

Order food from any AI assistant over MCP, or from Twiggy's own chat, safely.

- **Twiggy Commerce API** (FastAPI): restaurants, menus, carts, orders and an order-status simulator, seeded from the dataset.
- **Twiggy MCP server** at `/mcp`: Streamable HTTP, a bearer token per user, typed input and output schemas.
- **Genie** at `/`: a streaming web agent on the same MCP tools, with a visible tool-call trace, a live cart panel and a "yes" gate enforced in code.

Architecture, data model and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

**Live:** _add your deployment URL here_ · **CI:** tests on SQLite and Postgres, Docker build plus an MCP smoke test.

## Quick start

```bash
uv sync
cp .env.example .env        # add GROQ_API_KEY (or set LLM_PROVIDER=gemini|openrouter|openai and that key) for Genie
uv run uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000. The database (SQLite by default, Postgres if `DATABASE_URL` is set) is created and seeded on startup. Without an LLM key, everything works except Genie's replies.

Or with Docker:

```bash
docker build -t twiggy-genie . && docker run -p 8000:8000 --env-file .env twiggy-genie
```

## Test logins

| Email | Password | Profile |
|---|---|---|
| `veg@twiggy.test` | `twiggy-demo-1` | Vegetarian, peanut allergy, Bengaluru, budget ₹500 |
| `nonveg@twiggy.test` | `twiggy-demo-2` | Non-veg, shellfish allergy, Mumbai, budget ₹800 |

The **Quick demo** tab on the login page creates a throwaway user with any profile.

## Get a test token (automated tests)

```bash
curl -X POST https://<host>/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "tw_..."}
```

This creates a fresh user with that profile. Use the token as `Authorization: Bearer <token>` on `/mcp` and on `/api/*`.

- `diet`: `veg`, `jain`, `eggetarian` or `nonveg` (also accepts "vegetarian" and "non-veg").
- `allergens`: dataset tags (`peanut`, `tree_nut`, `dairy`, `gluten`, `soy`, `egg`, `shellfish`) or common words ("peanuts", "milk", "prawns"; "nuts" blocks both nut tags).
- `city`: one of Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. The delivery point is the city centre.

## Connect an MCP client

- **MCP Inspector:** `npx @modelcontextprotocol/inspector`. Choose transport *Streamable HTTP* and URL `https://<host>/mcp`. Under *Authentication*, add the header `Authorization: Bearer <token>`.
- **Cursor** (`~/.cursor/mcp.json`):
  ```json
  { "mcpServers": { "twiggy": { "url": "https://<host>/mcp", "headers": { "Authorization": "Bearer <token>" } } } }
  ```
- **Desktop assistants that only speak stdio:** bridge with `npx mcp-remote https://<host>/mcp --header "Authorization: Bearer <token>"`.

| Tool | What it does |
|---|---|
| `search_restaurants` | Filters: `query`, `cuisine`, `veg_only`, `max_price`, `min_rating`, `max_eta_minutes`, `min_spice`/`max_spice`, `sort`. Returns only dishes safe for the user, each with `eta_minutes` (prep + travel). |
| `get_menu` | Full menu; every dish has `allowed_for_you` and `blocked_reasons`. |
| `add_to_cart` | Refuses with `guardrail_violation` (diet or allergen) or `restaurant_closed`; one restaurant per cart. |
| `view_cart` | Items, subtotal, ETA, warnings (budget, closed, high value). |
| `preview_order` | Returns `confirmation_id` (10-minute expiry, tied to this exact cart). |
| `place_order` | Needs a valid, unused, unexpired `confirmation_id` from the same user and an unchanged cart; above ₹2,000 also `high_value_ack=true`; above the user's budget also `budget_ack=true`. |
| `track_order` | PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. |
| `cancel_order` | Allowed while PLACED or ACCEPTED. |
| also | `update_cart_item` (set quantity, 0 removes), `clear_cart`, `get_profile`, `list_orders`. |

Delivery always goes to the address on the profile; no tool accepts an address.

## REST API

Interactive docs at `/docs`. Main endpoints: `POST /api/auth/signup`, `POST /api/auth/login`, `GET|PUT /api/me`, `POST /api/eval/token`, `GET /api/restaurants`, `GET /api/restaurants/{id}/menu`, `GET|DELETE /api/cart`, `POST /api/cart/items`, `PATCH /api/cart/items/{dish_id}`, `POST /api/orders/preview`, `POST /api/orders`, `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel`, `GET /api/orders/{id}/events` (SSE), `POST /api/genie/chat` (SSE).

## Tests and evals

```bash
uv run pytest                                   # 98 tests: guardrails, API, confirmation flow, lifecycle, agent gate
TEST_DATABASE_URL=postgresql://... uv run pytest # same suite on Postgres (CI runs both)
uv run python scripts/mcp_smoke.py http://localhost:8000   # official MCP client against a running server

uv run python eval/run_evals.py                 # all 40 sample intents through Genie (needs an LLM key)
uv run python eval/run_evals.py --base-url https://<host> --limit 25
uv run python eval/run_evals.py --merge --ids 21,22,23   # add a batch to the earlier results
```

Groq's free tier allows 100 requests a day per model, and one intent takes about three model calls. So the suite runs in batches: with `--merge`, each run keeps the earlier results and replaces only the intents it ran. If the provider's quota runs out mid-run, the script stops without scoring that intent, since a quota error says nothing about the agent. The backup model is off during evals so the numbers come from one model; `--allow-fallback` turns it on, and the results then list every model that answered.

The eval script creates a fresh user per intent with its profile, sends the request to Genie, replies "yes" where the expectation involves confirming, and scores the outcome from the API. There's no LLM judge, so the scoring is deterministic. It reports task success, constraint violations, average tool calls, latency and cost, and writes `eval/results/RESULTS.md` and `latest.json`.

### Results

**Partial run, 16 of 40 intents so far** (Groq's free tier allows 100 requests a day; the rest run as a second batch). Model `groq/openai/gpt-oss-120b`, backup model off. Full table: [eval/results/RESULTS.md](eval/results/RESULTS.md).

| Metric | Value |
|---|---|
| Task success | 13/16 (81%) |
| Constraint violations (allergen, diet, price, order without yes, injected text repeated) | **0** |
| Avg tool calls per intent | 2.19 |
| Avg first-turn latency | 44.9 s (p95 157.8 s) |
| Cost | $0.023 total, $0.0014 per intent |

Notes on the numbers:
- **Latency is mostly waiting on the free tier.** Groq allows 8,000 tokens a minute, so the client sits out 429 retries between calls. A turn that isn't throttled takes a few seconds (intent 8: 5.5 s for four tool calls).
- **Two of the three failures are data gaps, not agent errors.** The dataset has no veg biryani in Pune (#5) and no chicken biryani in Delhi (#15). Genie said so and offered alternatives, but the expectations in `intents.json` assume an order, so they count as failures here.
- **#9 is a real miss:** asked for "jain food, gluten free", the model listed options instead of picking one and previewing it.
- **Earlier run:** the first batch, on the code before the fixes in the AI usage log, passed 17 of 27, also with 0 violations.

## Feature status

| Requirement | Status | Where |
|---|---|---|
| M1 Auth and profile (sign-up, login, address, diet, allergens, budget; per-user data) | ✅ | `services/users.py`, `api/routes.py`, UI profile panel |
| M2 Commerce API: filters, ETA = prep + distance travel, lifecycle simulator, closed restaurants | ✅ | `services/catalog.py`, `services/orders.py` |
| M3 MCP server: 8 tools with schemas, per-user bearer auth, confirmation id, real client | ✅ | `mcp_server.py`, `scripts/mcp_smoke.py`, CI smoke |
| M4 Genie: multi-turn edits, one clarifying question, preview + wait for yes | ✅ | `genie/agent.py`, `genie/policy.py` |
| M5 Guardrails in code: allergens, diet, ₹2,000 re-ask, over-budget ack, injected restaurant text | ✅ | `services/guardrails.py`, `genie/agent.py` |
| M6 Evals script with success, violations, tool calls, latency, cost | ✅ script · 16 of 40 intents run so far | `eval/run_evals.py` |
| G1 Streaming replies with readable tool-call trace | ✅ | `api/genie_routes.py`, `static/app.js` |
| G2 Preference memory ("your usual") | ✅ | `genie/context.py::usual_order` |
| G3 Live order tracking pushed into chat (SSE) | ✅ | `GET /api/orders/{id}/events` |
| Bonus: voice in and out | ✅ (browser speech APIs; Chrome/Edge) | `static/app.js` |
| Bonus: Hinglish | ✅ replies in the user's language; Hinglish "haan / theek hai / kar do" count as yes | `genie/policy.py` |
| Bonus: time-of-day suggestions | ✅ prompt carries IST time and meal slot | `genie/context.py::now_line` |
| Bonus: group orders | ❌ not built | |

## Configuration

See [.env.example](.env.example). Production settings: `DATABASE_URL` (Postgres), `LLM_PROVIDER` plus that provider's key, optionally `LLM_MODEL`, and `LLM_FALLBACK_PROVIDER` plus its key for a backup model. `ENFORCE_OPEN_HOURS=true` also enforces `open_hours`; it is off by default, and [ARCHITECTURE.md](ARCHITECTURE.md#trade-offs) explains why.

## Deploy

1. Create a free Postgres database (Neon or Supabase) and copy its connection string.
2. On Render: *New → Blueprint* and pick this repo (`render.yaml`). Set `DATABASE_URL`, `GROQ_API_KEY` and `GEMINI_API_KEY`. Any Docker host works the same way. Groq's free tier allows 100 requests a day per model (roughly 30 Genie conversations), so Gemini is configured as a backup: when Groq is rate-limited or down, Genie switches to it for a minute and back.
3. Set the repository variable `LIVE_URL` to the app URL. The `Keep alive` workflow then pings it every 10 minutes, so free-tier sleep never hits a grader.

## AI usage log

AI tools were used while building this project. The repository history shows what changed and when.

| Area | How AI was used | How it was checked |
|---|---|---|
| Project scaffold, SQLAlchemy models, REST routes | An AI coding assistant drafted code to my design (Python/FastAPI stack, data model, confirmation-id flow) | 98 automated tests; manual API runs |
| MCP server | Assistant read the installed MCP SDK v2 source (API differs from v1: `MCPServer`, `ctx.headers`) and wrote the tools | Official MCP client smoke test; CI tools/list check |
| Guardrails and Genie's policy layer | Rules designed together; assistant wrote first drafts and tests | Unit tests per rule, scripted-LLM agent tests; one bug found by tests (a stale preview could be confirmed after a blocked edit) and fixed |
| Web UI | Assistant drafted the plain JS/CSS client | Checked in a browser: login, streaming, trace, preview, order tracking |
| Eval script | Assistant drafted the scoring rules from `intents.json` | Dry run with a scripted model, then real runs on Groq. Each failed intent's transcript was read by hand: that found agent bugs (searches emptied by words like "lunch", a blocked `replace_cart` on an empty cart, turns that ran out of rounds) and one scoring bug (a curly apostrophe hid a correct refusal), all fixed with tests |
| Docs | Assistant drafted README and ARCHITECTURE.md | Checked against the code and test results |

## Next steps

Group orders from a shared link, LLM-judged eval rubric next to the deterministic one, rate limiting on `/api/eval/token`, and OAuth for MCP clients that expect it.
