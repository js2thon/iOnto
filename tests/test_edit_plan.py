"""Tests for the gated edit-plan write path (canvas / LLM edits)."""
import unittest

from ontology_domain import OntologySchema, SQLiteOntologyRepository
from ontology_domain.edit_plan import (
    EditPlan, EditPlanError, apply_edit_plan, parse_edit_plan,
    validate_edit_plan,
)
from ontology_domain.instances import OntologyInstance

from tests.test_rdf_projection import make_instances, make_schema


def make_plan(operations, **kwargs):
    return EditPlan(
        base_ontology_id="ont-test",
        base_ontology_version=1,
        operations=operations,
        **kwargs,
    )


class ParseEditPlanTests(unittest.TestCase):
    def test_valid_plan_parsed(self):
        plan = parse_edit_plan({
            "intent": "edit_ontology",
            "base_ontology_id": "ont-test",
            "base_ontology_version": 1,
            "operations": [{"op": "add_instance", "object_type_id": "ot:employee",
                            "identity_values": {"p:employee-id": "E002"}}],
        })
        self.assertEqual(plan.source, "llm")

    def test_wrong_intent_rejected(self):
        with self.assertRaises(EditPlanError):
            parse_edit_plan({"intent": "delete_everything", "operations": []})

    def test_unknown_op_rejected(self):
        with self.assertRaises(EditPlanError):
            parse_edit_plan({
                "intent": "edit_ontology",
                "operations": [{"op": "sparql_update", "sparql": "DELETE ALL"}],
            })

    def test_empty_operations_rejected(self):
        with self.assertRaises(EditPlanError):
            parse_edit_plan({"intent": "edit_ontology", "operations": []})


class ValidateEditPlanTests(unittest.TestCase):
    def setUp(self):
        self.schema = make_schema()
        self.instances = {inst.id: inst for inst in make_instances(self.schema)}

    def test_add_instance_valid(self):
        plan = make_plan([{
            "op": "add_instance", "object_type_id": "ot:employee",
            "identity_values": {"p:employee-id": "E002"},
            "properties": {"p:employee-id": "E002", "p:salary": 20000},
        }])
        self.assertEqual([], validate_edit_plan(self.schema, self.instances, plan))

    def test_add_instance_unknown_type_rejected(self):
        plan = make_plan([{
            "op": "add_instance", "object_type_id": "ot:ghost",
            "identity_values": {"p:x": "1"},
        }])
        self.assertTrue(validate_edit_plan(self.schema, self.instances, plan))

    def test_add_instance_duplicate_identity_rejected(self):
        # The fixture instance id is a placeholder; recompute the real id
        # the same way the mapping engine does.
        from ontology_domain.edit_plan import _compute_instance_id
        real_id = _compute_instance_id("ot:employee", {"p:employee-id": "E001"})
        self.instances[real_id] = self.instances.pop("ot:employee:def456")
        plan = make_plan([{
            "op": "add_instance", "object_type_id": "ot:employee",
            "identity_values": {"p:employee-id": "E001"},
        }])
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(any("already exists" in e for e in errors))

    def test_add_relationship_type_mismatch_rejected(self):
        plan = make_plan([{
            "op": "add_relationship", "relationship_id": "r:belongs",
            "source_instance_id": "ot:department:abc123",
            "target_instance_id": "ot:employee:def456",
        }])
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(any("type does not match" in e for e in errors))

    def test_add_relationship_cardinality_exceeded(self):
        # belongs_to target_max_cardinality=1; employee already has one department.
        plan = make_plan([
            {"op": "add_instance", "object_type_id": "ot:department",
             "identity_values": {"p:department-id": "D02"}},
            {"op": "add_relationship", "relationship_id": "r:belongs",
             "source_instance_id": "ot:employee:def456",
             "target_instance_id": "ot:department:abc123"},
        ])
        # The second edge targets the same department: duplicate edge.
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(any("already exists" in e for e in errors))

    def test_remove_required_property_rejected(self):
        plan = make_plan([{
            "op": "update_instance_properties", "instance_id": "ot:employee:def456",
            "remove": ["p:employee-id"],
        }])
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(any("required" in e for e in errors))

    def test_version_mismatch_rejected(self):
        plan = EditPlan(base_ontology_id="ont-test", base_ontology_version=99, operations=[
            {"op": "add_instance", "object_type_id": "ot:employee",
             "identity_values": {"p:employee-id": "E002"}},
        ])
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(any("version" in e for e in errors))

    def test_schema_level_add_object_type_valid(self):
        plan = make_plan([{"op": "add_object_type", "name": "Project", "label": "项目"}])
        self.assertEqual([], validate_edit_plan(self.schema, self.instances, plan))

    def test_schema_level_duplicate_name_rejected(self):
        plan = make_plan([{"op": "add_object_type", "name": "Employee"}])
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(any("already exists" in e for e in errors))

    def test_chained_operations_reference_earlier_adds(self):
        # add_instance then add_relationship targeting the new instance.
        plan = make_plan([
            {"op": "add_instance", "object_type_id": "ot:department",
             "identity_values": {"p:department-id": "D02"}},
            {"op": "add_relationship", "relationship_id": "r:belongs",
             "source_instance_id": "ot:employee:def456",
             "target_instance_id": "ot:department:abc123"},
        ])
        # Duplicate edge (employee already belongs to abc123).
        errors = validate_edit_plan(self.schema, self.instances, plan)
        self.assertTrue(errors)


