"""Tests for Data-Source → TBox pipeline optimizations."""
from __future__ import annotations

import unittest

from ontology_domain.schema_autogen import (
    AutogenColumn, AutogenForeignKey, AutogenTable,
    build_schema_from_metadata, is_junction_table, map_kind_to_data_type,
    pick_primary_key, score_pk_candidate, source_metadata_to_autogen_tables,
    stable_id,
)
from ontology_domain.semantic_enrichment import (
    ColumnSuggestion, EnhancementSuggestions, TableSuggestion, apply_suggestions,
)
from ontology_domain.tbox_pipeline import run_tbox_pipeline
from ontology_domain.models import OntologySchema


class TestSourceMetadataBridge(unittest.TestCase):
    def test_bridge_preserves_description_pk_fk_samples(self):
        metadata = {
            "employees": {
                "source_kind": "postgresql",
                "row_count": 100,
                "description": "员工主数据",
                "primary_key": "emp_id",
                "primary_key_columns": ["emp_id"],
                "columns": [
                    {
                        "name": "emp_id", "kind": "integer", "nullable": False,
                        "unique": True, "null_count": 0, "distinct_count": 100,
                        "sample_values": [1, 2, 3], "description": "员工编号",
                        "sql_type": "integer",
                    },
                    {
                        "name": "name", "kind": "text", "nullable": False,
                        "unique": False, "null_count": 0, "distinct_count": 98,
                        "sample_values": ["张三", "李四"], "description": "姓名",
                    },
                    {
                        "name": "dept_id", "kind": "integer", "nullable": True,
                        "unique": False, "null_count": 5, "distinct_count": 10,
                        "sample_values": [10, 20],
                    },
                ],
                "foreign_keys": [
                    {
                        "source_column": "dept_id",
                        "target_table": "departments",
                        "target_column": "id",
                        "constraint_name": "fk_emp_dept",
                    }
                ],
            },
            "departments": {
                "source_kind": "postgresql",
                "row_count": 10,
                "description": "部门",
                "primary_key": "id",
                "columns": [
                    {
                        "name": "id", "kind": "integer", "nullable": False,
                        "unique": True, "null_count": 0, "distinct_count": 10,
                        "sample_values": [10, 20],
                    },
                    {
                        "name": "title", "kind": "text", "nullable": False,
                        "unique": False, "null_count": 0, "distinct_count": 10,
                        "sample_values": ["研发", "销售"],
                    },
                ],
                "foreign_keys": [],
            },
        }
        tables = source_metadata_to_autogen_tables(metadata)
        self.assertEqual(set(tables), {"employees", "departments"})
        emp = tables["employees"]
        self.assertEqual(emp.description, "员工主数据")
        self.assertEqual(emp.primary_key, "emp_id")
        self.assertEqual(emp.primary_key_columns, ["emp_id"])
        self.assertEqual(len(emp.foreign_keys), 1)
        self.assertEqual(emp.foreign_keys[0].constraint_name, "fk_emp_dept")
        col = next(c for c in emp.columns if c.name == "emp_id")
        self.assertEqual(col.description, "员工编号")
        self.assertEqual(col.sample_values, [1, 2, 3])
        self.assertTrue(col.unique)


class TestTypeMappingAndPK(unittest.TestCase):
    def test_map_sql_types(self):
        self.assertEqual(map_kind_to_data_type("text", "jsonb"), "json")
        self.assertEqual(map_kind_to_data_type("text", "uuid"), "string")
        self.assertEqual(map_kind_to_data_type("float", "numeric(10,2)"), "decimal")
        self.assertEqual(map_kind_to_data_type("date", "timestamp with time zone"), "datetime")
        self.assertEqual(map_kind_to_data_type("integer", ""), "integer")

    def test_pk_scoring_prefers_id(self):
        id_col = AutogenColumn(name="id", kind="integer", unique=True, nullable=False, null_count=0, distinct_count=50)
        name_col = AutogenColumn(name="display_name", kind="text", unique=False, nullable=True)
        self.assertGreater(
            score_pk_candidate(id_col, row_count=50),
            score_pk_candidate(name_col, row_count=50),
        )

    def test_composite_pk(self):
        table = AutogenTable(
            table="order_lines",
            columns=[
                AutogenColumn(name="order_id", kind="integer"),
                AutogenColumn(name="line_no", kind="integer"),
                AutogenColumn(name="sku", kind="text"),
            ],
            primary_key_columns=["order_id", "line_no"],
        )
        cols, itype = pick_primary_key(table)
        self.assertEqual(cols, ["order_id", "line_no"])
        self.assertEqual(itype, "composite")


