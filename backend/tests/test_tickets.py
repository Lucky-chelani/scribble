from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.ticket import Ticket

TICKETS = "/api/tickets"
SIGNUP = "/api/auth/signup"
LOGIN = "/api/auth/login"
ME = "/api/auth/me"
PASSWORD = "StrongPassword123!"
QUERY = "My payment was deducted but my order was not created."


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def auth(tokens):
    return bearer(tokens["access_token"])


def make_user_headers(client, email: str) -> dict:
    creds = {"email": email, "password": PASSWORD}
    assert client.post(SIGNUP, json=creds).status_code == 201
    login = client.post(LOGIN, json=creds)
    assert login.status_code == 200
    return bearer(login.json()["access_token"])


def create(client, headers, query=QUERY, category="payment") -> dict:
    r = client.post(
        TICKETS,
        json={"original_query": query, "category": category},
        headers=headers,
    )
    assert r.status_code == 201
    return r.json()


# ---------- create ----------

def test_create_ticket_requires_auth(client):
    r = client.post(TICKETS, json={"original_query": QUERY})
    assert r.status_code == 401


def test_create_ticket_success(client, auth):
    r = client.post(
        TICKETS,
        json={"original_query": QUERY, "category": "payment"},
        headers=auth,
    )
    assert r.status_code == 201
    body = r.json()
    assert "id" in body
    assert body["status"] == "open"
    assert body["original_query"] == QUERY
    assert body["category"] == "payment"
    assert body["created_at"]
    assert body["updated_at"]


def test_create_ticket_normalizes_category(client, auth):
    body = create(client, auth, category="  Technical_Support ")
    assert body["category"] == "technical_support"


def test_create_ticket_blank_category_becomes_none(client, auth):
    body = create(client, auth, category="   ")
    assert body["category"] is None


def test_create_ticket_without_category(client, auth):
    r = client.post(TICKETS, json={"original_query": QUERY}, headers=auth)
    assert r.status_code == 201
    assert r.json()["category"] is None


def test_create_ticket_owner_comes_from_token(client, auth, db_session):
    me = client.get(ME, headers=auth).json()
    body = create(client, auth)
    assert body["user_id"] == me["id"]

    row = db_session.scalar(select(Ticket).where(Ticket.id == UUID(body["id"])))
    assert row is not None
    assert str(row.user_id) == me["id"]
    assert row.status == "open"


def test_create_ticket_rejects_user_id_and_status(client, auth, db_session):
    r = client.post(
        TICKETS,
        json={
            "original_query": QUERY,
            "status": "closed",
            "user_id": str(uuid4()),
        },
        headers=auth,
    )
    assert r.status_code == 422
    assert db_session.scalars(select(Ticket)).all() == []


def test_create_ticket_short_query(client, auth):
    r = client.post(TICKETS, json={"original_query": "abc"}, headers=auth)
    assert r.status_code == 422


def test_create_ticket_whitespace_query(client, auth):
    r = client.post(TICKETS, json={"original_query": "        "}, headers=auth)
    assert r.status_code == 422


def test_create_ticket_missing_query(client, auth):
    r = client.post(TICKETS, json={"category": "payment"}, headers=auth)
    assert r.status_code == 422


# ---------- list ----------

def test_list_requires_auth(client):
    r = client.get(TICKETS)
    assert r.status_code == 401


def test_list_empty(client, auth):
    r = client.get(TICKETS, headers=auth)
    assert r.status_code == 200
    assert r.json() == {"items": [], "limit": 20, "offset": 0}


def test_list_only_own_tickets(client, auth):
    other = make_user_headers(client, "other@example.com")
    mine = create(client, auth)
    create(client, other, query="The other customer's own problem")

    r = client.get(TICKETS, headers=auth)
    assert r.status_code == 200
    items = r.json()["items"]
    assert [t["id"] for t in items] == [mine["id"]]
    assert "user_id" not in items[0]


def test_list_newest_first(client, auth):
    first = create(client, auth, query="First ticket from the customer")
    second = create(client, auth, query="Second ticket from the customer")
    third = create(client, auth, query="Third ticket from the customer")

    items = client.get(TICKETS, headers=auth).json()["items"]
    assert [t["id"] for t in items] == [third["id"], second["id"], first["id"]]


def test_list_pagination(client, auth):
    created = [
        create(client, auth, query=f"Ticket number {i} from the customer")
        for i in range(3)
    ]
    newest_first = [t["id"] for t in reversed(created)]

    page1 = client.get(f"{TICKETS}?limit=2&offset=0", headers=auth).json()
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    assert [t["id"] for t in page1["items"]] == newest_first[:2]

    page2 = client.get(f"{TICKETS}?limit=2&offset=2", headers=auth).json()
    assert page2["offset"] == 2
    assert [t["id"] for t in page2["items"]] == newest_first[2:]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=abc"])
def test_list_invalid_pagination(client, auth, query):
    r = client.get(f"{TICKETS}?{query}", headers=auth)
    assert r.status_code == 422


# ---------- get one ----------

def test_get_requires_auth(client, auth):
    ticket = create(client, auth)
    r = client.get(f"{TICKETS}/{ticket['id']}")
    assert r.status_code == 401


def test_get_own_ticket(client, auth):
    ticket = create(client, auth)
    r = client.get(f"{TICKETS}/{ticket['id']}", headers=auth)
    assert r.status_code == 200
    assert r.json()["id"] == ticket["id"]
    assert r.json()["user_id"] == ticket["user_id"]


def test_get_other_users_ticket_returns_404(client, auth):
    other = make_user_headers(client, "other@example.com")
    theirs = create(client, other, query="The other customer's own problem")

    r = client.get(f"{TICKETS}/{theirs['id']}", headers=auth)
    assert r.status_code == 404
    assert r.json()["detail"] == "Ticket not found"


def test_get_unknown_ticket_returns_404(client, auth):
    r = client.get(f"{TICKETS}/{uuid4()}", headers=auth)
    assert r.status_code == 404


def test_get_malformed_uuid_returns_422(client, auth):
    r = client.get(f"{TICKETS}/abc", headers=auth)
    assert r.status_code == 422