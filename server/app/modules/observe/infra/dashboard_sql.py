"""SQL pieces the observe dashboard aggregates with, on PostgreSQL and SQLite.

The dashboard reads metrics that steps keep in a JSON column and buckets rows
by time. Neither has one spelling on both databases, so each piece here
compiles to its own SQL per dialect, and reads a value the way the dashboard
read it in Python:

- ``json_int``: an integer metric. A JSON number, truncated toward zero, a
  string of digits, or a boolean as 1 or 0; anything else is NULL.
- ``json_float``: a JSON number; anything else is NULL.
- ``json_text``: a non-empty JSON string; anything else is NULL.
- ``json_is_array``: whether the key holds a JSON array.
- ``seconds_since``: whole seconds from a moment to a timestamp, never below 0.

Keys are fixed identifiers written into the SQL, never caller input.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import BigInteger, Boolean, Float, String, literal_column
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.functions import FunctionElement


def _key_literal(key: str) -> Any:
    if not key.isidentifier():
        raise ValueError(f"Not a metric key: {key!r}")
    return literal_column(f"'{key}'")


def _parts(element: FunctionElement[Any], compiler: Any, **kw: Any) -> tuple[str, str]:
    column, key = list(element.clauses)
    return compiler.process(column, **kw), str(key.name).strip("'")  # type: ignore[attr-defined]


class json_int(FunctionElement[int]):  # noqa: N801 - reads as a SQL function
    type = BigInteger()
    inherit_cache = True
    name = "json_int"

    def __init__(self, column: ColumnElement[Any], key: str) -> None:
        super().__init__(column, _key_literal(key))


class json_float(FunctionElement[float]):  # noqa: N801
    type = Float()
    inherit_cache = True
    name = "json_float"

    def __init__(self, column: ColumnElement[Any], key: str) -> None:
        super().__init__(column, _key_literal(key))


class json_text(FunctionElement[str]):  # noqa: N801
    type = String()
    inherit_cache = True
    name = "json_text"

    def __init__(self, column: ColumnElement[Any], key: str) -> None:
        super().__init__(column, _key_literal(key))


class json_is_array(FunctionElement[bool]):  # noqa: N801
    type = Boolean()
    inherit_cache = True
    name = "json_is_array"

    def __init__(self, column: ColumnElement[Any], key: str) -> None:
        super().__init__(column, _key_literal(key))


class seconds_since(FunctionElement[int]):  # noqa: N801
    """Whole seconds from ``start`` (seconds since the epoch) to ``column``."""

    type = BigInteger()
    inherit_cache = True
    name = "seconds_since"

    def __init__(self, column: ColumnElement[Any], start: ColumnElement[Any]) -> None:
        super().__init__(column, start)


# PostgreSQL: the columns are ``json``; ``->`` keeps the JSON value, ``->>``
# reads it as text, and json_typeof says what it is before anything is cast.


@compiles(json_int, "postgresql")
def _json_int_pg(element: json_int, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    value, text = f"({column} -> '{key}')", f"({column} ->> '{key}')"
    return (
        f"(CASE WHEN json_typeof({value}) = 'number' THEN trunc(CAST({text} AS DOUBLE PRECISION))::bigint"
        f" WHEN json_typeof({value}) = 'string' AND btrim({text}) ~ '^[0-9]+$'"
        f" THEN CAST(btrim({text}) AS BIGINT)"
        f" WHEN json_typeof({value}) = 'boolean' THEN (CASE WHEN {text} = 'true' THEN 1 ELSE 0 END) END)"
    )


@compiles(json_float, "postgresql")
def _json_float_pg(element: json_float, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    return (
        f"(CASE WHEN json_typeof({column} -> '{key}') = 'number'"
        f" THEN CAST({column} ->> '{key}' AS DOUBLE PRECISION) END)"
    )


@compiles(json_text, "postgresql")
def _json_text_pg(element: json_text, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    return f"(CASE WHEN json_typeof({column} -> '{key}') = 'string' THEN NULLIF({column} ->> '{key}', '') END)"


@compiles(json_is_array, "postgresql")
def _json_is_array_pg(element: json_is_array, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    return f"(json_typeof({column} -> '{key}') = 'array')"


@compiles(seconds_since, "postgresql")
def _seconds_since_pg(element: seconds_since, compiler: Any, **kw: Any) -> str:
    column, start = (compiler.process(clause, **kw) for clause in element.clauses)
    return f"GREATEST(0, floor(extract(epoch FROM {column}) - {start}))::bigint"


# SQLite: the columns hold JSON text; json_type names the value's kind.


@compiles(json_int, "sqlite")
def _json_int_sqlite(element: json_int, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    path = f"'$.{key}'"
    text = f"trim(json_extract({column}, {path}))"
    return (
        f"(CASE WHEN json_type({column}, {path}) IN ('integer', 'real')"
        f" THEN CAST(json_extract({column}, {path}) AS INTEGER)"
        f" WHEN json_type({column}, {path}) = 'text' AND {text} <> '' AND {text} NOT GLOB '*[^0-9]*'"
        f" THEN CAST({text} AS INTEGER)"
        f" WHEN json_type({column}, {path}) = 'true' THEN 1"
        f" WHEN json_type({column}, {path}) = 'false' THEN 0 END)"
    )


@compiles(json_float, "sqlite")
def _json_float_sqlite(element: json_float, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    path = f"'$.{key}'"
    return (
        f"(CASE WHEN json_type({column}, {path}) IN ('integer', 'real')"
        f" THEN CAST(json_extract({column}, {path}) AS REAL) END)"
    )


@compiles(json_text, "sqlite")
def _json_text_sqlite(element: json_text, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    path = f"'$.{key}'"
    return f"(CASE WHEN json_type({column}, {path}) = 'text' THEN NULLIF(json_extract({column}, {path}), '') END)"


@compiles(json_is_array, "sqlite")
def _json_is_array_sqlite(element: json_is_array, compiler: Any, **kw: Any) -> str:
    column, key = _parts(element, compiler, **kw)
    return f"(json_type({column}, '$.{key}') = 'array')"


@compiles(seconds_since, "sqlite")
def _seconds_since_sqlite(element: seconds_since, compiler: Any, **kw: Any) -> str:
    column, start = (compiler.process(clause, **kw) for clause in element.clauses)
    return f"MAX(0, CAST((julianday({column}) - 2440587.5) * 86400.0 - {start} AS INTEGER))"
