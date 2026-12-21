import os
import tempfile
from pathlib import Path

# Point the app at a throwaway SQLite file before anything imports app.config.
# Set TEST_DATABASE_URL to run the suite against Postgres instead (CI does).
_tmp = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_tmp.as_posix()}"
os.environ["ENFORCE_OPEN_HOURS"] = "false"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    # One client for the whole run: the MCP session manager can only be started once per process.
    with TestClient(app) as c:
        yield c


@pytest.fixture
def make_user(client):
    """Create a fresh eval user and return auth headers for it."""

    def _make(diet="veg", allergens=(), city="Bengaluru", budget=500):
        r = client.post(
            "/api/eval/token", json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}
        )
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}

    return _make
