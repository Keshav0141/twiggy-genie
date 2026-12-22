"""Create tables and load the dataset (idempotent). Run: uv run python -m app.seed"""

import json

from sqlalchemy import func, select, text

from app import config
from app.db import Base, engine, session_scope
from app.models import Dish, Restaurant, User

# Public test logins for reviewers (listed in the README). Not secrets: demo data only.
DEMO_USERS = [
    dict(email="veg@twiggy.test", password="twiggy-demo-1", name="Asha (demo)", diet="veg",
         allergens=["peanut"], city="Bengaluru", budget=500, address_line="12 MG Road"),
    dict(email="nonveg@twiggy.test", password="twiggy-demo-2", name="Rahul (demo)", diet="nonveg",
         allergens=["shellfish"], city="Mumbai", budget=800, address_line="5 Linking Road, Bandra"),
]


# Any fixed number: the Postgres advisory lock that serialises first-time setup.
_SETUP_LOCK = 727274


def init_db() -> None:
    """Create tables and seed once. Serverless hosts can start several instances at the same
    moment, so on Postgres the setup runs under an advisory lock: the others wait, then find
    everything already there."""
    if engine.dialect.name != "postgresql":
        _setup()
        return
    with engine.connect() as lock_conn:
        lock_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _SETUP_LOCK})
        try:
            _setup()
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _SETUP_LOCK})


def _setup() -> None:
    Base.metadata.create_all(engine)
    with session_scope() as db:
        if not db.scalar(select(func.count()).select_from(Restaurant)):
            _load_catalogue(db)
    if config.SEED_DEMO_USERS:
        _seed_demo_users()


def _seed_demo_users() -> None:
    from app.services.users import create_user  # local import: services import models/db

    for demo in DEMO_USERS:
        with session_scope() as db:
            if not db.scalar(select(User).where(User.email == demo["email"])):
                create_user(db, **demo)


def _load_catalogue(db) -> None:
    restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((config.DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
    db.add_all(Restaurant(**r) for r in restaurants)
    db.flush()
    db.add_all(Dish(**d) for d in dishes)


if __name__ == "__main__":
    init_db()
    print("database ready:", config.DATABASE_URL.split("@")[-1])
