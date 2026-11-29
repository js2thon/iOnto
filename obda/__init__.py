"""OBDA (Ontology-Based Data Access) virtual mapping for iOnto.

Query-time rewriting: ontology queries are answered against the live
physical source (PostgreSQL / registered files) instead of a materialized
in-memory copy. The LLM still only produces a declarative query plan;
all data access stays deterministic.
"""
from .registry import RegisteredSource, SourceConnection, SourceRegistry
from .sources import (
    FileVirtualSource,
    LocalFrameSource,
    PostgresVirtualSource,
    TableSchema,
    normalize_row,
)
from .predicates import FilterSpec, PushdownPlan, analyze_pushdown, PgPredicateCompiler
from .adapter import VirtualOntologyAdapter
from .executor import execute_virtual_plan

__all__ = [
    "RegisteredSource", "SourceConnection", "SourceRegistry",
    "FileVirtualSource", "LocalFrameSource", "PostgresVirtualSource",
    "TableSchema", "normalize_row",
    "FilterSpec", "PushdownPlan", "analyze_pushdown", "PgPredicateCompiler",
    "VirtualOntologyAdapter", "execute_virtual_plan",
]
