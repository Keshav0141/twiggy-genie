"""Read-only lookups Genie's code needs for its own checks and for the system prompt.
(Actions always go through MCP tools; these only read.)"""

import re
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import select

from app.db import session_scope
from app.models import Cart, CartItem, Dish, GroupOrder, Order, Restaurant, User
from app.services import catalog

_FILLER = {"regular", "special", "combo", "half", "full", "plate", "with", "style", "house", "fresh"}


@lru_cache(maxsize=1)
def menu_vocab() -> frozenset[str]:
    """Words that name food on Twiggy (dish names and cuisines), used to spot vague requests."""
    words: set[str] = set()
    with session_scope() as db:
        for (name,) in db.execute(select(Dish.name)).all():
            words |= {w for w in re.findall(r"[a-z]+", name.lower()) if len(w) >= 4}
        for (cuisine,) in db.execute(select(Restaurant.cuisine).distinct()).all():
            words |= set(re.findall(r"[a-z]+", cuisine.lower()))
    return frozenset(words - _FILLER)


@lru_cache(maxsize=1)
def cuisines() -> tuple[str, ...]:
    """Cuisines in the catalogue, so Genie only ever offers ones that exist."""
    with session_scope() as db:
        return tuple(sorted(c for (c,) in db.execute(select(Restaurant.cuisine).distinct()).all()))


def cart_dishes(user_id: int) -> dict[str, str]:
    """Dish id -> name for what is in the cart now."""
    with session_scope() as db:
        rows = db.execute(select(Dish.id, Dish.name).join(CartItem, CartItem.dish_id == Dish.id)
                          .join(Cart, Cart.id == CartItem.cart_id).where(Cart.user_id == user_id))
        return {dish_id: name for dish_id, name in rows}


def cart_item_count(user_id: int) -> int:
    with session_scope() as db:
        cart = db.scalar(select(Cart).where(Cart.user_id == user_id))
        return sum(i.quantity for i in cart.items) if cart else 0


def dish_check_info(user_id: int, dish_id: str) -> tuple[Dish | None, int | None]:
    """The dish (detached) and its ETA to this user, for chat-stated limits."""
    with session_scope() as db:
        dish = db.get(Dish, (dish_id or "").strip().upper())
        user = db.get(User, user_id)
        if dish is None or user is None:
            return None, None
        travel = catalog.travel_minutes(catalog.restaurant_distance(dish.restaurant, user))
        db.expunge(dish)
        return dish, dish.prep_minutes + travel


def usual_order(user_id: int) -> str | None:
    """'Your usual': the restaurant and dishes the user orders most (G2 preference memory)."""
    with session_scope() as db:
        orders = db.scalars(
            select(Order).where(
                Order.user_id == user_id, Order.status != "CANCELLED",
                # A group order is what the friends like, not this user's usual.
                Order.id.not_in(select(GroupOrder.order_id).where(GroupOrder.order_id.is_not(None))),
            ).order_by(Order.placed_at.desc()).limit(20)
        ).all()
        if not orders:
            return None
        by_restaurant = Counter(o.restaurant_id for o in orders)
        rid, times = by_restaurant.most_common(1)[0]
        dishes = Counter()
        for o in orders:
            if o.restaurant_id == rid:
                for i in o.items:
                    dishes[(i.dish_id, i.name)] += i.quantity
        top = ", ".join(f"{name} ({did})" for (did, name), _ in dishes.most_common(2))
        name = db.get(Restaurant, rid).name
        return f"{top} from {name} ({rid}); ordered from there {times} time(s) recently"


def profile_line(user_id: int) -> str:
    with session_scope() as db:
        u = db.get(User, user_id)
        allergens = ", ".join(u.allergens) if u.allergens else "none"
        addr = u.address_line or "city centre"
        return f"diet={u.diet}; allergens={allergens}; default budget=₹{u.budget}; city={u.city}; address={addr}"


def now_line() -> str:
    now = datetime.now(timezone.utc).astimezone(catalog.IST)
    hour = now.hour
    if hour < 5 or hour >= 23:
        meal = "a late-night bite"
    elif hour < 11:
        meal = "breakfast"
    elif hour < 16:
        meal = "lunch"
    elif hour < 19:
        meal = "evening snacks"
    else:
        meal = "dinner"
    return f"{now:%A %H:%M} IST, a typical time for {meal}"
