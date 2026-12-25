"""Deterministic rules around the LLM. These decide things a model should not be trusted with:

- is this message a clear "yes" to the preview on screen?          -> is_affirmative
- did the user state extra limits in this conversation?            -> extract_constraints
- does a dish break those limits?                                  -> constraint_violations
- is the request too vague to act on?                              -> looks_ambiguous
- or clear enough that asking back would be wrong?                 -> leaves_pick_to_genie
- does it only change how many, so the dishes must stay?           -> only_changes_quantity

The backend already enforces the *profile* (diet/allergens). These add limits stated in chat
("no peanuts", "under 300", "in 30 minutes") which can be stricter than the profile.
"""

import re
from dataclasses import dataclass, field

from app.models import Dish
from app.services.guardrails import (ALLERGEN_WORDS, DIET_ALLOWED_VEG_TYPES, KNOWN_ALLERGENS, dish_allergens,
                                     normalize_allergens)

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
_NOT = r"(?<!non )(?<!non-)(?<!not )(?<!not a )"
_VEG = re.compile(_NOT + r"\b(?:vegetarian|veg only|only veg|pure veg)\b|"
                  r"\b(?:i am veg|i'm veg|no meat|no non[- ]?veg|(?:don't|do not) eat (?:meat|non[- ]?veg))\b")
_VEGAN = re.compile(_NOT + r"\bvegan\b")

# How an allergen is ruled out in chat. A message is cut into pieces at commas, "and", "or"; a piece either
# says so itself (NO_X, X_FREE) or is a bare allergen (JUST_X) in a list with one that does.
_X = r"\b(" + "|".join(sorted(ALLERGEN_WORDS, key=len, reverse=True)) + ")"
_FILLER = r"(?:(?:any|the|all|both|more|me|anything|food|dishes|with|that|has|have|contains?|containing)\s+)*"
_PIECES = re.compile(r"[,.;!?&/+\n]|\b(?:and|or|nor|but|aur)\b")
_NO_COMMA = re.compile("(" + _X + r"s?)\s+(?=" + _X + r"s?\b)")  # speech input types "peanuts soy and dairy"
_NO_X = re.compile(
    r"\b(?:no|not|zero|nothing|without|avoid|skip|hold|except|exclud(?:e|ing)|bina|free (?:of|from)|"
    r"(?<!not )(?:allergic|allergy|allergies|intolerant|sensitive)(?: to| are|(?=\s*[:-]))|"
    r"(?:\w+n't|cant|dont|doesnt|cannot|not|never) (?:eat|have|take|do|want|add|put|give|include|contain|use))"
    r"(?:\s*[:-]\s*|\s+)" + _FILLER + _X + r"s?\b")
_X_FREE = re.compile(_X + r"(?:s?less|s?[ -]+(?:free|allerg(?:y|ies|ic)|intoleran(?:t|ce)|sensitiv(?:e|ity)|"
                     r"se allergy|(?:bhi )?(?:nahi|nahin|mat)))\b")
_JUST_X = re.compile(
    r"^(?:(?:i|i'm|im|am|have|a|an|my|any|the|also|to|all)\s+)*" + _X
    + r"s?\b(?:\s+(?:please|pls|plz|too|products?|items?|under|below|within|in|for|i|at)\b.*)?$")
# "seafood, gluten free" orders seafood, so these don't join a list that ends in "free".
_ORDERED_BY_NAME = {"paneer", "cheese", "seafood", "prawn", "shrimp", "crab", "lobster"}
_MONEY = re.compile(r"(?:under|below|less than|within|max(?:imum)?|upto|up to|budget(?: of)?|<)\s*(?:rs\.?|₹|inr)?\s*(\d{2,5})(?!\d|\s*(?:min|mins|minutes)\b)", re.IGNORECASE)
_MINUTES = re.compile(r"(?:in|within|under|below)\s*(\d{1,3})\s*(?:min|mins|minutes)\b", re.IGNORECASE)


def _stricter(a: str | None, b: str | None) -> str | None:
    if not a or not b:
        return a or b
    return a if _DIET_STRICTNESS.index(a) >= _DIET_STRICTNESS.index(b) else b


