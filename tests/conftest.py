import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


data = TemporaryDirectory(prefix="commerce-tests-")
root = Path(data.name)
for name in ("APP_DATABASE_URL", "COMMERCE_DATABASE_URL"):
    os.environ.pop(name, None)
os.environ.update(
    PYTHON_DOTENV_DISABLED="1", APP_ISOLATED="true", APP_DB_PATH=str(root / "support.db"),
    JWT_SECRET_KEY=secrets.token_urlsafe(40), RATE_LIMIT_ENABLED="false", APP_LOG_FILE="",
)


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from commerce.client import CommerceClient
    from commerce.gateway import create_app
    from commerce.knowledge import Knowledge
    from commerce.repository import Repository
    from commerce_service import create_app as business_app

    key = secrets.token_urlsafe(40)
    with TestClient(business_app(Repository(root / "commerce.db", 15), key)) as upstream:
        with TestClient(create_app(commerce_client=CommerceClient(upstream, key), knowledge=Knowledge())) as gateway:
            yield gateway, upstream


def pytest_sessionfinish(session, exitstatus):
    from database import engine
    engine.dispose()
    data.cleanup()
