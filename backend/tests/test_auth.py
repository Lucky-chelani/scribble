from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from sqlalchemy import select, update

from app.core.config import settings
from app.models.auth_session import AuthSession
from app.models.user import User

SIGNUP = "/api/auth/signup"
LOGIN = "/api/auth/login"
REFRESH = "/api/auth/refresh"
ME = "/api/auth/me"
LOGOUT = "/api/auth/logout"
PASSWORD = "StrongPassword123!"


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---------- health ----------

def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


# ---------- signup ----------

def test_signup_success(client, credentials):
    r = client.post(SIGNUP, json=credentials)
    assert r.status_code == 201
    body = r.json()
    assert "user_id" in body
    assert body["email"] == credentials["email"]
    assert "password" not in body
    assert "password_hash" not in body


def test_signup_normalizes_email(client):
    r = client.post(SIGNUP, json={"email": "Mixed.Case@Example.COM", "password": PASSWORD})
    assert r.status_code == 201
    assert r.json()["email"] == "mixed.case@example.com"

    login = client.post(LOGIN, json={"email": "Mixed.Case@Example.COM", "password": PASSWORD})
    assert login.status_code == 200


def test_signup_duplicate_email(client, credentials):
    first = client.post(SIGNUP, json=credentials)
    second = client.post(SIGNUP, json=credentials)
    assert first.status_code == 201
    assert second.status_code == 409


def test_signup_duplicate_email_different_case(client, registered):
    r = client.post(SIGNUP, json={"email": registered["email"].upper(), "password": PASSWORD})
    assert r.status_code == 409


def test_signup_invalid_email(client):
    r = client.post(SIGNUP, json={"email": "invalid", "password": PASSWORD})
    assert r.status_code == 422


def test_signup_short_password(client):
    r = client.post(SIGNUP, json={"email": "test@example.com", "password": "123"})
    assert r.status_code == 422


def test_signup_stores_hashed_password(client, db_session, credentials):
    client.post(SIGNUP, json=credentials)
    user = db_session.scalar(select(User).where(User.email == credentials["email"]))
    assert user is not None
    assert user.password_hash != credentials["password"]
    assert user.password_hash.startswith("$argon2")


# ---------- login ----------

def test_login_success(client, db_session, registered):
    r = client.post(LOGIN, json=registered)
    assert r.status_code == 200
    body = r.json()
    assert body["access_token"]
    assert body["refresh_token"]
    assert body["token_type"] == "bearer"

    stored = db_session.scalars(select(AuthSession.refresh_token_hash)).all()
    assert len(stored) == 1
    assert body["refresh_token"] not in stored  # DB mein sirf hash jata hai


def test_login_wrong_password(client, registered):
    r = client.post(LOGIN, json={"email": registered["email"], "password": "WrongPassword!"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password"


def test_login_unknown_email(client):
    r = client.post(LOGIN, json={"email": "unknown@example.com", "password": PASSWORD})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password"


# ---------- /me ----------

def test_me_without_token(client):
    r = client.get(ME)
    assert r.status_code == 401


def test_me_with_token(client, registered, tokens):
    r = client.get(ME, headers=bearer(tokens["access_token"]))
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == registered["email"]
    assert body["name"] is None
    assert body["phone"] is None
    assert "password_hash" not in body


def test_me_with_garbage_token(client):
    r = client.get(ME, headers=bearer("abc"))
    assert r.status_code == 401


def test_me_with_expired_token(client):
    payload = {
        "sub": str(uuid4()),
        "type": "access",
        "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    r = client.get(ME, headers=bearer(token))
    assert r.status_code == 401


def test_me_rejects_token_with_wrong_type(client, registered, tokens):
    user_id = client.get(ME, headers=bearer(tokens["access_token"])).json()["id"]
    payload = {
        "sub": user_id,
        "type": "refresh",
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    r = client.get(ME, headers=bearer(token))
    assert r.status_code == 401


# ---------- refresh ----------

def test_refresh_rotates_tokens(client, tokens):
    r = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    body = r.json()
    assert body["access_token"]
    assert body["refresh_token"] != tokens["refresh_token"]


def test_refresh_new_access_token_works(client, tokens):
    body = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]}).json()
    r = client.get(ME, headers=bearer(body["access_token"]))
    assert r.status_code == 200


def test_refresh_old_token_reuse_rejected(client, tokens):
    first = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert first.status_code == 200
    reuse = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert reuse.status_code == 401


def test_refresh_reuse_revokes_all_sessions(client, tokens):
    new = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]}).json()
    # Purana token dobara: chori ka shak, saari sessions band
    client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    r = client.post(REFRESH, json={"refresh_token": new["refresh_token"]})
    assert r.status_code == 401


def test_refresh_unknown_token(client):
    r = client.post(REFRESH, json={"refresh_token": "garbage"})
    assert r.status_code == 401


def test_refresh_expired_session(client, db_session, tokens):
    db_session.execute(
        update(AuthSession).values(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    )
    db_session.commit()
    r = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 401


# ---------- logout ----------

def test_logout_revokes_refresh_token(client, tokens):
    r = client.post(
        LOGOUT,
        json={"refresh_token": tokens["refresh_token"]},
        headers=bearer(tokens["access_token"]),
    )
    assert r.status_code == 200
    assert r.json()["message"] == "Logged out successfully"

    again = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert again.status_code == 401


def test_logout_requires_access_token(client, tokens):
    r = client.post(LOGOUT, json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 401

    still_valid = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert still_valid.status_code == 200


def test_logout_cannot_revoke_another_users_session(client, tokens):
    other = {"email": "other@example.com", "password": PASSWORD}
    assert client.post(SIGNUP, json=other).status_code == 201
    other_tokens = client.post(LOGIN, json=other).json()

    # User A, User B ka refresh token bhej kar logout karne ki koshish karta hai
    r = client.post(
        LOGOUT,
        json={"refresh_token": other_tokens["refresh_token"]},
        headers=bearer(tokens["access_token"]),
    )
    assert r.status_code == 200

    # B ki session abhi bhi zinda honi chahiye
    still = client.post(REFRESH, json={"refresh_token": other_tokens["refresh_token"]})
    assert still.status_code == 200