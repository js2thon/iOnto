"""iOnto V5 ontology domain model package.

Core models, mapping, TBox generation and enrichment are always importable
(stdlib + package-local). RDF/SHACL projection is an optional layer that
requires ``rdflib`` (and optionally ``pyshacl``); it is loaded lazily so
lightweight CI and domain-only consumers do not need those dependencies.
"""
from __future__ import annotations

from typing import Any

from .models import (
    SCHEMA_VERSION, Constraint, Identity, MappingContract, ObjectType,
    OntologySchema, Property, Relationship, SemanticTerms, new_id,
)
from .legacy_adapter import legacy_snapshot_to_v5
from .instances import FieldLineage, OntologyInstance, RelationshipLineage, SourceLineage, SourceRecordRef
from .mapping_engine import MappingExecutionError, apply_transform, execute_mapping
from .sqlite_repository import RepositoryError, SQLiteOntologyRepository
from .edit_plan import (
    EditPlan, EditPlanError, apply_edit_plan, parse_edit_plan,
    validate_edit_plan,
)
from .semantic_enrichment import (
    ColumnSuggestion, EnhancementSuggestions, TableSuggestion,
    apply_suggestions, request_suggestions,
)
from .schema_autogen import (
    AutogenColumn, AutogenForeignKey, AutogenTable,
    build_schema_from_metadata, source_metadata_to_autogen_tables,
    autogen_tables_from_table_metas, legacy_ontology_id,
)
from .tbox_pipeline import (
    TBoxPipelineResult, run_tbox_pipeline, normalize_tables,
    overlay_modeling_relationships, apply_ontology_identity_overrides,
)

# Optional RDF / SHACL surface — resolved on first attribute access.
_RDF_EXPORTS = {
    "INFERRED_GRAPH_IRI",
    "ProjectionContext",
    "ProjectionError",
    "build_shacl_shapes",
    "export_trig",
    "export_turtle",
    "project_instances",
    "project_schema",
    "run_shacl_validation",
}

__all__ = [
    "SCHEMA_VERSION", "Constraint", "Identity", "MappingContract", "ObjectType",
    "OntologySchema", "Property", "Relationship", "SemanticTerms", "new_id",
    "legacy_snapshot_to_v5", "FieldLineage", "OntologyInstance", "SourceLineage",
    "SourceRecordRef", "RelationshipLineage", "MappingExecutionError", "apply_transform", "execute_mapping",
    "RepositoryError", "SQLiteOntologyRepository",
    "INFERRED_GRAPH_IRI", "ProjectionContext", "ProjectionError",
    "build_shacl_shapes", "export_trig", "export_turtle", "project_instances",
    "project_schema", "run_shacl_validation",
    "EditPlan", "EditPlanError", "apply_edit_plan", "parse_edit_plan",
    "validate_edit_plan",
    "ColumnSuggestion", "EnhancementSuggestions", "TableSuggestion",
    "apply_suggestions", "request_suggestions",
    "AutogenColumn", "AutogenForeignKey", "AutogenTable",
    "build_schema_from_metadata", "source_metadata_to_autogen_tables",
    "autogen_tables_from_table_metas", "legacy_ontology_id",
    "TBoxPipelineResult", "run_tbox_pipeline", "normalize_tables",
    "overlay_modeling_relationships", "apply_ontology_identity_overrides",
]


def __getattr__(name: str) -> Any:
    """Lazy-load optional RDF projection symbols (require rdflib)."""
    if name in _RDF_EXPORTS:
        try:
            from . import rdf_projection as _rdf
        except ImportError as exc:  # pragma: no cover - environment without rdflib
            raise ImportError(
                f"ontology_domain.{name} requires the optional RDF stack "
                f"(rdflib, and pyshacl for SHACL). Install project requirements "
                f"or `pip install rdflib pyshacl`. Original error: {exc}"
            ) from exc
        return getattr(_rdf, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list:
    return sorted(set(__all__))
