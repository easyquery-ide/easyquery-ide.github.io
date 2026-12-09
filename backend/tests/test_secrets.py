import os
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from google.api_core.exceptions import GoogleAPICallError

from easyquery import secrets
from easyquery.secrets import (
    GoogleCloudKmsKeyEncryptionKey,
    LocalKeyEncryptionKey,
    SecretContext,
    SecretKeyProviderError,
)


class FakeKmsClient:
    def __init__(self) -> None:
        self._key = bytes(range(32))
        self.encrypt_requests: list[dict[str, object]] = []

    def encrypt(self, request: dict[str, object], *, timeout: float) -> SimpleNamespace:
        assert timeout == 10.0
        self.encrypt_requests.append(request)
        plaintext = request["plaintext"]
        aad = request["additional_authenticated_data"]
        if not isinstance(plaintext, bytes) or not isinstance(aad, bytes):
            raise TypeError("KMS request values must be bytes")
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, aad)
        return SimpleNamespace(ciphertext=nonce + ciphertext)

    def decrypt(self, request: dict[str, object], *, timeout: float) -> SimpleNamespace:
        assert timeout == 10.0
        ciphertext = request["ciphertext"]
        aad = request["additional_authenticated_data"]
        if not isinstance(ciphertext, bytes) or not isinstance(aad, bytes):
            raise TypeError("KMS request values must be bytes")
        nonce = ciphertext[:12]
        plaintext = AESGCM(self._key).decrypt(nonce, ciphertext[12:], aad)
        return SimpleNamespace(plaintext=plaintext)


@pytest.fixture
def context() -> SecretContext:
    return SecretContext(uuid4(), uuid4(), "postgres", "connection")


def test_secret_is_encrypted_and_bound_to_context(context: SecretContext) -> None:
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    secret = key.encrypt(b"database password", context)
    assert b"database password" not in secret.ciphertext
    assert key.decrypt(secret, context) == b"database password"
    for changed in (
        replace(context, tenant_id=uuid4()),
        replace(context, owner_id=uuid4()),
        replace(context, provider="bigquery"),
        replace(context, purpose="model"),
    ):
        with pytest.raises(InvalidTag):
            key.decrypt(secret, changed)


def test_tampering_and_wrong_key_fail(context: SecretContext) -> None:
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    secret = key.encrypt(b"secret", context)
    tampered = replace(
        secret, ciphertext=secret.ciphertext[:-1] + bytes([secret.ciphertext[-1] ^ 1])
    )
    with pytest.raises(InvalidTag):
        key.decrypt(tampered, context)
    with pytest.raises(InvalidTag):
        LocalKeyEncryptionKey("key-1", bytes(reversed(range(32)))).decrypt(secret, context)
    with pytest.raises(ValueError, match="different encryption key"):
        LocalKeyEncryptionKey("key-2", bytes(range(32))).decrypt(secret, context)


def test_encryption_rejects_empty_or_invalid_inputs(context: SecretContext) -> None:
    with pytest.raises(ValueError):
        LocalKeyEncryptionKey("key-1", b"short")
    key = LocalKeyEncryptionKey("key-1", bytes(range(32)))
    with pytest.raises(ValueError):
        key.encrypt(b"", context)
    with pytest.raises(ValueError):
        key.encrypt(b"secret", replace(context, purpose=""))


def test_google_cloud_kms_wraps_data_keys_and_binds_context(context: SecretContext) -> None:
    client = FakeKmsClient()
    key = GoogleCloudKmsKeyEncryptionKey(
        "kms-key-v1",
        "projects/test/locations/us/keyRings/easyquery/cryptoKeys/secrets",
        client,
    )
    secret = key.encrypt(b"database password", context)

    assert client.encrypt_requests[0]["name"] == (
        "projects/test/locations/us/keyRings/easyquery/cryptoKeys/secrets"
    )
    wrapped_plaintext = client.encrypt_requests[0]["plaintext"]
    assert isinstance(wrapped_plaintext, bytes)
    assert len(wrapped_plaintext) == 32
    assert wrapped_plaintext != b"database password"
    assert key.decrypt(secret, context) == b"database password"
    with pytest.raises(InvalidTag):
        key.decrypt(secret, replace(context, purpose="model"))


def test_google_cloud_kms_configuration_uses_adc_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeKmsClient()
    monkeypatch.setattr(secrets.kms_v1, "KeyManagementServiceClient", lambda: client)
    monkeypatch.setenv("EASYQUERY_SECRET_KEY_PROVIDER", "google-cloud-kms")
    monkeypatch.setenv(
        "EASYQUERY_KMS_KEY_IDS",
        '{"kms-key-v1":"projects/test/locations/us/keyRings/easyquery/cryptoKeys/secrets"}',
    )
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "kms-key-v1")
    secrets.configured_secret_keys.cache_clear()
    try:
        keys, active_key_id = secrets.configured_secret_keys()
        assert active_key_id == "kms-key-v1"
        assert keys["kms-key-v1"].key_id == "kms-key-v1"
    finally:
        secrets.configured_secret_keys.cache_clear()


def test_google_cloud_kms_failures_are_explicit(context: SecretContext) -> None:
    class UnavailableKmsClient(FakeKmsClient):
        def encrypt(self, request: dict[str, object], *, timeout: float) -> SimpleNamespace:
            assert request["name"] == (
                "projects/test/locations/us/keyRings/easyquery/cryptoKeys/secrets"
            )
            assert timeout == 10.0
            raise GoogleAPICallError("KMS unavailable")

    key = GoogleCloudKmsKeyEncryptionKey(
        "kms-key-v1",
        "projects/test/locations/us/keyRings/easyquery/cryptoKeys/secrets",
        UnavailableKmsClient(),
    )
    with pytest.raises(SecretKeyProviderError, match="Google Cloud KMS encrypt operation failed"):
        key.encrypt(b"database password", context)