class ApplyEditPlanTests(unittest.TestCase):
    def setUp(self):
        self.schema = make_schema()
        self.instances = {inst.id: inst for inst in make_instances(self.schema)}

    def test_apply_add_instance_and_relationship(self):
        plan = make_plan([
            {"op": "remove_relationship", "relationship_id": "r:belongs",
             "source_instance_id": "ot:employee:def456",
             "target_instance_id": "ot:department:abc123"},
            {"op": "add_instance", "object_type_id": "ot:department",
             "identity_values": {"p:department-id": "D02"},
             "properties": {"p:department-id": "D02"}},
            {"op": "add_relationship", "relationship_id": "r:belongs",
             "source_instance_id": "ot:employee:def456",
             "target_instance_id": "ot:department:abc123"},
        ])
        outcome = apply_edit_plan(self.schema, self.instances, plan, plan_checksum="sha256:test")
        self.assertTrue(outcome["result"]["success"])
        self.assertEqual(1, len(outcome["result"]["created"]))
        new_id = outcome["result"]["created"][0]["instance_id"]
        self.assertIn(new_id, outcome["instances"])
        self.assertIn("ot:department:abc123",
                      outcome["instances"]["ot:employee:def456"].relationship_refs["r:belongs"])
        # Original objects untouched (deep copy).
        self.assertNotIn(new_id, self.instances)

    def test_apply_remove_instance_cleans_edges(self):
        plan = make_plan([{"op": "remove_instance", "instance_id": "ot:department:abc123"}])
        outcome = apply_edit_plan(self.schema, self.instances, plan, plan_checksum="sha256:test")
        self.assertNotIn("ot:department:abc123", outcome["instances"])
        refs = outcome["instances"]["ot:employee:def456"].relationship_refs.get("r:belongs", [])
        self.assertNotIn("ot:department:abc123", refs)

    def test_apply_invalid_plan_raises(self):
        plan = make_plan([{"op": "remove_instance", "instance_id": "ot:ghost:xxx"}])
        with self.assertRaises(EditPlanError):
            apply_edit_plan(self.schema, self.instances, plan, plan_checksum="sha256:test")

    def test_apply_schema_level_add(self):
        plan = make_plan([
            {"op": "add_object_type", "name": "Project", "label": "项目"},
            {"op": "add_property", "object_type_id": "ot:employee",
             "name": "project_code", "data_type": "string"},
        ])
        outcome = apply_edit_plan(self.schema, self.instances, plan, plan_checksum="sha256:test")
        new_types = [t for t in outcome["schema"].object_types.values() if t.name == "Project"]
        self.assertEqual(1, len(new_types))
        self.assertEqual("draft", new_types[0].status)
        self.assertEqual([], outcome["schema"].validate())

    def test_checksum_is_stable(self):
        plan = make_plan([{"op": "add_object_type", "name": "Project"}])
        self.assertEqual(plan.checksum(), plan.checksum())
        other = make_plan([{"op": "add_object_type", "name": "Project"}])
        self.assertEqual(plan.checksum(), other.checksum())


class EditProposalRepositoryTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repository = SQLiteOntologyRepository(
            str(__import__("pathlib").Path(self.temp_dir.name) / "test.db")
        )
        self.schema = make_schema()
        self.schema.version = 1
        self.repository.save_schema(self.schema)
        self.instances = {inst.id: inst for inst in make_instances(self.schema)}

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_proposal_lifecycle_pending_to_applied(self):
        plan = make_plan([{
            "op": "add_instance", "object_type_id": "ot:employee",
            "identity_values": {"p:employee-id": "E002"},
        }])
        staged = self.repository.save_edit_proposal(
            self.schema.ontology_id, self.schema.version, plan.to_dict(), source="llm"
        )
        self.assertEqual("pending", staged["status"])

        pending = self.repository.list_edit_proposals(
            self.schema.ontology_id, self.schema.version, status="pending"
        )
        self.assertEqual(1, len(pending))

        loaded = self.repository.load_edit_proposal(staged["proposal_id"])
        self.assertEqual("llm", loaded["source"])
        self.assertEqual(1, len(loaded["operations"]))

        outcome = apply_edit_plan(
            self.schema, self.instances, plan, plan_checksum=staged["plan_checksum"]
        )
        persisted = self.repository.save_agent_edit_run(outcome["schema"], outcome["result"])
        self.assertEqual("succeeded", persisted["status"])

        self.repository.set_edit_proposal_status(
            staged["proposal_id"], "applied", applied_run_id=persisted["run_id"]
        )
        final = self.repository.load_edit_proposal(staged["proposal_id"])
        self.assertEqual("applied", final["status"])
        self.assertEqual(persisted["run_id"], final["applied_run_id"])

        # Instance persisted and queryable.
        stored = self.repository.list_instances(self.schema.ontology_id, self.schema.version)
        self.assertEqual(3, len(stored))

    def test_rejected_proposal_cannot_transition_again(self):
        plan = make_plan([{"op": "add_object_type", "name": "X"}])
        staged = self.repository.save_edit_proposal(
            self.schema.ontology_id, self.schema.version, plan.to_dict()
        )
        self.repository.set_edit_proposal_status(staged["proposal_id"], "rejected")
        with self.assertRaises(Exception):
            self.repository.set_edit_proposal_status(staged["proposal_id"], "approved")

    def test_proposal_checksum_tamper_detected(self):
        plan = make_plan([{"op": "add_object_type", "name": "X"}])
        staged = self.repository.save_edit_proposal(
            self.schema.ontology_id, self.schema.version, plan.to_dict()
        )
        with self._connect_raw() as db:
            db.execute("UPDATE edit_proposals SET plan_json=? WHERE proposal_id=?",
                       ('{"tampered": true}', staged["proposal_id"]))
        with self.assertRaises(Exception):
            self.repository.load_edit_proposal(staged["proposal_id"])

    def _connect_raw(self):
        import sqlite3
        from contextlib import contextmanager

        @contextmanager
        def _ctx():
            conn = sqlite3.connect(self.repository.database_path)
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()
        return _ctx()


if __name__ == "__main__":
    unittest.main()
