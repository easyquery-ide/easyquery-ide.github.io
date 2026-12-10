import pytest

from easyquery.snapshot_sort import sort_snapshot


def test_sort_uses_column_position_and_exact_numeric_values() -> None:
    schema = [{"name": "same", "type": "text"}, {"name": "same", "type": "numeric"}]
    rows = [
        ["a", "12345678901234567890.2"],
        ["b", None],
        ["c", "12345678901234567890.1"],
        ["d", "12345678901234567890.2"],
    ]
    assert [row[0] for row in sort_snapshot(schema, rows, 1, "asc")] == ["c", "a", "d", "b"]
    assert [row[0] for row in sort_snapshot(schema, rows, 1, "desc")] == ["a", "d", "c", "b"]
    assert rows[0][0] == "a"


def test_sort_handles_special_numeric_values_and_invalid_columns() -> None:
    schema = [{"name": "n", "type": "float8"}]
    rows = [[None], ["NaN"], ["Infinity"], ["-Infinity"], ["0"]]
    assert [row[0] for row in sort_snapshot(schema, rows, 0, "asc")] == [
        "-Infinity",
        "0",
        "Infinity",
        "NaN",
        None,
    ]
    with pytest.raises(ValueError, match="outside"):
        sort_snapshot(schema, rows, 1, "asc")
    with pytest.raises(ValueError, match="invalid value"):
        sort_snapshot(schema, [["not numeric"]], 0, "asc")
