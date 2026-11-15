import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.main import app
from app.models.recording import Recording
from app.api.recordings import get_storage_or_503
from app.services.storage_service import StoredObject, get_storage

PASSWORD = "StrongPassword123!"


class FakeStorage:
    def __init__(self):
        self.objects = {}
        self.deleted = []

    def put(self, key, size=2048, content_type="audio/webm"):
        self.objects[key] = StoredObject(size=size, content_type=content_type)

    def create_upload_url(self, key, content_type, expires_in):
        return f"https://fake-storage.test/upload/{key}?expires={expires_in}"

    def create_download_url(self, key, expires_in):
        return f"https://fake-storage.test/download/{key}?expires={expires_in}"

    def get_object_info(self, key):
        return self.objects.get(key)

    def delete_object(self, key):
        self.objects.pop(key, None)
        self.deleted.append(key)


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
    return make_user_headers(client, "recording_test@example.com")


@pytest.fixture
def other_auth(client):
    return make_user_headers(client, "recording_other@example.com")


@pytest.fixture
def call_id(client, auth):
    return make_call(client, auth)


@pytest.fixture
def storage():
    fake = FakeStorage()
    app.dependency_overrides[get_storage_or_503] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_storage_or_503, None)


def base(call_id):
    return f"/api/calls/{call_id}/recording"


def request_upload(client, auth, call_id, fmt="webm"):
    return client.post(base(call_id) + "/upload-url", json={"format": fmt}, headers=auth)


def uploaded(client, storage, auth, call_id, fmt="webm", size=2048):
    r = request_upload(client, auth, call_id, fmt)
    assert r.status_code == 200, r.text
    key = r.json()["object_key"]
    storage.put(key, size=size)
    return key


def complete(client, auth, call_id, key, duration=None):
    return client.post(
        base(call_id) + "/complete",
        json={"object_key": key, "duration_seconds": duration},
        headers=auth,
    )


# ---------- upload-url ----------


def test_upload_url_returns_server_made_key(client, auth, call_id, storage):
    r = request_upload(client, auth, call_id)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["method"] == "PUT"
    assert data["headers"] == {"Content-Type": "audio/webm"}
    assert data["expires_in"] == settings.recording_url_expires_seconds
    assert data["object_key"].startswith(f"recordings/{call_id}/")
    assert data["object_key"].endswith(".webm")
    assert data["object_key"] in data["upload_url"]


def test_upload_url_content_type_follows_format(client, auth, call_id, storage):
    r = request_upload(client, auth, call_id, "mp3")
    assert r.json()["headers"] == {"Content-Type": "audio/mpeg"}


def test_each_upload_url_gets_a_new_key(client, auth, call_id, storage):
    first = request_upload(client, auth, call_id).json()["object_key"]
    second = request_upload(client, auth, call_id).json()["object_key"]
    assert first != second


@pytest.mark.parametrize(
    "payload", [{"format": "exe"}, {"format": "webm", "extra": 1}, {}]
)
def test_upload_url_bad_body_returns_422(client, auth, call_id, storage, payload):
    r = client.post(base(call_id) + "/upload-url", json=payload, headers=auth)
    assert r.status_code == 422


# ---------- complete ----------


def test_complete_creates_recording(client, auth, call_id, storage, db_session):
    key = uploaded(client, storage, auth, call_id)
    r = complete(client, auth, call_id, key, duration=125)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["call_id"] == call_id
    assert data["format"] == "webm"
    assert data["duration_seconds"] == 125
    assert "id" in data and "created_at" in data
    assert "storage_url" not in data and "object_key" not in data
    row = db_session.execute(select(Recording)).scalar_one()
    assert row.storage_url == key


def test_complete_without_duration(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id)
    r = complete(client, auth, call_id, key)
    assert r.status_code == 201
    assert r.json()["duration_seconds"] is None


def test_complete_when_file_not_uploaded_returns_409(client, auth, call_id, storage):
    key = request_upload(client, auth, call_id).json()["object_key"]
    r = complete(client, auth, call_id, key)
    assert r.status_code == 409
    assert r.json()["detail"] == "Recording file has not been uploaded"


def test_complete_empty_file_returns_409(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id, size=0)
    r = complete(client, auth, call_id, key)
    assert r.status_code == 409


