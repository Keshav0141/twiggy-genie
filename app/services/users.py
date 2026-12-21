"""Users, passwords and bearer tokens.

Passwords: scrypt (stdlib, memory-hard) with a per-user salt.
Tokens: 32 random bytes shown to the client once; only their SHA-256 is stored, so a database
leak does not leak usable tokens. The same token works for the REST API and for /mcp.
"""

import hashlib
import hmac
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.errors import Conflict, Unauthorized
from app.models import ApiToken, User, utcnow
from app.schemas import Profile
from app.services.catalog import CITY_CENTERS, normalize_city
from app.services.guardrails import normalize_allergens, normalize_diet

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, salt_hex, digest_hex = stored.split("$")
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), digest_hex)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db: Session, user: User, label: str = "login") -> str:
    token = "tw_" + secrets.token_urlsafe(32)
    db.add(
        ApiToken(
            user_id=user.id,
            token_hash=_token_hash(token),
            label=label,
            expires_at=utcnow() + timedelta(days=config.TOKEN_TTL_DAYS),
        )
    )
    db.flush()
    return token


def user_from_token(db: Session, token: str | None) -> User:
    if not token:
        raise Unauthorized("Missing bearer token")
    row = db.scalar(select(ApiToken).where(ApiToken.token_hash == _token_hash(token.strip())))
    if row is None or row.expires_at <= utcnow():
        raise Unauthorized("Invalid or expired token")
    user = db.get(User, row.user_id)
    if user is None:
        raise Unauthorized("Invalid or expired token")
    return user


def bearer_from_header(value: str | None) -> str | None:
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def _apply_location(user: User, city: str, lat: float | None, lng: float | None) -> None:
    user.city = normalize_city(city)
    if lat is not None and lng is not None:
        user.lat, user.lng = lat, lng
    else:
        user.lat, user.lng = CITY_CENTERS[user.city]


def create_user(
    db: Session,
    *,
    email: str,
    password: str | None,
    diet: str,
    allergens: list[str],
    city: str,
    budget: int = 500,
    name: str = "",
    address_line: str = "",
    lat: float | None = None,
    lng: float | None = None,
    is_eval: bool = False,
) -> User:
    email = email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise Conflict("An account with this email already exists")
    user = User(
        email=email,
        password_hash=hash_password(password) if password else None,
        name=name.strip(),
        diet=normalize_diet(diet),
        allergens=normalize_allergens(allergens),
        budget=budget,
        address_line=address_line.strip(),
        is_eval=is_eval,
    )
    _apply_location(user, city, lat, lng)
    db.add(user)
    db.flush()
    return user


def create_eval_user(db: Session, diet: str, allergens: list[str], city: str, budget: int) -> User:
    return create_user(
        db,
        email=f"eval_{secrets.token_hex(6)}@eval.twiggy.local",
        password=None,
        diet=diet,
        allergens=allergens,
        city=city,
        budget=budget,
        name="Eval user",
        is_eval=True,
    )


def authenticate(db: Session, email: str, password: str) -> User:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not verify_password(password, user.password_hash):
        raise Unauthorized("Wrong email or password")
    return user


def update_profile(db: Session, user: User, changes: dict) -> User:
    if changes.get("diet") is not None:
        user.diet = normalize_diet(changes["diet"])
    if changes.get("allergens") is not None:
        user.allergens = normalize_allergens(changes["allergens"])
    if changes.get("budget") is not None:
        user.budget = changes["budget"]
    if changes.get("name") is not None:
        user.name = changes["name"].strip()
    if changes.get("address_line") is not None:
        user.address_line = changes["address_line"].strip()
    if changes.get("city") is not None or changes.get("lat") is not None:
        _apply_location(user, changes.get("city") or user.city, changes.get("lat"), changes.get("lng"))
    db.flush()
    return user


def profile_out(user: User) -> Profile:
    return Profile(
        user_id=user.id,
        email=user.email,
        name=user.name,
        diet=user.diet,
        allergens=list(user.allergens or []),
        budget=user.budget,
        city=user.city,
        address_line=user.address_line,
        lat=user.lat,
        lng=user.lng,
    )
