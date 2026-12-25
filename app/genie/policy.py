"""Deterministic rules around the LLM. These decide things a model should not be trusted with:

- is this message a clear "yes" to the preview on screen?          -> is_affirmative
- did the user state extra limits in this conversation?            -> extract_constraints
- does a dish break those limits?                                  -> constraint_violations
- is the request too vague to act on?                              -> looks_ambiguous
- or clear enough that asking back would be wrong?                 -> leaves_pick_to_genie

The backend already enforces the *profile* (diet/allergens). These add limits stated in chat
("no peanuts", "under 300", "in 30 minutes") which can be stricter than the profile.
"""

import re
from dataclasses import dataclass, field

from app.models import Dish
from app.services.guardrails import DIET_ALLOWED_VEG_TYPES, dish_allergens, normalize_allergens

# --- Confirmation -------------------------------------------------------------------------

_YES = re.compile(
    r"^\s*(yes|yeah|yep|yup|ya|yes please|sure|ok|okay|confirm(ed)?|go ahead|place (it|the order)|"
    r"order (it|now)|do it|done|haan|haa|han|ha|ji|haan ji|theek hai|thik hai|kar do|order kar do|"
    r"bilkul|perfect|sounds good|looks good|lgtm)\b[\s!.,]*(please|pls|plz|ji|bhai|yaar)?[\s!.]*$",
    re.IGNORECASE,
)
_NO = re.compile(r"\b(no|nope|nah|cancel|stop|don'?t|do not|wait|nahi|nahin|mat|ruko)\b", re.IGNORECASE)
_EDIT_WORDS = re.compile(
    r"\b(but|instead|change|make|swap|replace|add|remove|more|less|another|different|two|three|\d+)\b", re.IGNORECASE
)


def is_affirmative(text: str) -> bool:
    """A short, unconditional yes. "yes but make it two" is NOT a yes: it is an edit."""
    return bool(_YES.match(text or "")) and not _NO.search(text) and not _EDIT_WORDS.search(text)


def is_negative(text: str) -> bool:
    return bool(_NO.search(text or ""))


# --- Constraints stated in chat -----------------------------------------------------------


@dataclass
class Constraints:
    diet: str | None = None  # stricter diet stated in chat
    allergens: list[str] = field(default_factory=list)
    max_total: int | None = None  # "under 300"
    max_eta_minutes: int | None = None  # "in 30 minutes"

    def to_dict(self) -> dict:
        return {"diet": self.diet, "allergens": self.allergens, "max_total": self.max_total,
                "max_eta_minutes": self.max_eta_minutes}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Constraints":
        return cls(**(d or {}))

    def describe(self) -> str:
        parts = []
        if self.diet:
            parts.append(f"diet {self.diet}")
        if self.allergens:
            parts.append("no " + ", ".join(self.allergens))
        if self.max_total:
            parts.append(f"total at most ₹{self.max_total}")
        if self.max_eta_minutes:
            parts.append(f"arrives within {self.max_eta_minutes} min")
        return "; ".join(parts) or "none"


_DIET_STRICTNESS = ["nonveg", "eggetarian", "veg", "jain"]
_ALLERGEN_PHRASE = re.compile(
    r"\b(?:no|without|allergic to|allergy to|avoid|free of|nothing with)\s+([a-z ,\-]+?)(?=$|[.!?;]|\b(?:and i|i am|i'm|please|under|below|within|in \d))",
    re.IGNORECASE,
)
_FREE_SUFFIX = re.compile(r"\b(gluten|dairy|nut|peanut|soy|egg|lactose)[- ]free\b", re.IGNORECASE)
_MONEY = re.compile(r"(?:under|below|less than|within|max(?:imum)?|upto|up to|budget(?: of)?|<)\s*(?:rs\.?|₹|inr)?\s*(\d{2,5})(?!\d|\s*(?:min|mins|minutes)\b)", re.IGNORECASE)
_MINUTES = re.compile(r"(?:in|within|under|below)\s*(\d{1,3})\s*(?:min|mins|minutes)\b", re.IGNORECASE)


def _stricter(a: str | None, b: str | None) -> str | None:
    if not a or not b:
        return a or b
    return a if _DIET_STRICTNESS.index(a) >= _DIET_STRICTNESS.index(b) else b


