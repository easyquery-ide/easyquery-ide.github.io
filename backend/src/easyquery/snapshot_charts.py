"""Aggregate charts over an already-authorized captured result, without running source SQL."""

import json
from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal, TypedDict

MAX_GROUPS = 100
MAX_PRECISION = 4096


class ChartPoint(TypedDict):
    category: object
    value: str | None
    rows: int


def chart_snapshot(
    schema: list[dict[str, str]],
    rows: list[list[object]],
    group_index: int,
    aggregation: Literal["count", "sum"],
    value_index: int | None,
) -> list[ChartPoint]:
    if not 0 <= group_index < len(schema):
        raise ValueError("Group column is outside the result schema")
    if aggregation == "sum" and (value_index is None or not 0 <= value_index < len(schema)):
        raise ValueError("Select a value column for sum")
    if aggregation == "count" and value_index is not None:
        raise ValueError("Count does not take a value column")

    groups: dict[str, tuple[object, list[Decimal]]] = {}
    counts: dict[str, int] = {}
    greatest_adjusted = 0
    least_exponent = 0
    for row in rows:
        category = row[group_index]
        key = json.dumps(category, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if key not in groups:
            if len(groups) >= MAX_GROUPS:
                raise ValueError(f"Chart supports at most {MAX_GROUPS} distinct groups")
            groups[key] = (category, [])
            counts[key] = 0
        counts[key] += 1
        if aggregation == "sum" and value_index is not None and row[value_index] is not None:
            raw = row[value_index]
            if (
                isinstance(raw, bool)
                or not isinstance(raw, (int, float, str))
                or len(str(raw)) > 4096
            ):
                raise ValueError("Sum requires finite numeric values")
            try:
                number = Decimal(str(raw))
            except InvalidOperation:
                raise ValueError("Sum requires finite numeric values") from None
            if not number.is_finite() or abs(number.adjusted()) > MAX_PRECISION:
                raise ValueError("Sum requires finite numeric values within the supported range")
            exponent = number.as_tuple().exponent
            if not isinstance(exponent, int):
                raise ValueError("Sum requires finite numeric values")
            greatest_adjusted = max(greatest_adjusted, number.adjusted())
            least_exponent = min(least_exponent, exponent)
            groups[key][1].append(number)

    precision = greatest_adjusted - least_exponent + len(str(len(rows))) + 2
    if precision > MAX_PRECISION:
        raise ValueError("Sum exceeds the supported exact numeric precision")
    with localcontext() as context:
        context.prec = max(28, precision)
        return [
            {
                "category": category,
                "value": str(counts[key])
                if aggregation == "count"
                else str(sum(values, Decimal(0)))
                if values
                else None,
                "rows": counts[key],
            }
            for key, (category, values) in groups.items()
        ]
