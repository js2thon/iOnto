"""Unified Data-Source → TBox pipeline for iOnto.

Orchestrates:
  1. source_metadata extraction / load + integrity validation / fingerprint
  2. source_metadata → AutogenTable normalization
  3. business object discovery (candidates pending review)
  4. rule-based V5 OntologySchema generation
  5. optional projection of approved business objects into TBox
  6. optional profile-aware LLM semantic enrichment (suggestions only)
  7. schema validation
  8. optional SQLite persistence (versioned)

UI and Streamlit pages should call run_tbox_pipeline() instead of
wiring these steps ad hoc.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import OntologySchema
from .business_object_discovery import discover_business_objects
from .business_object_projection import project_approved_business_objects
from .source_metadata import source_metadata_fingerprint, validate_source_metadata
from .schema_autogen import (
    AutogenForeignKey,
    AutogenTable,
    DEFAULT_FK_MATCH_RATIO_MIN,
    build_schema_from_metadata,
    legacy_ontology_id,
    pick_primary_key,
    source_metadata_to_autogen_tables,
)
from .semantic_enrichment import (
    EnhancementSuggestions,
    apply_suggestions,
    request_suggestions,
)


@dataclass
class TBoxPipelineResult:
    """Outcome of a full or partial TBox generation run."""
    schema: OntologySchema
    tables: Dict[str, AutogenTable] = field(default_factory=dict)
    suggestions: Optional[EnhancementSuggestions] = None
    applied_count: int = 0
    steps: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    source: str = ""  # source_metadata | profiling | modeling | mixed
    validation_report: Dict[str, Any] = field(default_factory=dict)
    source_fingerprint: str = ""
    business_object_discovery: Dict[str, Any] = field(default_factory=dict)
    business_object_projection: Dict[str, Any] = field(default_factory=dict)


def normalize_tables(
    *,
    source_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
    autogen_tables: Optional[Dict[str, AutogenTable]] = None,
) -> Dict[str, AutogenTable]:
    """Prefer explicit AutogenTable input; otherwise convert source_metadata."""
    if autogen_tables:
        return dict(autogen_tables)
    if source_metadata:
        return source_metadata_to_autogen_tables(source_metadata)
    return {}


def overlay_modeling_relationships(
    tables: Dict[str, AutogenTable],
    link_types: Dict[str, Any],
) -> Dict[str, AutogenTable]:
    """Merge modeling-page relationships into AutogenTable FK lists."""
    if not tables or not link_types:
        return tables
    out = dict(tables)
    for _name, link_info in (link_types or {}).items():
        if not isinstance(link_info, dict):
            continue
        source = str(link_info.get("source") or "")
        target = str(link_info.get("target") or "")
        if source not in out or target not in out:
            continue
        sc = str(link_info.get("source_property") or "")
        tc = str(link_info.get("target_property") or "")
        if not sc:
            continue
        existing = {
            (fk.source_column, fk.target_table, fk.target_column)
            for fk in (out[source].foreign_keys or [])
        }
        if (sc, target, tc) in existing:
            continue
        fks = list(out[source].foreign_keys or [])
        fks.append(AutogenForeignKey(
            source_table=source,
            source_column=sc,
            target_table=target,
            target_column=tc or "id",
            rule="modeling",
            match_ratio=1.0,
        ))
        t = out[source]
        out[source] = AutogenTable(
            table=t.table,
            columns=list(t.columns),
            description=t.description,
            primary_key=t.primary_key,
            primary_key_columns=list(t.primary_key_columns),
            foreign_keys=fks,
            source_kind=t.source_kind,
            row_count=t.row_count,
        )
    return out


def apply_ontology_identity_overrides(
    tables: Dict[str, AutogenTable],
    object_types: Dict[str, Any],
) -> Dict[str, AutogenTable]:
    """Prefer modeling-confirmed primary keys when type name matches a table."""
    if not tables or not object_types:
        return tables
    out = dict(tables)
    for type_name, info in object_types.items():
        if type_name not in out or not isinstance(info, dict):
            continue
        pk = info.get("primary_key")
        if not pk:
            continue
        t = out[type_name]
        out[type_name] = AutogenTable(
            table=t.table,
            columns=list(t.columns),
            description=t.description or str(info.get("description") or ""),
            primary_key=str(pk),
            primary_key_columns=[str(pk)],
            foreign_keys=list(t.foreign_keys),
            source_kind=t.source_kind,
            row_count=t.row_count,
        )
    return out


def run_tbox_pipeline(
    *,
    source_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
    autogen_tables: Optional[Dict[str, AutogenTable]] = None,
    ontology_id: Optional[str] = None,
    version: int = 1,
    fk_match_ratio_min: float = DEFAULT_FK_MATCH_RATIO_MIN,
    detect_junction_tables: bool = True,
    llm_client: Any = None,
    llm_model: str = "",
    auto_apply_suggestions: bool = False,
    accepted_tables: Optional[Dict[str, Dict[str, bool]]] = None,
    repository: Any = None,
    persist: bool = False,
    source_label: str = "",
    approved_business_object_ids: Optional[List[str]] = None,
) -> TBoxPipelineResult:
    """Run the full Data-Source → TBox pipeline."""
    steps: List[str] = []
    warnings: List[str] = []
    validation_report: Dict[str, Any] = {"valid": True, "errors": [], "warnings": []}
    source_fingerprint = ""
    business_object_discovery: Dict[str, Any] = {}
    discovery_summary: Dict[str, Any] = {}
    business_object_projection: Dict[str, Any] = {}

    source = source_label
    if not source:
        if autogen_tables and source_metadata:
            source = "mixed"
        elif source_metadata:
            source = "source_metadata"
        elif autogen_tables:
            source = "profiling"
        else:
            source = "unknown"

    if source_metadata:
        validation_report = validate_source_metadata(source_metadata)
        source_fingerprint = source_metadata_fingerprint(source_metadata)
        warnings.extend(validation_report.get("warnings") or [])
        if not validation_report.get("valid", False):
            details = "; ".join((validation_report.get("errors") or [])[:10])
            raise ValueError("Invalid source metadata: " + details)
        steps.append("validate_source_metadata:ok")
        if source_fingerprint:
            steps.append("source_fingerprint:" + source_fingerprint[:12])

    tables = normalize_tables(
        source_metadata=source_metadata,
        autogen_tables=autogen_tables,
    )
    if not tables:
        raise ValueError("TBox pipeline requires source_metadata or autogen_tables")
    steps.append(f"normalize:{len(tables)}_tables")

    business_object_discovery = discover_business_objects(tables)
    discovery_summary = business_object_discovery.get("summary", {})
    steps.append(
        "business_object_discovery:"
        f"objects={discovery_summary.get('object_candidate_count', 0)},"
        f"merges={discovery_summary.get('merge_candidate_count', 0)},"
        f"relations={discovery_summary.get('relation_candidate_count', 0)}"
    )

    oid = ontology_id or legacy_ontology_id()
    next_version = version
    if persist and repository is not None:
        versions = repository.list_schema_versions(oid)
        next_version = max([int(v["version"]) for v in versions] + [0]) + 1
        steps.append(f"persist_version:{next_version}")

    for table_name, table in tables.items():
        key_columns, _key_type = pick_primary_key(table)
        if not key_columns:
            warnings.append(
                f"identity_unresolved:{table_name}: review candidate key before release"
            )

    schema = build_schema_from_metadata(
        tables,
        ontology_id=oid,
        version=next_version,
        fk_match_ratio_min=fk_match_ratio_min,
        detect_junction_tables=detect_junction_tables,
    )

    projection_result = project_approved_business_objects(
        schema,
        tables,
        business_object_discovery,
        approved_candidate_ids=approved_business_object_ids,
    )
    schema = projection_result.schema
    business_object_projection = projection_result.report
    if business_object_projection.get("projected"):
        steps.append(
            "business_object_projection:projected="
            f"{len(business_object_projection['projected'])}"
        )
    if business_object_projection.get("blocked"):
        warnings.append(
            "business_object_projection_blocked:"
            + str(len(business_object_projection["blocked"]))
        )
    schema.metadata["business_object_projection"] = {
        "status": business_object_projection.get("status"),
        "projected_count": len(business_object_projection.get("projected") or []),
        "blocked_count": len(business_object_projection.get("blocked") or []),
    }
    schema.metadata["source_fingerprint"] = source_fingerprint or None
    schema.metadata["source_table_count"] = len(tables)
    schema.metadata["pipeline_version"] = "5.4"
    schema.metadata["business_object_discovery"] = discovery_summary
    steps.append(
        f"rule_tbox:objects={len(schema.object_types)}"
        f",props={len(schema.properties)}"
        f",rels={len(schema.relationships)}"
        f",ids={len(schema.identities)}"
    )

    suggestions: Optional[EnhancementSuggestions] = None
    applied = 0
    if llm_client and llm_model:
        suggestions = request_suggestions(llm_client, llm_model, tables)
        if suggestions.error:
            warnings.append(f"llm_enrichment_failed:{suggestions.error}")
            steps.append("llm_enrichment:error")
        else:
            steps.append(f"llm_enrichment:suggestions={len(suggestions.tables)}")
            if auto_apply_suggestions and suggestions.tables:
                applied = apply_suggestions(
                    schema, suggestions, accepted_tables=accepted_tables,
                )
                steps.append(f"apply_suggestions:{applied}")
    else:
        steps.append("llm_enrichment:skipped")

    errors = schema.validate()
    validation_report["schema_errors"] = errors
    validation_report["valid"] = bool(validation_report.get("valid", True) and not errors)
    if errors:
        warnings.append("schema_validate:" + "; ".join(errors[:5]))
        steps.append("validate:failed")
    else:
        steps.append("validate:ok")

    if persist and repository is not None:
        repository.save_schema(schema)
        steps.append("saved")

    schema.metadata["tbox_source"] = source
    schema.metadata["tbox_steps"] = list(steps)

    return TBoxPipelineResult(
        schema=schema,
        tables=tables,
        suggestions=suggestions,
        applied_count=applied,
        steps=steps,
        warnings=warnings,
        source=source,
        validation_report=validation_report,
        source_fingerprint=source_fingerprint,
        business_object_discovery=business_object_discovery,
        business_object_projection=business_object_projection,
    )
