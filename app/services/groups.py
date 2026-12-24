"""Group orders: one shared cart, many people, one person who pays.

Rules, all enforced here:
- each dish is checked against the diet and allergens of the person who picked it, when it is
  added and again at preview and placing;
- a member can only change their own dishes;
- only the host can preview, place or cancel, and placing goes through the same confirmation id
  checks as a normal order. Any edit by anyone bumps `version`, so the host can never confirm
  something other than what they were shown.
"""

import hashlib
import secrets
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.errors import Conflict, ConfirmationInvalid, GuardrailViolation, NotFound, Unauthorized
from app.models import GroupItem, GroupMember, GroupOrder, Order, User, utcnow
from app.schemas import CartItemOut, GroupItemOut, GroupMemberOut, GroupMenuOut, GroupOut, OrderOut, PreviewOut
from app.services import catalog, orders
from app.services.cart import get_or_create_cart
from app.services.guardrails import dish_violations, normalize_allergens, normalize_diet

# Group previews carry this instead of a real cart version, so the normal place_order (which
# compares it with the host's own cart) can never accept one.
GROUP_PREVIEW_VERSION = -1


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _get(db: Session, code: str, lock: bool = False) -> GroupOrder:
    query = select(GroupOrder).where(GroupOrder.id == code)
    group = db.scalar(query.with_for_update() if lock else query)
    if group is None:
        raise NotFound("This group order link is not valid.")
    return group


def _status(group: GroupOrder) -> str:
    return "expired" if group.status == "open" and utcnow() >= group.expires_at else group.status


def _open(db: Session, code: str) -> GroupOrder:
    """The group, locked: two people adding at once must not end up with the same version."""
    group = _get(db, code, lock=True)
    status = _status(group)
    if status != "open":
        raise Conflict(f"This group order is {status}; it can't be changed any more.")
    return group


def _require_host(group: GroupOrder, user: User) -> None:
    if group.host_id != user.id:
        raise NotFound("This group order link is not valid.")  # same answer as an unknown link


def _member(group: GroupOrder, user: User | None, key: str | None) -> GroupMember | None:
    if user is not None and group.host_id == user.id:
        return next(m for m in group.members if m.user_id == user.id)
    if key:
        return next((m for m in group.members if m.key_hash == _hash(key)), None)
    return None


def _rules(group: GroupOrder, member: GroupMember) -> tuple[str, list[str]]:
    """The host's rules come from their live profile, which may have changed since."""
    who = group.host if member.user_id == group.host_id else member
    return who.diet, who.allergens or []


def _violations(group: GroupOrder) -> list[str]:
    return [f"{m.name}: {reason}" for m in group.members for i in m.items
            for reason in dish_violations(i.dish, *_rules(group, m))]


def group_out(db: Session, group: GroupOrder, me: GroupMember | None) -> GroupOut:
    members = []
    for m in group.members:
        items = [GroupItemOut(dish_id=i.dish.id, name=i.dish.name, unit_price=i.dish.price, quantity=i.quantity,
                              line_total=i.dish.price * i.quantity) for i in m.items]
        members.append(GroupMemberOut(name=m.name, is_host=m.user_id == group.host_id, is_you=m is me, items=items,
                                      subtotal=sum(i.line_total for i in items)))
    host_view = me is not None and me.user_id == group.host_id
    order = db.get(Order, group.order_id) if group.order_id else None
    return GroupOut(
        code=group.id,
        status=_status(group),
        restaurant_id=group.restaurant_id,
        restaurant_name=catalog.get_restaurant(db, group.restaurant_id).name,
        host_name=next(m.name for m in group.members if m.user_id == group.host_id),
        members=members,
        item_count=sum(i.quantity for m in members for i in m.items),
        total=sum(m.subtotal for m in members),
        you_are_host=host_view,
        joined=me is not None,
        expires_at=group.expires_at,
        order_status=orders.sync_status(order) if order else None,
        order_id=group.order_id if host_view else None,
    )


# --- Everyone with the link ----------------------------------------------------------------


def view(db: Session, code: str, user: User | None, key: str | None) -> GroupOut:
    group = _get(db, code)
    return group_out(db, group, _member(group, user, key))


def join(db: Session, code: str, name: str, diet: str, allergens: list[str]) -> tuple[str, GroupOut]:
    group = _open(db, code)
    name = " ".join(name.split())
    if not name:
        raise Conflict("Please enter your name.")
    if any(m.name.lower() == name.lower() for m in group.members):
        raise Conflict(f"Someone called {name} is already in this group. Add an initial so people can tell you apart.")
    if len(group.members) >= config.GROUP_MAX_MEMBERS:
        raise Conflict(f"This group is full ({config.GROUP_MAX_MEMBERS} people).")
    key = secrets.token_urlsafe(24)
    member = GroupMember(name=name, diet=normalize_diet(diet), allergens=normalize_allergens(allergens),
                         key_hash=_hash(key))
    group.members.append(member)
    db.flush()
    return key, group_out(db, group, member)


def menu(db: Session, code: str, user: User | None, key: str | None) -> GroupMenuOut:
    group = _get(db, code)
    member = _member(group, user, key)
    if member is None:
        raise Unauthorized("Join the group order first.")
    diet, allergens = _rules(group, member)
    # The menu as this member would see it, delivered to the host's address.
    eater = SimpleNamespace(diet=diet, allergens=allergens, lat=group.host.lat, lng=group.host.lng)
    dishes = catalog.get_menu(db, eater, group.restaurant_id).dishes
    allowed = [d for d in dishes if d.allowed_for_you]
    return GroupMenuOut(dishes=allowed, hidden_count=len(dishes) - len(allowed))


