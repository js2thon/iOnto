"""Regression tests for source metadata quality gates and fingerprints."""
import unittest

from ontology_domain.source_metadata import (
    merge_metadata_edits,
    source_metadata_fingerprint,
    validate_source_metadata,
)
from ontology_domain.schema_autogen import AutogenColumn, AutogenTable, pick_primary_key
from ontology_domain.tbox_pipeline import run_tbox_pipeline


class SourceMetadataQualityTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {
            "employees": {
                "source_id": "hr",
                "row_count": 2,
                "primary_key": "id",
                "primary_key_columns": ["id"],
                "columns": [
                    {"name": "id", "kind": "integer", "sql_type": "bigint"},
                    {"name": "dept_id", "kind": "integer"},
                ],
                "foreign_keys": [
                    {"source_column": "dept_id", "target_table": "departments",
                     "target_column": "id", "constraint_name": "fk_emp_dept"}
                ],
            },
            "departments": {
                "source_id": "hr",
                "row_count": 1,
                "primary_key_columns": ["id"],
                "columns": [{"name": "id", "kind": "integer"}],
                "foreign_keys": [],
            },
        }

    def test_valid_metadata_and_composite_pk_shape(self):
        report = validate_source_metadata(self.metadata)
        self.assertTrue(report["valid"])
        self.assertEqual(report["table_count"], 2)
        self.assertEqual(report["column_count"], 3)

    def test_broken_declared_fk_is_blocking(self):
        broken = {
            "employees": {
                "columns": [{"name": "id"}],
                "foreign_keys": [{"source_column": "missing", "target_table": "x",
                                  "target_column": "id"}],
            }
        }
        report = validate_source_metadata(broken)
        self.assertFalse(report["valid"])
        self.assertTrue(any("source column" in error for error in report["errors"]))

    def test_unselected_fk_target_is_warning_not_blocker(self):
        partial = {
            "employees": {
                "columns": [{"name": "dept_id"}],
                "foreign_keys": [{"source_column": "dept_id", "target_table": "departments",
                                  "target_column": "id"}],
            }
        }
        report = validate_source_metadata(partial)
        self.assertTrue(report["valid"])
        self.assertTrue(report["warnings"])

    def test_fingerprint_ignores_sample_values_and_row_counts(self):
        first = source_metadata_fingerprint(self.metadata)
        changed = {
            key: dict(value) for key, value in self.metadata.items()
        }
        changed["employees"]["row_count"] = 200
        changed["employees"]["columns"] = [
            dict(col, sample_values=["redacted"]) for col in self.metadata["employees"]["columns"]
        ]
        self.assertEqual(first, source_metadata_fingerprint(changed))

    def test_fingerprint_changes_on_structural_change(self):
        first = source_metadata_fingerprint(self.metadata)
        changed = {
            key: dict(value) for key, value in self.metadata.items()
        }
        changed["employees"]["columns"] = list(self.metadata["employees"]["columns"]) + [
            {"name": "email", "kind": "text"}
        ]
        self.assertNotEqual(first, source_metadata_fingerprint(changed))


    def test_pipeline_blocks_invalid_metadata(self):
        broken = {"items": {"columns": [{"name": "id"}], "primary_key": "missing"}}
        with self.assertRaisesRegex(ValueError, "Invalid source metadata"):
            run_tbox_pipeline(source_metadata=broken)

    def test_column_rename_preserves_type_and_updates_fk_target(self):
        base = {
            "departments": {
                "primary_key": "id",
                "primary_key_columns": ["id", "tenant_id"],
                "columns": [
                    {"name": "id", "kind": "integer", "sql_type": "bigint"},
                    {"name": "tenant_id", "kind": "integer", "sql_type": "integer"},
                ],
                "foreign_keys": [],
            },
            "employees": {
                "columns": [{"name": "dept_id", "kind": "integer"}],
                "foreign_keys": [
                    {"source_column": "dept_id", "target_table": "departments", "target_column": "id"}
                ],
            },
        }
        merged = merge_metadata_edits(base, {
            "departments": {
                "columns": [
                    {"_old_name": "id", "name": "department_id", "kind": "integer"},
                    {"_old_name": "tenant_id", "name": "tenant_id", "kind": "integer"},
                ]
            }
        })
        self.assertEqual(merged["departments"]["columns"][0]["sql_type"], "bigint")
        self.assertEqual(merged["departments"]["primary_key_columns"], ["department_id", "tenant_id"])
        self.assertEqual(merged["employees"]["foreign_keys"][0]["target_column"], "department_id")

    def test_business_object_key_and_name_are_editable_and_fingerprinted(self):
        base = {"customers": {
            "source_id": "crm",
            "columns": [{"name": "id", "kind": "integer"}],
            "foreign_keys": [],
        }}
        edited = merge_metadata_edits(base, {"customers": {
            "business_object_key": "enterprise.customer",
            "business_object_name": "客户",
        }})
        self.assertEqual("enterprise.customer", edited["customers"]["business_object_key"])
        self.assertEqual("客户", edited["customers"]["business_object_name"])
        self.assertNotEqual(source_metadata_fingerprint(base), source_metadata_fingerprint(edited))

    def test_ambiguous_pk_is_not_guessed(self):
        table = AutogenTable(
            table="records",
            row_count=100,
            columns=[
                AutogenColumn(name="id", kind="text", unique=True, nullable=False,
                              null_count=0, distinct_count=100),
                AutogenColumn(name="record_code", kind="text", unique=True, nullable=False,
                              null_count=0, distinct_count=100),
            ],
        )
        self.assertEqual(pick_primary_key(table), ([], "technical"))


if __name__ == "__main__":
    unittest.main()
