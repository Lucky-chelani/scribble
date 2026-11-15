from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import settings
from app.services.storage_service import (
    S3Storage,
    StorageNotConfiguredError,
    get_storage,
)


def make_storage():
    return S3Storage(
        bucket="test-bucket",
        endpoint_url="https://account.r2.cloudflarestorage.com",
        access_key_id="AKIATESTKEY",
        secret_access_key="test-secret",
        region="auto",
    )


def test_upload_url_is_signed_for_the_key():
    url = make_storage().create_upload_url("recordings/abc/file.webm", "audio/webm", 900)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "account.r2.cloudflarestorage.com"
    assert parsed.path == "/test-bucket/recordings/abc/file.webm"
    assert query["X-Amz-Expires"] == ["900"]
    assert "X-Amz-Signature" in query


def test_download_url_is_signed_for_the_key():
    url = make_storage().create_download_url("recordings/abc/file.webm", 300)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.path == "/test-bucket/recordings/abc/file.webm"
    assert query["X-Amz-Expires"] == ["300"]
    assert "X-Amz-Signature" in query


def test_get_storage_raises_when_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "s3_bucket", None)
    get_storage.cache_clear()
    with pytest.raises(StorageNotConfiguredError):
        get_storage()