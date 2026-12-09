"""Context-bound encryption primitives; this module does not store or authorize secrets."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol
from uuid import UUID

import psycopg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import kms_v1
from psycopg.pq import TransactionStatus

_NONCE_LENGTH = 12
_KEY_LENGTH = 32
_KMS_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class SecretContext:
    tenant_id: UUID
    owner_id: UUID
    provider: str
    purpose: str

    def associated_data(self) -> bytes:
        if not self.provider or not self.purpose:
            raise ValueError("provider and purpose are required")
        return json.dumps(
            [
                "easyquery-secret-v1",
                str(self.tenant_id),
                str(self.owner_id),
                self.provider,
                self.purpose,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")


@dataclass(frozen=True)
class EncryptedSecret:
    key_id: str
    wrapped_key: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


class KeyEncryptionKey(Protocol):
    key_id: str

    def encrypt(self, plaintext: bytes, context: SecretContext) -> EncryptedSecret: ...

    def decrypt(self, secret: EncryptedSecret, context: SecretContext) -> bytes: ...


class SecretKeyProviderError(RuntimeError):
    """A configured remote key provider could not complete a cryptographic operation."""


class LocalKeyEncryptionKey:
    """Wrap per-secret keys using an externally provisioned AES-256 key."""

    def __init__(self, key_id: str, key: bytes) -> None:
        if not key_id or len(key) != _KEY_LENGTH:
            raise ValueError("a key ID and a 32-byte encryption key are required")
        self.key_id = key_id
        self._key = AESGCM(key)

    def encrypt(self, plaintext: bytes, context: SecretContext) -> EncryptedSecret:
        if not plaintext:
            raise ValueError("secret must not be empty")
        aad = context.associated_data() + b"\x00" + self.key_id.encode("utf-8")
        data_key = AESGCM.generate_key(bit_length=256)
        key_nonce = os.urandom(_NONCE_LENGTH)
        data_nonce = os.urandom(_NONCE_LENGTH)
        wrapped_key = key_nonce + self._key.encrypt(key_nonce, data_key, aad)
        ciphertext = data_nonce + AESGCM(data_key).encrypt(data_nonce, plaintext, aad)
        return EncryptedSecret(self.key_id, wrapped_key, ciphertext)

    def decrypt(self, secret: EncryptedSecret, context: SecretContext) -> bytes:
        if secret.key_id != self.key_id:
            raise ValueError("secret requires a different encryption key")
        aad = context.associated_data() + b"\x00" + self.key_id.encode("utf-8")
        nonce, wrapped_key = secret.wrapped_key[:_NONCE_LENGTH], secret.wrapped_key[_NONCE_LENGTH:]
        data_key = self._key.decrypt(nonce, wrapped_key, aad)
        nonce, ciphertext = secret.ciphertext[:_NONCE_LENGTH], secret.ciphertext[_NONCE_LENGTH:]
        return AESGCM(data_key).decrypt(nonce, ciphertext, aad)


class GoogleCloudKmsKeyEncryptionKey:
    """Wrap per-secret keys with a Google Cloud KMS symmetric key."""

    def __init__(
        self,
        key_id: str,
        key_name: str,
        client: kms_v1.KeyManagementServiceClient | None = None,
    ) -> None:
        parts = key_name.split("/")
        if (
            not key_id
            or len(parts) != 8
            or parts[0] != "projects"
            or parts[2] != "locations"
            or parts[4] != "keyRings"
            or parts[6] != "cryptoKeys"
            or not all(parts[index] for index in (1, 3, 5, 7))
        ):
            raise ValueError("a key ID and full Google Cloud KMS CryptoKey name are required")
        self.key_id = key_id
        self._key_name = key_name
        self._client = client or kms_v1.KeyManagementServiceClient()

    def encrypt(self, plaintext: bytes, context: SecretContext) -> EncryptedSecret:
        if not plaintext:
            raise ValueError("secret must not be empty")
        aad = context.associated_data() + b"\x00" + self.key_id.encode("utf-8")
        data_key = AESGCM.generate_key(bit_length=256)
        try:
            wrapped_key = self._client.encrypt(
                request={
                    "name": self._key_name,
                    "plaintext": data_key,
                    "additional_authenticated_data": aad,
                },
                timeout=_KMS_TIMEOUT_SECONDS,
            ).ciphertext
        except GoogleAPICallError as exc:
            raise SecretKeyProviderError("Google Cloud KMS encrypt operation failed") from exc
        data_nonce = os.urandom(_NONCE_LENGTH)
        ciphertext = data_nonce + AESGCM(data_key).encrypt(data_nonce, plaintext, aad)
        return EncryptedSecret(self.key_id, wrapped_key, ciphertext)

    def decrypt(self, secret: EncryptedSecret, context: SecretContext) -> bytes:
        if secret.key_id != self.key_id:
            raise ValueError("secret requires a different encryption key")
        aad = context.associated_data() + b"\x00" + self.key_id.encode("utf-8")
        try:
            data_key = self._client.decrypt(
                request={
                    "name": self._key_name,
                    "ciphertext": secret.wrapped_key,
                    "additional_authenticated_data": aad,
                },
                timeout=_KMS_TIMEOUT_SECONDS,
            ).plaintext
        except GoogleAPICallError as exc:
            raise SecretKeyProviderError("Google Cloud KMS decrypt operation failed") from exc
        if len(data_key) != _KEY_LENGTH:
            raise ValueError("unwrapped data key has an invalid length")
        nonce, ciphertext = secret.ciphertext[:_NONCE_LENGTH], secret.ciphertext[_NONCE_LENGTH:]
        return AESGCM(data_key).decrypt(nonce, ciphertext, aad)


@lru_cache(maxsize=1)
def configured_secret_keys() -> tuple[dict[str, KeyEncryptionKey], str]:
    """Load local or Google Cloud KMS key-encryption keys from deployment configuration."""
    provider = os.environ.get("EASYQUERY_SECRET_KEY_PROVIDER", "local")
    active_key_id = os.environ.get("EASYQUERY_ACTIVE_SECRET_KEY_ID")
    if not active_key_id:
        raise RuntimeError("secret encryption keys are not configured")
    if provider == "local":
        setting_name = "EASYQUERY_SECRET_KEYS"
    elif provider == "google-cloud-kms":
        setting_name = "EASYQUERY_KMS_KEY_IDS"
    else:
        raise ValueError("EASYQUERY_SECRET_KEY_PROVIDER must be local or google-cloud-kms")
    raw = os.environ.get(setting_name)
    if not raw:
        raise RuntimeError(f"{setting_name} is required for the selected key provider")
    try:
        values = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError(f"{setting_name} must be valid JSON") from None
    if not isinstance(values, dict) or not values:
        raise RuntimeError(f"{setting_name} must be a non-empty JSON object")
    if provider == "google-cloud-kms":
        if not all(
            isinstance(key_id, str) and key_id and isinstance(key_name, str)
            for key_id, key_name in values.items()
        ):
            raise TypeError("KMS key IDs must map non-empty aliases to resource names")
        client = kms_v1.KeyManagementServiceClient()
        keys: dict[str, KeyEncryptionKey] = {
            key_id: GoogleCloudKmsKeyEncryptionKey(key_id, key_name, client)
            for key_id, key_name in values.items()
        }
    else:
        keys = {}
        for key_id, encoded in values.items():
            if not isinstance(key_id, str) or not key_id or not isinstance(encoded, str):
                raise TypeError("secret keys must map non-empty IDs to hexadecimal strings")
            try:
                key = bytes.fromhex(encoded)
            except ValueError:
                raise ValueError(f"secret key {key_id!r} must be hexadecimal") from None
            keys[key_id] = LocalKeyEncryptionKey(key_id, key)
    if active_key_id not in keys:
        raise ValueError(f"active secret key ID is not present in {setting_name}")
    return keys, active_key_id


def rotate_connection_secrets(
    conn: psycopg.Connection[tuple[Any, ...]],
    keys: Mapping[str, KeyEncryptionKey],
    active_key_id: str,
) -> int:
    """Re-encrypt all stored connection secrets in one transaction using the active key."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("secret rotation requires an idle connection")
    active_key = keys.get(active_key_id)
    if active_key is None:
        raise ValueError("active secret key is unavailable")
    rotated = 0
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT id, tenant_id, owner_id, dialect, secret_key_id,
                   secret_wrapped_key, secret_ciphertext
            FROM easyquery.connection_profiles
            WHERE secret_key_id IS NOT NULL AND secret_key_id <> %s
            FOR UPDATE
            """,
            (active_key_id,),
        ).fetchall()
        for row in rows:
            (
                profile_id,
                tenant_id,
                owner_id,
                dialect,
                old_key_id,
                wrapped_key,
                ciphertext,
            ) = row
            old_key = keys.get(old_key_id)
            if old_key is None:
                raise ValueError(f"required secret key is unavailable: {old_key_id}")
            context = SecretContext(tenant_id, owner_id, dialect, "database-connection")
            plaintext = old_key.decrypt(
                EncryptedSecret(old_key_id, wrapped_key, ciphertext), context
            )
            updated = active_key.encrypt(plaintext, context)
            conn.execute(
                """
                UPDATE easyquery.connection_profiles
                SET secret_key_id = %s, secret_wrapped_key = %s, secret_ciphertext = %s,
                    updated_at = now()
                WHERE id = %s AND secret_key_id = %s
                """,
                (
                    updated.key_id,
                    updated.wrapped_key,
                    updated.ciphertext,
                    profile_id,
                    old_key_id,
                ),
            )
            rotated += 1
    return rotated
