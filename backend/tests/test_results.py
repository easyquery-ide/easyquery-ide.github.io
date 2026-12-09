import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag

from easyquery.results import FileResultStore, encode_snapshot
from easyquery.secrets import LocalKeyEncryptionKey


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
