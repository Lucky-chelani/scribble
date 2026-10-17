import uuid

import pytest

from app.repositories import transcript_repository as repo
from app.models.transcript import Transcript
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

PASSWORD = "StrongPassword123!"


def make_user_headers(client, email):
    r = client.post("/api/auth/signup", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    r = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def make_call(client, headers):
    r = client.post(
        "/api/tickets",
        json={"original_query": "My payment was deducted but my order was not created."},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    ticket_id = r.json()["id"]
    r = client.post(
        f"/api/tickets/{ticket_id}/calls", json={"transport": "browser"}, headers=headers
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture
def auth(client):
    return make_user_headers(client, "transcript_test@example.com")


@pytest.fixture
def other_auth(client):
    return make_user_headers(client, "transcript_other@example.com")


@pytest.fixture
def call_id(client, auth):
    return make_call(client, auth)


def url(call_id):
    return f"/api/calls/{call_id}/transcript"


def body(n=2, **extra):
    segments = [
        {
            "sequence_no": i,
            "speaker": "customer" if i % 2 == 0 else "agent",
            "text": f"message {i}",
            "start_ms": i * 1000,
            "end_ms": i * 1000 + 800,
            "confidence": 0.9,
        }
        for i in range(n)
    ]
    return {"segments": segments, **extra}


# ---------- save ----------


def test_save_transcript_returns_201(client, auth, call_id):
    r = client.put(url(call_id), json=body(2, language="en"), headers=auth)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["call_id"] == call_id
    assert data["language"] == "en"
    assert data["full_text"] == "customer: message 0\nagent: message 1"
    assert "id" in data and "created_at" in data


def test_save_uses_given_full_text(client, auth, call_id):
    r = client.put(url(call_id), json=body(2, full_text="custom text"), headers=auth)
    assert r.status_code == 201
    assert r.json()["full_text"] == "custom text"


def test_text_is_stripped(client, auth, call_id):
    payload = body(1)
    payload["segments"][0]["text"] = "  hello  "
    assert client.put(url(call_id), json=payload, headers=auth).status_code == 201
    r = client.get(url(call_id) + "/segments", headers=auth)
    assert r.json()["items"][0]["text"] == "hello"


def test_segments_saved_in_sequence_order(client, auth, call_id):
    payload = body(3)
    payload["segments"].reverse()
    assert client.put(url(call_id), json=payload, headers=auth).status_code == 201
    r = client.get(url(call_id) + "/segments", headers=auth)
    assert [s["sequence_no"] for s in r.json()["items"]] == [0, 1, 2]


def test_optional_segment_fields_can_be_null(client, auth, call_id):
    payload = {"segments": [{"sequence_no": 0, "speaker": "agent", "text": "hi"}]}
    assert client.put(url(call_id), json=payload, headers=auth).status_code == 201
    item = client.get(url(call_id) + "/segments", headers=auth).json()["items"][0]
    assert item["start_ms"] is None and item["end_ms"] is None
    assert item["confidence"] is None


def test_duplicate_save_returns_409_and_keeps_original(client, auth, call_id):
    assert client.put(url(call_id), json=body(2), headers=auth).status_code == 201
    r = client.put(url(call_id), json=body(5), headers=auth)
    assert r.status_code == 409
    assert r.json()["detail"] == "Transcript already exists for this call"
    seg = client.get(url(call_id) + "/segments", headers=auth).json()
    assert seg["total"] == 2


def test_each_call_has_its_own_transcript(client, auth, call_id):
    second_call = make_call(client, auth)
    assert client.put(url(call_id), json=body(1), headers=auth).status_code == 201
    assert client.put(url(second_call), json=body(1), headers=auth).status_code == 201


# ---------- read ----------


def test_get_transcript(client, auth, call_id):
    saved = client.put(url(call_id), json=body(2), headers=auth).json()
    r = client.get(url(call_id), headers=auth)
    assert r.status_code == 200
    assert r.json()["id"] == saved["id"]


def test_get_before_save_returns_404(client, auth, call_id):
    r = client.get(url(call_id), headers=auth)
    assert r.status_code == 404
    assert r.json()["detail"] == "Transcript not found"


def test_segments_before_save_returns_404(client, auth, call_id):
    r = client.get(url(call_id) + "/segments", headers=auth)
    assert r.status_code == 404
    assert r.json()["detail"] == "Transcript not found"


def test_segments_pagination(client, auth, call_id):
    client.put(url(call_id), json=body(5), headers=auth)
    r = client.get(url(call_id) + "/segments?limit=2&offset=2", headers=auth)
    data = r.json()
    assert r.status_code == 200
    assert [s["sequence_no"] for s in data["items"]] == [2, 3]
    assert data["total"] == 5 and data["limit"] == 2 and data["offset"] == 2


def test_segments_offset_past_end_is_empty(client, auth, call_id):
    client.put(url(call_id), json=body(2), headers=auth)
    r = client.get(url(call_id) + "/segments?offset=10", headers=auth)
    assert r.status_code == 200
    assert r.json()["items"] == [] and r.json()["total"] == 2


@pytest.mark.parametrize("query", ["limit=0", "limit=501", "offset=-1"])
def test_segments_bad_pagination_returns_422(client, auth, call_id, query):
    client.put(url(call_id), json=body(1), headers=auth)
    r = client.get(url(call_id) + f"/segments?{query}", headers=auth)
    assert r.status_code == 422


def test_segment_values_are_returned(client, auth, call_id):
    client.put(url(call_id), json=body(1), headers=auth)
    item = client.get(url(call_id) + "/segments", headers=auth).json()["items"][0]
    assert item["speaker"] == "customer"
    assert item["start_ms"] == 0 and item["end_ms"] == 800
    assert item["confidence"] == 0.9


# ---------- ownership / auth ----------


def test_other_user_gets_404_everywhere(client, auth, other_auth, call_id):
    client.put(url(call_id), json=body(1), headers=auth)
    assert client.put(url(call_id), json=body(1), headers=other_auth).status_code == 404
    assert client.get(url(call_id), headers=other_auth).status_code == 404
    assert client.get(url(call_id) + "/segments", headers=other_auth).status_code == 404


def test_other_user_cannot_block_my_transcript(client, auth, other_auth, call_id):
    assert client.put(url(call_id), json=body(1), headers=other_auth).status_code == 404
    assert client.put(url(call_id), json=body(1), headers=auth).status_code == 201


def test_unknown_call_returns_404(client, auth):
    missing = "11111111-1111-1111-1111-111111111111"
    assert client.put(url(missing), json=body(1), headers=auth).status_code == 404
    assert client.get(url(missing), headers=auth).status_code == 404


def test_malformed_call_id_returns_422(client, auth):
    assert client.get(url("not-a-uuid"), headers=auth).status_code == 422


def test_missing_token_returns_401(client, call_id):
    assert client.put(url(call_id), json=body(1)).status_code == 401
    assert client.get(url(call_id)).status_code == 401
    assert client.get(url(call_id) + "/segments").status_code == 401


# ---------- validation ----------


def _bad(**override):
    payload = body(1)
    payload["segments"][0].update(override)
    return payload


@pytest.mark.parametrize(
    "payload",
    [
        _bad(speaker="bot"),
        _bad(text="   "),
        _bad(sequence_no=-1),
        _bad(start_ms=-5),
        _bad(start_ms=900, end_ms=100),
        _bad(confidence=1.5),
        _bad(confidence=-0.1),
        {"segments": []},
        {},
        {**body(1), "unexpected": "field"},
    ],
)
def test_invalid_payload_returns_422(client, auth, call_id, payload):
    assert client.put(url(call_id), json=payload, headers=auth).status_code == 422


def test_duplicate_sequence_no_returns_422(client, auth, call_id):
    payload = body(2)
    payload["segments"][1]["sequence_no"] = 0
    assert client.put(url(call_id), json=payload, headers=auth).status_code == 422


def test_invalid_payload_saves_nothing(client, auth, call_id):
    client.put(url(call_id), json=_bad(confidence=9), headers=auth)
    assert client.get(url(call_id), headers=auth).status_code == 404


# ---------- transaction ----------


def test_failed_segment_insert_rolls_back_transcript(client, auth, call_id, db_session):
    segments = [
        {"sequence_no": 0, "speaker": "agent", "text": "a", "start_ms": None,
         "end_ms": None, "confidence": None},
        {"sequence_no": 0, "speaker": "agent", "text": "b", "start_ms": None,
         "end_ms": None, "confidence": None},
    ]
    with pytest.raises(IntegrityError):
        repo.create_with_segments(
            db_session,
            call_id=uuid.UUID(call_id),
            full_text="x",
            language=None,
            segments=segments,
        )
    count = db_session.execute(select(func.count()).select_from(Transcript)).scalar_one()
    assert count == 0