import json
import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag

from easyquery.bigquery_estimates import EstimateReceipt, issue_receipt, read_receipt, sql_digest
from easyquery.secrets import configured_secret_keys
from easyquery.tenancy import TenantContext


def test_receipt_is_bound_to_identity_and_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EASYQUERY_SECRET_KEYS", json.dumps({"test": bytes(range(32)).hex()}))
    monkeypatch.setenv("EASYQUERY_ACTIVE_SECRET_KEY_ID", "test")
    configured_secret_keys.cache_clear()
    context = TenantContext(uuid4(), uuid4())
    receipt = EstimateReceipt(
        uuid4(), datetime.now(UTC), sql_digest("SELECT 1"), 0, 100, int(time.time()) + 60
    )
    try:
        token = issue_receipt(context, receipt)
        assert read_receipt(context, token) == receipt
        with pytest.raises(InvalidTag):
            read_receipt(TenantContext(context.tenant_id, uuid4()), token)
        monkeypatch.setattr("easyquery.bigquery_estimates.time.time", lambda: receipt.expires_at)
        with pytest.raises(ValueError, match="expired"):
            read_receipt(context, token)
    finally:
        configured_secret_keys.cache_clear()