def extract_constraints(text: str, current: Constraints) -> Constraints:
    """Accumulate limits from a user message. Limits only ever get stricter within a session."""
    t = (text or "").lower()
    c = Constraints(**current.to_dict())

    diet = None
    if re.search(r"\bjain\b", t):
        diet = "jain"
    elif re.search(r"\b(vegetarian|veg only|pure veg|i am veg|i'm veg|no meat|no non-?veg)\b", t):
        diet = "veg"
    elif re.search(r"\beggetarian\b", t):
        diet = "eggetarian"
    c.diet = _stricter(c.diet, diet)

    words: list[str] = []
    for m in _ALLERGEN_PHRASE.finditer(t):
        words += [w.strip() for w in re.split(r",|\band\b|\bor\b", m.group(1)) if w.strip()]
    words += [m.group(1) for m in _FREE_SUFFIX.finditer(t)]
    known = {"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"}
    found = [a for a in normalize_allergens(words) if a in known]
    c.allergens = sorted(set(c.allergens) | set(found))

    money = [int(m.group(1)) for m in _MONEY.finditer(t)]
    if money:
        c.max_total = min([c.max_total, *money] if c.max_total else money)
    mins = [int(m.group(1)) for m in _MINUTES.finditer(t)]
    if mins:
        c.max_eta_minutes = min([c.max_eta_minutes, *mins] if c.max_eta_minutes else mins)
    return c


def constraint_violations(dish: Dish, c: Constraints) -> list[str]:
    reasons = []
    if c.diet:
        if dish.veg_type not in DIET_ALLOWED_VEG_TYPES[c.diet] or (c.diet == "jain" and not dish.jain_friendly):
            reasons.append(f"'{dish.name}' does not fit the {c.diet} diet the user asked for")
    for a in sorted(dish_allergens(dish) & set(c.allergens)):
        reasons.append(f"'{dish.name}' contains {a}, which the user asked to avoid")
    return reasons


# --- Ask vs act ---------------------------------------------------------------------------

_FOOD_WORDS = {
    "food", "eat", "hungry", "order", "meal", "lunch", "dinner", "breakfast", "snack", "brunch", "dessert",
    "sweet", "spicy", "mild", "veg", "vegetarian", "nonveg", "jain", "chicken", "mutton", "fish", "prawn",
    "egg", "paneer", "curry", "rice", "biryani", "dosa", "idli", "pizza", "noodles", "chinese", "south",
    "north", "indian", "healthy", "salad", "seafood", "street", "chaat", "drink", "coffee", "tea", "usual",
    "again", "repeat", "reorder", "light", "heavy", "cheap", "budget", "fast", "quick", "track", "cancel",
    "cart", "status", "where", "khana", "bhook", "nashta", "teekha", "halka",
}
# Asking for food without saying which.
_REQUEST_WORDS = {"food", "eat", "hungry", "meal", "breakfast", "brunch", "lunch", "dinner", "snack", "something",
                  "anything", "khana", "bhook", "nashta", "kuch"}
# These narrow the choice, but are not a dish either.
_TASTE_WORDS = {"spicy", "mild", "light", "heavy", "cheap", "quick", "fast", "veg", "nonveg", "teekha", "halka"}
_NOT_A_DISH = _REQUEST_WORDS | _TASTE_WORDS | {"order", "jain", "vegetarian", "budget"}
_WANTS_TO_BROWSE = re.compile(
    r"\b(show|list|options?|choices|menu|which|whats?|suggest\w*|recommend\w*|do you have|(is|are) there)\b")
_EDIT_INTENT = re.compile(r"\b(make it|swap|replace|remove|add|another|more|less|instead|change|same)\b", re.IGNORECASE)


def looks_ambiguous(text: str, has_context: bool, menu_vocab: set[str]) -> bool:
    """True when the message names no food, cuisine, constraint or action we could act on.
    Edits like "make it two" are only clear if there is something to edit."""
    t = (text or "").lower()
    if _EDIT_INTENT.search(t):
        return not has_context
    if has_context:
        return False
    if _words(t) & (_FOOD_WORDS | menu_vocab):
        return False
    if _MONEY.search(t) or _MINUTES.search(t):
        return False
    return True


def leaves_pick_to_genie(text: str, menu_vocab: set[str]) -> bool:
    """True when the user asks for food and gives limits or a taste, but names no dish or cuisine:
    "jain food, gluten free", "something light". Any safe match is a right answer, so there is
    nothing to ask. (A named dish or cuisine may be unavailable or unsafe: that is the model's call.)"""
    t = (text or "").lower()
    words = _words(t)
    if not words & _REQUEST_WORDS or _WANTS_TO_BROWSE.search(t):
        return False
    limits = extract_constraints(t, Constraints())
    avoided = {w for w in words if set(normalize_allergens([w])) & set(limits.allergens)}
    if words & (_FOOD_WORDS | menu_vocab) - _NOT_A_DISH - avoided:
        return False
    return limits != Constraints() or bool(words & _TASTE_WORDS)


def _words(text: str) -> set[str]:
    words = set(re.findall(r"[a-z]+", text))
    return words | {w[:-1] for w in words if w.endswith("s")}
