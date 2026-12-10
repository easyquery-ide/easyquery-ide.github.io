import json
import os
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPICallError, NotFound

from easyquery import api, results
from easyquery.results import (
    FileResultStore,
    GoogleCloudStorageResultStore,
    ResultStoreError,
    encode_snapshot,
)
from easyquery.secrets import LocalKeyEncryptionKey, configured_secret_keys
from easyquery.tenancy import TenantContext


class InMemoryCloudBucket:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_download = False

    def blob(self, name: str) -> "InMemoryCloudBlob":
        return InMemoryCloudBlob(self, name)


class InMemoryCloudBlob:
    def __init__(self, bucket: InMemoryCloudBucket, name: str) -> None:
        self._bucket = bucket
        self._name = name
        self.size: int | None = None
        self.generation: int | None = None

    def upload_from_string(
        self,
        data: bytes,
        *,
        content_type: str,
        if_generation_match: int,
        timeout: int,
    ) -> None:
        assert content_type == "application/octet-stream"
        assert if_generation_match == 0
        assert timeout == 10
        if self._name in self._bucket.objects:
            raise GoogleAPICallError("object already exists")
        self._bucket.objects[self._name] = data

    def reload(self, *, timeout: int) -> None:
        assert timeout == 10
        data = self._bucket.objects.get(self._name)
        if data is None:
            raise NotFound("object not found")
        self.size = len(data)
        self.generation = 1

    def download_as_bytes(self, *, if_generation_match: int, timeout: int) -> bytes:
        assert if_generation_match == 1
        assert timeout == 10
        if self._bucket.fail_download:
            raise GoogleAPICallError("service unavailable")
        try:
            return self._bucket.objects[self._name]
        except KeyError:
            raise NotFound("object not found") from None

    def delete(self, *, timeout: int) -> None:
        assert timeout == 10
        try:
            del self._bucket.objects[self._name]
        except KeyError:
            raise NotFound("object not found") from None


class InMemoryCloudStorageClient:
    def __init__(self, bucket: InMemoryCloudBucket) -> None:
        self._bucket = bucket

    def bucket(self, name: str) -> InMemoryCloudBucket:
        assert name == "easyquery-test-results"
        return self._bucket


def test_snapshot_row_and_byte_limits_never_emit_partial_rows() -> None:
    schema = [{"name": "value", "type": "STRING"}]
    payload, count, size, truncated = encode_snapshot(
        schema, [["first"], ["second"], ["third"]], max_rows=2, max_bytes=1024
    )
    assert (count, size, truncated) == (2, len(payload), True)
    assert json.loads(payload) == {
        "schema": schema,
        "rows": [["first"], ["second"]],
        "truncated": True,
    }

    limited, count, size, truncated = encode_snapshot(
        schema,
        [["a" * 300], ["next"]],
        max_rows=10,
        max_bytes=200,
    )
    assert (count, size, truncated) == (0, len(limited), True)
    assert json.loads(limited)["rows"] == []


def test_snapshot_storage_encrypts_binds_context_and_uses_private_files(tmp_path: Path) -> None:
    tenant_id, owner_id, job_id, snapshot_id = (uuid4() for _ in range(4))
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    store = FileResultStore(tmp_path / "private-results", {"key-1": key}, "key-1", 1024)
    payload = b'{"rows":[["sensitive-result"]]}'
    file_size = store.write(snapshot_id, tenant_id, owner_id, job_id, payload)

    path = tmp_path / "private-results" / snapshot_id.hex
    assert path.stat().st_size == file_size
    assert os.stat(path).st_mode & 0o077 == 0
    assert b"sensitive-result" not in path.read_bytes()
    assert store.read(snapshot_id, tenant_id, owner_id, job_id) == payload
    with pytest.raises(InvalidTag):
        store.read(snapshot_id, uuid4(), owner_id, job_id)

    store.delete(snapshot_id)
    with pytest.raises(FileNotFoundError):
        store.read(snapshot_id, tenant_id, owner_id, job_id)


def test_filesystem_result_store_reports_storage_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    root = tmp_path / "results"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    store = FileResultStore(root, {"key-1": key}, "key-1", 1024)
    snapshot_id, tenant_id, owner_id, job_id = (uuid4() for _ in range(4))

    with pytest.raises(ResultStoreError, match="permissions"):
        store.write(snapshot_id, tenant_id, owner_id, job_id, b"result")

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("storage unavailable")

    monkeypatch.setattr(Path, "unlink", denied)
    with pytest.raises(ResultStoreError, match="delete"):
        store.delete(snapshot_id)


