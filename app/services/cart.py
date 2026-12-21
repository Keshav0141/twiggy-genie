"""Carts. One per user, one restaurant per cart, every add re-checked against the guardrails."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.errors import Conflict, GuardrailViolation, NotFound, RestaurantClosed
from app.models import Cart, CartItem, User
from app.schemas import CartItemOut, CartOut
from app.services import catalog
from app.services.guardrails import dish_violations


def get_or_create_cart(db: Session, user: User) -> Cart:
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None:
        cart = Cart(user_id=user.id, version=0)
        db.add(cart)
        db.flush()
    return cart


def _bump(cart: Cart) -> None:
    """Any change invalidates confirmation ids issued for the previous version."""
    cart.version += 1
    if not cart.items:
        cart.restaurant_id = None


def cart_out(db: Session, user: User, cart: Cart) -> CartOut:
    items = [
        CartItemOut(
            dish_id=i.dish.id,
            name=i.dish.name,
            unit_price=i.dish.price,
            quantity=i.quantity,
            line_total=i.dish.price * i.quantity,
            veg_type=i.dish.veg_type,
            spice_level=i.dish.spice_level,
            allergens=sorted(i.dish.allergens or []),
            prep_minutes=i.dish.prep_minutes,
        )
        for i in cart.items
    ]
    subtotal = sum(i.line_total for i in items)
    warnings: list[str] = []
    eta = None
    name = None
    if cart.restaurant_id and cart.items:
        r = catalog.get_restaurant(db, cart.restaurant_id)
        name = r.name
        eta = max(i.dish.prep_minutes for i in cart.items) + catalog.travel_minutes(catalog.restaurant_distance(r, user))
        if not catalog.is_open_now(r):
            warnings.append(f"{r.name} is closed now; this cart cannot be ordered.")
        distance = catalog.restaurant_distance(r, user)
        if distance > config.MAX_DELIVERY_KM:
            warnings.append(f"{r.name} is {distance:.0f} km from your address, so delivery takes about {eta} min.")
        # Profile may have changed since items were added: re-check every line.
        for i in cart.items:
            for reason in dish_violations(i.dish, user.diet, user.allergens):
                warnings.append(f"Remove {i.dish.id}: {reason}")
        if subtotal > user.budget:
            warnings.append(f"Subtotal ₹{subtotal} is above your budget of ₹{user.budget}.")
        if subtotal > config.HIGH_VALUE_THRESHOLD:
            warnings.append(f"Total above ₹{config.HIGH_VALUE_THRESHOLD}: the user must confirm the amount again.")
    return CartOut(
        restaurant_id=cart.restaurant_id if cart.items else None,
        restaurant_name=name,
        items=items,
        item_count=sum(i.quantity for i in items),
        subtotal=subtotal,
        eta_minutes=eta,
        version=cart.version,
        warnings=warnings,
    )


def view_cart(db: Session, user: User) -> CartOut:
    return cart_out(db, user, get_or_create_cart(db, user))


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> CartOut:
    if quantity < 1:
        raise Conflict("quantity must be at least 1")
    dish = catalog.get_dish(db, dish_id)

    # Guardrail 1: diet and allergens. Checked here, in code, for every caller.
    reasons = dish_violations(dish, user.diet, user.allergens)
    if reasons:
        raise GuardrailViolation(
            f"Cannot add {dish.id} ({dish.name}): " + "; ".join(reasons), dish_id=dish.id, reasons=reasons
        )

    restaurant = dish.restaurant
    if not catalog.is_open_now(restaurant):
        raise RestaurantClosed(f"{restaurant.name} ({restaurant.id}) is closed and cannot take orders.")
    distance = catalog.restaurant_distance(restaurant, user)
    if config.ENFORCE_DELIVERY_RADIUS and distance > config.MAX_DELIVERY_KM:
        raise Conflict(f"{restaurant.name} is {distance:.1f} km away and does not deliver to your address.")

    cart = get_or_create_cart(db, user)
    if cart.items and cart.restaurant_id != restaurant.id:
        if not replace_cart:
            raise Conflict(
                f"Your cart has items from another restaurant ({cart.restaurant_id}). "
                "Ask the user, then call again with replace_cart=true to empty it first.",
                cart_restaurant_id=cart.restaurant_id,
            )
        cart.items.clear()

    line = next((i for i in cart.items if i.dish_id == dish.id), None)
    new_qty = quantity + (line.quantity if line else 0)
    if new_qty > config.MAX_QTY_PER_ITEM:
        raise Conflict(f"At most {config.MAX_QTY_PER_ITEM} of one dish per order.")
    if line:
        line.quantity = new_qty
    else:
        cart.items.append(CartItem(dish_id=dish.id, quantity=quantity, dish=dish))
    cart.restaurant_id = restaurant.id
    _bump(cart)
    db.flush()
    return cart_out(db, user, cart)


def update_cart_item(db: Session, user: User, dish_id: str, quantity: int) -> CartOut:
    """Set a line's quantity; 0 removes it. Used for 'make it two' and swaps."""
    if quantity < 0 or quantity > config.MAX_QTY_PER_ITEM:
        raise Conflict(f"quantity must be between 0 and {config.MAX_QTY_PER_ITEM}")
    cart = get_or_create_cart(db, user)
    key = (dish_id or "").strip().upper()
    line = next((i for i in cart.items if i.dish_id == key), None)
    if line is None:
        raise NotFound(f"{dish_id} is not in your cart")
    if quantity == 0:
        cart.items.remove(line)
    else:
        line.quantity = quantity
    _bump(cart)
    db.flush()
    return cart_out(db, user, cart)


def clear_cart(db: Session, user: User) -> CartOut:
    cart = get_or_create_cart(db, user)
    cart.items.clear()
    _bump(cart)
    db.flush()
    return cart_out(db, user, cart)
