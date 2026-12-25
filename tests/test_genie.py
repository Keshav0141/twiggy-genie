"""Genie agent tests with a scripted LLM: they check the code-enforced parts (confirmation gate,
chat-stated limits, ask-vs-act), not the model's taste. The full path runs: SSE route -> agent
-> MCP client -> /mcp -> services -> DB."""

import json

import httpx
import openai
import pytest
from sqlalchemy import func, select

from app.api.genie_routes import get_llm
from app.db import session_scope
from app.genie.llm import LLMEvent, LLMResult, ToolCall
from app.main import app
from app.models import Order


class ScriptedLLM:
    """Each step is a function(messages) -> LLMResult, so a step can read earlier tool results."""

    model = "scripted"

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = []

    async def stream(self, messages, tools, allow_tools):
        self.calls.append({"allow_tools": allow_tools, "tools": [t["function"]["name"] for t in tools],
                           "system": messages[0]["content"]})
        result = self.steps.pop(0)(messages) if self.steps else LLMResult(text="ok")
        if result.text:
            yield LLMEvent(text=result.text)
        yield LLMEvent(result=result)


def say(text):
    return lambda msgs: LLMResult(text=text)


def call(name, args=None):
    return lambda msgs: LLMResult(tool_calls=[ToolCall(id=f"c_{name}", name=name, arguments=args or {})])


def call_with(name, make_args):
    return lambda msgs: LLMResult(tool_calls=[ToolCall(id=f"c_{name}", name=name, arguments=make_args(msgs))])


def last_tool_json(msgs):
    content = [m for m in msgs if m["role"] == "tool"][-1]["content"]
    return json.loads(content.split(": ", 1)[1])


def first_dish_from_search(msgs):
    return {"dish_id": last_tool_json(msgs)["results"][0]["matching_dishes"][0]["id"]}


@pytest.fixture
def genie(client):
    def run(headers, message, steps, session_id=None):
        llm = ScriptedLLM(steps)
        app.dependency_overrides[get_llm] = lambda: llm
        try:
            r = client.post("/api/genie/chat", json={"message": message, "session_id": session_id}, headers=headers)
        finally:
            app.dependency_overrides.pop(get_llm, None)
        assert r.status_code == 200, r.text
        events = [json.loads(chunk[6:]) for chunk in r.text.split("\n\n") if chunk.startswith("data: ")]
        sid = next(e["session_id"] for e in events if e["type"] == "session")
        text = next(e["text"] for e in events if e["type"] == "message_end")
        return sid, events, text, llm

    return run


def order_count(headers, client):
    return len(client.get("/api/orders", headers=headers).json()["orders"])


ORDER_FLOW = [
    call("search_restaurants", {"min_spice": 4, "max_price": 300}),
    call_with("add_to_cart", first_dish_from_search),
    call("preview_order"),
    say("Here is your order."),
]


def test_preview_then_yes_places_order(client, make_user, genie):
    h = make_user(diet="veg", allergens=["peanut"])
    sid, events, text, _ = genie(h, "order something spicy under 300", ORDER_FLOW)
    types = [e["type"] for e in events]
    assert "preview" in types and "cart" in types
    assert "yes" in text.lower()  # code appended the explicit ask
    assert order_count(h, client) == 0  # nothing ordered before the yes

    sid, events, text, llm = genie(h, "yes", [], session_id=sid)
    assert llm.calls == []  # the yes is handled by code, not the model
    assert any(e["type"] == "order" for e in events)
    assert order_count(h, client) == 1


