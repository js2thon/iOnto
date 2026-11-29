"""S1 execution channel: plan -> pushdown fetch -> Python post-filter.

Produces result envelopes byte-identical to the materialized executor for
lookup / search / count. neighbors / path stay on the pipeline's graph
code path (the adapter's lazy links graph).
"""
from __future__ import annotations

from typing import Any, Dict, List

from ontology_query_pipeline import _matches

from .adapter import VirtualOntologyAdapter
from .predicates import (
    CompiledPredicate, FilterSpec, PgPredicateCompiler, analyze_pushdown,
    compile_row_filter,
)
from .sources import VirtualSource


def _record(type_name: str, pk: str, data: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": type_name, "primary_key": str(pk),
            "node_id": f"{type_name}:{pk}", "data": dict(data)}


def _column_map(adapter: VirtualOntologyAdapter, type_name: str) -> Dict[str, str]:
    """property name -> source column name (identity for the legacy surface)."""
    info = adapter.object_types.get(type_name) or {}
    return {str(p): str(p) for p in info.get("properties", [])}


def _fetch_filtered(adapter: VirtualOntologyAdapter, type_name: str,
                    filters: List[Dict[str, Any]],
                    keyword: str) -> List[Dict[str, Any]]:
    """Fetch rows for one type with safe pushdown + authoritative post-filter."""
    info = adapter.object_types[type_name]
    pk_field = info["primary_key"]
    table = adapter._table_for_type(type_name)
    source: VirtualSource = adapter.source

    table_schema = source.table_schema(table)
    column_map = _column_map(adapter, type_name)
    plan = analyze_pushdown(filters, keyword, table_schema, column_map)

    if plan.pushed:
        if getattr(source, "source_kind", "") == "postgresql":
            compiler = PgPredicateCompiler()
            pushed = compiler.compile(table, plan.pushed, [pk_field])
        else:
            pushed = compile_row_filter(plan.pushed, [pk_field])
    else:
        pushed = CompiledPredicate(order_fields=[pk_field])

    result = source.fetch_rows(table, pushed=pushed)

    records: List[Dict[str, Any]] = []
    keyword_lower = str(keyword or "").lower()
    for row in result.rows:
        pk_value = row.get(pk_field)
        if pk_value is None or str(pk_value).strip() == "":
            continue
        if keyword_lower:
            blob = " ".join(
                str(v).lower() for v in row.values() if v is not None)
            if keyword_lower not in blob:
                continue
        # authoritative post-filter over ALL filters (pushed or deferred)
        if not _matches(row, filters):
            continue
        records.append(_record(type_name, str(pk_value), row))
        adapter._record_provenance(
            f"{type_name}:{pk_value}", table, str(pk_value), pk_field,
            result.fetched_at)
    return records


def execute_virtual_plan(adapter: VirtualOntologyAdapter,
                          plan: Dict[str, Any]) -> Dict[str, Any]:
    """Execute lookup / search / count against the live source (S1)."""
    intent = plan["intent"]
    limit = plan["limit"]

    if intent == "lookup":
        type_name = plan["target_type"]
        info = adapter.object_types[type_name]
        pk_field = info["primary_key"]
        table = adapter._table_for_type(type_name)
        row = adapter.source.fetch_row_by_key(
            table, [pk_field], str(plan["primary_key"]))
        records = []
        if row is not None:
            pk_value = row.get(pk_field)
            if pk_value is not None and _matches(row, plan.get("filters") or []):
                records = [_record(type_name, str(pk_value), row)]
                adapter._record_provenance(
                    f"{type_name}:{pk_value}", table, str(pk_value), pk_field,
                    "")
        return {"intent": intent, "count": len(records),
                "records": records[:limit], "truncated": len(records) > limit,
                "relations": []}

    # search / count / aggregate
    types = [plan["target_type"]] if plan.get("target_type") else list(adapter.object_types)
    keyword = str(plan.get("keyword") or "")
    records: List[Dict[str, Any]] = []
    for type_name in types:
        records.extend(_fetch_filtered(
            adapter, type_name, plan.get("filters") or [], keyword))

    if intent == "count":
        return {"intent": intent, "count": len(records),
                "matched_object_count": len(records),
                "matched_object_ids": [x["node_id"] for x in records[:limit]],
                "records": records[:limit],
                "truncated": len(records) > limit}

    if intent == "aggregate":
        # 虚拟模式聚合：在已取回的行上执行与本地模式相同的确定性聚合语义
        from ontology_query_pipeline import _execute_aggregate
        return _execute_aggregate(adapter, plan)

    return {"intent": intent, "count": len(records),
            "records": records[:limit], "truncated": len(records) > limit,
            "relations": []}
