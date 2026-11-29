"""Tests for SHACL validation over the V5 projection."""
import unittest

from ontology_domain import Constraint, OntologySchema
from ontology_domain.instances import OntologyInstance
from ontology_domain.rdf_projection import (
    ProjectionError, build_shacl_shapes, run_shacl_validation,
)

from tests.test_rdf_projection import make_instances, make_schema


def add_shacl_constraint(schema: OntologySchema) -> None:
    constraint = Constraint(
        id="c:salary-min", name="薪资下限", target_ref="p:salary",
        constraint_type="min_value", severity="error",
        parameters={"value": 5000},
        validation_engine="shacl", message="薪资不得低于 5000",
    )
    schema.constraints = {constraint.id: constraint}


class ShaclShapeGenerationTests(unittest.TestCase):
    def test_shapes_generated_for_all_object_types(self):
        schema = make_schema()
        graph = build_shacl_shapes(schema)
        self.assertGreater(len(graph), 0)
        text = graph.serialize(format="turtle")
        self.assertIn("NodeShape", text)
        self.assertIn("PropertyShape", text)

    def test_enum_constraint_becomes_sh_in(self):
        schema = make_schema()
        graph = build_shacl_shapes(schema)
        text = graph.serialize(format="turtle")
        self.assertIn("P1", text)
        self.assertIn("P3", text)


class ShaclValidationTests(unittest.TestCase):
    def test_valid_instances_conform(self):
        schema = make_schema()
        instances = make_instances(schema)
        report = run_shacl_validation(schema, instances)
        self.assertIsNotNone(report["conformance"])
        self.assertTrue(report["conformance"], msg=str(report.get("results_text", "")))

    def test_wrong_datatype_detected(self):
        schema = make_schema()
        instances = make_instances(schema)
        # Corrupt the salary literal: string where integer is declared.
        instances[1].properties["p:salary"] = "not-a-number"
        report = run_shacl_validation(schema, instances)
        self.assertFalse(report["conformance"])
        paths = {r["path"] for r in report["results"]}
        self.assertIn("p:salary", paths)

    def test_cardinality_violation_detected(self):
        schema = make_schema()
        instances = make_instances(schema)
        # belongs_to has target_max_cardinality=1; add a second department.
        instances[1].relationship_refs["r:belongs"].append("ot:department:zzz999")
        report = run_shacl_validation(schema, instances)
        self.assertFalse(report["conformance"])

    def test_required_property_violation_detected(self):
        schema = make_schema()
        instances = make_instances(schema)
        # employee_id is required; drop it.
        del instances[1].properties["p:employee-id"]
        report = run_shacl_validation(schema, instances)
        self.assertFalse(report["conformance"])
        paths = {r["path"] for r in report["results"]}
        self.assertIn("p:employee-id", paths)

    def test_explicit_shacl_constraint_reported_with_constraint_id(self):
        schema = make_schema()
        add_shacl_constraint(schema)
        instances = make_instances(schema)
        # Salary 10000 >= 5000 passes; violate it instead.
        instances[1].properties["p:salary"] = 3000
        report = run_shacl_validation(schema, instances)
        self.assertFalse(report["conformance"])
        matched = [r for r in report["results"] if r.get("constraint_id") == "c:salary-min"]
        self.assertTrue(matched, msg=str(report["results"]))
        self.assertEqual(matched[0]["target_ref"], "p:salary")
        self.assertEqual(matched[0]["focus_instance_id"], "ot:employee:def456")

    def test_focus_instance_id_resolved(self):
        schema = make_schema()
        instances = make_instances(schema)
        instances[1].properties["p:salary"] = "bad"
        report = run_shacl_validation(schema, instances)
        focus_ids = {r["focus_instance_id"] for r in report["results"]}
        self.assertIn("ot:employee:def456", focus_ids)


if __name__ == "__main__":
    unittest.main()