def test_code_previews_when_model_asks_for_yes_without_one(client, make_user, genie):
    h = make_user(diet="veg", allergens=["peanut"])
    steps = [call("search_restaurants", {"min_spice": 4, "max_price": 300}),
             call_with("add_to_cart", first_dish_from_search),
             say("Masala dosa, 272. Reply yes to place the order.")]  # model skipped preview_order
    sid, events, _, _ = genie(h, "order something spicy under 300", steps)
    genie_calls = [e for e in events if e["type"] == "tool_call" and e["by"] == "genie"]
    assert [e["name"] for e in genie_calls] == ["preview_order"]
    assert any(e["type"] == "preview" for e in events)
    assert order_count(h, client) == 0

    genie(h, "yes", [], session_id=sid)
    assert order_count(h, client) == 1


def test_reply_always_names_what_the_yes_is_for(client, make_user, genie):
    h = make_user(diet="veg", allergens=["peanut"])
    *_, events, text, _ = genie(h, "order something spicy under 300", ORDER_FLOW[:3] + [say("Spice House: 1. Reply yes.")])
    preview = next(e for e in events if e["type"] == "preview")["preview"]
    assert f"1 × {preview['items'][0]['name']} from {preview['restaurant_name']}: ₹{preview['total']}" in text


def test_a_complete_reply_is_left_alone(client, make_user, genie):
    def complete(msgs):  # the size is left out and the spaces are narrow no-break ones, as real models write it
        name = last_tool_json(msgs)["items"][0]["name"].split(" (")[0].replace(" ", "\u202f")
        return LLMResult(text=f"1 × {name}. Reply **yes** to place the order.")

    h = make_user(diet="veg", allergens=["peanut"])
    *_, text, llm = genie(h, "order something spicy under 300", ORDER_FLOW[:3] + [complete])
    assert text.count("Reply **yes**") == 1 and len(llm.calls) == 4


