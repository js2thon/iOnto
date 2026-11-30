"""Conservative business-object discovery over normalized source metadata.

The module proposes semantic object groups; it never merges TBox classes or
publishes mappings automatically. Cross-source merges require explicit
business_object_key evidence. Heuristic matches remain review candidates.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Dict, List


def _token(value: str) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(value or ""))
    value = re.sub(r"[^0-9a-zA-Z一-鿿]+", "_", value).strip("_").lower()
    for suffix in ("_table", "_info", "_detail", "_details", "_master", "_data"):
        if value.endswith(suffix):
            value = value[:-len(suffix)]
    return value


def _stable_id(*parts: str) -> str:
    raw = "::".join(str(p) for p in parts)
    return "bo_candidate:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _table_identity(table: Any) -> List[str]:
    cols = list(table.primary_key_columns or ([table.primary_key] if table.primary_key else []))
    if cols:
        return cols
    # Candidate keys are only evidence, never declared identities.
    return [c.name for c in table.columns if c.unique and not c.nullable]


def _source_table_key(table: Any) -> str:
    if isinstance(table, dict):
        source_id = table.get("source_id") or "default"
        table_name = table.get("table") or ""
    else:
        source_id = getattr(table, "source_id", "default") or "default"
        table_name = getattr(table, "table", "") or ""
    return f"{source_id}::{table_name}"


def discover_business_objects(tables: Dict[str, Any]) -> Dict[str, Any]:
    """Return object, property, relation and identity candidates with evidence.

    Safe merge policy:
    - explicit equal business_object_key: mergeable candidate (confidence 1.0)
    - same business_object_name + matching identity field names: review (>=0.9)
    - normalized table name + matching identity field names: review (0.82)
    - weaker name-only similarity is reported but never grouped.
    """
    entries = []
    for table_name, table in sorted((tables or {}).items()):
        explicit_key = str(getattr(table, "business_object_key", "") or "").strip()
        business_name = str(getattr(table, "business_object_name", "") or "").strip()
        identity_cols = _table_identity(table)
        entries.append({
            "table": table_name,
            "source_id": str(getattr(table, "source_id", "default") or "default"),
            "source_kind": str(getattr(table, "source_kind", "") or ""),
            "name_token": _token(business_name or table_name),
            "business_object_name": business_name,
            "explicit_key": explicit_key,
            "identity_columns": identity_cols,
            "primary_key_source": str(getattr(table, "primary_key_source", "") or ""),
            "description": str(getattr(table, "description", "") or ""),
            "columns": list(getattr(table, "columns", []) or []),
            "foreign_keys": list(getattr(table, "foreign_keys", []) or []),
        })

    # Union-find only for explicit keys: heuristic matches must remain reviewable.
    parent = list(range(len(entries)))
    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    explicit_groups: Dict[str, List[int]] = defaultdict(list)
    for i, item in enumerate(entries):
        if item["explicit_key"]:
            explicit_groups[item["explicit_key"]].append(i)
    for indices in explicit_groups.values():
        for i in indices[1:]:
            union(indices[0], i)

    groups: Dict[int, List[int]] = defaultdict(list)
    for i in range(len(entries)):
        groups[find(i)].append(i)

    object_candidates = []
    table_to_candidate = {}
    for indices in groups.values():
        members = [entries[i] for i in indices]
        explicit = members[0]["explicit_key"] if len(members) > 1 else members[0]["explicit_key"]
        names = [m["business_object_name"] for m in members if m["business_object_name"]]
        label = names[0] if names else members[0]["table"]
        candidate_id = _stable_id("explicit", explicit) if explicit else _stable_id(
            "table", _source_table_key(members[0])
        )
        sources = sorted({m["source_id"] for m in members})
        table_refs = sorted(_source_table_key(m) for m in members)
        properties: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        identities = []
        for m in members:
            for col in m["columns"]:
                col_name = str(getattr(col, "name", "") or "")
                if not col_name:
                    continue
                properties[_token(col_name)].append({
                    "source_id": m["source_id"], "table": m["table"],
                    "column": col_name,
                    "data_type": str(getattr(col, "sql_type", "") or getattr(col, "kind", "string")),
                    "description": str(getattr(col, "description", "") or ""),
                })
            if m["identity_columns"]:
                identities.append({
                    "source_id": m["source_id"], "table": m["table"],
                    "columns": list(m["identity_columns"]),
                    "declared": bool(m["primary_key_source"]),
                })
            table_to_candidate[_source_table_key(m)] = candidate_id
        property_candidates = []
        for prop_name, refs in sorted(properties.items()):
            property_candidates.append({
                "name": prop_name,
                "label": next((r["description"] for r in refs if r["description"]), prop_name),
                "source_fields": refs,
                "confidence": 1.0 if len(refs) > 1 else 0.65,
                "status": "candidate" if len(refs) > 1 else "single_source",
            })
        object_candidates.append({
            "id": candidate_id, "name": label, "source_ids": sources,
            "source_tables": table_refs, "properties": property_candidates,
            "identity_candidates": identities,
            "merge_policy": "explicit_key" if explicit else "single_table",
            "review_status": "pending" if explicit else "not_required",
            "confidence": 1.0 if explicit else 0.65,
        })

    # Similarity suggestions are kept separate from committed groups.
    merge_candidates = []
    for i, left in enumerate(entries):
        for right in entries[i + 1:]:
            if _source_table_key(left) == _source_table_key(right):
                continue
            if left["explicit_key"] and left["explicit_key"] == right["explicit_key"]:
                continue
            same_name = left["name_token"] == right["name_token"] and bool(left["name_token"])
            shared_identity = set(left["identity_columns"]) & set(right["identity_columns"])
            same_business_name = bool(left["business_object_name"] and
                                      left["business_object_name"].casefold() == right["business_object_name"].casefold())
            if same_business_name and shared_identity:
                confidence, reason = 0.92, "business_object_name_and_identity_field_overlap"
            elif same_name and shared_identity:
                confidence, reason = 0.82, "normalized_table_name_and_identity_field_overlap"
            elif same_name:
                confidence, reason = 0.68, "normalized_table_name_only"
            else:
                continue
            merge_candidates.append({
                "left": _source_table_key(left), "right": _source_table_key(right),
                "confidence": confidence, "evidence": [reason],
                "shared_identity_fields": sorted(shared_identity),
                "status": "pending_review", "auto_merge": False,
            })

    relation_candidates = []
    for item in entries:
        for fk in item["foreign_keys"]:
            target = str(getattr(fk, "target_table", "") or "")
            target_ref = f"{item['source_id']}::{target}"
            relation_candidates.append({
                "source_table": _source_table_key(item),
                "source_column": str(getattr(fk, "source_column", "") or ""),
                "target_table": target_ref,
                "target_column": str(getattr(fk, "target_column", "") or ""),
                "source_object_candidate": table_to_candidate.get(_source_table_key(item)),
                "target_object_candidate": table_to_candidate.get(target_ref),
                "evidence": str(getattr(fk, "constraint_name", "") or getattr(fk, "rule", "fk")),
                "confidence": 1.0 if getattr(fk, "constraint_name", None) else getattr(fk, "match_ratio", None),
                "status": "candidate",
            })

    return {
        "version": "1.0",
        "object_candidates": sorted(object_candidates, key=lambda x: x["id"]),
        "merge_candidates": sorted(merge_candidates, key=lambda x: (x["left"], x["right"])),
        "relation_candidates": relation_candidates,
        "summary": {
            "source_table_count": len(entries),
            "object_candidate_count": len(object_candidates),
            "merge_candidate_count": len(merge_candidates),
            "relation_candidate_count": len(relation_candidates),
            "explicit_merge_group_count": sum(1 for g in object_candidates if g["merge_policy"] == "explicit_key"),
        },
    }
