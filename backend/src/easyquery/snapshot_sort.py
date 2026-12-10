"""Sort captured result rows by column position without rerunning the source query."""

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Literal

_NUMERIC = re.compile(
    r"^(?:u?int|integer|smallint|bigint|tinyint|float|double|real|numeric|bignumeric|decimal|number)",
    re.IGNORECASE,
)


def sort_snapshot(
    schema: list[dict[str, str]],
    rows: list[list[object]],
    index: int,
    direction: Literal["asc", "desc"],
) -> list[list[object]]:
    if not 0 <= index < len(schema):
        raise ValueError("Sort column is outside the result schema")
    numeric = bool(_NUMERIC.match(schema[index]["type"]))
    present = [row for row in rows if row[index] is not None]
    nulls = [row for row in rows if row[index] is None]

    def key(row: list[object]) -> tuple[int, Decimal | str]:
        value = row[index]
        if numeric:
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                raise ValueError("Numeric result contains an invalid value")
            try:
                number = Decimal(str(value))
            except InvalidOperation:
                raise ValueError("Numeric result contains an invalid value") from None
            return (1, Decimal(0)) if number.is_nan() else (0, number)
        if isinstance(value, str):
            return (0, value)
        return (0, json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))

    present.sort(key=key, reverse=direction == "desc")
    return present + nulls