def test_llm_cannot_place_orders(client, make_user, genie):
    h = make_user(diet="nonveg")
    steps = [call("search_restaurants", {}), call_with("add_to_cart", first_dish_from_search),
             call("preview_order"),
             lambda msgs: LLMResult(tool_calls=[ToolCall(
                 id="x", name="place_order", arguments={"confirmation_id": last_tool_json(msgs)["confirmation_id"]})]),
             say("done")]
    _, events, _, llm = genie(h, "order me a biryani", steps)
    assert "place_order" not in llm.calls[0]["tools"]
    blocked = [e for e in events if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert blocked and blocked[0]["blocked"]
    assert order_count(h, client) == 0


def test_yes_with_an_edit_is_not_a_confirmation(client, make_user, genie):
    h = make_user(diet="nonveg")
    sid, *_ = genie(h, "order something spicy under 300", ORDER_FLOW)
    _, _, _, llm = genie(h, "yes but make it two", [say("Sure, which one?")], session_id=sid)
    assert len(llm.calls) == 1  # went to the model
    assert order_count(h, client) == 0


def test_cart_edit_after_preview_needs_new_preview(client, make_user, genie):
    h = make_user(diet="nonveg")
    sid, events, *_ = genie(h, "order something spicy under 300", ORDER_FLOW)
    dish_id = next(e for e in events if e["type"] == "preview")["preview"]["items"][0]["dish_id"]
    genie(h, "make it two", [call("update_cart_item", {"dish_id": dish_id, "quantity": 2}), say("Updated.")],
          session_id=sid)
    _, _, text, _ = genie(h, "yes", [say("Let me prepare the preview again.")], session_id=sid)
    assert order_count(h, client) == 0  # the old preview no longer counts


def test_null_arguments_mean_not_given(client, make_user, genie):
    h = make_user(diet="nonveg")
    steps = [call("search_restaurants", {"query": "biryani", "sort": None, "limit": None, "veg_only": None}),
             call_with("add_to_cart", lambda msgs: {**first_dish_from_search(msgs), "quantity": None, "replace_cart": None}),
             call("preview_order"), say("ok")]
    _, events, _, _ = genie(h, "a biryani", steps)
    assert all(e["ok"] for e in events if e["type"] == "tool_result")
    assert any(e["type"] == "preview" for e in events)


def test_provider_errors_are_not_shown_raw(client, make_user, genie):
    def fail(msgs):
        raise openai.APIError("Tool call validation failed: [`/sort`: expected string]",
                              request=httpx.Request("POST", "https://example.invalid"), body=None)

    r = make_user()
    app.dependency_overrides[get_llm] = lambda: ScriptedLLM([fail])
    try:
        text = client.post("/api/genie/chat", json={"message": "a biryani"}, headers=r).text
    finally:
        app.dependency_overrides.pop(get_llm, None)
    assert "Please try again" in text and "validation" not in text


def test_chat_stated_allergen_is_enforced(client, make_user, genie):
    h = make_user(diet="veg", allergens=[])  # profile has no allergens
    menu = client.get("/api/restaurants/R007/menu", headers=h).json()["dishes"]
    peanut = next(d for d in menu if "peanut" in d["allergens"] and d["allowed_for_you"])
    _, events, _, _ = genie(h, "a dessert from R007, no peanuts please",
                            [call("add_to_cart", {"dish_id": peanut["id"]}), say("ok")])
    res = next(e for e in events if e["type"] == "tool_result" and e["name"] == "add_to_cart")
    assert res["blocked"] and "peanut" in res["summary"]
    assert client.get("/api/cart", headers=h).json()["items"] == []


def test_chat_stated_budget_blocks_preview(client, make_user, genie):
    h = make_user(diet="nonveg")
    menu = client.get("/api/restaurants/R001/menu", headers=h).json()["dishes"]
    d1, d2 = sorted((d for d in menu if d["allowed_for_you"]), key=lambda d: d["price"])[:2]
    limit = d2["price"] + 1  # each dish fits, both together do not
    steps = [call("add_to_cart", {"dish_id": d1["id"]}), call("add_to_cart", {"dish_id": d2["id"]}),
             call("preview_order"), say("Here you go")]
    _, events, _, _ = genie(h, f"something under {limit}", steps)
    prev = next(e for e in events if e["type"] == "tool_result" and e["name"] == "preview_order")
    assert not prev["ok"] and "limit" in prev["summary"]
    assert not any(e["type"] == "preview" for e in events)


def test_vague_request_turns_tools_off(client, make_user, genie):
    h = make_user()
    _, _, text, llm = genie(h, "something nice", [say("What are you in the mood for?")])
    assert llm.calls[0]["allow_tools"] is False
    _, _, _, llm = genie(h, "make it two", [say("Two of what?")])
    assert llm.calls[0]["allow_tools"] is False


def test_limits_without_a_dish_tell_the_model_to_pick(client, make_user, genie):
    h = make_user(diet="jain", allergens=["gluten"])
    steps = [call("search_restaurants", {}), call_with("add_to_cart", first_dish_from_search),
             call("preview_order"), say("Reply yes to order.")]
    sid, _, _, llm = genie(h, "jain food, gluten free", steps)
    assert "CLEAR ENOUGH TO ACT ON" in llm.calls[0]["system"] and llm.calls[0]["allow_tools"] is True
    # With a dish in the cart, a limit may be about that dish: the model decides.
    _, _, _, llm = genie(h, "something light", [say("ok")], session_id=sid)
    assert "CLEAR ENOUGH" not in llm.calls[0]["system"]
    _, _, _, llm = genie(make_user(), "something nice", [say("What are you in the mood for?")])
    assert "TOO VAGUE" in llm.calls[0]["system"] and "CLEAR ENOUGH" not in llm.calls[0]["system"]


def test_allergy_stated_after_filling_the_cart_blocks_the_preview(client, make_user, genie):
    h = make_user(diet="veg", allergens=[])
    menu = client.get("/api/restaurants/R007/menu", headers=h).json()["dishes"]
    peanut = next(d for d in menu if "peanut" in d["allergens"] and d["allowed_for_you"])
    sid, events, _, _ = genie(h, "a dessert from R007", [call("add_to_cart", {"dish_id": peanut["id"]}),
                                                         call("preview_order"), say("Reply yes to order.")])
    assert any(e["type"] == "preview" for e in events)

    # The model ignores the allergy and asks for a yes again; code refuses to preview that cart.
    _, events, text, _ = genie(h, "oh wait, I have a peanut allergy", [say("Reply yes to order.")], session_id=sid)
    assert not any(e["type"] == "preview" for e in events)
    assert "contains peanut" in text and "BLOCKED" not in text
    genie(h, "yes", [say("Which dish should I swap it for?")], session_id=sid)
    assert order_count(h, client) == 0


def test_high_value_needs_two_yeses(client, make_user, genie):
    h = make_user(diet="nonveg", budget=400)
    steps = [call("search_restaurants", {}),
             lambda msgs: LLMResult(tool_calls=[ToolCall(id="a", name="add_to_cart", arguments={
                 **first_dish_from_search(msgs), "quantity": 20})]),
             call("preview_order"), say("Big order! Reply yes to confirm.")]
    sid, *_ = genie(h, "order 20 biryanis for the office", steps)
    _, _, text, _ = genie(h, "yes", [], session_id=sid)
    assert "once more" in text and order_count(h, client) == 0
    genie(h, "yes", [], session_id=sid)
    assert order_count(h, client) == 1


def test_over_budget_preview_says_so_and_yes_places_it(client, make_user, genie):
    h = make_user(diet="nonveg", budget=50)
    steps = [call("search_restaurants", {}), call_with("add_to_cart", first_dish_from_search),
             call("preview_order"), say("Here it is. Reply yes to order.")]  # model didn't mention the budget
    sid, _, text, _ = genie(h, "order me a biryani", steps)
    assert "budget" in text.lower() and order_count(h, client) == 0
    _, events, *_ = genie(h, "yes", [], session_id=sid)
    place = next(e for e in events if e["type"] == "tool_call" and e["name"] == "place_order")
    assert place["args"]["budget_ack"] is True
    assert order_count(h, client) == 1


def test_history_endpoint_and_isolation(client, make_user, genie):
    a, b = make_user(), make_user()
    sid, *_ = genie(a, "hi", [say("Hello! What would you like?")])
    hist = client.get(f"/api/genie/sessions/{sid}", headers=a).json()["messages"]
    assert [m["role"] for m in hist] == ["user", "assistant"]
    assert client.get(f"/api/genie/sessions/{sid}", headers=b).status_code == 404


def test_order_events_stream(client, make_user):
    h = make_user(diet="nonveg")
    d = client.get("/api/restaurants", headers=h).json()["results"][0]["matching_dishes"][0]["id"]
    client.post("/api/cart/items", json={"dish_id": d}, headers=h)
    cid = client.post("/api/orders/preview", headers=h).json()["confirmation_id"]
    oid = client.post("/api/orders", json={"confirmation_id": cid}, headers=h).json()["order_id"]
    client.post(f"/api/orders/{oid}/cancel", headers=h)
    r = client.get(f"/api/orders/{oid}/events", headers=h)
    assert '"CANCELLED"' in r.text
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Order).where(Order.id == oid)) == 1


