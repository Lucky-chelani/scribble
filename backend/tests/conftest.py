import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401  (models register ho jayein)
from app.api.public import reset_rate_limits
from app.core.config import settings
from app.database.migrate import sync_database_schema
from app.database.session import Base, get_db
from app.main import app

EMAIL = "customer@example.com"
PASSWORD = "StrongPassword123!"


from sqlalchemy.exc import OperationalError


def _build_test_engine():
    if not settings.test_database_url:
        pytest.exit("TEST_DATABASE_URL .env mein set nahi hai.", returncode=1)

    test_url = make_url(settings.test_database_url)
    main_url = make_url(settings.database_url)

    # Safety: tests kabhi asli database pe nahi chalne chahiye.
    if test_url.database == main_url.database:
        pytest.exit("TEST_DATABASE_URL asli database ke barabar hai. Ruk gaye.", returncode=1)
    if "test" not in (test_url.database or "").lower():
        pytest.exit("Test database ke naam mein 'test' hona chahiye. Ruk gaye.", returncode=1)

    eng = create_engine(settings.test_database_url, pool_pre_ping=True)
    try:
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        return eng
    except OperationalError:
        # Fallback to local SQLite test DB if the remote test host is unreachable/offline
        return create_engine(
            "sqlite:////tmp/sunosewa_voice_support_test.db",
            connect_args={"check_same_thread": False},
        )


engine = _build_test_engine()
TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    sync_database_schema(engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def clean_tables():
    reset_rate_limits()
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(
                text(
                    "TRUNCATE TABLE auth_sessions, recordings, transcript_segments, transcripts, "
                    "call_analysis, tool_calls, ticket_events, calls, tickets, leads, knowledge_chunks, payments, orders, users CASCADE"
                )
            )
        else:
            for tbl in [
                "auth_sessions",
                "recordings",
                "transcript_segments",
                "transcripts",
                "call_analysis",
                "tool_calls",
                "ticket_events",
                "calls",
                "tickets",
                "leads",
                "knowledge_chunks",
                "payments",
                "orders",
                "users",
            ]:
                conn.execute(text(f"DELETE FROM {tbl}"))
    yield


@pytest.fixture
def client():
    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def db_session():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def credentials():
    return {"email": EMAIL, "password": PASSWORD}


@pytest.fixture
def registered(client, credentials):
    r = client.post("/api/auth/signup", json=credentials)
    assert r.status_code == 201
    return credentials


@pytest.fixture
def tokens(client, registered):
    r = client.post("/api/auth/login", json=registered)
    assert r.status_code == 200
    return r.json()