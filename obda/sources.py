"""Virtual data sources: query-time access to the live physical source.

The VirtualSource protocol is the single seam between the ontology query
pipeline and physical storage. Implementations must:
- return rows already normalized via normalize_row (json_safe-equivalent),
- order rows by the requested key fields (determinism for validation),
- quote identifiers and bind parameters (never string-format values).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol, Tuple

if TYPE_CHECKING:
    from .predicates import CompiledPredicate

from .registry import SourceConnection


def _quote_ident(name: str) -> str:
    """Quote a PostgreSQL identifier (same semantics as the main app)."""
    return '"' + str(name).replace('"', '""') + '"'


def normalize_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """json_safe-equivalent normalization (independent of the Streamlit app).

    pandas Timestamp / datetime -> isoformat; numpy scalars -> .item();
    NaN -> None; plain scalars pass through; everything else -> str().
    """
    clean: Dict[str, Any] = {}
    for key, value in row.items():
        if value is None:
            clean[str(key)] = None
            continue
        try:
            is_nan = value != value  # NaN is the only value != itself
        except (TypeError, ValueError):
            is_nan = False
        if is_nan:
            clean[str(key)] = None
            continue
        if hasattr(value, "item"):
            try:
                value = value.item()
            except Exception:
                pass
        if isinstance(value, (datetime,)):
            clean[str(key)] = value.isoformat()
        elif isinstance(value, (str, int, float, bool)):
            clean[str(key)] = value
        else:
            clean[str(key)] = str(value)
    return clean


@dataclass
class TableSchema:
    columns: Dict[str, str] = field(default_factory=dict)  # name -> kind


@dataclass
class FetchResult:
    rows: List[Dict[str, Any]]
    fetched_at: str
    pushed_sql: Optional[str] = None
    row_count_fetched: int = 0


class VirtualSource(Protocol):
    source_id: str
    source_kind: str

    def table_schema(self, table: str) -> TableSchema: ...
    def fetch_rows(self, table: str, *,
                   pushed: Optional["CompiledPredicate"] = None,
                   limit: Optional[int] = None) -> FetchResult: ...
    def fetch_row_by_key(self, table: str, key_fields: List[str],
                         key_value: str) -> Optional[Dict[str, Any]]: ...
    def fetch_key_columns(self, table: str, key_fields: List[str]) -> List[str]: ...
    def fetch_join_pairs(self, source_table: str, target_table: str,
                         join_keys: List[Dict[str, str]]) -> List[Tuple[str, str]]: ...
    def health_check(self) -> Dict[str, Any]: ...
    def structure_fingerprint(self) -> str: ...


def _now_iso() -> str:
    return datetime.now().isoformat()


# ---------------------------------------------------------------------------
# PostgreSQL virtual source
# ---------------------------------------------------------------------------
_PG_TEXT_KINDS = {"character varying", "varchar", "text", "char", "character", "name", "citext"}
_PG_INT_KINDS = {"smallint", "integer", "bigint", "int2", "int4", "int8", "serial", "bigserial"}
_PG_FLOAT_KINDS = {"numeric", "decimal", "real", "double precision", "float4", "float8", "money"}


def _pg_kind(data_type: str) -> str:
    dt = str(data_type or "").lower()
    if dt in _PG_TEXT_KINDS:
        return "text"
    if dt in _PG_INT_KINDS:
        return "integer"
    if dt in _PG_FLOAT_KINDS:
        return "float"
    if dt == "boolean":
        return "boolean"
    if dt in {"date", "timestamp without time zone", "timestamp with time zone", "timestamptz"}:
        return "date"
    return "other"


pg_kind = _pg_kind  # public alias for the modeling metadata layer


class PostgresVirtualSource:
    """Query-time access to a live PostgreSQL source via SQLAlchemy."""

    def __init__(self, source_id: str, connection: SourceConnection,
                 engine_factory=None) -> None:
        self.source_id = source_id
        self.source_kind = "postgresql"
        self.connection = connection
        self._engine = None
        self._engine_factory = engine_factory  # injectable for tests
        self._schema_cache: Dict[str, TableSchema] = {}

    def _get_engine(self):
        if self._engine is None:
            if self._engine_factory is not None:
                self._engine = self._engine_factory(self.connection)
            else:
                from sqlalchemy import create_engine
                self._engine = create_engine(
                    "postgresql+psycopg2://{user}:{password}@{host}:{port}/{database}".format(
                        user=self.connection.user,
                        password=self.connection.password,
                        host=self.connection.host,
                        port=self.connection.port,
                        database=self.connection.database,
                    ),
                    pool_pre_ping=True,
                )
        return self._engine

    def _qualified(self, table: str) -> str:
        schema = self.connection.schema or "public"
        return f"{_quote_ident(schema)}.{_quote_ident(table)}"

    def table_schema(self, table: str) -> TableSchema:
        if table in self._schema_cache:
            return self._schema_cache[table]
        from sqlalchemy import text
        sql = text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = :schema AND table_name = :table "
            "ORDER BY ordinal_position"
        )
        with self._get_engine().connect() as conn:
            rows = conn.execute(sql, {"schema": self.connection.schema, "table": table}).fetchall()
        schema = TableSchema(columns={str(r[0]): _pg_kind(r[1]) for r in rows})
        self._schema_cache[table] = schema
        return schema

    def fetch_rows(self, table: str, *,
                   pushed: Optional["CompiledPredicate"] = None,
                   limit: Optional[int] = None) -> FetchResult:
        from sqlalchemy import text
        order_cols = pushed.order_fields if pushed is not None else []
        sql_text = f"SELECT * FROM {self._qualified(table)}"
        params: Dict[str, Any] = {}
        if pushed is not None and pushed.where_sql:
            sql_text += " WHERE " + pushed.where_sql
            params.update(pushed.params)
        if order_cols:
            order_expr = ", ".join(_quote_ident(c) for c in order_cols)
            sql_text += " ORDER BY " + order_expr
        if limit is not None:
            sql_text += " LIMIT " + str(int(limit))
        with self._get_engine().connect() as conn:
            raw_rows = conn.execute(text(sql_text), params).mappings().all()
        rows = [normalize_row(dict(r)) for r in raw_rows]
        return FetchResult(
            rows=rows, fetched_at=_now_iso(),
            pushed_sql=(pushed.where_sql if pushed is not None else None),
            row_count_fetched=len(rows),
        )

    def fetch_row_by_key(self, table: str, key_fields: List[str],
                         key_value: str) -> Optional[Dict[str, Any]]:
        from sqlalchemy import text
        if len(key_fields) != 1:
            # composite keys: fall back to filtered scan
            from .predicates import CompiledPredicate  # local import avoids cycle
            pushed = CompiledPredicate(
                where_sql="", params={}, order_fields=list(key_fields))
            result = self.fetch_rows(table, pushed=pushed)
            for row in result.rows:
                if all(str(row.get(k)) == str(key_value) for k in key_fields):
                    return row
            return None
        col = _quote_ident(key_fields[0])
        sql_text = f"SELECT * FROM {self._qualified(table)} WHERE {col}::text = :pk LIMIT 1"
        with self._get_engine().connect() as conn:
            raw = conn.execute(text(sql_text), {"pk": str(key_value)}).mappings().first()
        return normalize_row(dict(raw)) if raw is not None else None

    def fetch_key_columns(self, table: str, key_fields: List[str]) -> List[str]:
        from sqlalchemy import text
        cols = ", ".join(_quote_ident(c) for c in key_fields)
        sql_text = f"SELECT {cols} FROM {self._qualified(table)}"
        order_expr = ", ".join(_quote_ident(c) for c in key_fields)
        sql_text += " ORDER BY " + order_expr
        with self._get_engine().connect() as conn:
            raw_rows = conn.execute(text(sql_text)).fetchall()
        return [str(r[0]) for r in raw_rows]

    def fetch_join_pairs(self, source_table: str, target_table: str,
                         join_keys: List[Dict[str, str]]) -> List[Tuple[str, str]]:
        from sqlalchemy import text
        if not join_keys:
            return []
        # join_keys entries carry source_field/target_field plus pk columns
        # provided by the caller as source_pk/target_pk.
        first = join_keys[0]
        source_pk = str(first.get("source_pk") or "")
        target_pk = str(first.get("target_pk") or "")
        source_field = str(first.get("source_field") or "")
        target_field = str(first.get("target_field") or "")
        if not (source_pk and target_pk and source_field and target_field):
            return []
        s = _quote_ident(source_table)
        t = _quote_ident(target_table)
        sql_text = (
            f"SELECT DISTINCT src.{_quote_ident(source_pk)} AS src, "
            f"tgt.{_quote_ident(target_pk)} AS tgt "
            f"FROM {self._qualified(source_table)} src "
            f"JOIN {self._qualified(target_table)} tgt "
            f"ON src.{_quote_ident(source_field)} = tgt.{_quote_ident(target_field)} "
            f"ORDER BY src, tgt"
        )
        with self._get_engine().connect() as conn:
            raw_rows = conn.execute(text(sql_text)).fetchall()
        return [(str(r[0]), str(r[1])) for r in raw_rows]

    def health_check(self) -> Dict[str, Any]:
        from sqlalchemy import text
        try:
            with self._get_engine().connect() as conn:
                version = conn.execute(text("SELECT version()")).scalar()
            return {"ok": True, "detail": str(version)[:200], "checked_at": _now_iso()}
        except Exception as exc:
            return {"ok": False, "detail": str(exc)[:300], "checked_at": _now_iso()}

    def structure_fingerprint(self) -> str:
        payload = {"source_id": self.source_id, "kind": "postgresql",
                   "database": self.connection.database,
                   "schema": self.connection.schema}
        return "sha256:" + hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# File virtual source (registered disk path only; uploader bytes are not virtualizable)
# ---------------------------------------------------------------------------
class FileVirtualSource:
    """Re-reads a registered CSV/Excel path at query time."""

    def __init__(self, source_id: str, file_path: str) -> None:
        self.source_id = source_id
        self.source_kind = "file"
        self.file_path = file_path
        self._schema_cache: Dict[str, TableSchema] = {}

    def _read_table(self, table: str) -> List[Dict[str, Any]]:
        import pandas as pd
        path = self.file_path
        if str(table) and table != os.path.splitext(os.path.basename(path))[0]:
            raise ValueError(f"文件源只包含单一表：{os.path.basename(path)}")
        if path.lower().endswith(".csv"):
            df = pd.read_csv(path)
        elif path.lower().endswith((".xlsx", ".xls")):
            df = pd.read_excel(path)
        else:
            raise ValueError(f"不支持的文件类型：{path}")
        return [normalize_row(dict(r.items())) for r in df.to_dict(orient="records")]

    def table_schema(self, table: str) -> TableSchema:
        if table in self._schema_cache:
            return self._schema_cache[table]
        import pandas as pd
        if self.file_path.lower().endswith(".csv"):
            df = pd.read_csv(self.file_path, nrows=0)
        else:
            df = pd.read_excel(self.file_path, nrows=0)
        kind_map = {"object": "text", "int64": "integer", "int32": "integer",
                    "float64": "float", "float32": "float", "bool": "boolean"}
        schema = TableSchema(columns={
            str(c): kind_map.get(str(df[c].dtype), "other") for c in df.columns})
        self._schema_cache[table] = schema
        return schema

    def fetch_rows(self, table: str, *,
                   pushed: Optional["CompiledPredicate"] = None,
                   limit: Optional[int] = None) -> FetchResult:
        rows = self._read_table(table)
        if pushed is not None and pushed.row_filter is not None:
            rows = [r for r in rows if pushed.row_filter(r)]
        if pushed is not None and pushed.order_fields:
            rows = sorted(rows, key=lambda r: tuple(str(r.get(c) or "") for c in pushed.order_fields))
        if limit is not None:
            rows = rows[: int(limit)]
        return FetchResult(rows=rows, fetched_at=_now_iso(),
                           row_count_fetched=len(rows))

    def fetch_row_by_key(self, table: str, key_fields: List[str],
                         key_value: str) -> Optional[Dict[str, Any]]:
        for row in self._read_table(table):
            if all(str(row.get(k)) == str(key_value) for k in key_fields):
                return row
        return None

    def fetch_key_columns(self, table: str, key_fields: List[str]) -> List[str]:
        rows = self._read_table(table)
        rows = sorted(rows, key=lambda r: tuple(str(r.get(c) or "") for c in key_fields))
        return [str(r.get(key_fields[0])) for r in rows]

    def fetch_join_pairs(self, source_table: str, target_table: str,
                         join_keys: List[Dict[str, str]]) -> List[Tuple[str, str]]:
        if not join_keys:
            return []
        first = join_keys[0]
        source_pk = str(first.get("source_pk") or "")
        target_pk = str(first.get("target_pk") or "")
        source_field = str(first.get("source_field") or "")
        target_field = str(first.get("target_field") or "")
        if not (source_pk and target_pk and source_field and target_field):
            return []
        src_rows = self._read_table(source_table)
        tgt_rows = self._read_table(target_table)
        tgt_index = {}
        for row in tgt_rows:
            tgt_index.setdefault(str(row.get(target_field)), []).append(row)
        pairs = set()
        for row in src_rows:
            fk = row.get(source_field)
            if fk is None:
                continue
            for tgt in tgt_index.get(str(fk), []):
                pairs.add((str(row.get(source_pk)), str(tgt.get(target_pk))))
        return sorted(pairs)

    def health_check(self) -> Dict[str, Any]:
        ok = os.path.isfile(self.file_path)
        return {"ok": ok,
                "detail": self.file_path if ok else f"文件不存在：{self.file_path}",
                "checked_at": _now_iso()}

    def structure_fingerprint(self) -> str:
        payload = {"source_id": self.source_id, "kind": "file",
                   "path": self.file_path}
        if os.path.isfile(self.file_path):
            payload["size"] = os.path.getsize(self.file_path)
        return "sha256:" + hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# LocalFrameSource: in-memory rows, for tests and file-backed sessions
# ---------------------------------------------------------------------------
class LocalFrameSource:
    """In-memory row-dict source implementing the VirtualSource protocol.

    Used by the equivalence test suite and as the seam for any source that
    already lives in memory. Mutation between execute and validate is the
    source-drift scenario the fail-closed validation must catch.
    """

    def __init__(self, source_id: str, tables: Dict[str, List[Dict[str, Any]]],
                 source_kind: str = "local") -> None:
        self.source_id = source_id
        self.source_kind = source_kind
        self._tables: Dict[str, List[Dict[str, Any]]] = {
            str(t): [normalize_row(dict(r)) for r in rows]
            for t, rows in tables.items()
        }

    # test seam: mutate the live source
    def mutate(self, table: str, rows: List[Dict[str, Any]]) -> None:
        self._tables[str(table)] = [normalize_row(dict(r)) for r in rows]

    def table_schema(self, table: str) -> TableSchema:
        rows = self._tables.get(str(table)) or []
        columns: Dict[str, str] = {}
        for row in (rows or [{}]):
            for key, value in row.items():
                if key not in columns:
                    if isinstance(value, bool):
                        columns[key] = "boolean"
                    elif isinstance(value, int):
                        columns[key] = "integer"
                    elif isinstance(value, float):
                        columns[key] = "float"
                    else:
                        columns[key] = "text"
        return TableSchema(columns=columns)

    def _sorted_rows(self, table: str, order_fields: List[str]) -> List[Dict[str, Any]]:
        rows = [dict(r) for r in self._tables.get(str(table)) or []]
        if order_fields:
            rows = sorted(rows, key=lambda r: tuple(str(r.get(c) or "") for c in order_fields))
        return rows

    def fetch_rows(self, table: str, *,
                   pushed: Optional["CompiledPredicate"] = None,
                   limit: Optional[int] = None) -> FetchResult:
        order_fields = pushed.order_fields if pushed is not None else []
        rows = self._sorted_rows(table, order_fields)
        if pushed is not None and pushed.row_filter is not None:
            rows = [r for r in rows if pushed.row_filter(r)]
        if limit is not None:
            rows = rows[: int(limit)]
        return FetchResult(rows=rows, fetched_at=_now_iso(),
                           row_count_fetched=len(rows))

    def fetch_row_by_key(self, table: str, key_fields: List[str],
                         key_value: str) -> Optional[Dict[str, Any]]:
        for row in self._sorted_rows(table, list(key_fields)):
            if all(str(row.get(k)) == str(key_value) for k in key_fields):
                return dict(row)
        return None

    def fetch_key_columns(self, table: str, key_fields: List[str]) -> List[str]:
        rows = self._sorted_rows(table, list(key_fields))
        return [str(r.get(key_fields[0])) for r in rows]

    def fetch_join_pairs(self, source_table: str, target_table: str,
                         join_keys: List[Dict[str, str]]) -> List[Tuple[str, str]]:
        if not join_keys:
            return []
        first = join_keys[0]
        source_pk = str(first.get("source_pk") or "")
        target_pk = str(first.get("target_pk") or "")
        source_field = str(first.get("source_field") or "")
        target_field = str(first.get("target_field") or "")
        if not (source_pk and target_pk and source_field and target_field):
            return []
        src_rows = self._sorted_rows(source_table, [source_pk])
        tgt_rows = self._sorted_rows(target_table, [target_pk])
        tgt_index: Dict[str, List[Dict[str, Any]]] = {}
        for row in tgt_rows:
            tgt_index.setdefault(str(row.get(target_field)), []).append(row)
        pairs = set()
        for row in src_rows:
            fk = row.get(source_field)
            if fk is None:
                continue
            for tgt in tgt_index.get(str(fk), []):
                pairs.add((str(row.get(source_pk)), str(tgt.get(target_pk))))
        return sorted(pairs)

    def health_check(self) -> Dict[str, Any]:
        return {"ok": True, "detail": f"{len(self._tables)} tables in memory",
                "checked_at": _now_iso()}

    def structure_fingerprint(self) -> str:
        payload = {"source_id": self.source_id, "kind": self.source_kind,
                   "tables": sorted(self._tables.keys())}
        return "sha256:" + hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
