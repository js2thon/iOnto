"""Tests for Ontosphere refine write-back (import_refined_rdf)."""
import unittest

from ontology_domain.models import OntologySchema
from ontology_domain.rdf_projection import (
    ProjectionContext, ProjectionError, export_turtle, import_refined_rdf,
    project_schema,
)
from ontology_domain.schema_autogen import (
    AutogenColumn, AutogenTable, build_schema_from_metadata,
)


class _FakeRepository:
    """Minimal repository double: tracks saved versions per ontology."""

    def __init__(self):
        self.saved = {}

    def list_schema_versions(self, ontology_id):
        return [{"version": v} for v in self.saved.get(ontology_id, [])]

    def save_schema(self, schema):
        self.saved.setdefault(schema.ontology_id, []).append(schema.version)


def _base_schema():
    tables = {
        "employees": AutogenTable(
            table="employees",
            columns=[
                AutogenColumn(name="emplid", kind="text"),
                AutogenColumn(name="name", kind="text"),
                AutogenColumn(name="salary", kind="integer"),
            ],
            primary_key="emplid",
        ),
    }
    return build_schema_from_metadata(tables, ontology_id="ontology:refine-test")


def _refined_turtle(schema, *, label="员工", comment="员工主数据", salary_type=None):
    ctx = ProjectionContext(schema.ontology_id)
    graph = project_schema(schema, ctx)
    emp = next(iter(schema.object_types.values()))
    cls = ctx.uri_for(emp.id)
    graph.set((cls, __import__("rdflib").RDFS.label, __import__("rdflib").Literal(label)))
    graph.set((cls, __import__("rdflib").RDFS.comment, __import__("rdflib").Literal(comment)))
    if salary_type is not None:
        from rdflib import RDFS
        from rdflib.namespace import XSD
        salary_prop = next(
            p for p in schema.properties.values() if p.name == "salary"
        )
        graph.set((ctx.uri_for(salary_prop.id), RDFS.range, XSD[salary_type]))
    return graph.serialize(format="turtle")


class ImportRefinedTests(unittest.TestCase):
    def test_writeback_creates_new_version(self):
        base = _base_schema()
        repo = _FakeRepository()
        repo.save_schema(base)
        refined = _refined_turtle(base)
        result = import_refined_rdf(base, refined, repo)
        self.assertEqual(result.version, 2)
        self.assertEqual(repo.saved["ontology:refine-test"], [1, 2])
        self.assertEqual(
            result.metadata["refined_from"]["base_version"], 1
        )

    def test_writeback_updates_labels_and_comments(self):
        base = _base_schema()
        repo = _FakeRepository()
        repo.save_schema(base)
        refined = _refined_turtle(base, label="职员", comment="企业员工主数据")
        result = import_refined_rdf(base, refined, repo)
        emp = next(t for t in result.object_types.values() if t.name == "employees")
        self.assertEqual(emp.label, "职员")
        self.assertEqual(emp.description, "企业员工主数据")

    def test_writeback_updates_property_datatype(self):
        base = _base_schema()
        repo = _FakeRepository()
        repo.save_schema(base)
        refined = _refined_turtle(base, salary_type="decimal")
        result = import_refined_rdf(base, refined, repo)
        salary = next(
            p for p in result.properties.values() if p.name == "salary"
        )
        self.assertEqual(salary.data_type, "decimal")

    def test_writeback_preserves_structure(self):
        base = _base_schema()
        repo = _FakeRepository()
        repo.save_schema(base)
        refined = _refined_turtle(base)
        result = import_refined_rdf(base, refined, repo)
        self.assertEqual(len(result.object_types), len(base.object_types))
        self.assertEqual(len(result.properties), len(base.properties))
        self.assertEqual(len(result.identities), len(base.identities))
        emp = next(t for t in result.object_types.values() if t.name == "employees")
        self.assertEqual(len(emp.property_ids), 3)
        self.assertTrue(emp.identity_ids)

    def test_writeback_rejects_unparseable_rdf(self):
        base = _base_schema()
        repo = _FakeRepository()
        with self.assertRaises(ProjectionError):
            import_refined_rdf(base, "this is not < rdf", repo)

    def test_writeback_ignores_foreign_namespace(self):
        base = _base_schema()
        repo = _FakeRepository()
        repo.save_schema(base)
        refined = _refined_turtle(base) + (
            "@prefix ext: <http://external.example/> .\n"
            "ext:Thing a <http://www.w3.org/2002/07/owl#Class> .\n"
            'ext:Thing <http://www.w3.org/2000/01/rdf-schema#label> "外部" .\n'
        )
        result = import_refined_rdf(base, refined, repo)
        self.assertEqual(len(result.object_types), len(base.object_types))

    def test_roundtrip_export_import(self):
        base = _base_schema()
        repo = _FakeRepository()
        repo.save_schema(base)
        turtle = export_turtle(base, [])
        result = import_refined_rdf(base, turtle, repo)
        # Same content -> same labels, new version
        self.assertEqual(result.version, 2)
        emp = next(t for t in result.object_types.values() if t.name == "employees")
        self.assertEqual(emp.label, base.object_types[emp.id].label)


if __name__ == "__main__":
    unittest.main()
