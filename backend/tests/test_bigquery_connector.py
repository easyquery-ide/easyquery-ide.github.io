import json
from decimal import Decimal
from unittest.mock import MagicMock, Mock

import pytest
from google.cloud import bigquery

from easyquery.connectors.bigquery import BigQueryConnector, service_account_credentials


@pytest.mark.parametrize(
    "data",
    [
        {"type": "service_account", "token_uri": "http://127.0.0.1/token"},
        {
            "type": "service_account",
            "token_uri": "https://oauth2.googleapis.com/token",
            "universe_domain": "attacker.invalid",
        },
        {"type": "authorized_user", "token_uri": "https://oauth2.googleapis.com/token"},
    ],
)
def test_credentials_reject_non_google_token_endpoints(data: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        service_account_credentials(json.dumps(data))


def test_dry_run_keeps_unknown_estimates_distinct_from_zero() -> None:
    connector = BigQueryConnector.__new__(BigQueryConnector)
    connector.client = Mock()
    connector.client.query.return_value.total_bytes_processed = None
    assert connector.estimate("SELECT 1") is None
    config = connector.client.query.call_args.kwargs["job_config"]
    assert config.dry_run and not config.use_query_cache and not config.use_legacy_sql
    connector.client.query.return_value.total_bytes_processed = -1
    with pytest.raises(ValueError):
        connector.estimate("SELECT 1")


def test_execution_requires_cap_and_uses_stable_job_id() -> None:
    connector = BigQueryConnector.__new__(BigQueryConnector)
    connector.client = Mock()
    with pytest.raises(ValueError):
        connector.submit("SELECT 1", job_id="job-1", max_bytes_billed=0, timeout_seconds=30)
    connector.client.query.assert_not_called()
    connector.submit("SELECT 1", job_id="job-1", max_bytes_billed=1048576, timeout_seconds=30)
    kwargs = connector.client.query.call_args.kwargs
    assert kwargs["job_id"] == "job-1"
    assert kwargs["job_retry"] is None
    assert kwargs["job_config"].maximum_bytes_billed == 1048576
    assert int(kwargs["job_config"].job_timeout_ms) == 30000


def test_results_preserve_exact_values_and_fetch_in_pages() -> None:
    connector = BigQueryConnector.__new__(BigQueryConnector)
    job = Mock()
    rows = MagicMock()
    rows.schema = [
        bigquery.SchemaField("number", "INTEGER"),
        bigquery.SchemaField("amount", "NUMERIC"),
        bigquery.SchemaField("nested", "RECORD"),
    ]
    nested = bigquery.table.Row((Decimal("1.234"),), {"amount": 0})
    row = bigquery.table.Row(
        (9007199254740992, Decimal("123.456"), {"items": [nested]}),
        {"number": 0, "amount": 1, "nested": 2},
    )
    rows.__iter__.return_value = iter([row])
    job.result.return_value = rows
    schema, values = connector.results(job, 30)
    assert schema == [
        {"name": "number", "type": "INTEGER"},
        {"name": "amount", "type": "NUMERIC"},
        {"name": "nested", "type": "RECORD"},
    ]
    assert list(values) == [["9007199254740992", "123.456", {"items": [{"amount": "1.234"}]}]]
    kwargs = job.result.call_args.kwargs
    assert kwargs["timeout"] == 30 and kwargs["page_size"] == 100
    assert kwargs["job_retry"] is None