def test_changing_how_many_never_changes_the_dish(client, make_user, genie):
    h = make_user(diet="veg", budget=100)  # two will be over budget, which tempts models to find something cheaper
    sid, *_ = genie(h, "order something spicy under 300", ORDER_FLOW)
    dish = client.get("/api/cart", headers=h).json()["items"][0]["dish_id"]
    other = next(d for r in client.get("/api/restaurants", headers=h).json()["results"] for d in r["matching_dishes"]
                 if d["id"] != dish)["id"]
    genie(h, "make it two", [
        call("update_cart_item", {"dish_id": dish, "quantity": 0}), call("clear_cart"),
        call("add_to_cart", {"dish_id": other, "quantity": 2, "replace_cart": True}), say("Swapped.")], session_id=sid)
    assert [(i["dish_id"], i["quantity"]) for i in client.get("/api/cart", headers=h).json()["items"]] == [(dish, 1)]
    genie(h, "clear my cart", [call("clear_cart"), say("Cleared.")], session_id=sid)  # still fine when asked
    assert client.get("/api/cart", headers=h).json()["items"] == []


def test_replace_cart_on_empty_cart_is_not_blocked(client, make_user, genie):
    h = make_user(diet="nonveg")
    steps = [call("search_restaurants", {}),
             lambda msgs: LLMResult(tool_calls=[ToolCall(id="a", name="add_to_cart", arguments={
                 **first_dish_from_search(msgs), "replace_cart": True})]),
             say("Added.")]
    _, events, _, _ = genie(h, "a biryani", steps)
    add = next(e for e in events if e["type"] == "tool_result" and e["name"] == "add_to_cart")
    assert add["ok"] and not add["blocked"]