def _avoided_allergens(t: str) -> list[str]:
    """Allergens the message rules out: "no nuts, soy or dairy", "I have a peanut allergy", "I can't eat gluten"."""
    words: list[str] = []
    before: list[str] = []  # bare allergens so far, in case the list ends in "free" or "allergy"
    in_list = False  # after "no nuts, ...": bare allergens that follow belong to it
    for piece in filter(None, (p.strip(" -") for p in _PIECES.split(_NO_COMMA.sub(r"\1, ", t)))):
        no_x, x_free, just_x = _NO_X.findall(piece), _X_FREE.findall(piece), _JUST_X.match(piece)
        words += no_x + x_free + (before if x_free else [])
        if just_x and in_list:
            words.append(just_x[1])
        before = [*before, just_x[1]] if just_x and just_x[1] not in _ORDERED_BY_NAME else []
        in_list = bool(no_x) or (in_list and bool(just_x))
    if re.search(r"\bco?eliac\b", t):
        words.append("gluten")
    return words


def extract_constraints(text: str, current: Constraints) -> Constraints:
    """Accumulate limits from a user message. Limits only ever get stricter within a session."""
    t = (text or "").lower().replace("\u2019", "'")  # phones type a curly apostrophe
    c = Constraints(**current.to_dict())

    vegan = bool(_VEGAN.search(t))
    diet = None
    if re.search(r"\bjain\b", t):
        diet = "jain"
    elif vegan or _VEG.search(t):
        diet = "veg"
    elif re.search(r"\beggetarian\b", t):
        diet = "eggetarian"
    c.diet = _stricter(c.diet, diet)

    words = _avoided_allergens(t) + (["dairy", "egg"] if vegan else [])
    c.allergens = sorted(set(c.allergens) | set(normalize_allergens(words)) & set(KNOWN_ALLERGENS))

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
            reasons.append(f"'{dish.name}' does not fit the {c.diet} diet asked for in this chat")
    for a in sorted(dish_allergens(dish) & set(c.allergens)):
        reasons.append(f"'{dish.name}' contains {a}, which was ruled out in this chat")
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
# These need something in the cart, even when they name a dish: "remove the paneer".
_NEEDS_A_CART = re.compile(r"\b(swap|replace|remove|change)\b", re.IGNORECASE)
# Not enough to add anything by themselves: "add it to my cart", "make it large".
_NOTHING_TO_ADD = _NOT_A_DISH | {"cart", "track", "cancel", "status", "where", "large"}


def looks_ambiguous(text: str, has_context: bool, menu_vocab: set[str]) -> bool:
    """True when the message names no food, cuisine, constraint or action we could act on.
    Edits like "make it two" are only clear if there is something to edit, but "add butter chicken"
    is a fine first message."""
    t = (text or "").lower()
    if _EDIT_INTENT.search(t):
        names_a_dish = _words(t) & ((_FOOD_WORDS | menu_vocab) - _NOTHING_TO_ADD)
        return not has_context and (not names_a_dish or bool(_NEEDS_A_CART.search(t)))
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


_NUMBER = r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
_NEW_QUANTITY = re.compile(rf"\b(?:make|increase|reduce|change|set|update)\b.*\b{_NUMBER}\b|\b{_NUMBER} more\b|\bdouble\b")
_QUANTITY_TALK = set("""make increase reduce change set update double more it that this them those these the a an to of from for
    me us i we you can could please pls plz yes yeah ok okay but actually instead just only now also order quantity qty
    plate plates portion portions piece pieces want need add get""".split())


def only_changes_quantity(text: str, cart_dish_names: list[str]) -> bool:
    """True for "make it two", "one more", "make the butter chicken 3": every word is about how many, or
    names a dish already in the cart. Then the dishes themselves must not change."""
    t = (text or "").lower()
    if not cart_dish_names or not _NEW_QUANTITY.search(t):
        return False
    in_cart = _words(" ".join(cart_dish_names).lower())
    return all(re.fullmatch(_NUMBER, w) or w in _QUANTITY_TALK or w in in_cart for w in re.findall(r"[a-z]+|\d+", t))


def _words(text: str) -> set[str]:
    words = set(re.findall(r"[a-z]+", text))
    return words | {w[:-1] for w in words if w.endswith("s")}
