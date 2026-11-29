"""Tests for canvas tool-call translation into V5 edit operations."""
import unittest

from ontology_domain.rdf_projection import (
    CanvasEditTranslationError, ProjectionContext, translate_canvas_tool_call,
)

from tests.test_rdf_projection import make_instances, make_schema


def _ctx(schema, instances):
    ctx = ProjectionContext(schema.ontology_id)
    for object_type in schema.object_types:
        ctx.uri_for(object_type)
    for prop_id in schema.properties:
        ctx.uri_for(prop_id)
    for rel_id in schema.relationships:
        ctx.uri_for(rel_id)
    for inst in instances:
        ctx.uri_for(inst.id)
    return ctx


class TranslateCanvasToolCallTests(unittest.TestCase):
    def setUp(self):
        self.schema = make_schema()
        self.instances = make_instances(self.schema)
        self.ctx = _ctx(self.schema, self.instances)

    def _iri(self, v5_id):
        return str(self.ctx.uri_for(v5_id))

    def test_add_node_translates_to_add_instance(self):
        ops = translate_canvas_tool_call(
            self.schema, self.instances, "addNode",
            {"typeIri": self._iri("ot:employee"), "label": "E002"},
        )
        self.assertEqual(1, len(ops))
        self.assertEqual("add_instance", ops[0]["op"])
        self.assertEqual("ot:employee", ops[0]["object_type_id"])
        self.assertEqual({"p:employee-id": "E002"}, ops[0]["identity_values"])

    def test_add_node_unknown_type_rejected(self):
        with self.assertRaises(CanvasEditTranslationError):
            translate_canvas_tool_call(
                self.schema, self.instances, "addNode",
                {"typeIri": "http://example.org/unknown", "label": "X"},
            )

    def test_add_node_missing_label_rejected(self):
        with self.assertRaises(CanvasEditTranslationError):
            translate_canvas_tool_call(
                self.schema, self.instances, "addNode",
                {"typeIri": self._iri("ot:employee")},
            )

    def test_remove_node_translates(self):
        ops = translate_canvas_tool_call(
            self.schema, self.instances, "removeNode",
            {"iri": self._iri("ot:employee:def456")},
        )
        self.assertEqual([{"op": "remove_instance", "instance_id": "ot:employee:def456"}], ops)

    def test_add_link_translates(self):
        ops = translate_canvas_tool_call(
            self.schema, self.instances, "addLink",
            {
                "subjectIri": self._iri("ot:employee:def456"),
                "predicateIri": self._iri("r:belongs"),
                "objectIri": self._iri("ot:department:abc123"),
            },
        )
        self.assertEqual("add_relationship", ops[0]["op"])
        self.assertEqual("r:belongs", ops[0]["relationship_id"])

    def test_remove_link_translates(self):
        ops = translate_canvas_tool_call(
            self.schema, self.instances, "removeLink",
            {
                "subjectIri": self._iri("ot:employee:def456"),
                "predicateIri": self._iri("r:belongs"),
                "objectIri": self._iri("ot:department:abc123"),
            },
        )
        self.assertEqual("remove_relationship", ops[0]["op"])

    def test_update_node_translates_set_properties(self):
        ops = translate_canvas_tool_call(
            self.schema, self.instances, "updateNode",
            {
                "iri": self._iri("ot:employee:def456"),
                "setProperties": [{"predicateIri": self._iri("p:salary"), "value": 20000}],
            },
        )
        self.assertEqual("update_instance_properties", ops[0]["op"])
        self.assertEqual({"p:salary": 20000}, ops[0]["set"])

    def test_update_node_schema_property_rejected(self):
        with self.assertRaises(CanvasEditTranslationError):
            translate_canvas_tool_call(
                self.schema, self.instances, "updateNode",
                {
                    "iri": self._iri("ot:employee:def456"),
                    "setProperties": [{"predicateIri": "http://example.org/new-prop", "value": 1}],
                },
            )

    def test_non_edit_tool_rejected(self):
        for tool in ("runLayout", "queryGraph", "focusNode", "exportGraph", "runReasoning"):
            with self.assertRaises(CanvasEditTranslationError):
                translate_canvas_tool_call(self.schema, self.instances, tool, {})

    def test_unknown_iri_rejected(self):
        with self.assertRaises(CanvasEditTranslationError):
            translate_canvas_tool_call(
                self.schema, self.instances, "removeNode",
                {"iri": "https://ionto.local/ont-test/ot-ghost-xxx"},
            )

    def test_translated_ops_pass_edit_plan_validation(self):
        """The translated operations must satisfy the same whitelist validator."""
        from ontology_domain.edit_plan import EditPlan, validate_edit_plan

        ops = translate_canvas_tool_call(
            self.schema, self.instances, "addNode",
            {"typeIri": self._iri("ot:employee"), "label": "E002"},
        )
        plan = EditPlan(
            base_ontology_id=self.schema.ontology_id,
            base_ontology_version=self.schema.version,
            operations=ops,
            source="canvas",
        )
        instance_map = {inst.id: inst for inst in self.instances}
        self.assertEqual([], validate_edit_plan(self.schema, instance_map, plan))


if __name__ == "__main__":
    unittest.main()