def test_last_round_has_no_tools_so_the_model_must_answer(client, make_user, genie):
    h = make_user(diet="nonveg")
    steps = [call("search_restaurants", {})] * 5 + [say("Here's what I found.")]
    _, _, text, llm = genie(h, "show me biryani", steps)
    assert [c["allow_tools"] for c in llm.calls] == [True] * 5 + [False]
    assert "too many steps" not in text


def test_tool_calls_on_the_last_round_are_dropped_and_code_previews(client, make_user, genie):
    h = make_user(diet="nonveg")
    stray = lambda msgs: LLMResult(tool_calls=[ToolCall(id="s", name="search_restaurants", arguments={})])
    steps = ([call("search_restaurants", {}), call_with("add_to_cart", first_dish_from_search)]
             + [call("view_cart")] * 3 + [stray])  # 6th round: tools were not offered, model calls one anyway
    _, events, text, llm = genie(h, "chicken biryani for two", steps)
    assert llm.calls[-1]["allow_tools"] is False
    assert "too many steps" not in text
    assert sum(e["type"] == "tool_call" and e["name"] == "search_restaurants" for e in events) == 1  # stray not run
    assert any(e["type"] == "preview" for e in events) and "yes" in text.lower()


def test_silent_model_after_searches_gets_an_honest_reply(client, make_user, genie):
    h = make_user(diet="veg")
    steps = [call("search_restaurants", {"query": "chicken biryani"}), say("")]  # model ends with no text
    _, _, text, _ = genie(h, "chicken biryani for two", steps)
    assert "couldn't find" in text and "Done." not in text


def test_refused_tool_call_on_the_last_round_ends_the_turn_cleanly(client, make_user, genie):
    h = make_user(diet="nonveg")
    steps = [call("search_restaurants", {})] * 5 + [lambda msgs: LLMResult(stray_tool_call=True)]
    _, events, text, _ = genie(h, "chicken biryani for two", steps)
    assert "couldn't find" in text and not any(e["type"] == "error" for e in events)


def test_refused_tool_call_after_filling_the_cart_still_gets_a_preview(client, make_user, genie):
    h = make_user(diet="nonveg")
    steps = ([call("search_restaurants", {}), call_with("add_to_cart", first_dish_from_search)]
             + [call("view_cart")] * 3 + [lambda msgs: LLMResult(stray_tool_call=True)])
    _, events, text, _ = genie(h, "chicken biryani for two", steps)
    assert any(e["type"] == "preview" for e in events) and "yes" in text.lower()


def test_vague_request_still_gets_a_question_if_the_model_only_tried_a_tool(client, make_user, genie):
    _, _, text, llm = genie(make_user(), "something nice", [lambda msgs: LLMResult(stray_tool_call=True)])
    assert llm.calls[0]["allow_tools"] is False
    assert "in the mood for" in text and "Done." not in text
