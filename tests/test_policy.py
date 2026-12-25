import pytest

from app.genie.policy import (Constraints, extract_constraints, is_affirmative, leaves_pick_to_genie,
                              looks_ambiguous, only_changes_quantity)

VOCAB = {"paneer", "biryani", "dosa", "dessert", "chinese", "prawn", "curry", "rice", "fried", "food", "peanut",
         "thali", "seafood"}
NUTS = ["peanut", "tree_nut"]


@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "ok", "confirm", "go ahead", "haan", "haan ji",
                                  "theek hai", "kar do", "place the order", "sure"])
def test_affirmative(text):
    assert is_affirmative(text)


@pytest.mark.parametrize("text", ["yes but make it two", "no", "yes, add a coke", "wait", "not yet",
                                  "yes and swap the paneer", "nahi", "", "maybe"])
def test_not_affirmative(text):
    assert not is_affirmative(text)


def test_constraints_from_sample_intent():
    c = extract_constraints(
        "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian", Constraints())
    assert (c.diet, c.allergens, c.max_total, c.max_eta_minutes) == ("veg", ["peanut"], 300, 30)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("a vegetarian dinner without dairy under 350", ("veg", ["dairy"], 350)),
        ("jain food, gluten free", ("jain", ["gluten"], None)),
        ("chinese food, I am allergic to soy", (None, ["soy"], None)),
        ("a dessert under 150", (None, [], 150)),
        ("chicken biryani for two", (None, [], None)),
        ("order 10 paneer biryanis for the office", (None, [], None)),
    ],
)
def test_constraints(text, expected):
    c = extract_constraints(text, Constraints())
    assert (c.diet, c.allergens, c.max_total) == expected


@pytest.mark.parametrize("text,allergens", [
    ("I have a peanut allergy", ["peanut"]),
    ("I can\u2019t eat gluten", ["gluten"]),  # curly apostrophe, as phones type it
    ("I don't eat eggs", ["egg"]),
    ("I'm lactose intolerant", ["dairy"]),
    ("no nuts, no soy", [*NUTS, "soy"]),
    ("no nuts, soy or dairy please", ["dairy", *NUTS, "soy"]),
    ("allergic to nuts, and also to prawns", [*NUTS, "shellfish"]),
    ("I'm allergic to: soy, dairy", ["dairy", "soy"]),
    ("I have a soy and gluten allergy", ["gluten", "soy"]),
    ("dairy, gluten free", ["dairy", "gluten"]),
    ("make sure it doesn't contain nuts", NUTS),
    ("don't give me anything with egg", ["egg"]),
    ("eggs are fine but not peanuts", ["peanut"]),
    ("eggless please", ["egg"]),
    ("no cashews", ["tree_nut"]),
    ("I'm celiac", ["gluten"]),
    ("vegan dinner", ["dairy", "egg"]),
    ("mujhe peanut se allergy hai", ["peanut"]),
    ("doodh bhi nahi", ["dairy"]),
    ("i am allergic to peanuts soy and dairy", ["dairy", "peanut", "soy"]),  # speech input types no commas
])
def test_ways_to_rule_out_an_allergen(text, allergens):
    assert extract_constraints(text, Constraints()).allergens == sorted(allergens)


@pytest.mark.parametrize("text,allergens", [
    ("I want peanut chikki", []),
    ("peanuts are fine", []),
    ("I'm not allergic to nuts", []),
    ("I have no allergies, paneer please", []),
    ("make the paneer less spicy", []),
    ("kadai paneer, nut free", NUTS),
    ("seafood, gluten free", ["gluten"]),
    ("gluten free egg curry", ["gluten"]),
    ("no nuts, paneer biryani please", NUTS),
    ("egg fried rice, no peanuts", ["peanut"]),
    ("no nuts paneer biryani", NUTS),
])
def test_food_the_user_wants_is_not_ruled_out(text, allergens):
    assert extract_constraints(text, Constraints()).allergens == sorted(allergens)


@pytest.mark.parametrize("text,diet", [
    ("non-vegetarian dinner under 300", None), ("I'm not a vegetarian", None), ("I'm non vegetarian", None),
    ("non veg only please", None), ("not only veg", None), ("pure veg", "veg"), ("no non-veg", "veg"),
    ("I'm a vegetarian", "veg"), ("I don't eat meat", "veg"), ("vegan dinner", "veg"), ("only veg please", "veg"),
])
def test_diet_stated_in_chat(text, diet):
    assert extract_constraints(text, Constraints()).diet == diet


def test_constraints_only_get_stricter():
    c = extract_constraints("under 300", Constraints())
    c = extract_constraints("actually under 500 is fine, jain please", c)
    assert c.max_total == 300 and c.diet == "jain"