def set_item(db: Session, code: str, user: User | None, key: str | None, dish_id: str, quantity: int) -> GroupOut:
    """Set how many of a dish the caller wants; 0 removes it. Only ever touches their own lines."""
    group = _open(db, code)
    member = _member(group, user, key)
    if member is None:
        raise Unauthorized("Join the group order first.")
    if quantity > config.MAX_QTY_PER_ITEM:
        raise Conflict(f"At most {config.MAX_QTY_PER_ITEM} of one dish per person.")
    dish = catalog.get_dish(db, dish_id)
    line = next((i for i in member.items if i.dish_id == dish.id), None)
    if quantity == 0:
        if line is None:
            return group_out(db, group, member)
        member.items.remove(line)
    else:
        if dish.restaurant_id != group.restaurant_id:
            raise Conflict("Everyone in a group order picks from the same restaurant.")
        reasons = dish_violations(dish, *_rules(group, member))
        if reasons:
            raise GuardrailViolation(f"Cannot add {dish.name}: " + "; ".join(reasons), dish_id=dish.id, reasons=reasons)
        orders.open_restaurant(db, group.restaurant_id)
        if line:
            line.quantity = quantity
        else:
            member.items.append(GroupItem(dish_id=dish.id, quantity=quantity, dish=dish))
    group.version += 1
    db.flush()
    return group_out(db, group, member)


# --- Host only -----------------------------------------------------------------------------


def current(db: Session, user: User) -> GroupOut | None:
    """The host's open group order, if there is one."""
    group = db.scalar(select(GroupOrder).where(
        GroupOrder.host_id == user.id, GroupOrder.status == "open", GroupOrder.expires_at > utcnow()
    ).order_by(GroupOrder.created_at.desc()).limit(1))
    return group_out(db, group, _member(group, user, None)) if group else None


def start(db: Session, user: User) -> GroupOut:
    """Turn the user's cart into a group order: the restaurant is fixed and their dishes become
    the host's own picks."""
    if current(db, user):
        raise Conflict("You already have a group order open. Place or cancel it first.")
    cart = get_or_create_cart(db, user)
    if not cart.items:
        raise Conflict("Add a dish first: its restaurant is the one your friends will order from.")
    orders.open_restaurant(db, cart.restaurant_id)
    host = GroupMember(user_id=user.id, name=(user.name or "Host")[:40], diet=user.diet, allergens=user.allergens or [])
    host.items = [GroupItem(dish_id=i.dish_id, quantity=i.quantity, dish=i.dish) for i in cart.items]
    group = GroupOrder(
        id=secrets.token_urlsafe(9), host_id=user.id, host=user, restaurant_id=cart.restaurant_id, status="open",
        version=1, members=[host], expires_at=utcnow() + timedelta(seconds=config.GROUP_TTL_SECONDS),
    )
    db.add(group)
    cart.items.clear()  # moved, not copied, so nothing gets ordered twice
    cart.version += 1
    cart.restaurant_id = None
    db.flush()
    return group_out(db, group, host)


def cancel(db: Session, user: User, code: str) -> GroupOut:
    group = _get(db, code, lock=True)
    _require_host(group, user)
    if group.status == "placed":
        raise Conflict("This group order was already placed. Cancel the order itself instead.")
    group.status = "cancelled"
    db.flush()
    return group_out(db, group, _member(group, user, None))


def preview(db: Session, user: User, code: str) -> PreviewOut:
    group = _open(db, code)
    _require_host(group, user)
    if not any(m.items for m in group.members):
        raise Conflict("Nobody has added a dish yet.")
    restaurant = orders.open_restaurant(db, group.restaurant_id)
    violations = _violations(group)
    if violations:
        raise GuardrailViolation("Some dishes can't be ordered: " + "; ".join(violations), reasons=violations)

    # One line per dish. Who picked what stays on the group page: names are typed by guests, so
    # they are kept out of order rows, which Genie's model reads.
    lines: dict[str, CartItemOut] = {}
    for item in (i for m in group.members for i in m.items):
        d = item.dish
        line = lines.setdefault(d.id, CartItemOut(
            dish_id=d.id, name=d.name, unit_price=d.price, quantity=0, line_total=0, veg_type=d.veg_type,
            spice_level=d.spice_level, allergens=sorted(d.allergens or []), prep_minutes=d.prep_minutes))
        line.quantity += item.quantity
        line.line_total = line.unit_price * line.quantity
    travel = catalog.travel_minutes(catalog.restaurant_distance(restaurant, user))
    eta = max(line.prep_minutes for line in lines.values()) + travel
    out = orders.issue_preview(db, user, restaurant, list(lines.values()), eta, GROUP_PREVIEW_VERSION)
    group.preview_id, group.preview_version = out.confirmation_id, group.version
    db.flush()
    return out


def place(db: Session, user: User, code: str, confirmation_id: str, high_value_ack: bool, budget_ack: bool) -> OrderOut:
    group = _open(db, code)
    _require_host(group, user)
    ticket = orders.load_preview(db, user, confirmation_id)
    if ticket.id != group.preview_id or group.version != group.preview_version:
        raise ConfirmationInvalid("The group order changed after this preview. Review it again before placing.")
    orders.check_acks(ticket, user, high_value_ack, budget_ack)
    restaurant = orders.open_restaurant(db, group.restaurant_id)
    violations = _violations(group)
    if violations:
        raise GuardrailViolation("Some dishes can't be ordered: " + "; ".join(violations), reasons=violations)
    order = orders.create_order(db, user, ticket, restaurant)
    group.order_id, group.status = order.id, "placed"
    db.flush()
    return orders.order_out(db, order)
