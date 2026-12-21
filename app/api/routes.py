"""REST API: auth, profile, eval tokens, catalogue, cart and orders.

Every handler that touches carts or orders takes `user` from the bearer token, never from the
request body, so one user can't read or change another user's data.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app import config
from app.api.deps import current_user
from app.db import get_db
from app.models import User
from app.schemas import (
    AddToCartIn,
    CancelIn,
    CartOut,
    EvalTokenIn,
    LoginIn,
    MenuOut,
    OrderList,
    OrderOut,
    PlaceOrderIn,
    PreviewOut,
    Profile,
    ProfileUpdateIn,
    SearchResult,
    SignupIn,
    TokenOut,
    UpdateCartItemIn,
)
from app.services import cart as cart_svc
from app.services import catalog
from app.services import orders as order_svc
from app.services import users as user_svc

router = APIRouter(prefix="/api")


def _bad_input(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


# --- Auth and profile ----------------------------------------------------------------------


@router.post("/auth/signup", response_model=TokenOut, status_code=201)
def signup(body: SignupIn, db: Session = Depends(get_db)):
    try:
        user = user_svc.create_user(db, **body.model_dump())
    except ValueError as exc:
        raise _bad_input(exc) from exc
    return TokenOut(token=user_svc.issue_token(db, user))


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = user_svc.authenticate(db, body.email, body.password)
    return TokenOut(token=user_svc.issue_token(db, user))


@router.post("/eval/token", response_model=TokenOut)
def eval_token(body: EvalTokenIn, db: Session = Depends(get_db)):
    """Fresh throwaway user with the given profile; the token is usable as the MCP bearer token."""
    if not config.EVAL_TOKEN_ENABLED:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        user = user_svc.create_eval_user(db, body.diet, body.allergens, body.city, body.budget)
    except ValueError as exc:
        raise _bad_input(exc) from exc
    return TokenOut(token=user_svc.issue_token(db, user, label="eval"))


@router.get("/me", response_model=Profile)
def me(user: User = Depends(current_user)):
    return user_svc.profile_out(user)


@router.put("/me", response_model=Profile)
def update_me(body: ProfileUpdateIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        user_svc.update_profile(db, user, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise _bad_input(exc) from exc
    return user_svc.profile_out(user)


# --- Catalogue -----------------------------------------------------------------------------


@router.get("/restaurants", response_model=SearchResult)
def search(
    q: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = Query(default=None, ge=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    sort: str = Query(default="rating", pattern="^(rating|eta|price|distance)$"),
    include_closed: bool = False,
    limit: int = Query(default=8, ge=1, le=20),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    return catalog.search_restaurants(
        db, user, q, cuisine, veg_only, max_price, min_rating, max_eta_minutes,
        min_spice, max_spice, sort, include_closed, limit,
    )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuOut)
def menu(restaurant_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return catalog.get_menu(db, user, restaurant_id)


# --- Cart ----------------------------------------------------------------------------------


@router.get("/cart", response_model=CartOut)
def get_cart(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return cart_svc.view_cart(db, user)


@router.post("/cart/items", response_model=CartOut)
def add_item(body: AddToCartIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return cart_svc.add_to_cart(db, user, body.dish_id, body.quantity, body.replace_cart)


@router.patch("/cart/items/{dish_id}", response_model=CartOut)
def update_item(dish_id: str, body: UpdateCartItemIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return cart_svc.update_cart_item(db, user, dish_id, body.quantity)


@router.delete("/cart", response_model=CartOut)
def empty_cart(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return cart_svc.clear_cart(db, user)


# --- Orders --------------------------------------------------------------------------------


@router.post("/orders/preview", response_model=PreviewOut)
def preview(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return order_svc.preview_order(db, user)


@router.post("/orders", response_model=OrderOut, status_code=201)
def place(body: PlaceOrderIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return order_svc.place_order(db, user, body.confirmation_id, body.high_value_ack, body.budget_ack)


@router.get("/orders", response_model=OrderList)
def my_orders(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return order_svc.list_orders(db, user)


@router.get("/orders/{order_id}", response_model=OrderOut)
def track(order_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return order_svc.track_order(db, user, order_id)


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel(order_id: str, body: CancelIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return order_svc.cancel_order(db, user, order_id, body.reason if body else "")
