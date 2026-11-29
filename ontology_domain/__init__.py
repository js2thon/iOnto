"""iOnto V5 ontology domain model package."""
from .models import (
    SCHEMA_VERSION, Constraint, Identity, MappingContract, ObjectType,
    OntologySchema, Property, Relationship, SemanticTerms, new_id,
)
from .legacy_adapter import legacy_snapshot_to_v5
from .instances import FieldLineage, OntologyInstance, RelationshipLineage, SourceLineage, SourceRecordRef
from .mapping_engine import MappingExecutionError, apply_transform, execute_mapping
from .sqlite_repository import RepositoryError, SQLiteOntologyRepository
from .rdf_projection import (
    INFERRED_GRAPH_IRI, ProjectionContext, ProjectionError,
    build_shacl_shapes, export_trig, export_turtle, project_instances,
    project_schema, run_shacl_validation,
)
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
from .tbox_pipeline import TBoxPipelineResult, run_tbox_pipeline, normalize_tables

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
]
