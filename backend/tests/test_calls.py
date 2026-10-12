from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models.call import Call

TICKETS = "/api/tickets"
CALLS = "/api/calls"
SIGNUP = "/api/auth/signup"
LOGIN = "/api/auth/login"
PASSWORD = "StrongPassword123!"
QUERY = "My payment was deducted but my order was not created."
CONFLICT = "Call status does not allow this action"


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def make_user_headers(client, email: str) -> dict:
    creds = {"email": email, "password": PASSWORD}
    assert client.post(SIGNUP, json=creds).status_code == 201
    login = client.post(LOGIN, json=creds)
    assert login.status_code == 200
    return bearer(login.json()["access_token"])


def make_ticket(client, headers) -> str:
    r = client.post(TICKETS, json={"original_query": QUERY}, headers=headers)
    assert r.status_code == 201
    return r.json()["id"]


def make_call(client, headers, ticket_id: str) -> dict:
    r = client.post(
        f"{TICKETS}/{ticket_id}/calls",
        json={"transport": "browser"},
        headers=headers,
    )
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def auth(tokens):
    return bearer(tokens["access_token"])


@pytest.fixture
def other_auth(client, auth):
    return make_user_headers(client, "other@example.com")


@pytest.fixture
def ticket_id(client, auth):
    return make_ticket(client, auth)


@pytest.fixture
def call_id(client, auth, ticket_id):
    return make_call(client, auth, ticket_id)["id"]


# ---------- create ----------

def test_create_call_requires_auth(client, ticket_id):
    r = client.post(f"{TICKETS}/{ticket_id}/calls", json={"transport": "browser"})
    assert r.status_code == 401


def test_create_call_success(client, auth, ticket_id):
    r = client.post(
        f"{TICKETS}/{ticket_id}/calls",
        json={"transport": "browser"},
        headers=auth,
    )
    assert r.status_code == 201
    body = r.json()
    assert body["id"]
    assert body["ticket_id"] == ticket_id
    assert body["status"] == "created"
    assert body["transport"] == "browser"
    assert body["started_at"] is None
    assert body["ended_at"] is None
    assert body["created_at"]


def test_create_call_without_body(client, auth, ticket_id):
    r = client.post(f"{TICKETS}/{ticket_id}/calls", headers=auth)
    assert r.status_code == 201
    assert r.json()["transport"] == "browser"


def test_create_call_rejects_extra_fields(client, auth, ticket_id, db_session):
    r = client.post(
        f"{TICKETS}/{ticket_id}/calls",
        json={"transport": "browser", "status": "completed"},
        headers=auth,
    )
    assert r.status_code == 422
    assert db_session.scalars(select(Call)).all() == []


def test_create_call_rejects_unknown_transport(client, auth, ticket_id):
    r = client.post(
        f"{TICKETS}/{ticket_id}/calls",
        json={"transport": "phone"},
        headers=auth,
    )
    assert r.status_code == 422


def test_create_call_on_other_users_ticket_returns_404(client, auth, other_auth):
    theirs = make_ticket(client, other_auth)
    r = client.post(
        f"{TICKETS}/{theirs}/calls",
        json={"transport": "browser"},
        headers=auth,
    )
    assert r.status_code == 404
    assert r.json()["detail"] == "Ticket not found"


def test_create_call_on_unknown_ticket_returns_404(client, auth):
    r = client.post(
        f"{TICKETS}/{uuid4()}/calls",
        json={"transport": "browser"},
        headers=auth,
    )
    assert r.status_code == 404


def test_create_call_malformed_ticket_id_returns_422(client, auth):
    r = client.post(
        f"{TICKETS}/abc/calls", json={"transport": "browser"}, headers=auth
    )
    assert r.status_code == 422


# ---------- start ----------

