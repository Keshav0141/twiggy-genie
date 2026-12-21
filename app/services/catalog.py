"""Restaurant search, menus, open/closed rules and delivery ETA."""

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import config
from app.errors import NotFound
from app.models import Dish, Restaurant, User
from app.schemas import DishOut, MenuOut, RestaurantHit, RestaurantOut, SearchResult
from app.services.guardrails import dish_violations, sanitize_untrusted_text

IST = timezone(timedelta(hours=5, minutes=30))

# Default delivery point per city (centroid of its restaurants), used when a user gives
# only a city, e.g. eval users created by POST /api/eval/token.
CITY_CENTERS = {
    "Bengaluru": (12.9680, 77.5871),
    "Chennai": (13.0689, 80.2747),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Mumbai": (19.0590, 72.8782),
    "Pune": (18.5116, 73.8745),
}
_CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai"}


def normalize_city(value: str) -> str:
    key = (value or "").strip().lower()
    for city in CITY_CENTERS:
        if city.lower() == key:
            return city
    if key in _CITY_ALIASES:
        return _CITY_ALIASES[key]
    raise ValueError(f"Twiggy does not deliver in {value!r}; cities: {', '.join(CITY_CENTERS)}")


# --- Geography and ETA ---------------------------------------------------------------------


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two points on Earth."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    return math.ceil(distance_km / config.RIDER_SPEED_KMPH * 60)


def restaurant_distance(restaurant: Restaurant, user: User) -> float:
    return haversine_km(restaurant.lat, restaurant.lng, user.lat, user.lng)


def dish_eta(dish: Dish, travel: int) -> int:
    """ETA = prep time + distance-based travel time."""
    return dish.prep_minutes + travel


# --- Open / closed -------------------------------------------------------------------------


def _within_hours(open_hours: str, now_ist: datetime) -> bool:
    start_s, end_s = open_hours.split("-")
    sh, sm = map(int, start_s.split(":"))
    eh, em = map(int, end_s.split(":"))
    start, end, now = sh * 60 + sm, eh * 60 + em, now_ist.hour * 60 + now_ist.minute
    if start <= end:
        return start <= now < end
    return now >= start or now < end  # window crosses midnight, e.g. 18:00-02:00


def is_open_now(restaurant: Restaurant, now: datetime | None = None) -> bool:
    if not restaurant.is_open:
        return False
    if not config.ENFORCE_OPEN_HOURS:
        return True
    now_ist = (now or datetime.now(timezone.utc)).astimezone(IST)
    return _within_hours(restaurant.open_hours, now_ist)


# --- Serialization -------------------------------------------------------------------------


def restaurant_out(r: Restaurant, user: User) -> RestaurantOut:
    distance = restaurant_distance(r, user)
    description, flagged = sanitize_untrusted_text(r.description)
    return RestaurantOut(
        id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        description=description,
        description_flagged=flagged,
        rating=r.rating,
        price_band=r.price_band,
        open_hours=r.open_hours,
        is_open=is_open_now(r),
        distance_km=round(distance, 1),
        travel_minutes=travel_minutes(distance),
        delivers_to_you=distance <= config.MAX_DELIVERY_KM,
    )


def dish_out(d: Dish, user: User, travel: int) -> DishOut:
    reasons = dish_violations(d, user.diet, user.allergens)
    return DishOut(
        id=d.id,
        restaurant_id=d.restaurant_id,
        name=d.name,
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=sorted(d.allergens or []),
        price=d.price,
        prep_minutes=d.prep_minutes,
        rating=d.rating,
        eta_minutes=dish_eta(d, travel),
        allowed_for_you=not reasons,
        blocked_reasons=reasons,
    )


def profile_summary(user: User) -> str:
    allergens = ", ".join(user.allergens) if user.allergens else "none"
    return f"diet={user.diet}; allergens excluded={allergens}"


# --- Queries -------------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    out = []
    for t in (text or "").lower().replace(",", " ").split():
        if len(t) > 3 and t.endswith("s"):
            t = t[:-1]  # "biryanis" -> "biryani", "desserts" -> "dessert"
        out.append(t)
    return out


def get_restaurant(db: Session, restaurant_id: str) -> Restaurant:
    r = db.get(Restaurant, (restaurant_id or "").strip().upper())
    if r is None:
        raise NotFound(f"No restaurant with id {restaurant_id!r}")
    return r


