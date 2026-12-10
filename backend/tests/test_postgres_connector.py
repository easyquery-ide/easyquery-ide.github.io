from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from easyquery.connectors import postgres


def test_source_connects_only_to_resolved_approved_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addresses = ["192.0.2.10", "192.0.2.11"]
    monkeypatch.setattr(postgres, "approved_addresses", lambda *args: addresses)
    calls: list[dict[str, object]] = []
    connection = object()

    def connect(**kwargs: object) -> object:
        calls.append(kwargs)
        if len(calls) == 1:
            raise psycopg.OperationalError("unavailable")
        return connection

    monkeypatch.setattr(postgres.psycopg, "connect", connect)
    result = postgres.connect_postgres(
        host="db.example",
        port=5432,
        database="analytics",
        username="readonly",
        password="secret",
        timeout_seconds=30,
        endpoints="db.example:5432",
        cidrs="192.0.2.0/24",
    )

    assert result is connection
    assert [call["hostaddr"] for call in calls] == addresses
    assert all(call["host"] == "db.example" for call in calls)
    assert all(call["sslmode"] == "verify-full" for call in calls)
    assert all(call["options"] == "-c default_transaction_read_only=on" for call in calls)


def test_source_connection_errors_do_not_include_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(postgres, "approved_addresses", lambda *args: ["192.0.2.10"])

    def connect(**kwargs: object) -> object:
        raise psycopg.OperationalError("secret-password was rejected")

    monkeypatch.setattr(postgres.psycopg, "connect", connect)
    with pytest.raises(postgres.SourceConnectionError) as error:
        postgres.connect_postgres(
            host="db.example",
            port=5432,
            database="analytics",
            username="readonly",
            password="secret-password",
            timeout_seconds=30,
            endpoints="db.example:5432",
            cidrs="192.0.2.0/24",
        )
    assert "secret-password" not in str(error.value)


def test_result_values_preserve_precision_and_encode_binary_types() -> None:
    value = {
        "amount": Decimal("12345678901234567890.123"),
        "date": date(2026, 12, 9),
        "timestamp": datetime(2026, 12, 9, tzinfo=UTC),
        "bytes": b"\x00\xff",
        "nested": [uuid4()],
    }

    converted = postgres._json_value(value)
    assert converted["amount"] == "12345678901234567890.123"
    assert converted["date"] == "2026-12-09"
    assert converted["timestamp"] == "2026-12-09T00:00:00+00:00"
    assert converted["bytes"] == "AP8="
    assert isinstance(converted["nested"][0], str)


def test_large_integers_remain_exact_in_json_consumers() -> None:
    assert postgres._json_value(9_007_199_254_740_991) == 9_007_199_254_740_991
    assert postgres._json_value(9_007_199_254_740_992) == "9007199254740992"
    assert postgres._json_value(-9_007_199_254_740_992) == "-9007199254740992"
    assert postgres._json_value(True) is True
