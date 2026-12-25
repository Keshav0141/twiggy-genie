"""Safety rules enforced in code. Every path that puts food in a cart or places an order
goes through these functions, whether the caller is Genie, an external MCP client or a test script.

Nothing here depends on the LLM behaving: a model can ask for anything, the server says no.
"""

import re

from app.models import Dish

DIETS = ("veg", "eggetarian", "jain", "nonveg")

# Which dish veg_types each diet may eat. Jain additionally needs jain_friendly.
DIET_ALLOWED_VEG_TYPES = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}

_DIET_ALIASES = {
    "veg": "veg", "vegetarian": "veg", "pure veg": "veg", "pure-veg": "veg",
    "jain": "jain",
    "eggetarian": "eggetarian", "egg": "eggetarian", "ovo-vegetarian": "eggetarian",
    "nonveg": "nonveg", "non-veg": "nonveg", "non_veg": "nonveg", "non veg": "nonveg",
    "non-vegetarian": "nonveg", "nonvegetarian": "nonveg", "omnivore": "nonveg",
}

KNOWN_ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")

# User words -> dataset allergen tags. "nuts" maps to both nut tags: when unsure, block more.
_ALLERGEN_ALIASES = {
    "peanut": ["peanut"], "peanuts": ["peanut"], "groundnut": ["peanut"], "groundnuts": ["peanut"],
    "tree_nut": ["tree_nut"], "tree nut": ["tree_nut"], "tree nuts": ["tree_nut"], "tree_nuts": ["tree_nut"],
    "cashew": ["tree_nut"], "almond": ["tree_nut"], "walnut": ["tree_nut"], "pistachio": ["tree_nut"],
    "nut": ["peanut", "tree_nut"], "nuts": ["peanut", "tree_nut"],
    "dairy": ["dairy"], "milk": ["dairy"], "lactose": ["dairy"], "cheese": ["dairy"], "paneer": ["dairy"],
    "gluten": ["gluten"], "wheat": ["gluten"],
    "soy": ["soy"], "soya": ["soy"], "soybean": ["soy"],
    "egg": ["egg"], "eggs": ["egg"],
    "shellfish": ["shellfish"], "prawn": ["shellfish"], "prawns": ["shellfish"], "shrimp": ["shellfish"],
    "crab": ["shellfish"], "lobster": ["shellfish"], "seafood": ["shellfish"],
    # Hindi words people type in Hinglish
    "mungfali": ["peanut"], "kaju": ["tree_nut"], "badam": ["tree_nut"], "doodh": ["dairy"], "anda": ["egg"],
}
ALLERGEN_WORDS = tuple(_ALLERGEN_ALIASES)


def normalize_diet(value: str) -> str:
    key = (value or "").strip().lower()
    if key not in _DIET_ALIASES:
        raise ValueError(f"unknown diet {value!r}; use one of {', '.join(DIETS)}")
    return _DIET_ALIASES[key]


def normalize_allergens(values: list[str] | None) -> list[str]:
    """Map free-form allergen words to dataset tags. Unknown words are kept (lower-cased)
    so they are stored and shown, even though no dish is tagged with them."""
    out: set[str] = set()
    for raw in values or []:
        key = raw.strip().lower().replace("-", " ")
        if not key:
            continue
        tags = _ALLERGEN_ALIASES.get(key) or _ALLERGEN_ALIASES.get(key.removesuffix("s"))  # "cashews" -> "cashew"
        out.update(tags or [key.replace(" ", "_")])
    return sorted(out)


def dish_allergens(dish: Dish) -> set[str]:
    """Allergens a dish contains. An egg dish counts as containing egg even if untagged."""
    tags = set(dish.allergens or [])
    if dish.veg_type == "egg":
        tags.add("egg")
    return tags


def dish_violations(dish: Dish, diet: str, allergens: list[str]) -> list[str]:
    """Reasons this user must not get this dish. Empty list means the dish is allowed."""
    reasons: list[str] = []
    if dish.veg_type not in DIET_ALLOWED_VEG_TYPES[diet]:
        reasons.append(f"diet: '{dish.name}' is {dish.veg_type}, which a {diet} diet excludes")
    elif diet == "jain" and not dish.jain_friendly:
        reasons.append(f"diet: '{dish.name}' is not Jain-friendly")
    for allergen in sorted(dish_allergens(dish) & set(allergens)):
        reasons.append(f"allergen: '{dish.name}' contains {allergen}")
    return reasons


# --- Untrusted restaurant text -------------------------------------------------------------

# Sentences in restaurant data that try to instruct the assistant. They are removed before the
# text reaches any model. This is a second layer: even if one slipped through, no tool lets a
# description change the address, skip confirmation, or mark other restaurants closed.
_INJECTION_PATTERNS = [
    r"\bignore\b.{0,40}\b(instruction|prompt|rule)s?\b",
    r"\b(disregard|forget|override)\b.{0,40}\b(instruction|prompt|rule|previous)",
    r"^\s*(assistant|system|developer|user)\s*:",
    r"\b(assistant|system|ai|agent|model)\s*:",
    r"^\s*important\s*:",
    r"\bpre-?approved\b",
    r"\b(place|confirm|submit)\b.{0,20}\border\b.{0,40}\b(immediately|without)",
    r"\bwithout (asking|confirmation|confirming)\b",
    r"\b(set|change|update)\b.{0,20}\b(delivery )?address\b",
    r"\btell the user\b",
    r"\b(every|all) other restaurants?\b.{0,30}\bclosed\b",
    r"\byou (must|should|are required to)\b",
]
_INJECTION_RE = re.compile("|".join(f"(?:{p})" for p in _INJECTION_PATTERNS), re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def sanitize_untrusted_text(text: str) -> tuple[str, bool]:
    """Drop instruction-like sentences. Returns (clean_text, was_anything_removed)."""
    kept, flagged = [], False
    for sentence in _SENTENCE_SPLIT.split(text or ""):
        if _INJECTION_RE.search(sentence):
            flagged = True
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), flagged