def test_complete_too_large_returns_413_and_deletes_file(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id, size=settings.recording_max_bytes + 1)
    r = complete(client, auth, call_id, key)
    assert r.status_code == 413
    assert key in storage.deleted
    assert client.get(base(call_id), headers=auth).status_code == 404


@pytest.mark.parametrize(
    "make_key",
    [
        lambda cid: "not-a-key",
        lambda cid: f"recordings/{uuid.uuid4()}/{'a' * 32}.webm",
        lambda cid: f"recordings/{cid}/{'a' * 32}.exe",
        lambda cid: f"recordings/{cid}/../{'a' * 32}.webm",
        lambda cid: f"recordings/{cid}/short.webm",
    ],
)
def test_complete_invalid_key_returns_422(client, auth, call_id, storage, make_key):
    key = make_key(call_id)
    storage.put(key)
    r = complete(client, auth, call_id, key)
    assert r.status_code == 422
    assert r.json()["detail"] == "Invalid object key"


@pytest.mark.parametrize("duration", [-1, 86401])
def test_complete_bad_duration_returns_422(client, auth, call_id, storage, duration):
    key = uploaded(client, storage, auth, call_id)
    assert complete(client, auth, call_id, key, duration=duration).status_code == 422


def test_second_complete_returns_409(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id)
    assert complete(client, auth, call_id, key).status_code == 201
    r = complete(client, auth, call_id, key)
    assert r.status_code == 409
    assert r.json()["detail"] == "Recording already exists for this call"


def test_upload_url_after_recording_exists_returns_409(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id)
    complete(client, auth, call_id, key)
    assert request_upload(client, auth, call_id).status_code == 409


# ---------- read ----------


def test_get_recording(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id)
    saved = complete(client, auth, call_id, key, duration=10).json()
    r = client.get(base(call_id), headers=auth)
    assert r.status_code == 200
    assert r.json()["id"] == saved["id"]


def test_get_recording_before_upload_returns_404(client, auth, call_id, storage):
    r = client.get(base(call_id), headers=auth)
    assert r.status_code == 404
    assert r.json()["detail"] == "Recording not found"


def test_playback_url(client, auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id)
    complete(client, auth, call_id, key)
    r = client.get(base(call_id) + "/playback-url", headers=auth)
    assert r.status_code == 200
    assert key in r.json()["url"]
    assert r.json()["expires_in"] == settings.recording_url_expires_seconds


def test_playback_url_before_upload_returns_404(client, auth, call_id, storage):
    r = client.get(base(call_id) + "/playback-url", headers=auth)
    assert r.status_code == 404


# ---------- ownership / auth ----------


def test_other_user_gets_404_everywhere(client, auth, other_auth, call_id, storage):
    key = uploaded(client, storage, auth, call_id)
    complete(client, auth, call_id, key)
    assert request_upload(client, other_auth, call_id).status_code == 404
    assert complete(client, other_auth, call_id, key).status_code == 404
    assert client.get(base(call_id), headers=other_auth).status_code == 404
    assert client.get(base(call_id) + "/playback-url", headers=other_auth).status_code == 404


def test_unknown_call_returns_404(client, auth, storage):
    missing = "11111111-1111-1111-1111-111111111111"
    assert request_upload(client, auth, missing).status_code == 404
    assert client.get(base(missing), headers=auth).status_code == 404


def test_malformed_call_id_returns_422(client, auth, storage):
    assert client.get(base("not-a-uuid"), headers=auth).status_code == 422


def test_missing_token_returns_401(client, call_id, storage):
    assert client.post(base(call_id) + "/upload-url", json={"format": "webm"}).status_code == 401
    assert client.post(base(call_id) + "/complete", json={"object_key": "x"}).status_code == 401
    assert client.get(base(call_id)).status_code == 401
    assert client.get(base(call_id) + "/playback-url").status_code == 401


# ---------- storage not configured ----------


def test_storage_not_configured_returns_503(client, auth, call_id, monkeypatch):
    monkeypatch.setattr(settings, "s3_bucket", None)
    get_storage.cache_clear()
    r = request_upload(client, auth, call_id)
    assert r.status_code == 503
    assert r.json()["detail"] == "Recording storage is not configured"