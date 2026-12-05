import os

# Must be set before the app is imported
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg2://voltcare:voltcare@localhost:5432/voltcare_test"
)
os.environ["LLM_PROVIDER"] = "mock"
os.environ["TWILIO_AUTH_TOKEN"] = "test-token"
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_VALIDATE_SIGNATURE"] = "true"
os.environ["PUBLIC_BASE_URL"] = "https://example.test"
os.environ["SMTP_USER"] = "bot@example.test"
os.environ["SMTP_PASSWORD"] = "secret"
os.environ["MANAGER_EMAIL"] = "farwamotez@gmail.com"
os.environ["ADMIN_EMAIL"] = "admin@test.fr"
os.environ["ADMIN_PASSWORD"] = "pass1234"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed  # noqa: E402


class FakeSMTP:
    sent: list = []

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **kw):
        pass

    def login(self, user, pwd):
        pass

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


@pytest.fixture(scope="session", autouse=True)
def database():
    Base.metadata.drop_all(bind=engine)
    seed()
    yield


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    import app.services.email_service as es

    FakeSMTP.sent = []
    monkeypatch.setattr(es.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def admin_headers(client):
    r = client.post("/api/auth/login", json={"email": "admin@test.fr", "password": "pass1234"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
