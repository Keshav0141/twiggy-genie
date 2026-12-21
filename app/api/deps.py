from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.services.users import bearer_from_header, user_from_token


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User:
    return user_from_token(db, bearer_from_header(authorization))
