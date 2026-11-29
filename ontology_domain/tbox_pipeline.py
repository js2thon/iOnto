"""Unified Data-Source → TBox pipeline for iOnto.

Orchestrates:
  1. source_metadata extraction / load
  2. source_metadata → AutogenTable normalization
  3. rule-based V5 OntologySchema generation
  4. optional profile-aware LLM semantic enrichment (suggestions only)
  5. optional apply of accepted suggestions
  6. schema validation

UI and Streamlit pages should call run_tbox_pipeline() instead of
wiring these steps ad hoc.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import OntologySchema
from .schema_autogen import (
    AutogenTable,
    DEFAULT_FK_MATCH_RATIO_MIN,
    build_schema_from_metadata,
    legacy_ontology_id,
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
) -> TBoxPipelineResult:
    """Run the full Data-Source → TBox pipeline.

    Parameters
    ----------
    source_metadata
        Output of source_metadata.extract_source_metadata (or edited workspace JSON).
    autogen_tables
        Pre-built AutogenTable dict; wins over source_metadata when both given.
    llm_client / llm_model
        Optional OpenAI-compatible client for semantic enrichment.
    auto_apply_suggestions
        When True, apply all suggestions immediately (useful for batch/CI).
        Production UI should keep this False and show a review step.
    accepted_tables
        Selective accept mask for apply_suggestions; only used when applying.
    """
    steps: List[str] = []
    warnings: List[str] = []

    tables = normalize_tables(
        source_metadata=source_metadata,
        autogen_tables=autogen_tables,
    )
    if not tables:
        raise ValueError("TBox pipeline requires source_metadata or autogen_tables")
    steps.append(f"normalize:{len(tables)}_tables")

    oid = ontology_id or legacy_ontology_id()
    schema = build_schema_from_metadata(
        tables,
        ontology_id=oid,
        version=version,
        fk_match_ratio_min=fk_match_ratio_min,
        detect_junction_tables=detect_junction_tables,
    )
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
    if errors:
        # Soft warning — callers may still inspect the schema
        warnings.append("schema_validate:" + "; ".join(errors[:5]))
        steps.append("validate:failed")
    else:
        steps.append("validate:ok")

    return TBoxPipelineResult(
        schema=schema,
        tables=tables,
        suggestions=suggestions,
        applied_count=applied,
        steps=steps,
        warnings=warnings,
    )
