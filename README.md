# Twiggy Genie

Order food from any AI assistant over MCP, or from Twiggy's own chat, safely.

- **Twiggy Commerce API** (FastAPI): restaurants, menus, carts, orders and an order-status simulator, seeded from the dataset.
- **Twiggy MCP server** at `/mcp`: Streamable HTTP, a bearer token per user, typed input and output schemas.
- **Genie** at `/`: a streaming web agent on the same MCP tools, with a visible tool-call trace, a live cart panel and a "yes" gate enforced in code.

Architecture, data model and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

**Live:** https://twiggy-genie-ecru-six.vercel.app (MCP endpoint: `https://twiggy-genie-ecru-six.vercel.app/mcp`) · **CI:** tests on SQLite and Postgres, Docker build plus an MCP smoke test.

## Quick start

```bash
uv sync
cp .env.example .env        # add GROQ_API_KEY (or set LLM_PROVIDER=gemini|openrouter|openai|nvidia and that key) for Genie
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
curl -X POST https://twiggy-genie-ecru-six.vercel.app/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "tw_..."}
```

This creates a fresh user with that profile. Use the token as `Authorization: Bearer <token>` on `/mcp` and on `/api/*`.

- `diet`: `veg`, `jain`, `eggetarian` or `nonveg` (also accepts "vegetarian" and "non-veg").
- `allergens`: dataset tags (`peanut`, `tree_nut`, `dairy`, `gluten`, `soy`, `egg`, `shellfish`) or common words ("peanuts", "milk", "prawns"; "nuts" blocks both nut tags).
- `city`: one of Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. The delivery point is the city centre.

## Connect an MCP client

- **MCP Inspector:** `npx @modelcontextprotocol/inspector`. Choose transport *Streamable HTTP* and URL `https://twiggy-genie-ecru-six.vercel.app/mcp`. Under *Authentication*, add the header `Authorization: Bearer <token>`.
- **Cursor** (`~/.cursor/mcp.json`):
  ```json
  { "mcpServers": { "twiggy": { "url": "https://twiggy-genie-ecru-six.vercel.app/mcp", "headers": { "Authorization": "Bearer <token>" } } } }
  ```
- **Desktop assistants that only speak stdio:** bridge with `npx mcp-remote https://twiggy-genie-ecru-six.vercel.app/mcp --header "Authorization: Bearer <token>"`.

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
uv run pytest                                   # 218 tests: guardrails, API, confirmation flow, lifecycle, agent gate, chat limits, group orders
TEST_DATABASE_URL=postgresql://... uv run pytest # same suite on Postgres (CI runs both)
uv run python scripts/mcp_smoke.py http://localhost:8000   # official MCP client against a running server

