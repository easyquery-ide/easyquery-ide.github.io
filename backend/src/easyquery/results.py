"""Bounded, encrypted result snapshots in private local or Google Cloud storage."""

import json
import os
import struct
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Protocol
from uuid import UUID

from google.api_core.exceptions import GoogleAPICallError, NotFound
from google.auth.exceptions import DefaultCredentialsError
from google.cloud import storage  # type: ignore[attr-defined]

from easyquery.secrets import (
    EncryptedSecret,
    KeyEncryptionKey,
    SecretContext,
    configured_secret_keys,
)

_MAGIC = b"EQRS1"
_HEADER = struct.Struct("!HII")
_MAX_KEY_ID_BYTES = 1024
_GOOGLE_STORAGE_TIMEOUT_SECONDS = 10


class ResultStore(Protocol):
    def write(
        self,
        snapshot_id: UUID,
        tenant_id: UUID,
        owner_id: UUID,
        job_id: UUID,
        payload: bytes,
    ) -> int: ...

    def read(
        self,
        snapshot_id: UUID,
        tenant_id: UUID,
        owner_id: UUID,
        job_id: UUID,
    ) -> bytes: ...

    def delete(self, snapshot_id: UUID) -> None: ...


class ResultStoreError(RuntimeError):
    """A result-store backend could not complete an operation."""


def _encode_encrypted_snapshot(
    payload: bytes,
    context: SecretContext,
    keys: Mapping[str, KeyEncryptionKey],
    active_key_id: str,
) -> bytes:
    encrypted = keys[active_key_id].encrypt(payload, context)
    key_id = encrypted.key_id.encode("utf-8")
    if not key_id or len(key_id) > _MAX_KEY_ID_BYTES:
        raise ValueError("result encryption key ID is invalid")
    return (
        _MAGIC
        + _HEADER.pack(len(key_id), len(encrypted.wrapped_key), len(encrypted.ciphertext))
        + key_id
        + encrypted.wrapped_key
        + encrypted.ciphertext
    )


def _decode_encrypted_snapshot(
    data: bytes,
    context: SecretContext,
    keys: Mapping[str, KeyEncryptionKey],
    max_bytes: int,
) -> bytes:
    if len(data) < len(_MAGIC) + _HEADER.size or not data.startswith(_MAGIC):
        raise ValueError("stored snapshot has an invalid format")
    key_length, wrapped_length, ciphertext_length = _HEADER.unpack_from(data, len(_MAGIC))
    if (
        not 1 <= key_length <= _MAX_KEY_ID_BYTES
        or wrapped_length < 28
        or ciphertext_length < 28
        or len(data) != len(_MAGIC) + _HEADER.size + key_length + wrapped_length + ciphertext_length
    ):
        raise ValueError("stored snapshot has an invalid format")
    offset = len(_MAGIC) + _HEADER.size
    key_id = data[offset : offset + key_length].decode("utf-8")
    offset += key_length
    wrapped_key = data[offset : offset + wrapped_length]
    ciphertext = data[offset + wrapped_length :]
    key = keys.get(key_id)
    if key is None:
        raise ValueError(f"result encryption key is unavailable: {key_id}")
    plaintext = key.decrypt(EncryptedSecret(key_id, wrapped_key, ciphertext), context)
    if len(plaintext) > max_bytes:
        raise ValueError("decrypted snapshot exceeds the configured byte limit")
    return plaintext


def configured_result_store() -> ResultStore:
    keys, active_key_id = configured_secret_keys()
    max_bytes = 16 * 1024 * 1024
    provider = os.environ.get("EASYQUERY_RESULT_STORE_PROVIDER", "filesystem")
    if provider == "filesystem":
        root = os.environ.get("EASYQUERY_RESULT_DIR")
        if not root:
            raise ValueError("EASYQUERY_RESULT_DIR is required for filesystem result storage")
        return FileResultStore(Path(root), keys, active_key_id, max_bytes)
    if provider == "google-cloud-storage":
        bucket_name = os.environ.get("EASYQUERY_RESULT_BUCKET")
        if not bucket_name:
            raise ValueError(
                "EASYQUERY_RESULT_BUCKET is required for Google Cloud Storage result storage"
            )
        return GoogleCloudStorageResultStore(bucket_name, keys, active_key_id, max_bytes)
    raise ValueError(f"unsupported result-store provider: {provider}")


