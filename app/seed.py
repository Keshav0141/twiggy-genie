"""Create tables and load the dataset (idempotent). Run: uv run python -m app.seed"""

import json

from sqlalchemy import func, select

from app import config
from app.db import Base, engine, session_scope
from app.models import Dish, Restaurant


def init_db() -> None:
    Base.metadata.create_all(engine)
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(Restaurant)):
            return
        restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
        dishes = json.loads((config.DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
        db.add_all(Restaurant(**r) for r in restaurants)
        db.flush()
        db.add_all(Dish(**d) for d in dishes)


if __name__ == "__main__":
    init_db()
    print("database ready:", config.DATABASE_URL.split("@")[-1])
