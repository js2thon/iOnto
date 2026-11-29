"""Automatic V5 schema generation from source metadata.

Builds ObjectType / Property / Relationship / Identity directly from
normalized table metadata (PostgreSQL catalog information or file
profiling), bypassing the legacy Ontology intermediate layer. The legacy
path stays untouched for the modeling-page confirmation flow; this
module feeds the graph workbench T-Box so auto-generated business
objects and relationships are visible immediately.

Identifier stability: reuses the legacy adapter's uuid5 namespace so the
same table/column names produce the same V5 ids as a legacy migration.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import (
    Identity, ObjectType, OntologySchema, Property, Relationship,
    SemanticTerms,
)
from .legacy_adapter import _NAMESPACE

# kind (text/integer/float/boolean/date/other) -> V5 data_type
KIND_TO_DATA_TYPE = {
    "text": "string",
    "integer": "integer",
    "float": "decimal",
    "boolean": "boolean",
    "date": "datetime",
    "other": "string",
}

DEFAULT_FK_MATCH_RATIO_MIN = 0.8


@dataclass
class AutogenColumn:
    """One column of normalized metadata input."""
    name: str
    kind: str = "text"            # text/integer/float/boolean/date/other
    description: str = ""         # PG COMMENT or empty for files
    nullable: bool = True


@dataclass
class AutogenForeignKey:
    """One relationship candidate: either a PG FK constraint or a scored
    name-rule candidate from file profiling."""
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    rule: str = "metadata"
    match_ratio: Optional[float] = None   # None for PG constraints (authoritative)
    constraint_name: Optional[str] = None


@dataclass
class AutogenTable:
    """One table of normalized metadata input."""
    table: str
    columns: List[AutogenColumn] = field(default_factory=list)
    description: str = ""          # PG table COMMENT
    primary_key: Optional[str] = None
    foreign_keys: List[AutogenForeignKey] = field(default_factory=list)


def stable_id(kind: str, *parts: str) -> str:
    """Same uuid5 scheme as legacy_adapter so ids stay stable across paths."""
    key = ":".join((kind,) + tuple(str(p) for p in parts))
    return f"{kind}:{uuid.uuid5(_NAMESPACE, key)}"


def legacy_ontology_id() -> str:
    """The fixed ontology id every legacy session derives to."""
    return stable_id("ontology", "legacy")


def _label_from_description(description: str, fallback: str) -> str:
    """Use the first sentence of a COMMENT as the label; fall back to the name."""
    text = (description or "").strip()
    if not text:
        return fallback
    first = text.split("\n")[0].split("。")[0].split(". ")[0].split(";")[0]
    first = first.strip()
    return first[:40] if first else fallback


def build_schema_from_metadata(
    tables: Dict[str, AutogenTable],
    *,
    ontology_id: str,
    version: int = 1,
    fk_match_ratio_min: float = DEFAULT_FK_MATCH_RATIO_MIN,
) -> OntologySchema:
    """Generate a complete V5 OntologySchema from normalized metadata.

    Relationships come from PG FK constraints (authoritative) plus scored
    name-rule candidates that meet the match-ratio threshold. All schema
    entities are created with draft/candidate status so the modeling-page
    confirmation flow still applies.
    """
    schema = OntologySchema(
        ontology_id=ontology_id,
        version=version,
        metadata={"generated_by": "schema_autogen"},
    )

    type_id_by_name: Dict[str, str] = {}
    property_id_by_table_and_name: Dict[tuple, str] = {}

    for table_name, table in tables.items():
        object_id = stable_id("object-type", table_name)
        type_id_by_name[table_name] = object_id
        prop_ids: List[str] = []
        for column in table.columns:
            prop_id = stable_id("property", table_name, column.name)
            property_id_by_table_and_name[(table_name, column.name)] = prop_id
            prop_ids.append(prop_id)
            schema.properties[prop_id] = Property(
                id=prop_id,
                name=column.name,
                label=_label_from_description(column.description, column.name),
                domain_object_type_id=object_id,
                data_type=KIND_TO_DATA_TYPE.get(column.kind, "string"),
                description=column.description,
                nullable=column.nullable,
                metadata={"source_kind": "metadata", "source_column": column.name},
            )
        identity_ids: List[str] = []
        if table.primary_key and (table_name, table.primary_key) in property_id_by_table_and_name:
            identity_id = stable_id("identity", table_name, table.primary_key)
            identity_ids.append(identity_id)
            schema.identities[identity_id] = Identity(
                id=identity_id,
                object_type_id=object_id,
                name=f"{table_name} primary key",
                property_refs=[property_id_by_table_and_name[(table_name, table.primary_key)]],
                identity_type="technical",
                metadata={"generated_from": "metadata_primary_key"},
            )
        schema.object_types[object_id] = ObjectType(
            id=object_id,
            name=table_name,
            label=_label_from_description(table.description, table_name),
            description=table.description,
            object_category="master",
            property_ids=prop_ids,
            identity_ids=identity_ids,
            metadata={"source_table": table_name},
        )

    # Relationships: PG constraints first (authoritative), then scored
    # name-rule candidates above the threshold; dedupe by endpoint pair.
    seen_edges: set = set()
    for table in tables.values():
        for fk in table.foreign_keys:
            if fk.source_table not in type_id_by_name or fk.target_table not in type_id_by_name:
                continue
            if fk.source_table == fk.target_table:
                continue
            if fk.match_ratio is not None and fk.match_ratio < fk_match_ratio_min:
                continue
            edge = (fk.source_table, fk.source_column, fk.target_table, fk.target_column)
            if edge in seen_edges:
                continue
            seen_edges.add(edge)
            rel_name = f"{fk.source_table}_to_{fk.target_table}"
            rel_id = stable_id("relationship", rel_name, fk.source_table, fk.target_table)
            confidence = 1.0 if fk.constraint_name else (fk.match_ratio or 0.0)
            schema.relationships[rel_id] = Relationship(
                id=rel_id,
                name=rel_name,
                label=rel_name,
                source_object_type_id=type_id_by_name[fk.source_table],
                target_object_type_id=type_id_by_name[fk.target_table],
                description=(
                    f"{fk.source_table}.{fk.source_column} → "
                    f"{fk.target_table}.{fk.target_column}（{fk.rule}）"
                ),
                status="candidate",
                confidence=round(confidence, 4) if confidence else None,
                metadata={
                    "generated_from": "metadata_fk",
                    "source_column": fk.source_column,
                    "target_column": fk.target_column,
                    "rule": fk.rule,
                    "constraint_name": fk.constraint_name,
                },
            )
            schema.object_types[type_id_by_name[fk.source_table]].relationship_ids.append(rel_id)
            schema.object_types[type_id_by_name[fk.target_table]].relationship_ids.append(rel_id)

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
    """Generate and persist the schema with a fresh version number.

    The next version is max(existing)+1 so published/run versions are
    never overwritten (save_schema enforces this too).
    """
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
    """Convert ontology_modeling.TableMeta profiling results to autogen input.

    FK candidates carry match_count; the ratio is match_count over the
    non-null source values (row_count is the fallback denominator).
    """
    tables: Dict[str, AutogenTable] = {}
    for name, meta in metas.items():
        columns = [
            AutogenColumn(
                name=col.name,
                kind=col.kind,
                nullable=bool(col.null_count or not col.non_null),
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
                source_table=cand.source_table,
                source_column=cand.source_column,
                target_table=cand.target_table,
                target_column=cand.target_column,
                rule=cand.rule,
                match_ratio=ratio,
            ))
        tables[name] = AutogenTable(
            table=name,
            columns=columns,
            primary_key=pk,
            foreign_keys=foreign_keys,
        )
    return tables
