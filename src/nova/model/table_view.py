"""Reversible column/row projection for homogeneous tool-result arrays.

This module never mutates its input. The caller decides whether the projected
JSON is small enough to replace the normal compact JSON representation.
"""
import json


MARKER = '__nova_lossless_table_v1__'
MIN_ROWS = 8
MAX_ROWS = 20_000
MAX_COLUMNS = 128
MIN_RESULT_CHARS = 2048
MAX_DEPTH = 64
SCALARS = (str, int, float, bool, type(None))


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':'))


def _canonical(value):
    return _encode_value(value, sort_keys=True)


def _encode_value(value, *, sort_keys=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':'), sort_keys=sort_keys)


def _contains_marker(value, depth=0):
    if depth > MAX_DEPTH:
        return True
    if isinstance(value, dict):
        return MARKER in value or any(_contains_marker(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return any(_contains_marker(v, depth + 1) for v in value)
    return False


def _table(value):
    if not MIN_ROWS <= len(value) <= MAX_ROWS or not all(isinstance(row, dict) for row in value):
        return value
    columns = set()
    for row in value:
        columns.update(row)
    if not 0 < len(columns) <= MAX_COLUMNS or not all(isinstance(k, str) for k in columns):
        return value
    columns = sorted(columns)
    if any(not isinstance(cell, SCALARS) for row in value for cell in row.values()):
        return value
    # Missing cells become null during decoding; canonical equality below
    # deliberately rejects that lossy case rather than adding a sentinel.
    return {MARKER: {'columns': columns,
                     'rows': [[row.get(column) for column in columns] for row in value]}}


def _convert(value, depth=0):
    if depth > MAX_DEPTH:
        return value
    if isinstance(value, dict):
        converted = {key: _convert(item, depth + 1) for key, item in value.items()}
        if all(new is old for new, old in zip(converted.values(), value.values())):
            return value
        return converted
    if isinstance(value, list):
        candidate = _table(value)
        if candidate is not value:
            return candidate
        converted = [_convert(item, depth + 1) for item in value]
        if all(new is old for new, old in zip(converted, value)):
            return value
        return converted
    return value


def _decode(value):
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {MARKER}:
        payload = value[MARKER]
        if not isinstance(payload, dict) or set(payload) != {'columns', 'rows'}:
            raise ValueError('Invalid table payload')
        columns, rows = payload['columns'], payload['rows']
        if (not isinstance(columns, list) or not columns
                or not all(isinstance(column, str) for column in columns)
                or len(set(columns)) != len(columns) or not isinstance(rows, list)):
            raise ValueError('Invalid table columns or rows')
        if any(not isinstance(row, list) or len(row) != len(columns) for row in rows):
            raise ValueError('Invalid table row')
        return [dict(zip(columns, row)) for row in rows]
    return {key: _decode(item) for key, item in value.items()}


def project_result(value):
    """Return a verified candidate, or the identical input when ineligible.

    JSON and recursion failures are handled by the policy caller, which already
    has a normal compact-JSON baseline. No partially converted value escapes.
    """
    if len(_encode(value)) < MIN_RESULT_CHARS or _contains_marker(value):
        return value
    candidate = _convert(value)
    if candidate is value or _canonical(_decode(candidate)) != _canonical(value):
        return value
    return candidate