def get_dish(db: Session, dish_id: str) -> Dish:
    d = db.get(Dish, (dish_id or "").strip().upper())
    if d is None:
        raise NotFound(f"No dish with id {dish_id!r}")
    return d


def search_restaurants(
    db: Session,
    user: User,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    sort: str = "rating",
    include_closed: bool = False,
    limit: int = 8,
    dishes_per_restaurant: int = 5,
) -> SearchResult:
    """Restaurants near the user that have at least one dish matching every filter AND safe
    for the user's diet and allergens. Unsafe dishes are never returned as matches."""
    restaurants = db.scalars(select(Restaurant).options(selectinload(Restaurant.dishes))).all()
    # Words that appear nowhere in the catalogue ("light", "lunch", "tasty") would make every
    # search empty, so they are dropped, and the note says which.
    catalogue_text = " ".join(f"{r.name} {r.cuisine} " + " ".join(d.name for d in r.dishes) for r in restaurants).lower()
    all_tokens = _tokens(query or "")
    tokens = [t for t in all_tokens if t in catalogue_text]
    ignored = [t for t in all_tokens if t not in tokens]
    hits: list[RestaurantHit] = []

    for r in restaurants:
        distance = restaurant_distance(r, user)
        if distance > config.MAX_DELIVERY_KM:
            continue
        open_now = is_open_now(r)
        if not open_now and not include_closed:
            continue
        if cuisine and cuisine.strip().lower() not in r.cuisine.lower():
            continue
        if min_rating is not None and r.rating < min_rating:
            continue
        travel = travel_minutes(distance)
        haystack_r = f"{r.name} {r.cuisine}".lower()

        matches: list[Dish] = []
        for d in r.dishes:
            if dish_violations(d, user.diet, user.allergens):
                continue
            if veg_only and d.veg_type != "veg":
                continue
            if max_price is not None and d.price > max_price:
                continue
            if max_eta_minutes is not None and dish_eta(d, travel) > max_eta_minutes:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            if tokens:
                haystack = f"{d.name.lower()} {haystack_r}"
                if not all(t in haystack for t in tokens):
                    continue
            matches.append(d)
        if not matches:
            continue

        matches.sort(key=lambda d: (-d.rating, dish_eta(d, travel), d.price))
        base = restaurant_out(r, user)
        hits.append(
            RestaurantHit(
                **base.model_dump(),
                matching_dishes=[dish_out(d, user, travel) for d in matches[:dishes_per_restaurant]],
                match_count=len(matches),
                best_eta_minutes=min(dish_eta(d, travel) for d in matches),
                min_price=min(d.price for d in matches),
            )
        )

    sort_keys = {
        "rating": lambda h: (-h.rating, h.best_eta_minutes),
        "eta": lambda h: (h.best_eta_minutes, -h.rating),
        "price": lambda h: (h.min_price, -h.rating),
        "distance": lambda h: (h.distance_km, -h.rating),
    }
    hits.sort(key=sort_keys.get(sort, sort_keys["rating"]))
    notes = []
    if ignored:
        notes.append(f"Ignored words not found in any menu: {', '.join(ignored)}.")
    if not hits:
        notes.append("No safe matches near the user. Tell the user plainly and offer the closest alternative "
                     "(another dish or cuisine, or looser price/ETA); don't keep repeating similar searches.")
    note = " ".join(notes)
    return SearchResult(
        results=hits[: max(1, min(limit, 20))],
        total_matches=len(hits),
        profile_filters=profile_summary(user),
        note=note,
    )


def get_menu(db: Session, user: User, restaurant_id: str) -> MenuOut:
    r = get_restaurant(db, restaurant_id)
    out = restaurant_out(r, user)
    dishes = [dish_out(d, user, out.travel_minutes) for d in r.dishes]
    notes = []
    if not out.is_open:
        notes.append("This restaurant is closed and cannot take orders.")
    if not out.delivers_to_you:
        notes.append(f"This restaurant is {out.distance_km} km away: delivery would take about "
                     f"{out.travel_minutes} min of travel on top of prep time.")
    return MenuOut(
        restaurant=out,
        dishes=dishes,
        allowed_count=sum(d.allowed_for_you for d in dishes),
        note=" ".join(notes),
    )
