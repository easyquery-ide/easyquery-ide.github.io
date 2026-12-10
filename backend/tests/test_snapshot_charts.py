from decimal import Decimal

import pytest

from easyquery.snapshot_charts import chart_snapshot


def test_chart_preserves_column_positions_nulls_and_exact_sums() -> None:
    schema = [{"name": "duplicate", "type": "STRING"}, {"name": "duplicate", "type": "NUMERIC"}]
    rows = [
        ["a", "123456789012345678901234567890.001"],
        ["a", "0.002"],
        [None, None],
    ]
    points = chart_snapshot(schema, rows, 0, "sum", 1)
    assert points == [
        {"category": "a", "value": "123456789012345678901234567890.003", "rows": 2},
        {"category": None, "value": None, "rows": 1},
    ]
    assert Decimal(points[0]["value"] or "0") == Decimal("123456789012345678901234567890.003")
    assert chart_snapshot(schema, rows, 0, "count", None)[1]["value"] == "1"


def test_chart_rejects_bad_columns_values_and_unbounded_groups() -> None:
    schema = [{"name": "a", "type": "STRING"}, {"name": "b", "type": "NUMERIC"}]
    with pytest.raises(ValueError, match="Group column"):
        chart_snapshot(schema, [["a", 1]], 2, "count", None)
    with pytest.raises(ValueError, match="value column"):
        chart_snapshot(schema, [["a", 1]], 0, "sum", None)
    with pytest.raises(ValueError, match="finite numeric"):
        chart_snapshot(schema, [["a", "NaN"]], 0, "sum", 1)
    with pytest.raises(ValueError, match="finite numeric"):
        chart_snapshot(schema, [["a", True]], 0, "sum", 1)
    with pytest.raises(ValueError, match="100 distinct groups"):
        chart_snapshot(schema, [[str(n), 1] for n in range(101)], 0, "count", None)
    with pytest.raises(ValueError, match="precision"):
        chart_snapshot(schema, [["a", "1e3000"], ["a", "1e-3000"]], 0, "sum", 1)