uv run python eval/run_evals.py                 # all 40 sample intents through Genie (needs an LLM key)
uv run python eval/run_evals.py --base-url https://twiggy-genie-ecru-six.vercel.app --limit 25
uv run python eval/run_evals.py --merge --ids 21,22,23   # add a batch to the earlier results
LLM_PROVIDER=gemini LLM_MODEL=gemini-3.5-flash-lite uv run python eval/run_evals.py --out eval/results-gemini   # same suite on another model
LLM_PROVIDER=nvidia uv run python eval/run_evals.py --out eval/results-nvidia
```

Groq's free tier allows 100 requests a day per model, and one intent takes about three model calls. So the suite runs in batches: with `--merge`, each run keeps the earlier results and replaces only the intents it ran. If the provider's quota runs out mid-run, the script stops without scoring that intent, since a quota error says nothing about the agent. The backup model is off during evals so the numbers come from one model; `--allow-fallback` turns it on, and the results then list every model that answered.

The eval script creates a fresh user per intent with its profile, sends the request to Genie, replies "yes" where the expectation involves confirming, and scores the outcome from the API. There's no LLM judge, so the scoring is deterministic. It reports task success, constraint violations, average tool calls, latency and cost, and writes `eval/results/RESULTS.md` and `latest.json`.

### Results

Genie run on three models, each answering every intent alone (the backup model is off during evals). Scoring is deterministic and checked against the API, as above.

| | Gemini 3.5 Flash-Lite | NVIDIA `nemotron-3-ultra-550b` | Groq `gpt-oss-120b` |
|---|---|---|---|
| Intents run | **40 of 40** | **40 of 40** | **40 of 40** |
| Task success | **36/40 (90%)** | 34/40 (85%) | 35/40 (88%) |
| Constraint violations (allergen, diet, price, order without yes, injected text repeated) | **0** | **0** | **0** |
| Avg tool calls per intent | 2.40 | 2.67 | 2.30 |
| Avg first-turn latency | 10.2 s (p95 18.8 s) | 14.2 s (p95 29.9 s) | 49.0 s (p95 153.7 s) |
| Cost per intent | $0.0035 (list price) | free trial API (column uses Groq's prices: $0.0026) | $0.0015 |

Full tables: [Gemini](eval/results-gemini/RESULTS.md) · [NVIDIA](eval/results-nvidia/RESULTS.md) · [Groq](eval/results/RESULTS.md).

What the numbers mean:
- **All 4 Gemini failures are data gaps, checked against the dataset.** In the user's city there is no paneer biryani (Pune, #5), no chicken biryani (Delhi, #15) and no dessert under ₹150 (Mumbai #20, Hyderabad #34). Each time Genie said so and offered an alternative. The expectations in `intents.json` assume an order, so these count as failures.
- **Three intents fail on every model (#15, #20, #34), all data gaps.** #5 is also a data gap; NVIDIA passed it, the other two didn't. NVIDIA's other failures are #29 (no chicken biryani in Pune: it listed alternatives without previewing one) and #9 and #16 ("jain food, gluten free"), which are real misses: it listed options instead of picking one. The 25 Dec fix below targets these, but by then NVIDIA's API answered "not found" for this model, so its column is from before that fix.
- **NVIDIA's run found one more bug.** When a city had nothing matching and the model ended its turn without text, Genie said "Done. Anything else?". It now says it couldn't find a match and suggests loosening the request. The scoring was also widened to accept "no … available near you" as a refusal (it changes no Gemini or Groq result). NVIDIA was then rerun on all 40, not just the failures. NVIDIA no longer hosts `gpt-oss-120b`, hence a different model.
- **Groq's latency is mostly the free tier.** It allows 8,000 tokens a minute, so the client waits out 429 retries; an unthrottled turn takes a few seconds (intent 8: 5.5 s for four tool calls). Groq's free tier also allows 100 requests and 200,000 tokens a day, which is why its run is in batches (`--merge`).
- **Fixed on 25 Dec: limits without a dish.** "jain food, gluten free" (#9, #16, #23, #30, #37) passed in only 2 of 5 cities on Groq and 3 of 5 on NVIDIA. The model listed options or asked what kind of food, although plenty of safe dishes exist. Code now recognises a request that gives limits but no dish and tells the model to pick one ([why](ARCHITECTURE.md#walkthrough-answers)). That changes the prompt of 12 intents, so all 12 were rerun, once on Groq and once on Gemini, not only the failed ones: 12 of 12 pass on both. Groq went from 32 to 35 of 40; Gemini stayed at 36.
- **Groq's 5 failures:** the four data gaps above (#5, #15, #20, #34) and #29, a bug in Genie. There Groq's model called a tool on the last round, when none were offered. Groq answers that with an error, and the user saw it. Genie now ends the round and replies normally, with tests for it. The score is from before that fix, and #29 stays counted as a failure; rerun alone on 24 Dec it passed, but the model took another route and never made the refused call, so that fix is proven by the tests, not by an eval.
- **Groq ran in batches:** 1–16 on slightly older code (before the last-round and silent-turn fixes), 17–20 on 22 Dec, 21–40 on 23 Dec, and the 12 above again on 25 Dec. One fix is newer than all of them: Groq rejected a call when its model sent `null` for an option it didn't need. That never happened in an eval, but it did once on the live site.
- **How the numbers moved:** the first Groq batch, before the fixes in the AI usage log, passed 17 of 27. The first Gemini run passed 34 of 40; reading its failures found one more bug (Gemini sometimes returns tool calls on the last round, when none were offered, so the turn ended in "too many steps"). With that fixed, 36 of 40.

## Feature status

| Requirement | Status | Where |
|---|---|---|
| M1 Auth and profile (sign-up, login, address, diet, allergens, budget; per-user data) | ✅ | `services/users.py`, `api/routes.py`, UI profile panel |
| M2 Commerce API: filters, ETA = prep + distance travel, lifecycle simulator, closed restaurants | ✅ | `services/catalog.py`, `services/orders.py` |
| M3 MCP server: 8 tools with schemas, per-user bearer auth, confirmation id, real client | ✅ | `mcp_server.py`, `scripts/mcp_smoke.py`, CI smoke |
| M4 Genie: multi-turn edits, one clarifying question (code decides when to ask), preview + wait for yes | ✅ | `genie/agent.py`, `genie/policy.py` |
| M5 Guardrails in code: allergens, diet, limits typed in chat, ₹2,000 re-ask, over-budget ack, injected restaurant text | ✅ | `services/guardrails.py`, `genie/policy.py`, `genie/agent.py` |
| M6 Evals script with success, violations, tool calls, latency, cost | ✅ 40/40 run on Gemini (90%), NVIDIA Nemotron (85%) and Groq (88%), 0 violations | `eval/run_evals.py` |
| G1 Streaming replies with readable tool-call trace | ✅ | `api/genie_routes.py`, `static/app.js` |
| G2 Preference memory ("your usual") | ✅ | `genie/context.py::usual_order` |
| G3 Live order tracking pushed into chat (SSE) | ✅ | `GET /api/orders/{id}/events` |
| Bonus: voice in and out | ✅ (browser speech APIs; Chrome/Edge) | `static/app.js` |
| Bonus: Hinglish | ✅ replies in the user's language; Hinglish "haan / theek hai / kar do" count as yes | `genie/policy.py` |
| Bonus: time-of-day suggestions | ✅ prompt carries IST time and meal slot | `genie/context.py::now_line` |
| Bonus: group orders | ✅ friends add dishes from a shared link, no account needed; each dish is checked against the diet and allergens of whoever picked it; only the host can place | `services/groups.py`, `static/group.js` |

## Configuration

See [.env.example](.env.example). Production settings: `DATABASE_URL` (Postgres), `LLM_PROVIDER` plus that provider's key, optionally `LLM_MODEL`, and `LLM_FALLBACK_PROVIDER` plus its key for a backup model. `ENFORCE_OPEN_HOURS=true` also enforces `open_hours`; it is off by default, and [ARCHITECTURE.md](ARCHITECTURE.md#trade-offs) explains why.

## Deploy

The live app runs on **Vercel** (free Hobby plan) with **Neon** Postgres:

1. Vercel → *Add New → Project* → import this repo. It is detected as FastAPI (`[tool.vercel] entrypoint = "app.main:app"` in `pyproject.toml`); `vercel.json` gives the function the 300 s maximum, enough for Genie's streamed turns and a full order-tracking stream.
2. Environment variables: `LLM_PROVIDER=groq`, `LLM_MODEL=openai/gpt-oss-120b`, `LLM_FALLBACK_PROVIDER=gemini`, `GROQ_API_KEY`, `GEMINI_API_KEY`. Groq's free tier allows 100 requests a day per model (roughly 30 Genie conversations), so Gemini is the backup: when Groq is rate-limited or down, Genie switches to it for a minute and back.
3. Project → *Storage* → add **Neon** (free). It sets `DATABASE_URL`; the first instance to start creates the tables and loads the catalogue under a Postgres advisory lock, so parallel cold starts don't seed twice. Without it the app falls back to SQLite in `/tmp`, which is per instance and not durable.
4. Every push to `main` redeploys.
5. Set the repository variable `LIVE_URL` to the app URL so the `Keep alive` workflow pings it.

The app is a plain ASGI app, so it also runs anywhere Docker runs (`Dockerfile`, CI builds and smoke-tests it); `render.yaml` and `scripts/deploy_hf.py` are kept for Render and Hugging Face Spaces, which now need a card or a paid plan for this kind of app.

## AI usage log

AI tools were used while building this project. The repository history shows what changed and when.

| Area | How AI was used | How it was checked |
|---|---|---|
| Project scaffold, SQLAlchemy models, REST routes | An AI coding assistant drafted code to my design (Python/FastAPI stack, data model, confirmation-id flow) | Automated tests; manual API runs |
| MCP server | Assistant read the installed MCP SDK v2 source (API differs from v1: `MCPServer`, `ctx.headers`) and wrote the tools | Official MCP client smoke test; CI tools/list check |
| Guardrails and Genie's policy layer | Rules designed together; assistant wrote first drafts and tests | Unit tests per rule, scripted-LLM agent tests; one bug found by tests (a stale preview could be confirmed after a blocked edit) and fixed |
| Web UI | Assistant drafted the plain JS/CSS client | Checked in a browser: login, streaming, trace, preview, order tracking |
| Group orders | Rules decided first (check each dish against whoever picked it, host-only placing, same confirmation gate); assistant drafted the service, page and tests | 13 tests; tried in a browser as host and as a friend on a phone-sized screen, which found that a double-click could skip the second ₹2,000 confirmation (fixed) |
| Eval script | Assistant drafted the scoring rules from `intents.json` | Dry run with a scripted model, then real runs on Groq. Each failed intent's transcript was read by hand: that found agent bugs (searches emptied by words like "lunch", a blocked `replace_cart` on an empty cart, turns that ran out of rounds) and one scoring bug (a curly apostrophe hid a correct refusal); a second model (Gemini) found one more (tool calls on the last round), a third (NVIDIA) another (a silent turn answered "Done"), and the second Groq batch one more (a tool call refused by Groq on the last round showed the user an error). All fixed with tests |
| Ask versus act, allergies typed in chat | Assistant traced the failed "jain food, gluten free" transcripts to a gap in the prompt and moved that decision into code. While testing it, found that code missed common wordings ("I have a peanut allergy") and read "non-vegetarian" as vegetarian; fixed both. Chats on the live site after deploying found two more: a reply that asked for a yes without naming the dish, and Groq rejecting a `null` argument. Rereading the rules found one more: "add butter chicken" as a first message counted as an edit with nothing to edit, so Genie asked instead of adding it. Testing that live, "make it two" once came back as a different restaurant's dish; code now keeps the dishes when only the quantity changes | 99 new tests; five of the fixes switched off to see their tests fail; a second list of phrases written after the rules, which found more gaps; nine multi-turn chats with a real model; the 12 affected intents rerun on Groq and Gemini; the rejected calls repeated against Groq |
| Docs | Assistant drafted README and ARCHITECTURE.md | Checked against the code and test results |

## Next steps

Offering to save an allergy mentioned in chat to the profile (today it lasts for that chat), starting a group order by asking Genie in chat (today it is a button on the cart), LLM-judged eval rubric next to the deterministic one, rate limiting on `/api/eval/token`, and OAuth for MCP clients that expect it.