def encode_snapshot(
    schema: Sequence[Mapping[str, str]],
    rows: Iterable[Sequence[object]],
    *,
    max_rows: int,
    max_bytes: int,
) -> tuple[bytes, int, int, bool]:
    """Encode rows incrementally, stopping before either configured cap is exceeded."""
    if max_rows < 1 or max_bytes < 128:
        raise ValueError("snapshot limits are too small")
    try:
        schema_bytes = json.dumps(
            list(schema), ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise ValueError("result schema is not JSON serializable") from None
    prefix = b'{"schema":' + schema_bytes + b',"rows":['
    suffix_reserve = len(b'],"truncated":true}')
    if len(prefix) + suffix_reserve > max_bytes:
        raise ValueError("result schema exceeds the configured byte limit")

    output = bytearray(prefix)
    count = 0
    truncated = False
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    iterator = iter(rows)
    while count < max_rows:
        try:
            row = next(iterator)
        except StopIteration:
            break
        try:
            encoded_row = bytearray()
            for chunk in encoder.iterencode(list(row)):
                encoded_chunk = chunk.encode("utf-8")
                if (
                    len(output)
                    + len(encoded_row)
                    + len(encoded_chunk)
                    + (1 if count else 0)
                    + suffix_reserve
                    > max_bytes
                ):
                    truncated = True
                    break
                encoded_row.extend(encoded_chunk)
        except (TypeError, ValueError):
            raise ValueError("result row is not JSON serializable") from None
        if truncated:
            break
        if count:
            output.extend(b",")
        output.extend(encoded_row)
        count += 1
    else:
        try:
            next(iterator)
            truncated = True
        except StopIteration:
            pass

    output.extend(b'],"truncated":')
    output.extend(b"true}" if truncated else b"false}")
    if len(output) > max_bytes:
        raise RuntimeError("snapshot byte limit accounting failed")
    return bytes(output), count, len(output), truncated


class FileResultStore:
    """Store opaque UUID-named, context-bound encrypted snapshot files."""

    def __init__(
        self,
        root: Path,
        keys: Mapping[str, KeyEncryptionKey],
        active_key_id: str,
        max_bytes: int,
    ) -> None:
        if active_key_id not in keys:
            raise ValueError("active result encryption key is unavailable")
        if max_bytes < 128:
            raise ValueError("result store byte limit is too small")
        self.root = root
        self.keys = keys
        self.active_key_id = active_key_id
        self.max_bytes = max_bytes

    def write(
        self,
        snapshot_id: UUID,
        tenant_id: UUID,
        owner_id: UUID,
        job_id: UUID,
        payload: bytes,
    ) -> int:
        if len(payload) > self.max_bytes:
            raise ValueError("snapshot exceeds the configured byte limit")
        context = SecretContext(tenant_id, owner_id, "result-snapshot", str(job_id))
        data = _encode_encrypted_snapshot(payload, context, self.keys, self.active_key_id)
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.root.stat().st_mode & 0o077:
                raise ResultStoreError(
                    "result directory permissions must not allow group or other access"
                )
            temp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=self.root, prefix=".easyquery-", delete=False
                ) as file:
                    temp_path = Path(file.name)
                    os.chmod(temp_path, 0o600)
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temp_path, self._path(snapshot_id))
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
        except OSError as exc:
            raise ResultStoreError("Unable to write the filesystem result snapshot") from exc
        return len(data)

    def read(
        self,
        snapshot_id: UUID,
        tenant_id: UUID,
        owner_id: UUID,
        job_id: UUID,
    ) -> bytes:
        path = self._path(snapshot_id)
        maximum_file_size = self.max_bytes + _MAX_KEY_ID_BYTES + 4096
        try:
            if path.stat().st_size > maximum_file_size:
                raise ValueError("stored snapshot exceeds the configured byte limit")
            data = path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise ResultStoreError("Unable to read the filesystem result snapshot") from exc
        context = SecretContext(tenant_id, owner_id, "result-snapshot", str(job_id))
        return _decode_encrypted_snapshot(data, context, self.keys, self.max_bytes)

    def delete(self, snapshot_id: UUID) -> None:
        try:
            self._path(snapshot_id).unlink(missing_ok=True)
        except OSError as exc:
            raise ResultStoreError("Unable to delete the filesystem result snapshot") from exc

    def _path(self, snapshot_id: UUID) -> Path:
        return self.root / snapshot_id.hex


