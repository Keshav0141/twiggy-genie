"""Group order endpoints. The link's code lets anyone view and join; a member proves who they are
with X-Group-Key (friends) or the normal bearer token (the host)."""

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.db import get_db
from app.errors import Unauthorized
from app.models import User
from app.schemas import (
    GroupJoinIn,
    GroupJoinOut,
    GroupMenuOut,
    GroupOut,
    OrderOut,
    PlaceOrderIn,
    PreviewOut,
    UpdateCartItemIn,
)
from app.services import groups
from app.services.users import bearer_from_header, user_from_token

router = APIRouter(prefix="/api/groups")


def optional_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User | None:
    """Friends have no account, and a stale login must not stop someone from joining."""
    try:
        return user_from_token(db, bearer_from_header(authorization))
    except Unauthorized:
        return None


@router.post("", response_model=GroupOut, status_code=201)
def start(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return groups.start(db, user)


@router.get("/current", response_model=GroupOut | None)
def current(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return groups.current(db, user)


@router.get("/{code}", response_model=GroupOut)
def view(code: str, x_group_key: str | None = Header(default=None), user: User | None = Depends(optional_user),
         db: Session = Depends(get_db)):
    return groups.view(db, code, user, x_group_key)


@router.post("/{code}/members", response_model=GroupJoinOut, status_code=201)
def join(code: str, body: GroupJoinIn, db: Session = Depends(get_db)):
    try:
        key, group = groups.join(db, code, body.name, body.diet, body.allergens)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return GroupJoinOut(member_key=key, group=group)


@router.get("/{code}/menu", response_model=GroupMenuOut)
def menu(code: str, x_group_key: str | None = Header(default=None), user: User | None = Depends(optional_user),
         db: Session = Depends(get_db)):
    return groups.menu(db, code, user, x_group_key)


@router.put("/{code}/items/{dish_id}", response_model=GroupOut)
def set_item(code: str, dish_id: str, body: UpdateCartItemIn, x_group_key: str | None = Header(default=None),
             user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    return groups.set_item(db, code, user, x_group_key, dish_id, body.quantity)


@router.delete("/{code}", response_model=GroupOut)
def cancel(code: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return groups.cancel(db, user, code)


@router.post("/{code}/preview", response_model=PreviewOut)
def preview(code: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return groups.preview(db, user, code)


@router.post("/{code}/orders", response_model=OrderOut, status_code=201)
def place(code: str, body: PlaceOrderIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return groups.place(db, user, code, body.confirmation_id, body.high_value_ack, body.budget_ack)
