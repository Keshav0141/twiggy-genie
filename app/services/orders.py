"""Order preview -> confirmation id -> place, plus the lifecycle simulator, tracking and cancel.

Why the confirmation id lives in code: the prompt can ask a model to "always confirm first",
but a model can be talked out of it (by a user, or by injected restaurant text). Here, an order
row can only be created from an unused, unexpired preview that belongs to the caller and matches
the cart they saw. No prompt can produce one of those.
"""

import secrets
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import config
from app.errors import Conflict, ConfirmationInvalid, GuardrailViolation, NotFound, RestaurantClosed
from app.models import Order, OrderItem, OrderPreview, User, utcnow
from app.schemas import OrderItemOut, OrderList, OrderOut, PreviewOut, TimelineStep
from app.services import catalog
from app.services.cart import cart_out, get_or_create_cart
from app.services.guardrails import dish_violations

LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = {"PLACED", "ACCEPTED"}


def delivery_address(user: User) -> str:
    return f"{user.address_line}, {user.city}" if user.address_line else f"{user.city} (city centre)"


# --- Preview -------------------------------------------------------------------------------


def preview_order(db: Session, user: User) -> PreviewOut:
    cart = get_or_create_cart(db, user)
    if not cart.items:
        raise Conflict("Your cart is empty. Add dishes before previewing an order.")
    restaurant = catalog.get_restaurant(db, cart.restaurant_id)
    if not catalog.is_open_now(restaurant):
        raise RestaurantClosed(f"{restaurant.name} ({restaurant.id}) is closed and cannot take orders.")

    violations = [r for i in cart.items for r in dish_violations(i.dish, user.diet, user.allergens)]
    if violations:
        raise GuardrailViolation("Cart has dishes you cannot have: " + "; ".join(violations), reasons=violations)

    view = cart_out(db, user, cart)
    high_value = view.subtotal > config.HIGH_VALUE_THRESHOLD
    now = utcnow()
    preview = OrderPreview(
        id="cnf_" + secrets.token_urlsafe(16),
        user_id=user.id,
        cart_version=cart.version,
        restaurant_id=restaurant.id,
        items=[i.model_dump() for i in view.items],
        total=view.subtotal,
        eta_minutes=view.eta_minutes,
        high_value=high_value,
        created_at=now,
        expires_at=now + timedelta(seconds=config.CONFIRMATION_TTL_SECONDS),
    )
    db.add(preview)
    db.flush()

    lines = ", ".join(f"{i.quantity} x {i.name}" for i in view.items)
    message = f"Order {lines} from {restaurant.name} for ₹{view.subtotal}, arriving in about {view.eta_minutes} min. "
    if high_value:
        message += (
            f"This is above ₹{config.HIGH_VALUE_THRESHOLD}: confirm the amount with the user a second time "
            "and pass high_value_ack=true. "
        )
    over_budget = view.subtotal > user.budget
    if over_budget:
        message += (
            f"This is ₹{view.subtotal - user.budget} over the user's budget of ₹{user.budget}: tell the user, and "
            "pass budget_ack=true only if they agree to go over it. "
        )
    message += "Show this to the user and place the order only after they say yes."
    return PreviewOut(
        confirmation_id=preview.id,
        expires_at=preview.expires_at,
        expires_in_seconds=config.CONFIRMATION_TTL_SECONDS,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=view.items,
        total=view.subtotal,
        eta_minutes=view.eta_minutes,
        deliver_to=delivery_address(user),
        budget=user.budget,
        over_budget=over_budget,
        requires_budget_ack=over_budget,
        requires_high_value_ack=high_value,
        message=message,
    )


# --- Place ---------------------------------------------------------------------------------


