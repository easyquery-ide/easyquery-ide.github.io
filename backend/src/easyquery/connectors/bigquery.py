"""BigQuery dry-run estimates and explicitly capped query submissions."""

import json
from collections.abc import Iterator, Mapping

from google.api_core.retry import Retry
from google.cloud import bigquery
from google.oauth2 import service_account

from easyquery.connectors.values import json_value

_TOKEN_URI = "https://oauth2.googleapis.com/token"


def service_account_credentials(secret: str) -> service_account.Credentials:
    """Load a service-account key without allowing credential-directed egress."""
    data = json.loads(secret)
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise ValueError("BigQuery requires a service-account JSON document")
    if (
        data.get("token_uri") != _TOKEN_URI
        or data.get("universe_domain", "googleapis.com") != "googleapis.com"
    ):
        raise ValueError("BigQuery credentials must use Google's standard token endpoint")
    return service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call,no-any-return]
        data, scopes=["https://www.googleapis.com/auth/bigquery"]
    )


class BigQueryConnector:
    """A provider primitive; authorization and cost confirmation belong to the caller."""

    def __init__(
        self,
        billing_project: str,
        location: str,
        credentials: service_account.Credentials,
    ) -> None:
        if not billing_project or not location:
            raise ValueError("BigQuery billing project and location are required")
        self.client = bigquery.Client(
            project=billing_project, location=location, credentials=credentials
        )

    def estimate(self, sql: str) -> int | None:
        job = self.client.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                dry_run=True, use_query_cache=False, use_legacy_sql=False
            ),
            retry=Retry(deadline=30),
            timeout=30,
            job_retry=None,
        )
        estimate = job.total_bytes_processed
        if estimate is None:
            return estimate
        if type(estimate) is int and estimate >= 0:
            return estimate
        raise ValueError("BigQuery returned an invalid scan estimate")

    def submit(
        self, sql: str, *, job_id: str, max_bytes_billed: int, timeout_seconds: int
    ) -> bigquery.QueryJob:
        if (
            not job_id
            or type(max_bytes_billed) is not int
            or max_bytes_billed < 1
            or type(timeout_seconds) is not int
            or not 1 <= timeout_seconds <= 300
        ):
            raise ValueError("BigQuery job ID, positive billing cap and valid timeout are required")
        config = bigquery.QueryJobConfig(
            maximum_bytes_billed=max_bytes_billed,
            use_query_cache=False,
            use_legacy_sql=False,
            job_timeout_ms=timeout_seconds * 1000,
        )
        return self.client.query(
            sql,
            job_config=config,
            job_id=job_id,
            job_retry=None,
            retry=Retry(deadline=30),
            timeout=30,
        )

    def results(
        self, job: bigquery.QueryJob, timeout_seconds: int
    ) -> tuple[list[dict[str, str]], Iterator[list[object]]]:
        if not 1 <= timeout_seconds <= 300:
            raise ValueError("BigQuery result timeout must be between 1 and 300 seconds")
        rows = job.result(
            timeout=timeout_seconds,
            page_size=100,
            retry=Retry(deadline=timeout_seconds),
            job_retry=None,
        )
        if rows.schema is None:
            raise ValueError("BigQuery did not return a result schema")
        schema = [{"name": field.name, "type": field.field_type} for field in rows.schema]
        return schema, ([_bigquery_value(row[index]) for index in range(len(row))] for row in rows)

    def close(self) -> None:
        self.client.close()  # type: ignore[no-untyped-call]


def _bigquery_value(value: object) -> object:
    if isinstance(value, bigquery.table.Row):
        return {key: _bigquery_value(item) for key, item in value.items()}
    if isinstance(value, Mapping):
        return {str(key): _bigquery_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_bigquery_value(item) for item in value]
    return json_value(value)
