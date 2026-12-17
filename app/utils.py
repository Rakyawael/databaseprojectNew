"""
utils.py - small helpers.

Database rows contain UUID, Decimal and datetime values. JSON cannot store
those directly, so we turn them into strings. We keep money as a STRING
(e.g. "18500.00") instead of a float, so no precision is lost.
"""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID


def to_json_value(value):
    """Convert one database value into something JSON can hold."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def row_to_dict(row: dict | None) -> dict | None:
    """Convert a whole row (a dict from dict_row) into JSON-friendly values."""
    if row is None:
        return None
    return {key: to_json_value(value) for key, value in row.items()}
