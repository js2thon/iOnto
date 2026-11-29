"""OWL-RL reasoning over the V5 RDF projection.

owlrl expands the full deductive closure in memory, so graphs above the
triple limit are skipped with an explicit status instead of hanging the
UI. Inferred triples are kept in a dedicated named graph
(urn:ionto:inferred) so they can be cleared without touching asserted
data — mirroring the ontosphere convention.

The Python-side result is authoritative (persisted, exportable, part of
the release gate); the ontosphere in-browser N3 reasoner is an
interactive preview only.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from rdflib import Graph, URIRef

from .instances import OntologyInstance
from .models import OntologySchema
from .rdf_projection import (
    INFERRED_GRAPH_IRI, ProjectionContext, project_instances, project_schema,
)

REASONING_MAX_TRIPLES = 50_000


def run_owlrl(
    schema: OntologySchema,
    instances: Optional[list[OntologyInstance]] = None,
    *,
    max_triples: int = REASONING_MAX_TRIPLES,
) -> Dict[str, Any]:
    """Run OWL-RL closure over the projection and return the inferred graph.

    Returns a report dict:
      - inferred: Graph with only the newly derived triples
      - inferred_count / asserted_count / duration_ms
      - skipped: None or "graph_too_large"
    """
    import time

    try:
        import owlrl
    except ImportError as exc:  # pragma: no cover - environment guard
        raise RuntimeError("owlrl is not installed") from exc

    ctx = ProjectionContext(schema.ontology_id)
    graph = Graph()
    for triple in project_schema(schema, ctx):
        graph.add(triple)
    for triple in project_instances(schema, instances or [], ctx):
        graph.add(triple)

    asserted_count = len(graph)
    if asserted_count > max_triples:
        return {
            "inferred": Graph(),
            "inferred_count": 0,
            "asserted_count": asserted_count,
            "duration_ms": 0,
            "skipped": "graph_too_large",
        }

    before = set(graph)
    started = time.perf_counter()
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(graph)
    duration_ms = int((time.perf_counter() - started) * 1000)

    inferred = Graph()
    for triple in graph:
        if triple not in before:
            inferred.add(triple)
    return {
        "inferred": inferred,
        "inferred_count": len(inferred),
        "asserted_count": asserted_count,
        "duration_ms": duration_ms,
        "skipped": None,
    }


def inferred_graph_iri() -> URIRef:
    return URIRef(INFERRED_GRAPH_IRI)