def place_order(
    db: Session, user: User, confirmation_id: str, high_value_ack: bool = False, budget_ack: bool = False
) -> OrderOut:
    preview = db.scalar(
        select(OrderPreview).where(OrderPreview.id == (confirmation_id or "").strip()).with_for_update()
    )
    # Same answer for "doesn't exist" and "someone else's", so ids can't be probed.
    if preview is None or preview.user_id != user.id:
        raise ConfirmationInvalid("Unknown confirmation id. Call preview_order and show the user the preview first.")
    if preview.used_at is not None:
        raise ConfirmationInvalid("This confirmation id was already used. Call preview_order again for a new order.")
    if utcnow() >= preview.expires_at:
        raise ConfirmationInvalid("This confirmation id has expired. Call preview_order again and re-confirm.")

    cart = get_or_create_cart(db, user)
    if cart.version != preview.cart_version:
        raise ConfirmationInvalid(
            "The cart changed after this preview. Call preview_order again so the user sees the final cart."
        )
    if preview.high_value and not high_value_ack:
        raise ConfirmationInvalid(
            f"Total ₹{preview.total} is above ₹{config.HIGH_VALUE_THRESHOLD}. Ask the user to confirm this amount "
            "again, then call place_order with high_value_ack=true.",
            reason="high_value_ack_required",
        )

    # Budget is checked against the profile now, not at preview time, in case the user lowered it.
    if preview.total > user.budget and not budget_ack:
        raise ConfirmationInvalid(
            f"Total ₹{preview.total} is above the user's budget of ₹{user.budget}. Ask the user whether to go over "
            "their budget; only if they agree, call place_order with budget_ack=true.",
            reason="budget_ack_required",
        )

    # Re-check at the last moment: the restaurant may have closed, the profile may have changed.
    restaurant = catalog.get_restaurant(db, preview.restaurant_id)
    if not catalog.is_open_now(restaurant):
        raise RestaurantClosed(f"{restaurant.name} closed since the preview; the order was not placed.")
    violations = [r for i in cart.items for r in dish_violations(i.dish, user.diet, user.allergens)]
    if violations:
        raise GuardrailViolation("Cart has dishes you cannot have: " + "; ".join(violations), reasons=violations)

    now = utcnow()
    order = Order(
        id="ord_" + secrets.token_urlsafe(10),
        user_id=user.id,
        restaurant_id=restaurant.id,
        confirmation_id=preview.id,
        total=preview.total,
        eta_minutes=preview.eta_minutes,
        delivery_address=delivery_address(user),  # always the profile address, never tool input
        status="PLACED",
        placed_at=now,
    )
    for item in preview.items:
        order.items.append(
            OrderItem(
                dish_id=item["dish_id"], name=item["name"], unit_price=item["unit_price"], quantity=item["quantity"]
            )
        )
    preview.used_at = now
    db.add(order)
    cart.items.clear()
    cart.version += 1
    cart.restaurant_id = None
    try:
        db.flush()
    except IntegrityError as exc:  # a concurrent call used the same id first
        raise ConfirmationInvalid("This confirmation id was already used.") from exc
    return order_out(db, order)


# --- Lifecycle simulator -------------------------------------------------------------------


def _stage_times(order: Order) -> list[datetime]:
    step = timedelta(seconds=config.SIM_STAGE_SECONDS)
    return [order.placed_at + step * k for k in range(len(LIFECYCLE))]


def sync_status(order: Order, now: datetime | None = None) -> str:
    """Status is a pure function of time since placing (unless cancelled). Computing it on read
    means no background worker is needed, which keeps it working on serverless hosts."""
    if order.status == "CANCELLED":
        return order.status
    now = now or utcnow()
    current = "PLACED"
    for status, at in zip(LIFECYCLE, _stage_times(order)):
        if now >= at:
            current = status
    if current != order.status:
        order.status = current
    return current


def order_out(db: Session, order: Order) -> OrderOut:
    status = sync_status(order)
    times = _stage_times(order)
    if status == "CANCELLED":
        timeline = []
        for s, at in zip(LIFECYCLE, times):
            reached = at <= (order.cancelled_at or order.placed_at)
            timeline.append(TimelineStep(status=s, at=at if reached else None, reached=reached))
        timeline.append(TimelineStep(status="CANCELLED", at=order.cancelled_at, reached=True))
    else:
        reached_upto = LIFECYCLE.index(status)
        timeline = [
            TimelineStep(status=s, at=at, reached=k <= reached_upto) for k, (s, at) in enumerate(zip(LIFECYCLE, times))
        ]
    items = [
        OrderItemOut(
            dish_id=i.dish_id, name=i.name, unit_price=i.unit_price, quantity=i.quantity,
            line_total=i.unit_price * i.quantity,
        )
        for i in order.items
    ]
    return OrderOut(
        order_id=order.id,
        status=status,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant.name if order.restaurant else order.restaurant_id,
        items=items,
        total=order.total,
        delivery_address=order.delivery_address,
        placed_at=order.placed_at,
        eta_minutes=order.eta_minutes,
        estimated_delivery_at=times[-1],
        timeline=timeline,
        can_cancel=status in CANCELLABLE,
        cancel_reason=order.cancel_reason,
    )


def _get_own_order(db: Session, user: User, order_id: str) -> Order:
    order = db.get(Order, (order_id or "").strip())
    if order is None or order.user_id != user.id:
        raise NotFound(f"No order {order_id!r} on your account")
    return order


def track_order(db: Session, user: User, order_id: str) -> OrderOut:
    out = order_out(db, _get_own_order(db, user, order_id))
    db.flush()  # persist a status that advanced
    return out


def list_orders(db: Session, user: User, limit: int = 10) -> OrderList:
    orders = db.scalars(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)
    ).all()
    return OrderList(orders=[order_out(db, o) for o in orders])


def cancel_order(db: Session, user: User, order_id: str, reason: str = "") -> OrderOut:
    order = _get_own_order(db, user, order_id)
    status = sync_status(order)
    if status == "CANCELLED":
        raise Conflict("This order is already cancelled.")
    if status not in CANCELLABLE:
        raise Conflict(f"Order is {status}; it can only be cancelled before the restaurant starts preparing it.")
    order.status = "CANCELLED"
    order.cancelled_at = utcnow()
    order.cancel_reason = (reason or "Cancelled by user")[:255]
    db.flush()
    return order_out(db, order)
