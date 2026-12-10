"""Tests for bounded and allowlisted catalog browsing."""

from unittest.mock import Mock

import pytest
from google.cloud.bigquery import SchemaField

from easyquery.catalog import bigquery_catalog


def _page(items: list[object], next_token: str | None = None) -> Mock:
    iterator = Mock()
    iterator.pages = iter([items])
    iterator.next_page_token = next_token
    return iterator


def test_bigquery_catalog_filters_pages_and_checks_paths() -> None:
    client = Mock()
    client.list_datasets.return_value = _page(
        [Mock(dataset_id="allowed"), Mock(dataset_id="private")], "provider-token"
    )
    root = bigquery_catalog(client, "project", ["allowed"], [], None, 2)
    assert [item["name"] for item in root["nodes"]] == ["allowed"]
    assert root["next_page_token"] == "provider-token"
    client.list_tables.return_value = _page(
        [
            Mock(table_id="orders", table_type="TABLE"),
            Mock(table_id="pg_catalog", table_type="TABLE"),
        ]
    )
    tables = bigquery_catalog(client, "project", ["allowed"], ["allowed"], None, 2)
    assert [item["name"] for item in tables["nodes"]] == ["orders"]
    client.get_table.return_value.schema = [
        SchemaField("id", "INTEGER", mode="REQUIRED"),
        SchemaField("price", "NUMERIC"),
    ]
    first = bigquery_catalog(client, "project", ["allowed"], ["allowed", "orders"], None, 1)
    second = bigquery_catalog(client, "project", ["allowed"], ["allowed", "orders"], "1", 1)
    assert first["nodes"][0]["nullable"] is False
    assert first["next_page_token"] == "1"
    assert second["nodes"][0]["type"] == "NUMERIC"
    assert second["next_page_token"] is None
    with pytest.raises(ValueError):
        bigquery_catalog(client, "project", ["allowed"], ["private"], None, 10)
    with pytest.raises(ValueError):
        bigquery_catalog(client, "project", ["allowed"], ["allowed", "x.y"], None, 10)
    with pytest.raises(ValueError):
        bigquery_catalog(client, "project", ["allowed"], ["allowed", "orders"], "bad", 10)