def test_start_call_success(client, auth, call_id):
    r = client.post(f"{CALLS}/{call_id}/start", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "in_progress"
    assert body["started_at"] is not None
    assert body["ended_at"] is None


def test_start_call_twice_conflicts(client, auth, call_id):
    assert client.post(f"{CALLS}/{call_id}/start", headers=auth).status_code == 200
    r = client.post(f"{CALLS}/{call_id}/start", headers=auth)
    assert r.status_code == 409
    assert r.json()["detail"] == CONFLICT


def test_start_call_requires_auth(client, call_id):
    r = client.post(f"{CALLS}/{call_id}/start")
    assert r.status_code == 401


def test_start_other_users_call_returns_404(client, call_id, other_auth):
    r = client.post(f"{CALLS}/{call_id}/start", headers=other_auth)
    assert r.status_code == 404
    assert r.json()["detail"] == "Call not found"


def test_start_unknown_call_returns_404(client, auth):
    r = client.post(f"{CALLS}/{uuid4()}/start", headers=auth)
    assert r.status_code == 404


def test_start_malformed_call_id_returns_422(client, auth):
    r = client.post(f"{CALLS}/abc/start", headers=auth)
    assert r.status_code == 422


# ---------- end ----------

def test_end_call_success(client, auth, call_id):
    started = client.post(f"{CALLS}/{call_id}/start", headers=auth).json()
    r = client.post(f"{CALLS}/{call_id}/end", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    assert body["ended_at"] is not None
    assert datetime.fromisoformat(body["ended_at"]) >= datetime.fromisoformat(
        started["started_at"]
    )


def test_end_call_twice_conflicts(client, auth, call_id):
    client.post(f"{CALLS}/{call_id}/start", headers=auth)
    assert client.post(f"{CALLS}/{call_id}/end", headers=auth).status_code == 200
    r = client.post(f"{CALLS}/{call_id}/end", headers=auth)
    assert r.status_code == 409
    assert r.json()["detail"] == CONFLICT


def test_end_before_start_conflicts(client, auth, call_id):
    r = client.post(f"{CALLS}/{call_id}/end", headers=auth)
    assert r.status_code == 409

    still = client.get(f"{CALLS}/{call_id}", headers=auth).json()
    assert still["status"] == "created"
    assert still["ended_at"] is None


def test_start_after_end_conflicts(client, auth, call_id):
    client.post(f"{CALLS}/{call_id}/start", headers=auth)
    client.post(f"{CALLS}/{call_id}/end", headers=auth)
    r = client.post(f"{CALLS}/{call_id}/start", headers=auth)
    assert r.status_code == 409


def test_end_other_users_call_returns_404(client, auth, call_id, other_auth):
    client.post(f"{CALLS}/{call_id}/start", headers=auth)
    r = client.post(f"{CALLS}/{call_id}/end", headers=other_auth)
    assert r.status_code == 404

    still = client.get(f"{CALLS}/{call_id}", headers=auth).json()
    assert still["status"] == "in_progress"


# ---------- get one ----------

def test_get_own_call(client, auth, ticket_id, call_id):
    r = client.get(f"{CALLS}/{call_id}", headers=auth)
    assert r.status_code == 200
    assert r.json()["id"] == call_id
    assert r.json()["ticket_id"] == ticket_id


def test_get_other_users_call_returns_404(client, call_id, other_auth):
    r = client.get(f"{CALLS}/{call_id}", headers=other_auth)
    assert r.status_code == 404


def test_get_call_requires_auth(client, call_id):
    r = client.get(f"{CALLS}/{call_id}")
    assert r.status_code == 401


# ---------- list for a ticket ----------

def test_list_calls_only_for_that_ticket(client, auth, ticket_id):
    other_ticket = make_ticket(client, auth)
    mine = make_call(client, auth, ticket_id)
    make_call(client, auth, other_ticket)

    r = client.get(f"{TICKETS}/{ticket_id}/calls", headers=auth)
    assert r.status_code == 200
    assert [c["id"] for c in r.json()["items"]] == [mine["id"]]


def test_list_calls_newest_first(client, auth, ticket_id):
    first = make_call(client, auth, ticket_id)
    second = make_call(client, auth, ticket_id)
    third = make_call(client, auth, ticket_id)

    items = client.get(f"{TICKETS}/{ticket_id}/calls", headers=auth).json()["items"]
    assert [c["id"] for c in items] == [third["id"], second["id"], first["id"]]


def test_list_calls_empty(client, auth, ticket_id):
    r = client.get(f"{TICKETS}/{ticket_id}/calls", headers=auth)
    assert r.status_code == 200
    assert r.json() == {"items": []}


def test_list_calls_on_other_users_ticket_returns_404(client, auth, other_auth):
    theirs = make_ticket(client, other_auth)
    r = client.get(f"{TICKETS}/{theirs}/calls", headers=auth)
    assert r.status_code == 404


def test_list_calls_requires_auth(client, ticket_id):
    r = client.get(f"{TICKETS}/{ticket_id}/calls")
    assert r.status_code == 401