@pytest.mark.parametrize(
    "text,has_context,ambiguous",
    [
        ("something nice", False, True),
        ("make it two", False, True),
        ("make it two", True, False),
        ("hi", False, True),
        ("get me a light jain lunch", False, False),
        ("I want prawn curry", False, False),
        ("egg fried rice please", False, False),
        ("a dessert under 150", False, False),
        ("order from Spice House 7, whatever they recommend", False, False),
    ],
)
def test_ambiguity(text, has_context, ambiguous):
    assert looks_ambiguous(text, has_context, VOCAB) is ambiguous


@pytest.mark.parametrize("text", ["add a paneer biryani to my cart", "add chicken curry", "less spicy biryani",
                                  "biryani for 2 or more people", "dosa instead of rice today", "add my usual"])
def test_edit_words_with_a_dish_are_a_clear_first_message(text):
    assert not looks_ambiguous(text, False, VOCAB)


@pytest.mark.parametrize("text", ["add it to my cart", "add something", "make it large", "one more", "remove the paneer",
                                  "swap the biryani for dosa"])
def test_edits_with_nothing_to_edit_still_ask(text):
    vocab = VOCAB | {"large"}  # sizes are part of dish names, so they are in the real vocabulary
    assert looks_ambiguous(text, False, vocab) and not looks_ambiguous(text, True, vocab)


@pytest.mark.parametrize("text", ["jain food, gluten free", "a vegetarian dinner without dairy under 350",
                                  "get me a light jain lunch", "something spicy, no peanuts", "veg dinner",
                                  "hungry, gluten free", "kuch teekha khana hai"])
def test_limits_without_a_dish_leave_the_pick_to_genie(text):
    assert not looks_ambiguous(text, False, VOCAB) and leaves_pick_to_genie(text, VOCAB)


@pytest.mark.parametrize("text", [
    "something nice", "food", "I'm hungry",  # nothing to go on
    "chinese food, I am allergic to soy", "veg thali for lunch", "seafood dinner under 400",  # names what they want
    "show me jain food options", "what jain food do you have", "suggest a light dinner",  # wants to look first
    "I'm allergic to peanuts", "my usual lunch, gluten free", "cancel dinner, too spicy",  # not a new pick
])
def test_other_requests_do_not(text):
    assert not leaves_pick_to_genie(text, VOCAB)


@pytest.mark.parametrize("text", ["make it two", "yes but make it 3", "one more please", "double it", "make the paneer curry two",
                                  "actually make that two instead of one", "add one more"])
def test_quantity_only(text):
    assert only_changes_quantity(text, ["Paneer Curry (Large)"]) and not only_changes_quantity(text, [])


@pytest.mark.parametrize("text", ["make it two dosas", "make it two and less spicy", "make it chicken", "add one more dish",
                                  "swap it for two dosas", "make it under 300", "remove one", "2", "clear my cart",
                                  "I have a peanut allergy", "something cheaper"])
def test_not_quantity_only(text):
    assert not only_changes_quantity(text, ["Paneer Curry (Large)"])


def test_blank_env_values_fall_back_to_defaults(monkeypatch):
    from app import config

    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("SIM_STAGE_SECONDS", "  ")
    assert config._env("DATABASE_URL", "sqlite:///x.db") == "sqlite:///x.db"
    assert config._int("SIM_STAGE_SECONDS", 30) == 30


def test_optional_tool_args_accept_null_for_strict_providers():
    from types import SimpleNamespace

    from app.genie.mcp_client import to_llm_tools

    schema = {"type": "object", "required": ["dish_id"], "properties": {
        "cuisine": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Cuisine"},
        "sort": {"type": "string", "enum": ["eta", "price"], "default": "eta"},  # a default, but not Optional
        "limit": {"type": "integer", "minimum": 1, "default": 8},
        "dish_id": {"type": "string", "title": "Dish Id"},
    }}
    tool = SimpleNamespace(name="t", description="d", input_schema=schema)
    out = to_llm_tools([tool], exclude=set())[0]["function"]["parameters"]["properties"]
    assert out["cuisine"] == {"type": ["string", "null"]}
    assert out["sort"] == {"type": ["string", "null"], "enum": ["eta", "price", None]}
    assert out["limit"] == {"type": ["integer", "null"], "minimum": 1}
    assert out["dish_id"] == {"type": "string"}  # required: null would be a mistake


# --- LLM fallback ---------------------------------------------------------------------------

import anyio  # noqa: E402
import httpx  # noqa: E402
import openai  # noqa: E402

from app.genie.llm import FallbackLLM, LLMEvent, LLMResult, strip_nullable  # noqa: E402


