"""Tests for automatic V5 schema generation from metadata."""
import tempfile
import unittest
from pathlib import Path

from ontology_domain import SQLiteOntologyRepository
from ontology_domain.legacy_adapter import legacy_snapshot_to_v5
from ontology_domain.models import OntologySchema
from ontology_domain.rdf_projection import export_turtle
from ontology_domain.schema_autogen import (
    AutogenColumn, AutogenForeignKey, AutogenTable,
    autogen_tables_from_table_metas, autogenerate_and_persist,
    build_schema_from_metadata, legacy_ontology_id, stable_id,
)


def make_tables():
    return {
        "employees": AutogenTable(
            table="employees",
            description="员工主数据表",
            primary_key="emplid",
            columns=[
                AutogenColumn(name="emplid", kind="text", nullable=False),
                AutogenColumn(name="name", kind="text", description="员工姓名"),
                AutogenColumn(name="salary", kind="integer"),
                AutogenColumn(name="dept_id", kind="text"),
            ],
            foreign_keys=[
                AutogenForeignKey(
                    source_table="employees", source_column="dept_id",
                    target_table="departments", target_column="dept_id",
                    rule="列名=目标主键", match_ratio=1.0,
                ),
            ],
        ),
        "departments": AutogenTable(
            table="departments",
            primary_key="dept_id",
            columns=[
                AutogenColumn(name="dept_id", kind="text", nullable=False),
                AutogenColumn(name="dept_name", kind="text"),
            ],
        ),
    }


class StableIdTests(unittest.TestCase):
    def test_same_id_as_legacy_adapter(self):
        legacy = legacy_snapshot_to_v5({
            "object_types": {"employees": {"primary_key": "emplid", "properties": ["emplid"]}}
        })
        legacy_object_id = next(iter(legacy.object_types))
        autogen_object_id = stable_id("object-type", "employees")
        self.assertEqual(legacy_object_id, autogen_object_id)

    def test_legacy_ontology_id_is_fixed(self):
        self.assertEqual(legacy_ontology_id(), legacy_ontology_id())
        self.assertTrue(legacy_ontology_id().startswith("ontology:"))


class BuildSchemaTests(unittest.TestCase):
    def test_objects_properties_relationships_generated(self):
        schema = build_schema_from_metadata(make_tables(), ontology_id="ontology:test")
        self.assertEqual(2, len(schema.object_types))
        self.assertEqual(6, len(schema.properties))
        self.assertEqual(1, len(schema.relationships))
        self.assertEqual(2, len(schema.identities))
        self.assertEqual([], schema.validate())

    def test_descriptions_and_labels_from_comments(self):
        schema = build_schema_from_metadata(make_tables(), ontology_id="ontology:test")
        emp = next(o for o in schema.object_types.values() if o.name == "employees")
        self.assertEqual("员工主数据表", emp.description)
        name_prop = next(p for p in schema.properties.values() if p.name == "name"
                         and p.domain_object_type_id == emp.id)
        self.assertEqual("员工姓名", name_prop.description)
        self.assertEqual("员工姓名", name_prop.label)

    def test_kind_to_data_type_mapping(self):
        schema = build_schema_from_metadata(make_tables(), ontology_id="ontology:test")
        salary = next(p for p in schema.properties.values() if p.name == "salary")
        self.assertEqual("integer", salary.data_type)

    def test_fk_match_ratio_below_threshold_dropped(self):
        tables = make_tables()
        tables["employees"].foreign_keys[0].match_ratio = 0.5
        schema = build_schema_from_metadata(tables, ontology_id="ontology:test")
        self.assertEqual(0, len(schema.relationships))

    def test_pg_constraint_fk_without_ratio_always_included(self):
        tables = make_tables()
        tables["employees"].foreign_keys[0].match_ratio = None
        tables["employees"].foreign_keys[0].constraint_name = "fk_emp_dept"
        schema = build_schema_from_metadata(tables, ontology_id="ontology:test")
        self.assertEqual(1, len(schema.relationships))
        rel = next(iter(schema.relationships.values()))
        self.assertEqual(1.0, rel.confidence)
        self.assertEqual("fk_emp_dept", rel.metadata["constraint_name"])

    def test_relationship_endpoints_attached_to_object_types(self):
        schema = build_schema_from_metadata(make_tables(), ontology_id="ontology:test")
        rel = next(iter(schema.relationships.values()))
        emp = next(o for o in schema.object_types.values() if o.name == "employees")
        dept = next(o for o in schema.object_types.values() if o.name == "departments")
        self.assertIn(rel.id, emp.relationship_ids)
        self.assertIn(rel.id, dept.relationship_ids)
        self.assertEqual(emp.id, rel.source_object_type_id)
        self.assertEqual(dept.id, rel.target_object_type_id)

    def test_duplicate_fk_edges_deduped(self):
        tables = make_tables()
        tables["employees"].foreign_keys.append(AutogenForeignKey(
            source_table="employees", source_column="dept_id",
            target_table="departments", target_column="dept_id",
            rule="列名={目标表}_id", match_ratio=0.9,
        ))
        schema = build_schema_from_metadata(tables, ontology_id="ontology:test")
        self.assertEqual(1, len(schema.relationships))


class AutogenFromTableMetasTests(unittest.TestCase):
    def test_conversion_from_profiling_metadata(self):
        from ontology_modeling import extract_table_metas
        import pandas as pd

        raw = {
            "employees": pd.DataFrame({
                "emplid": ["E001", "E002", "E003"],
                "dept_id": ["D01", "D01", "D02"],
            }),
            "departments": pd.DataFrame({
                "dept_id": ["D01", "D02"],
            }),
        }
        metas = extract_table_metas(raw, {})
        tables = autogen_tables_from_table_metas(metas)
        schema = build_schema_from_metadata(tables, ontology_id="ontology:test")
        # dept_id values all hit the target primary key -> ratio 1.0 -> kept.
        self.assertEqual(1, len(schema.relationships))
        self.assertEqual("employees", tables["employees"].table)
        self.assertEqual("emplid", tables["employees"].primary_key)


class PersistTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repository = SQLiteOntologyRepository(
            str(Path(self.temp_dir.name) / "test.db")
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_version_increments_and_idempotent_content(self):
        first = autogenerate_and_persist(make_tables(), self.repository)
        self.assertEqual(1, first.version)
        second = autogenerate_and_persist(make_tables(), self.repository)
        self.assertEqual(2, second.version)
        # Same ids across regenerations (uuid5 stability).
        self.assertEqual(set(first.object_types), set(second.object_types))
        self.assertEqual(set(first.properties), set(second.properties))

    def test_persisted_schema_loadable(self):
        schema = autogenerate_and_persist(make_tables(), self.repository)
        loaded = self.repository.load_schema(schema.ontology_id, schema.version)
        self.assertEqual(len(schema.object_types), len(loaded.object_types))
        self.assertEqual(len(schema.relationships), len(loaded.relationships))


class TBoxProjectionTests(unittest.TestCase):
    def test_relationships_visible_in_turtle_export(self):
        schema = build_schema_from_metadata(make_tables(), ontology_id="ontology:test")
        turtle = export_turtle(schema, [])
        self.assertIn("owl:Class", turtle)
        self.assertIn("owl:ObjectProperty", turtle)
        # Relationship name appears as an ObjectProperty with domain/range.
        self.assertIn("employees_to_departments", turtle)
        self.assertIn("rdfs:domain", turtle)
        self.assertIn("rdfs:range", turtle)


if __name__ == "__main__":
    unittest.main()
