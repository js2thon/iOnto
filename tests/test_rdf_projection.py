"""Tests for the V5 -> RDF projection layer."""
import unittest

from rdflib import RDF, RDFS, OWL, Graph, Literal, URIRef
from rdflib.namespace import XSD

from ontology_domain import (
    Constraint, Identity, ObjectType, OntologySchema, Property, Relationship,
)
from ontology_domain.instances import OntologyInstance, SourceLineage
from ontology_domain.rdf_projection import (
    INFERRED_GRAPH_IRI, ProjectionContext, ProjectionError,
    export_trig, export_turtle, project_instances, project_schema,
    _id_from_term, _term_for_id,
)


def make_schema():
    schema = OntologySchema(ontology_id="ont-test")
    employee = ObjectType(id="ot:employee", name="Employee", label="员工")
    department = ObjectType(id="ot:department", name="Department", label="部门")
    employee_id = Property(
        id="p:employee-id", name="employee_id", label="员工编号",
        domain_object_type_id=employee.id, required=True, nullable=False,
        data_type="string",
    )
    salary = Property(
        id="p:salary", name="salary", label="薪资",
        domain_object_type_id=employee.id, data_type="integer",
    )
    active = Property(
        id="p:active", name="active", label="在职",
        domain_object_type_id=employee.id, data_type="boolean",
    )
    grade = Property(
        id="p:grade", name="grade", label="职级",
        domain_object_type_id=employee.id, data_type="enum",
        enum_values=["P1", "P2", "P3"],
    )
    department_id = Property(
        id="p:department-id", name="department_id", label="部门编号",
        domain_object_type_id=department.id, data_type="string",
    )
    identity = Identity(
        id="i:employee", object_type_id=employee.id, name="员工业务身份",
        property_refs=[employee_id.id],
    )
    relation = Relationship(
        id="r:belongs", name="belongs_to", label="所属部门",
        source_object_type_id=employee.id, target_object_type_id=department.id,
        target_max_cardinality=1,
    )
    employee.property_ids = [employee_id.id, salary.id, active.id, grade.id]
    employee.identity_ids = [identity.id]
    employee.relationship_ids = [relation.id]
    department.property_ids = [department_id.id]
    department.relationship_ids = [relation.id]
    schema.object_types = {employee.id: employee, department.id: department}
    schema.properties = {
        employee_id.id: employee_id, salary.id: salary, active.id: active,
        grade.id: grade, department_id.id: department_id,
    }
    schema.identities = {identity.id: identity}
    schema.relationships = {relation.id: relation}
    return schema


def make_instances(schema):
    dept = OntologyInstance(
        id="ot:department:abc123", object_type_id="ot:department",
        identity_values={"p:department-id": "D01"},
        properties={"p:department-id": "D01"},
        ontology_id=schema.ontology_id, ontology_version=schema.version,
    )
    emp = OntologyInstance(
        id="ot:employee:def456", object_type_id="ot:employee",
        identity_values={"p:employee-id": "E001"},
        properties={
            "p:employee-id": "E001", "p:salary": 10000,
            "p:active": True, "p:grade": "P2",
        },
        relationship_refs={"r:belongs": ["ot:department:abc123"]},
        ontology_id=schema.ontology_id, ontology_version=schema.version,
    )
    return [dept, emp]


class TermMappingTests(unittest.TestCase):
    def test_term_round_trip(self):
        # Only ids whose body contains neither ":" nor "-" are reversible
        # by the pure string mapping; everything else goes through the
        # ProjectionContext registry (authoritative).
        for v5_id in ("ot:employee", "p:employeeid"):
            self.assertEqual(_id_from_term(_term_for_id(v5_id)), v5_id)

    def test_instance_id_round_trip_via_registry(self):
        # Hyphenated or multi-colon bodies are not reversible by the
        # string mapping alone; the ProjectionContext registry is
        # authoritative for every id it has projected.
        ctx = ProjectionContext("ont-test")
        for v5_id in ("ot:employee:def456", "p:employee-id",
                      "object-type:6f2c9e10-1234-5678-9abc-def012345678"):
            uri = ctx.uri_for(v5_id)
            self.assertEqual(ctx.id_for(uri), v5_id)

    def test_context_registry_round_trip(self):
        ctx = ProjectionContext("ont-test")
        uri = ctx.uri_for("ot:employee")
        self.assertEqual(ctx.id_for(uri), "ot:employee")
        self.assertIs(ctx.uri_for("ot:employee"), uri)