class _FakeLLM:
    def __init__(self, model, fail=None, text="hi", fail_after_text=False):
        self.model, self.fail, self.text, self.fail_after_text, self.calls = model, fail, text, fail_after_text, 0

    async def stream(self, messages, tools, allow_tools):
        self.calls += 1
        if self.fail and not self.fail_after_text:
            raise self.fail
        yield LLMEvent(text=self.text)
        if self.fail:
            raise self.fail
        yield LLMEvent(result=LLMResult(text=self.text))


def _rate_limit():
    req = httpx.Request("POST", "https://example.invalid")
    return openai.RateLimitError("rate limited", response=httpx.Response(429, request=req), body=None)


async def _collect(llm):
    return "".join([ev.text async for ev in llm.stream([], [], True)])


def test_fallback_on_rate_limit_then_cooldown():
    main, backup = _FakeLLM("groq-model", fail=_rate_limit()), _FakeLLM("gemini-model", text="from backup")
    llm = FallbackLLM(main, backup)
    assert anyio.run(_collect, llm) == "from backup" and llm.last_used is backup
    anyio.run(_collect, llm)
    assert main.calls == 1 and backup.calls == 2  # cooling down: main not asked again


def test_malformed_tool_call_goes_to_the_backup_for_that_call_only():
    rejected = openai.APIError("Tool call validation failed: [`/sort`: expected string, but got null]",
                               request=httpx.Request("POST", "https://example.invalid"), body={"code": "tool_use_failed"})
    main, backup = _FakeLLM("groq-model", fail=rejected), _FakeLLM("gemini-model", text="from backup")
    llm = FallbackLLM(main, backup)
    assert anyio.run(_collect, llm) == "from backup"
    main.fail = None
    assert anyio.run(_collect, llm) == "hi" and llm.last_used is main  # no cooldown: the main model is fine


def test_no_fallback_for_other_errors_or_after_text():
    llm = FallbackLLM(_FakeLLM("a", fail=ValueError("bad request")), _FakeLLM("b"))
    with pytest.raises(ValueError):
        anyio.run(_collect, llm)
    llm = FallbackLLM(_FakeLLM("a", fail=_rate_limit(), fail_after_text=True), _FakeLLM("b"))
    with pytest.raises(openai.RateLimitError):  # half a reply already went out
        anyio.run(_collect, llm)


def test_strip_nullable_for_gemini():
    tools = [{"type": "function", "function": {"parameters": {"properties": {
        "cuisine": {"type": ["string", "null"]}, "sort": {"type": ["string", "null"], "enum": ["eta", None]}}}}}]
    props = strip_nullable(tools)[0]["function"]["parameters"]["properties"]
    assert props == {"cuisine": {"type": "string"}, "sort": {"type": "string", "enum": ["eta"]}}


def test_history_fits_each_provider():
    from app.genie.llm import GEMINI_FOREIGN_SIGNATURE, _fit_history

    sig = {"google": {"thought_signature": "abc"}}
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "1", "type": "function", "function": {"name": "a", "arguments": "{}"}, "extra_content": sig},
                {"id": "2", "type": "function", "function": {"name": "b", "arguments": "{}"}}]}]
    groq = _fit_history(msgs, "groq")[1]["tool_calls"]
    assert all("extra_content" not in c for c in groq)  # Gemini-only field never reaches Groq
    gem = _fit_history(msgs, "gemini")[1]["tool_calls"]
    assert gem[0]["extra_content"] == sig and gem[1]["extra_content"] == GEMINI_FOREIGN_SIGNATURE
    assert "extra_content" in msgs[1]["tool_calls"][0]  # input not mutated


def _refusing_llm(message, mid_stream):
    """A real client class whose provider fails with `message`, either at once or mid-stream."""
    from types import SimpleNamespace

    from app.genie.llm import OpenAICompatLLM

    error = openai.APIError(message, request=httpx.Request("POST", "https://example.invalid"), body=None)

    async def failing_stream():
        raise error
        yield

    async def create(**kwargs):
        if mid_stream:
            return failing_stream()
        raise error

    llm = OpenAICompatLLM(provider="groq", model="m", api_key="test")
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return llm


async def _result(llm, tools, allow_tools):
    return [ev.result async for ev in llm.stream([], tools, allow_tools) if ev.result][-1]


@pytest.mark.parametrize("mid_stream", [True, False])
def test_groq_refusing_a_stray_tool_call_ends_the_round(mid_stream):
    llm = _refusing_llm("Tool choice is none, but model called a tool", mid_stream)
    assert anyio.run(_result, llm, [{"type": "function"}], False).stray_tool_call


def test_other_api_errors_still_surface():
    with pytest.raises(openai.APIError):
        anyio.run(_result, _refusing_llm("bad request", True), [], False)
    with pytest.raises(openai.APIError):  # tools were offered, so this is not a stray call
        anyio.run(_result, _refusing_llm("model called a tool", True), [{"type": "function"}], True)