class TestJunctionAndBuild(unittest.TestCase):
    def _sample_tables(self):
        return {
            "students": AutogenTable(
                table="students",
                columns=[
                    AutogenColumn(name="id", kind="integer", unique=True, nullable=False),
                    AutogenColumn(name="name", kind="text"),
                ],
                primary_key="id",
                primary_key_columns=["id"],
                description="学生",
            ),
            "courses": AutogenTable(
                table="courses",
                columns=[
                    AutogenColumn(name="id", kind="integer", unique=True, nullable=False),
                    AutogenColumn(name="title", kind="text"),
                ],
                primary_key="id",
                primary_key_columns=["id"],
            ),
            "student_courses": AutogenTable(
                table="student_courses",
                columns=[
                    AutogenColumn(name="student_id", kind="integer"),
                    AutogenColumn(name="course_id", kind="integer"),
                    AutogenColumn(name="enrolled_at", kind="date"),
                ],
                foreign_keys=[
                    AutogenForeignKey("student_courses", "student_id", "students", "id",
                                      rule="metadata", constraint_name="fk_sc_s"),
                    AutogenForeignKey("student_courses", "course_id", "courses", "id",
                                      rule="metadata", constraint_name="fk_sc_c"),
                ],
            ),
        }

    def test_is_junction(self):
        tables = self._sample_tables()
        self.assertTrue(is_junction_table(tables["student_courses"]))
        self.assertFalse(is_junction_table(tables["students"]))

    def test_build_detects_junction(self):
        tables = self._sample_tables()
        schema = build_schema_from_metadata(
            tables, ontology_id="test:ont", version=1, detect_junction_tables=True,
        )
        names = {t.name for t in schema.object_types.values()}
        self.assertIn("students", names)
        self.assertIn("courses", names)
        self.assertNotIn("student_courses", names)
        self.assertGreaterEqual(len(schema.relationships), 2)
        self.assertTrue(any(
            r.metadata.get("via_junction") == "student_courses"
            for r in schema.relationships.values()
        ))

    def test_build_with_fk_and_identity(self):
        tables = {
            "orders": AutogenTable(
                table="orders",
                columns=[
                    AutogenColumn(name="id", kind="integer", unique=True, nullable=False),
                    AutogenColumn(name="customer_id", kind="integer"),
                    AutogenColumn(name="amount", kind="float", sql_type="numeric(12,2)"),
                ],
                primary_key="id",
                foreign_keys=[
                    AutogenForeignKey("orders", "customer_id", "customers", "id",
                                      constraint_name="fk_ord_cust"),
                ],
            ),
            "customers": AutogenTable(
                table="customers",
                columns=[
                    AutogenColumn(name="id", kind="integer", unique=True, nullable=False),
                    AutogenColumn(name="code", kind="text", unique=True),
                ],
                primary_key="id",
            ),
        }
        schema = build_schema_from_metadata(tables, ontology_id="test:ont2", version=1)
        self.assertEqual(len(schema.object_types), 2)
        self.assertEqual(len(schema.identities), 2)
        amount = next(p for p in schema.properties.values() if p.name == "amount")
        self.assertEqual(amount.data_type, "decimal")
        self.assertEqual(len(schema.relationships), 1)
        rel = next(iter(schema.relationships.values()))
        self.assertEqual(rel.status, "candidate")
        self.assertEqual(rel.confidence, 1.0)


class TestApplySuggestionsParent(unittest.TestCase):
    def test_parent_and_column_label(self):
        tables = {
            "managers": AutogenTable(
                table="managers",
                columns=[AutogenColumn(name="id", kind="integer"), AutogenColumn(name="title", kind="text")],
                primary_key="id",
            ),
            "employees": AutogenTable(
                table="employees",
                columns=[AutogenColumn(name="id", kind="integer"), AutogenColumn(name="name", kind="text")],
                primary_key="id",
            ),
        }
        schema = build_schema_from_metadata(tables, ontology_id="t", version=1)
        suggestions = EnhancementSuggestions(
            tables=[
                TableSuggestion(
                    table="employees",
                    business_definition="公司雇员",
                    label_zh="雇员",
                    suggested_category="master",
                    suggested_parent="managers",
                    columns=[
                        ColumnSuggestion(column="name", label="姓名", description="员工姓名"),
                    ],
                )
            ],
            model="test-model",
        )
        n = apply_suggestions(schema, suggestions)
        self.assertEqual(n, 1)
        emp = next(t for t in schema.object_types.values() if t.name == "employees")
        self.assertEqual(emp.label, "雇员")
        self.assertEqual(emp.description, "公司雇员")
        self.assertEqual(emp.metadata.get("parent_object_type_name"), "managers")
        self.assertIn("parent_object_type_id", emp.metadata)
        name_prop = next(p for p in schema.properties.values()
                         if p.name == "name" and p.domain_object_type_id == emp.id)
        self.assertEqual(name_prop.label, "姓名")
        self.assertEqual(name_prop.description, "员工姓名")


class TestTBoxPipeline(unittest.TestCase):
    def test_pipeline_from_source_metadata(self):
        metadata = {
            "products": {
                "row_count": 5,
                "description": "产品目录",
                "primary_key": "sku",
                "columns": [
                    {"name": "sku", "kind": "text", "nullable": False, "unique": True,
                     "null_count": 0, "distinct_count": 5, "sample_values": ["A1"],
                     "description": "SKU"},
                    {"name": "price", "kind": "float", "nullable": True, "unique": False,
                     "null_count": 0, "distinct_count": 5, "sample_values": [9.9],
                     "sql_type": "numeric(10,2)"},
                ],
                "foreign_keys": [],
            }
        }
        result = run_tbox_pipeline(source_metadata=metadata, version=1)
        self.assertIsInstance(result.schema, OntologySchema)
        self.assertEqual(len(result.schema.object_types), 1)
        self.assertIn("normalize:1_tables", result.steps)
        self.assertIn("validate:ok", result.steps)
        self.assertEqual(result.applied_count, 0)


if __name__ == "__main__":
    unittest.main()
