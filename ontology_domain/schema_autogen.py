"""Automatic V5 schema generation from source metadata.

Builds ObjectType / Property / Relationship / Identity directly from
normalized table metadata (PostgreSQL catalog information or file
profiling), bypassing the legacy Ontology intermediate layer.

Enhancements (TBox pipeline optimization):
- source_metadata → AutogenTable bridge
- composite primary-key support
- PK candidate scoring (name heuristics + uniqueness)
- junction / association-table detection → Relationship only
- finer SQL/kind → data_type mapping
- cardinality hints on relationships
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    Identity, ObjectType, OntologySchema, Property, Relationship,
)
from .legacy_adapter import _NAMESPACE

KIND_TO_DATA_TYPE = {
    "text": "string",
    "integer": "integer",
    "float": "decimal",
    "boolean": "boolean",
    "date": "date",
    "datetime": "datetime",
    "timestamp": "datetime",
    "numeric": "decimal",
    "decimal": "decimal",
    "uuid": "string",
    "json": "json",
    "jsonb": "json",
    "other": "string",
}

_PK_NAME_PATTERNS = (
    re.compile(r"^id$", re.I),
    re.compile(r"^uuid$", re.I),
    re.compile(r"^guid$", re.I),
    re.compile(r".+_id$", re.I),
    re.compile(r"^pk_.+", re.I),
    re.compile(r".+_pk$", re.I),
    re.compile(r"^code$", re.I),
    re.compile(r".+_code$", re.I),
    re.compile(r"^key$", re.I),
)

DEFAULT_FK_MATCH_RATIO_MIN = 0.8


@dataclass
class AutogenColumn:
    """One column of normalized metadata input."""
    name: str
    kind: str = "text"
    description: str = ""
    nullable: bool = True
    unique: bool = False
    null_count: int = 0
    distinct_count: int = 0
    sample_values: List[Any] = field(default_factory=list)
    sql_type: str = ""


@dataclass
class AutogenForeignKey:
    """Relationship candidate from PG FK or scored name-rule."""
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    rule: str = "metadata"
    match_ratio: Optional[float] = None
    constraint_name: Optional[str] = None


@dataclass
class AutogenTable:
    """One table of normalized metadata input."""
    table: str
    columns: List[AutogenColumn] = field(default_factory=list)
    description: str = ""
    primary_key: Optional[str] = None
    primary_key_columns: List[str] = field(default_factory=list)
    primary_key_source: str = ""
    foreign_keys: List[AutogenForeignKey] = field(default_factory=list)
    source_kind: str = ""
    source_id: str = "default"
    row_count: int = 0
    business_object_key: str = ""
    business_object_name: str = ""


def stable_id(kind: str, *parts: str) -> str:
    key = ":".join((kind,) + tuple(str(p) for p in parts))
    return f"{kind}:{uuid.uuid5(_NAMESPACE, key)}"


def legacy_ontology_id() -> str:
    return stable_id("ontology", "legacy")


def _label_from_description(description: str, fallback: str) -> str:
    text = (description or "").strip()
    if not text:
        return fallback
    first = text.split("\n")[0].split("。")[0].split(". ")[0].split(";")[0]
    first = first.strip()
    return first[:40] if first else fallback


def map_kind_to_data_type(kind: str, sql_type: str = "") -> str:
    sql = (sql_type or "").lower().strip()
    if sql:
        if "json" in sql:
            return "json"
        if "uuid" in sql:
            return "string"
        if "bool" in sql:
            return "boolean"
        if "timestamp" in sql or "timestamptz" in sql:
            return "datetime"
        if sql == "date" or sql.startswith("date "):
            return "date"
        if any(t in sql for t in ("numeric", "decimal", "double", "real", "money")):
            return "decimal"
        if any(t in sql for t in ("int", "serial", "bigint", "smallint")):
            return "integer"
        if "time" in sql:
            return "datetime"
    return KIND_TO_DATA_TYPE.get((kind or "text").lower(), "string")


def score_pk_candidate(
    col: AutogenColumn,
    *,
    row_count: int = 0,
    is_declared_pk: bool = False,
) -> float:
    if is_declared_pk:
        return 10.0
    score = 0.0
    name = col.name or ""
    for pat in _PK_NAME_PATTERNS:
        if pat.match(name):
            score += 2.0
            break
    if col.unique:
        score += 1.5
    if not col.nullable and col.null_count == 0:
        score += 1.0
    if row_count > 0 and col.distinct_count >= row_count * 0.98:
        score += 1.0
    if col.kind in {"integer", "uuid"} or (col.sql_type and "uuid" in col.sql_type.lower()):
        score += 0.5
    if col.kind == "text" and col.sample_values:
        avg_len = sum(len(str(v)) for v in col.sample_values[:5]) / max(len(col.sample_values[:5]), 1)
        if avg_len > 64:
            score -= 1.0
    return score


def pick_primary_key(table: AutogenTable) -> Tuple[List[str], str]:
    if table.primary_key_columns:
        cols = list(table.primary_key_columns)
        return cols, ("composite" if len(cols) > 1 else "technical")
    if table.primary_key:
        return [table.primary_key], "technical"
    ranked = sorted(
        ((score_pk_candidate(c, row_count=table.row_count), c.name) for c in table.columns),
        key=lambda x: (-x[0], x[1]),
    )
    if not ranked or ranked[0][0] < 1.5:
        return [], "technical"
    # Never silently choose between equally plausible key candidates.
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.25:
        return [], "technical"
    if ranked[0][0] >= 2.0:
        return [ranked[0][1]], "technical"
    return [ranked[0][1]], "natural"


def is_junction_table(table: AutogenTable) -> bool:
    fks = table.foreign_keys or []
    if len(fks) < 2:
        return False
    targets = {(fk.target_table, fk.target_column) for fk in fks}
    if len(targets) < 2:
        return False
    fk_cols = {fk.source_column for fk in fks}
    payload = [c for c in table.columns if c.name not in fk_cols]
    declared_key = set(table.primary_key_columns or ([table.primary_key] if table.primary_key else []))
    # Prefer strong evidence: a composite key made from the FK columns.
    key_is_fk_pair = bool(declared_key) and declared_key.issubset(fk_cols)
    # For file sources without declared keys, only a very small payload is accepted.
    keyless_association = not declared_key and len(payload) <= 1 and len(table.columns) <= 4
    return (key_is_fk_pair or keyless_association) and len(payload) <= 3 and len(table.columns) <= 8


def source_metadata_to_autogen_tables(
    metadata: Dict[str, Dict[str, Any]],
) -> Dict[str, AutogenTable]:
    """Bridge source_metadata.extract_source_metadata output → AutogenTable dict."""
    tables: Dict[str, AutogenTable] = {}
    for name, meta in (metadata or {}).items():
        if not isinstance(meta, dict):
            continue
        columns: List[AutogenColumn] = []
        for col in meta.get("columns") or []:
            if not isinstance(col, dict) or not col.get("name"):
                continue
            columns.append(AutogenColumn(
                name=str(col["name"]),
                kind=str(col.get("kind") or "text"),
                description=str(col.get("description") or ""),
                nullable=bool(col.get("nullable", True)),
                unique=bool(col.get("unique", False)),
                null_count=int(col.get("null_count") or 0),
                distinct_count=int(col.get("distinct_count") or 0),
                sample_values=list(col.get("sample_values") or [])[:10],
                sql_type=str(col.get("sql_type") or col.get("udt_name") or ""),
            ))
        pk_source = str(meta.get("primary_key_source") or "")
        inferred_pk = pk_source == "inferred"
        # Profile-derived PK hints must pass the scorer again; do not promote them
        # to declared constraints and bypass ambiguity handling.
        pk = (str(meta.get("primary_key") or "") or None) if not inferred_pk else None
        pk_cols = (meta.get("primary_key_columns") or []) if not inferred_pk else []
        if isinstance(pk_cols, str):
            pk_cols = [pk_cols]
        pk_cols = [str(c) for c in pk_cols if c]
        if not pk_cols and pk:
            pk_cols = [pk]
        foreign_keys: List[AutogenForeignKey] = []
        for fk in meta.get("foreign_keys") or []:
            if not isinstance(fk, dict):
                continue
            sc = str(fk.get("source_column") or "")
            tt = str(fk.get("target_table") or "")
            tc = str(fk.get("target_column") or "")
            if not (sc and tt and tc):
                continue
            ratio = fk.get("match_ratio")
            if ratio is not None:
                try:
                    ratio = float(ratio)
                except (TypeError, ValueError):
                    ratio = None
            foreign_keys.append(AutogenForeignKey(
                source_table=name,
                source_column=sc,
                target_table=tt,
                target_column=tc,
                rule=str(fk.get("rule") or "metadata"),
                match_ratio=ratio,
                constraint_name=fk.get("constraint_name"),
            ))
        tables[name] = AutogenTable(
            table=name,
            columns=columns,
            description=str(meta.get("description") or ""),
            primary_key=pk,
            primary_key_columns=pk_cols,
            primary_key_source=pk_source if not inferred_pk else "",
            foreign_keys=foreign_keys,
            source_kind=str(meta.get("source_kind") or ""),
            source_id=str(meta.get("source_id") or "default"),
            row_count=int(meta.get("row_count") or 0),
            business_object_key=str(meta.get("business_object_key") or ""),
            business_object_name=str(meta.get("business_object_name") or ""),
        )
    return tables


def build_schema_from_metadata(
    tables: Dict[str, AutogenTable],
    *,
    ontology_id: str,
    version: int = 1,
    fk_match_ratio_min: float = DEFAULT_FK_MATCH_RATIO_MIN,
    detect_junction_tables: bool = True,
) -> OntologySchema:
    schema = OntologySchema(
        ontology_id=ontology_id,
        version=version,
        metadata={"generated_by": "schema_autogen"},
    )
    type_id_by_name: Dict[str, str] = {}
    property_id_by_table_and_name: Dict[tuple, str] = {}
    junction_tables: Dict[str, AutogenTable] = {}

    for table_name, table in tables.items():
        if detect_junction_tables and is_junction_table(table):
            junction_tables[table_name] = table
            continue

        object_id = stable_id("object-type", table_name)
        type_id_by_name[table_name] = object_id
        prop_ids: List[str] = []
        for column in table.columns:
            prop_id = stable_id("property", table_name, column.name)
            property_id_by_table_and_name[(table_name, column.name)] = prop_id
            prop_ids.append(prop_id)
            data_type = map_kind_to_data_type(column.kind, column.sql_type)
            schema.properties[prop_id] = Property(
                id=prop_id,
                name=column.name,
                label=_label_from_description(column.description, column.name),
                domain_object_type_id=object_id,
                data_type=data_type,
                description=column.description,
                nullable=column.nullable,
                metadata={
                    "source_kind": "metadata",
                    "source_column": column.name,
                    "sql_type": column.sql_type or None,
                    "sample_values": list(column.sample_values[:5]),
                },
            )

        pk_cols, identity_type = pick_primary_key(table)
        identity_ids: List[str] = []
        resolved_refs = [
            property_id_by_table_and_name[(table_name, c)]
            for c in pk_cols
            if (table_name, c) in property_id_by_table_and_name
        ]
        if resolved_refs:
            if len(resolved_refs) > 1:
                identity_type = "composite"
            identity_id = stable_id("identity", table_name, *pk_cols)
            identity_ids.append(identity_id)
            schema.identities[identity_id] = Identity(
                id=identity_id,
                object_type_id=object_id,
                name=f"{table_name} primary key",
                property_refs=resolved_refs,
                identity_type=identity_type,
                metadata={"generated_from": table.primary_key_source or ("metadata_primary_key" if table.primary_key_columns else "profile_inference"), "columns": list(pk_cols), "source_id": table.source_id},
            )

        schema.object_types[object_id] = ObjectType(
            id=object_id,
            name=table_name,
            label=_label_from_description(table.description, table_name),
            description=table.description,
            object_category="master",
            property_ids=prop_ids,
            identity_ids=identity_ids,
            metadata={
                "source_table": table_name,
                "source_kind": table.source_kind,
                "source_id": table.source_id,
                "row_count": table.row_count,
                "identity_inference": table.primary_key_source or ("declared" if table.primary_key_columns else "scored"),
            },
        )

    seen_edges: set = set()

    def _add_relationship(
        source_table: str,
        target_table: str,
        source_column: str,
        target_column: str,
        *,
        rule: str,
        match_ratio: Optional[float],
        constraint_name: Optional[str],
        via_junction: Optional[str] = None,
    ) -> None:
        if source_table not in type_id_by_name or target_table not in type_id_by_name:
            return
        if source_table == target_table:
            return
        if match_ratio is not None and match_ratio < fk_match_ratio_min:
            return
        edge = (source_table, source_column, target_table, target_column, via_junction or "")
        if edge in seen_edges:
            return
        seen_edges.add(edge)
        if via_junction:
            rel_name = f"{source_table}_{via_junction}_{target_table}"
        else:
            rel_name = f"{source_table}_to_{target_table}"
        rel_id = stable_id(
            "relationship", rel_name, source_table, target_table,
            source_column, via_junction or "",
        )
        confidence = 1.0 if constraint_name else (match_ratio or 0.0)
        schema.relationships[rel_id] = Relationship(
            id=rel_id,
            name=rel_name,
            label=rel_name if not via_junction else f"{source_table} ↔ {target_table}",
            source_object_type_id=type_id_by_name[source_table],
            target_object_type_id=type_id_by_name[target_table],
            description=(
                f"{source_table}.{source_column} → {target_table}.{target_column}"
                + (f" via {via_junction}" if via_junction else f"（{rule}）")
            ),
            relationship_kind="association",
            source_min_cardinality=0,
            source_max_cardinality=None if via_junction else 1,
            target_min_cardinality=0,
            target_max_cardinality=None,
            status="candidate",
            confidence=round(confidence, 4) if confidence else None,
            metadata={
                "generated_from": "junction" if via_junction else "metadata_fk",
                "source_column": source_column,
                "target_column": target_column,
                "rule": rule,
                "constraint_name": constraint_name,
                "source_id": tables[source_table].source_id,
                "via_junction": via_junction,
            },
        )
        schema.object_types[type_id_by_name[source_table]].relationship_ids.append(rel_id)
        schema.object_types[type_id_by_name[target_table]].relationship_ids.append(rel_id)

    for table in tables.values():
        if table.table in junction_tables:
            continue
        for fk in table.foreign_keys:
            _add_relationship(
                fk.source_table, fk.target_table,
                fk.source_column, fk.target_column,
                rule=fk.rule, match_ratio=fk.match_ratio,
                constraint_name=fk.constraint_name,
            )

    for jname, jtable in junction_tables.items():
        fks = list(jtable.foreign_keys)
        endpoints: List[AutogenForeignKey] = []
        for fk in fks:
            if fk.target_table in type_id_by_name:
                if all(fk.target_table != e.target_table for e in endpoints):
                    endpoints.append(fk)
            if len(endpoints) == 2:
                break
        if len(endpoints) == 2:
            a, b = endpoints[0], endpoints[1]
            _add_relationship(
                a.target_table, b.target_table,
                a.target_column, b.target_column,
                rule="junction", match_ratio=1.0, constraint_name=None, via_junction=jname,
            )
            _add_relationship(
                b.target_table, a.target_table,
                b.target_column, a.target_column,
                rule="junction", match_ratio=1.0, constraint_name=None, via_junction=jname,
            )
        else:
            object_id = stable_id("object-type", jname)
            type_id_by_name[jname] = object_id
            prop_ids = []
            for column in jtable.columns:
                prop_id = stable_id("property", jname, column.name)
                property_id_by_table_and_name[(jname, column.name)] = prop_id
                prop_ids.append(prop_id)
                schema.properties[prop_id] = Property(
                    id=prop_id, name=column.name,
                    label=_label_from_description(column.description, column.name),
                    domain_object_type_id=object_id,
                    data_type=map_kind_to_data_type(column.kind, column.sql_type),
                    description=column.description, nullable=column.nullable,
                    metadata={"source_kind": "metadata", "source_column": column.name},
                )
            schema.object_types[object_id] = ObjectType(
                id=object_id, name=jname,
                label=_label_from_description(jtable.description, jname),
                description=jtable.description or f"Association table {jname}",
                object_category="transaction", property_ids=prop_ids,
                metadata={"source_table": jname, "junction_fallback": True},
            )
            for fk in jtable.foreign_keys:
                _add_relationship(
                    jname, fk.target_table, fk.source_column, fk.target_column,
                    rule=fk.rule, match_ratio=fk.match_ratio,
                    constraint_name=fk.constraint_name,
                )

    errors = schema.validate()
    if errors:
        raise ValueError("Autogenerated schema is invalid: " + "; ".join(errors))
    return schema


def autogenerate_and_persist(
    tables: Dict[str, AutogenTable],
    repository: Any,
    *,
    ontology_id: Optional[str] = None,
    fk_match_ratio_min: float = DEFAULT_FK_MATCH_RATIO_MIN,
) -> OntologySchema:
    ontology_id = ontology_id or legacy_ontology_id()
    versions = repository.list_schema_versions(ontology_id)
    next_version = max([int(v["version"]) for v in versions] + [0]) + 1
    schema = build_schema_from_metadata(
        tables, ontology_id=ontology_id, version=next_version,
        fk_match_ratio_min=fk_match_ratio_min,
    )
    repository.save_schema(schema)
    return schema


def autogen_tables_from_table_metas(metas: Dict[str, Any]) -> Dict[str, AutogenTable]:
    tables: Dict[str, AutogenTable] = {}
    for name, meta in metas.items():
        columns = [
            AutogenColumn(
                name=col.name, kind=col.kind,
                nullable=bool(col.null_count or not getattr(col, "non_null", True)),
                unique=bool(getattr(col, "unique", False)),
                null_count=int(getattr(col, "null_count", 0) or 0),
                distinct_count=int(getattr(col, "distinct_count", 0) or 0),
                sample_values=list(getattr(col, "sample_values", None) or [])[:10],
            )
            for col in meta.columns
        ]
        pk = None
        for candidate in meta.primary_key_candidates:
            if candidate.unique and candidate.non_null:
                pk = candidate.column
                break
        foreign_keys: List[AutogenForeignKey] = []
        for cand in meta.fk_candidates:
            ratio = None
            if cand.match_count is not None and meta.row_count > 0:
                non_null = meta.row_count - (next(
                    (c.null_count for c in meta.columns if c.name == cand.source_column), 0))
                ratio = cand.match_count / max(non_null, 1)
            foreign_keys.append(AutogenForeignKey(
                source_table=cand.source_table, source_column=cand.source_column,
                target_table=cand.target_table, target_column=cand.target_column,
                rule=cand.rule, match_ratio=ratio,
            ))
        tables[name] = AutogenTable(
            table=name, columns=columns, primary_key=pk,
            primary_key_columns=[pk] if pk else [],
            foreign_keys=foreign_keys,
            row_count=int(getattr(meta, "row_count", 0) or 0),
            source_kind=str(getattr(meta, "source_kind", "") or ""),
        )
    return tables
