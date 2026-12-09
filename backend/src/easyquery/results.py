"""Bounded, encrypted result snapshots on a private filesystem volume."""

import json
import os
import struct
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from uuid import UUID

from easyquery.secrets import (
    EncryptedSecret,
    KeyEncryptionKey,
    SecretContext,
)

_MAGIC = b"EQRS1"
_HEADER = struct.Struct("!HII")
_MAX_KEY_ID_BYTES = 1024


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
        encrypted = self.keys[self.active_key_id].encrypt(payload, context)
        key_id = encrypted.key_id.encode("utf-8")
        if not key_id or len(key_id) > _MAX_KEY_ID_BYTES:
            raise ValueError("result encryption key ID is invalid")
        data = (
            _MAGIC
            + _HEADER.pack(len(key_id), len(encrypted.wrapped_key), len(encrypted.ciphertext))
            + key_id
            + encrypted.wrapped_key
            + encrypted.ciphertext
        )
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise PermissionError(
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
        if path.stat().st_size > maximum_file_size:
            raise ValueError("stored snapshot exceeds the configured byte limit")
        data = path.read_bytes()
        if len(data) < len(_MAGIC) + _HEADER.size or not data.startswith(_MAGIC):
            raise ValueError("stored snapshot has an invalid format")
        key_length, wrapped_length, ciphertext_length = _HEADER.unpack_from(data, len(_MAGIC))
        if (
            not 1 <= key_length <= _MAX_KEY_ID_BYTES
            or wrapped_length < 28
            or ciphertext_length < 28
            or len(data)
            != len(_MAGIC) + _HEADER.size + key_length + wrapped_length + ciphertext_length
        ):
            raise ValueError("stored snapshot has an invalid format")
        offset = len(_MAGIC) + _HEADER.size
        key_id = data[offset : offset + key_length].decode("utf-8")
        offset += key_length
        wrapped_key = data[offset : offset + wrapped_length]
        ciphertext = data[offset + wrapped_length :]
        key = self.keys.get(key_id)
        if key is None:
            raise ValueError(f"result encryption key is unavailable: {key_id}")
        context = SecretContext(tenant_id, owner_id, "result-snapshot", str(job_id))
        plaintext = key.decrypt(EncryptedSecret(key_id, wrapped_key, ciphertext), context)
        if len(plaintext) > self.max_bytes:
            raise ValueError("decrypted snapshot exceeds the configured byte limit")
        return plaintext

    def delete(self, snapshot_id: UUID) -> None:
        self._path(snapshot_id).unlink(missing_ok=True)

    def _path(self, snapshot_id: UUID) -> Path:
        return self.root / snapshot_id.hex
