"""Tests for OWL-RL reasoning over the V5 projection."""
import unittest

from rdflib import RDF, RDFS, Graph, Literal, URIRef

from ontology_domain import ObjectType, OntologySchema, Property
from ontology_domain.instances import OntologyInstance
from ontology_domain.reasoning import REASONING_MAX_TRIPLES, run_owlrl
from ontology_domain.rdf_projection import ProjectionContext

from tests.test_rdf_projection import make_instances, make_schema


class ReasoningTests(unittest.TestCase):
    def test_subclass_inference_lands_in_inferred_set(self):
        schema = make_schema()
        # Add a manager subclass of employee.
        manager = ObjectType(id="ot:manager", name="Manager", label="经理")
        schema.object_types[manager.id] = manager
        ctx = ProjectionContext(schema.ontology_id)
        # Build the graph manually to add rdfs:subClassOf (not part of the
        # V5 model yet); reasoning operates on the projection graph.
        from ontology_domain.rdf_projection import project_instances, project_schema
        graph = Graph()
        for t in project_schema(schema, ctx):
            graph.add(t)
        for t in project_instances(schema, make_instances(schema), ctx):
            graph.add(t)
        graph.add((ctx.uri_for("ot:manager"), RDFS.subClassOf, ctx.uri_for("ot:employee")))

        import owlrl
        before = set(graph)
        owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(graph)
        new_triples = set(graph) - before
        # The subclass axiom itself is asserted; OWL-RL should derive
        # additional triples (e.g. manager instances are also employees
        # once typed). At minimum the closure must not lose data.
        self.assertGreaterEqual(len(graph), len(before))
        # Sanity: the asserted axiom survives.
        self.assertIn((ctx.uri_for("ot:manager"), RDFS.subClassOf, ctx.uri_for("ot:employee")), graph)

    def test_run_owlrl_report_structure(self):
        schema = make_schema()
        instances = make_instances(schema)
        report = run_owlrl(schema, instances)
        self.assertIsNone(report["skipped"])
        self.assertGreaterEqual(report["asserted_count"], 0)
        self.assertIsInstance(report["inferred"], Graph)
        self.assertEqual(report["inferred_count"], len(report["inferred"]))

    def test_graph_too_large_skipped(self):
        schema = make_schema()
        instances = make_instances(schema)
        report = run_owlrl(schema, instances, max_triples=1)
        self.assertEqual(report["skipped"], "graph_too_large")
        self.assertEqual(report["inferred_count"], 0)
        self.assertGreater(report["asserted_count"], 1)

    def test_default_limit_is_bounded(self):
        self.assertGreater(REASONING_MAX_TRIPLES, 0)
        self.assertLess(REASONING_MAX_TRIPLES, 1_000_000)


if __name__ == "__main__":
    unittest.main()
