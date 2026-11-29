"""Predicate pushdown analysis and SQL compilation.

Only predicates with a provably exact SQL equivalent are pushed down; the
rest are deferred to the authoritative Python post-filter (_matches in
ontology_query_pipeline). Pushdown is a performance optimization, never a
semantic authority.
"""
from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .sources import TableSchema, _quote_ident  # noqa: F401  (type-only usage)


FILTER_OPERATORS = {
    "eq": operator.eq, "ne": operator.ne, "gt": operator.gt,
    "gte": operator.ge, "lt": operator.lt, "lte": operator.le,
}

_NUMERIC_KINDS = {"integer", "float"}


@dataclass
class FilterSpec:
    property: str
    operator: str
    value: Any


@dataclass
class CompiledPredicate:
    """A compiled WHERE fragment plus bound parameters.

    row_filter is the Python-side equivalent (used by file/local sources
    that cannot execute SQL); where_sql is the SQL fragment (PostgreSQL).
    At least one of them is set when the predicate is pushed.
    """
    where_sql: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    order_fields: List[str] = field(default_factory=list)
    row_filter: Optional[Callable[[Dict[str, Any]], bool]] = None


@dataclass
class PushdownPlan:
    pushed: List[FilterSpec] = field(default_factory=list)
    deferred: List[FilterSpec] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)


def _value_is_floatable(value: Any) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def _pushable(spec: FilterSpec, column_kind: Optional[str]) -> Tuple[bool, str]:
    """Decide whether one filter has an exact SQL equivalent.

    Authority is the Python _matches semantics:
    - eq on text: case-sensitive string equality; None never matches.
    - eq on numeric: float(actual) == float(value) when value parses.
    - gt/gte/lt/lte: float comparison; conversion failure -> False.
    - contains: lowercase substring on str(actual or "").
    """
    op = spec.operator
    if op not in FILTER_OPERATORS and op != "contains":
        return False, f"未知操作符 {op}"
    if column_kind is None:
        return False, f"属性 {spec.property} 不在源表列中"
    if op == "contains":
        if column_kind == "text":
            return True, ""
        return False, f"contains 仅 text 列可下推（{spec.property} 为 {column_kind}）"
    # eq/ne/gt/gte/lt/lte
    if column_kind == "text":
        if op in {"eq", "ne"}:
            return True, ""
        return False, f"{op} 仅数值列可下推（{spec.property} 为 text）"
    if column_kind in _NUMERIC_KINDS:
        if _value_is_floatable(spec.value):
            return True, ""
        return False, f"{spec.property} 的过滤值 {spec.value!r} 不是数值"
    return False, f"列类型 {column_kind} 不支持下推"


def analyze_pushdown(filters: List[Dict[str, Any]], keyword: str,
                     table_schema: TableSchema,
                     column_map: Dict[str, str]) -> PushdownPlan:
    """Split filters into pushed vs deferred. keyword is never pushed."""
    plan = PushdownPlan()
    if keyword:
        plan.reasons.append("keyword 跨列拼接语义不下推，取回后 Python 匹配")
    for item in filters or []:
        prop = str(item.get("property") or "")
        op = str(item.get("operator") or "")
        spec = FilterSpec(property=prop, operator=op, value=item.get("value"))
        column = column_map.get(prop)
        column_kind = table_schema.columns.get(column) if column else None
        ok, reason = _pushable(spec, column_kind)
        if ok:
            plan.pushed.append(spec)
        else:
            plan.deferred.append(spec)
            plan.reasons.append(f"{prop}.{op}: {reason}")
    return plan


class PgPredicateCompiler:
    """Compile pushed FilterSpecs into a WHERE fragment with bound params."""

    def compile(self, table: str, pushed: List[FilterSpec],
                key_fields: List[str]) -> CompiledPredicate:
        clauses: List[str] = []
        params: Dict[str, Any] = {}
        for index, spec in enumerate(pushed):
            col = _quote_ident(spec.property)
            pname = f"p{index}"
            op = spec.operator
            if op == "contains":
                clauses.append(f"position(lower(:{pname}) in lower({col})) > 0")
                params[pname] = str(spec.value)
            elif op in {"eq", "ne"}:
                symbol = "=" if op == "eq" else "<>"
                clauses.append(f"{col} {symbol} :{pname}")
                params[pname] = spec.value
            else:  # gt/gte/lt/lte on numeric columns
                symbol = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
                clauses.append(f"{col} {symbol} :{pname}::float")
                params[pname] = float(spec.value)
        return CompiledPredicate(
            where_sql=" AND ".join(clauses) if clauses else "",
            params=params,
            order_fields=list(key_fields),
        )


def compile_row_filter(pushed: List[FilterSpec],
                       key_fields: List[str]) -> CompiledPredicate:
    """Python-side equivalent of the compiled predicate (file/local sources).

    Mirrors _matches semantics exactly for the pushed subset so that
    file/local sources behave identically to PostgreSQL pushdown.
    """
    from ontology_query_pipeline import _matches

    def row_filter(row: Dict[str, Any]) -> bool:
        return _matches(row, [
            {"property": s.property, "operator": s.operator, "value": s.value}
            for s in pushed
        ])

    return CompiledPredicate(
        where_sql="", params={}, order_fields=list(key_fields),
        row_filter=row_filter if pushed else None,
    )