class SchemaProjectionTests(unittest.TestCase):
    def test_classes_and_properties(self):
        schema = make_schema()
        graph = project_schema(schema)
        ctx = ProjectionContext(schema.ontology_id)
        employee_cls = ctx.uri_for("ot:employee")
        self.assertIn((employee_cls, RDF.type, OWL.Class), graph)
        self.assertIn((employee_cls, RDFS.label, Literal("员工")), graph)
        salary = ctx.uri_for("p:salary")
        self.assertIn((salary, RDF.type, OWL.DatatypeProperty), graph)
        self.assertIn((salary, RDFS.range, XSD.integer), graph)
        self.assertIn((salary, RDFS.domain, employee_cls), graph)

    def test_relationship_and_identity(self):
        schema = make_schema()
        graph = project_schema(schema)
        ctx = ProjectionContext(schema.ontology_id)
        rel = ctx.uri_for("r:belongs")
        self.assertIn((rel, RDF.type, OWL.ObjectProperty), graph)
        self.assertIn((rel, RDFS.domain, ctx.uri_for("ot:employee")), graph)
        self.assertIn((rel, RDFS.range, ctx.uri_for("ot:department")), graph)
        self.assertIn((ctx.uri_for("ot:employee"), OWL.hasKey, ctx.uri_for("p:employee-id")), graph)


class InstanceProjectionTests(unittest.TestCase):
    def test_typed_literals(self):
        schema = make_schema()
        instances = make_instances(schema)
        graph = project_instances(schema, instances)
        ctx = ProjectionContext(schema.ontology_id)
        emp = ctx.uri_for("ot:employee:def456")
        self.assertIn((emp, ctx.uri_for("p:salary"), Literal(10000, datatype=XSD.integer)), graph)
        self.assertIn((emp, ctx.uri_for("p:active"), Literal(True, datatype=XSD.boolean)), graph)
        self.assertIn((emp, ctx.uri_for("p:grade"), Literal("P2", datatype=XSD.string)), graph)

    def test_relationship_edges_consistent(self):
        schema = make_schema()
        instances = make_instances(schema)
        graph = project_instances(schema, instances)
        ctx = ProjectionContext(schema.ontology_id)
        emp = ctx.uri_for("ot:employee:def456")
        dept = ctx.uri_for("ot:department:abc123")
        edge = (emp, ctx.uri_for("r:belongs"), dept)
        self.assertIn(edge, graph)
        # Both endpoints are typed nodes: no dangling edges.
        self.assertIn((dept, RDF.type, ctx.uri_for("ot:department")), graph)
        self.assertIn((emp, RDF.type, ctx.uri_for("ot:employee")), graph)

    def test_unknown_object_type_rejected(self):
        schema = make_schema()
        bad = OntologyInstance(
            id="ot:ghost:xxx", object_type_id="ot:ghost",
            identity_values={"p:x": "1"},
        )
        with self.assertRaises(ProjectionError):
            project_instances(schema, [bad])

    def test_no_dangling_edges_full_export(self):
        schema = make_schema()
        instances = make_instances(schema)
        graph = Graph()
        graph += project_schema(schema)
        graph += project_instances(schema, instances)
        ctx = ProjectionContext(schema.ontology_id)
        known = {ctx.uri_for(v5_id) for v5_id in schema.object_types}
        known |= {ctx.uri_for(v5_id) for v5_id in schema.properties}
        known |= {ctx.uri_for(v5_id) for v5_id in schema.relationships}
        known |= {ctx.uri_for(inst.id) for inst in instances}
        for s, p, o in graph:
            for term in (s, o):
                if isinstance(term, URIRef) and str(ctx.namespace) in str(term):
                    self.assertIn(term, known, f"dangling term {term}")


class ExportTests(unittest.TestCase):
    def test_turtle_reparse(self):
        schema = make_schema()
        instances = make_instances(schema)
        turtle = export_turtle(schema, instances)
        reparsed = Graph().parse(data=turtle, format="turtle")
        self.assertGreater(len(reparsed), 0)

    def test_trig_contains_named_graph(self):
        schema = make_schema()
        instances = make_instances(schema)
        inferred = Graph()
        ctx = ProjectionContext(schema.ontology_id)
        inferred.add((ctx.uri_for("ot:employee:def456"),
                      ctx.uri_for("r:belongs"),
                      ctx.uri_for("ot:department:abc123")))
        trig = export_trig(schema, instances, inferred=inferred)
        self.assertIn(INFERRED_GRAPH_IRI, trig)
        from rdflib import Dataset
        dataset = Dataset()
        dataset.parse(data=trig, format="trig")
        names = {str(g.identifier) for g in dataset.graphs()}
        self.assertIn(INFERRED_GRAPH_IRI, names)
        self.assertIn("urn:ionto:data", names)


if __name__ == "__main__":
    unittest.main()