class GoogleCloudStorageResultStore:
    """Store context-bound encrypted snapshots as immutable Cloud Storage objects."""

    def __init__(
        self,
        bucket_name: str,
        keys: Mapping[str, KeyEncryptionKey],
        active_key_id: str,
        max_bytes: int,
    ) -> None:
        if not bucket_name:
            raise ValueError("result bucket name is required")
        if active_key_id not in keys:
            raise ValueError("active result encryption key is unavailable")
        if max_bytes < 128:
            raise ValueError("result store byte limit is too small")
        try:
            self._bucket = storage.Client().bucket(bucket_name)
        except DefaultCredentialsError as exc:
            raise ResultStoreError("Google Cloud Storage credentials are unavailable") from exc
        self.keys = keys
        self.active_key_id = active_key_id
        self.max_bytes = max_bytes

    def write(
        self,
        snapshot_id: UUID,
        tenant_id: UUID,
        owner_id: UUID,
        job_id: UUID,
        payload: bytes,
    ) -> int:
        if len(payload) > self.max_bytes:
            raise ValueError("snapshot exceeds the configured byte limit")
        context = SecretContext(tenant_id, owner_id, "result-snapshot", str(job_id))
        data = _encode_encrypted_snapshot(payload, context, self.keys, self.active_key_id)
        try:
            self._bucket.blob(snapshot_id.hex).upload_from_string(
                data,
                content_type="application/octet-stream",
                if_generation_match=0,
                timeout=_GOOGLE_STORAGE_TIMEOUT_SECONDS,
            )
        except GoogleAPICallError as exc:
            raise ResultStoreError("Google Cloud Storage upload failed") from exc
        return len(data)

    def read(
        self,
        snapshot_id: UUID,
        tenant_id: UUID,
        owner_id: UUID,
        job_id: UUID,
    ) -> bytes:
        blob = self._bucket.blob(snapshot_id.hex)
        try:
            blob.reload(timeout=_GOOGLE_STORAGE_TIMEOUT_SECONDS)
        except NotFound as exc:
            raise FileNotFoundError(snapshot_id.hex) from exc
        except GoogleAPICallError as exc:
            raise ResultStoreError("Google Cloud Storage metadata lookup failed") from exc
        maximum_file_size = self.max_bytes + _MAX_KEY_ID_BYTES + 4096
        if type(blob.size) is not int or blob.size > maximum_file_size:
            raise ValueError("stored snapshot exceeds the configured byte limit")
        if type(blob.generation) is not int:
            raise ResultStoreError("Google Cloud Storage object generation is unavailable")
        try:
            data = blob.download_as_bytes(
                if_generation_match=blob.generation,
                timeout=_GOOGLE_STORAGE_TIMEOUT_SECONDS,
            )
        except NotFound as exc:
            raise FileNotFoundError(snapshot_id.hex) from exc
        except GoogleAPICallError as exc:
            raise ResultStoreError("Google Cloud Storage download failed") from exc
        if len(data) != blob.size:
            raise ResultStoreError("Google Cloud Storage object changed during download")
        context = SecretContext(tenant_id, owner_id, "result-snapshot", str(job_id))
        return _decode_encrypted_snapshot(data, context, self.keys, self.max_bytes)

    def delete(self, snapshot_id: UUID) -> None:
        try:
            self._bucket.blob(snapshot_id.hex).delete(timeout=_GOOGLE_STORAGE_TIMEOUT_SECONDS)
        except NotFound:
            return
        except GoogleAPICallError as exc:
            raise ResultStoreError("Google Cloud Storage delete failed") from exc
