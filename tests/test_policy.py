import pytest

from app.genie.policy import Constraints, extract_constraints, is_affirmative, looks_ambiguous

VOCAB = {"paneer", "biryani", "dosa", "dessert", "chinese", "prawn", "curry", "rice", "fried"}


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


def test_blank_env_values_fall_back_to_defaults(monkeypatch):
    from app import config

    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("SIM_STAGE_SECONDS", "  ")
    assert config._env("DATABASE_URL", "sqlite:///x.db") == "sqlite:///x.db"
    assert config._int("SIM_STAGE_SECONDS", 30) == 30


def test_optional_tool_args_accept_null_for_strict_providers():
    from app.genie.mcp_client import _simplify_schema

    schema = {"type": "object", "properties": {
        "cuisine": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Cuisine"},
        "sort": {"anyOf": [{"type": "string", "enum": ["eta", "price"]}, {"type": "null"}]},
        "query": {"type": "string", "title": "Query"},
    }}
    out = _simplify_schema(schema)["properties"]
    assert out["cuisine"] == {"type": ["string", "null"]}
    assert out["sort"] == {"type": ["string", "null"], "enum": ["eta", "price", None]}
    assert out["query"] == {"type": "string"}
    assert _simplify_schema(schema, nullable=False)["properties"]["cuisine"] == {"type": "string"}
