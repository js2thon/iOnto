"""Integration: edited source_metadata flows into TBox via pipeline."""
from __future__ import annotations

import unittest

from ontology_domain.schema_autogen import source_metadata_to_autogen_tables
from ontology_domain.tbox_pipeline import (
    apply_ontology_identity_overrides,
    overlay_modeling_relationships,
    run_tbox_pipeline,
)


class SourceMetadataToTBoxTests(unittest.TestCase):
    def test_edited_description_reaches_object_type(self):
        metadata = {
            "employees": {
                "row_count": 2,
                "description": "编辑后的员工主数据",
                "primary_key": "emplid",
                "primary_key_columns": ["emplid"],
                "columns": [
                    {
                        "name": "emplid", "kind": "text", "nullable": False,
                        "unique": True, "null_count": 0, "distinct_count": 2,
                        "sample_values": ["E1", "E2"], "description": "工号",
                    },
                    {
                        "name": "name", "kind": "text", "nullable": True,
                        "unique": False, "null_count": 0, "distinct_count": 2,
                        "sample_values": ["张三"], "description": "姓名",
                    },
                ],
                "foreign_keys": [],
            }
        }
        result = run_tbox_pipeline(source_metadata=metadata, version=1)
        self.assertTrue(any(s.startswith("normalize:") for s in result.steps))
        obj = next(iter(result.schema.object_types.values()))
        self.assertEqual(obj.description, "编辑后的员工主数据")
        self.assertEqual(result.source, "source_metadata")
        prop = next(p for p in result.schema.properties.values() if p.name == "name")
        self.assertEqual(prop.description, "姓名")

    def test_modeling_overlay_adds_relationship_keeps_profiles(self):
        metadata = {
            "employees": {
                "row_count": 1,
                "description": "员工",
                "primary_key": "id",
                "columns": [
                    {"name": "id", "kind": "integer", "nullable": False, "unique": True,
                     "null_count": 0, "distinct_count": 1, "sample_values": [1]},
                    {"name": "dept_id", "kind": "integer", "nullable": True, "unique": False,
                     "null_count": 0, "distinct_count": 1, "sample_values": [10]},
                ],
                "foreign_keys": [],
            },
            "departments": {
                "row_count": 1,
                "description": "部门",
                "primary_key": "id",
                "columns": [
                    {"name": "id", "kind": "integer", "nullable": False, "unique": True,
                     "null_count": 0, "distinct_count": 1, "sample_values": [10]},
                    {"name": "title", "kind": "text", "nullable": False, "unique": False,
                     "null_count": 0, "distinct_count": 1, "sample_values": ["研发"]},
                ],
                "foreign_keys": [],
            },
        }
        tables = source_metadata_to_autogen_tables(metadata)
        tables = apply_ontology_identity_overrides(
            tables,
            {"employees": {"primary_key": "id"}, "departments": {"primary_key": "id"}},
        )
        tables = overlay_modeling_relationships(
            tables,
            {
                "emp_dept": {
                    "source": "employees",
                    "target": "departments",
                    "source_property": "dept_id",
                    "target_property": "id",
                }
            },
        )
        result = run_tbox_pipeline(autogen_tables=tables, source_label="source_metadata+modeling")
        self.assertGreaterEqual(len(result.schema.relationships), 1)
        emp = next(t for t in result.schema.object_types.values() if t.name == "employees")
        self.assertEqual(emp.description, "员工")


if __name__ == "__main__":
    unittest.main()