def test_google_cloud_storage_result_store_encrypts_and_uses_immutable_objects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id, owner_id, job_id, snapshot_id = (uuid4() for _ in range(4))
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    bucket = InMemoryCloudBucket()
    monkeypatch.setattr(
        results.storage,
        "Client",
        lambda: InMemoryCloudStorageClient(bucket),
    )
    store = GoogleCloudStorageResultStore(
        "easyquery-test-results",
        {"key-1": key},
        "key-1",
        1024,
    )
    payload = b'{"rows":[["sensitive-result"]]}'

    file_size = store.write(snapshot_id, tenant_id, owner_id, job_id, payload)

    assert file_size == len(bucket.objects[snapshot_id.hex])
    assert b"sensitive-result" not in bucket.objects[snapshot_id.hex]
    assert store.read(snapshot_id, tenant_id, owner_id, job_id) == payload
    with pytest.raises(InvalidTag):
        store.read(snapshot_id, uuid4(), owner_id, job_id)
    with pytest.raises(ResultStoreError, match="Google Cloud Storage upload failed"):
        store.write(snapshot_id, tenant_id, owner_id, job_id, payload)

    store.delete(snapshot_id)
    store.delete(snapshot_id)
    with pytest.raises(FileNotFoundError):
        store.read(snapshot_id, tenant_id, owner_id, job_id)


def test_google_cloud_storage_failures_are_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id, owner_id, job_id, snapshot_id = (uuid4() for _ in range(4))
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    bucket = InMemoryCloudBucket()
    monkeypatch.setattr(
        results.storage,
        "Client",
        lambda: InMemoryCloudStorageClient(bucket),
    )
    store = GoogleCloudStorageResultStore(
        "easyquery-test-results",
        {"key-1": key},
        "key-1",
        1024,
    )
    store.write(snapshot_id, tenant_id, owner_id, job_id, b"result")
    bucket.fail_download = True

    with pytest.raises(ResultStoreError, match="Google Cloud Storage download failed"):
        store.read(snapshot_id, tenant_id, owner_id, job_id)


def test_google_cloud_storage_rejects_oversized_objects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot_id = uuid4()
    bucket = InMemoryCloudBucket()
    bucket.objects[snapshot_id.hex] = b"x" * 6000
    monkeypatch.setattr(
        results.storage,
        "Client",
        lambda: InMemoryCloudStorageClient(bucket),
    )
    store = GoogleCloudStorageResultStore(
        "easyquery-test-results",
        {"key-1": LocalKeyEncryptionKey("key-1", bytes(range(32)))},
        "key-1",
        128,
    )

    with pytest.raises(ValueError, match="stored snapshot exceeds the configured byte limit"):
        store.read(snapshot_id, uuid4(), uuid4(), uuid4())


def test_result_rows_api_returns_service_unavailable_on_store_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id, owner_id, job_id, snapshot_id = (uuid4() for _ in range(4))
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (
        snapshot_id,
        snapshot_id.hex,
        [{"name": "value", "type": "STRING"}],
        1,
        8,
        datetime.now(UTC),
    )
    unavailable_store = Mock()
    unavailable_store.read.side_effect = ResultStoreError("storage unavailable")
    monkeypatch.setattr(
        api,
        "_tenant_context",
        lambda tenant, identity: TenantContext(tenant, owner_id),
    )
    monkeypatch.setattr(
        api,
        "tenant_transaction",
        lambda connection, context: nullcontext(connection),
    )
    monkeypatch.setattr(api, "_result_store", lambda: unavailable_store)

    with pytest.raises(HTTPException) as error:
        api.get_query_rows(tenant_id, job_id, None, conn)

    assert error.value.status_code == 503


def test_google_cloud_storage_requires_credentials_and_bucket_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))

    def missing_credentials() -> InMemoryCloudStorageClient:
        raise results.DefaultCredentialsError("application credentials unavailable")

    monkeypatch.setattr(results.storage, "Client", missing_credentials)
    with pytest.raises(ResultStoreError, match="credentials are unavailable"):
        GoogleCloudStorageResultStore("easyquery-test-results", {"key-1": key}, "key-1", 1024)

    monkeypatch.setattr(
        results.storage,
        "Client",
        lambda: InMemoryCloudStorageClient(InMemoryCloudBucket()),
    )
    monkeypatch.setenv("EASYQUERY_RESULT_STORE_PROVIDER", "google-cloud-storage")
    monkeypatch.delenv("EASYQUERY_RESULT_BUCKET", raising=False)
    monkeypatch.setenv("EASYQUERY_SECRET_KEY_PROVIDER", "local")
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", '{"key-1":"' + bytes(range(32)).hex() + '"}')
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "key-1")

    configured_secret_keys.cache_clear()
    try:
        with pytest.raises(ValueError, match="EASYQUERY_RESULT_BUCKET is required"):
            results.configured_result_store()
    finally:
        configured_secret_keys.cache_clear()
