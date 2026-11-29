"""Tests for source metadata extraction, merge and persistence."""
import os
import tempfile
import unittest

import pandas as pd

from ontology_domain.source_metadata import (
    extract_source_metadata,
    load_source_metadata,
    merge_metadata_edits,
    metadata_to_rows,
    rename_columns_in_data,
    save_source_metadata,
)


def _sample_data():
    return {
        "employees": pd.DataFrame({
            "emplid": ["E001", "E002", "E003"],
            "name": ["张三", "李四", "王五"],
            "dept_id": ["D01", "D01", "D02"],
            "salary": [10000, 20000, 30000],
        }),
        "departments": pd.DataFrame({
            "dept_id": ["D01", "D02"],
            "dept_name": ["研发", "销售"],
        }),
    }


class ExtractTests(unittest.TestCase):
    def test_extract_file_source(self):
        meta = extract_source_metadata(_sample_data(), {"employees": "file", "departments": "file"})
        self.assertEqual(set(meta), {"employees", "departments"})
        emp = meta["employees"]
        self.assertEqual(emp["row_count"], 3)
        self.assertEqual(emp["primary_key"], "emplid")
        self.assertEqual(emp["primary_key_source"], "inferred")
        names = [c["name"] for c in emp["columns"]]
        self.assertEqual(names, ["emplid", "name", "dept_id", "salary"])
        emplid_col = emp["columns"][0]
        self.assertTrue(emplid_col["unique"])
        self.assertEqual(emplid_col["null_count"], 0)
        self.assertEqual(emplid_col["kind"], "text")

    def test_extract_pg_metadata_overlay(self):
        pg_meta = {
            "employees": {
                "description": "员工表",
                "primary_key": "emplid",
                "columns": {
                    "emplid": {"kind": "text", "description": "工号", "nullable": False},
                    "name": {"kind": "text", "description": "姓名", "nullable": True},
                },
                "foreign_keys": [{
                    "source_column": "dept_id",
                    "target_table": "departments",
                    "target_column": "dept_id",
                }],
            }
        }
        meta = extract_source_metadata(
            _sample_data(), {"employees": "postgresql"},
            pg_column_kinds={"employees": {"emplid": "text"}},
            pg_table_metadata=pg_meta,
        )
        emp = meta["employees"]
        self.assertEqual(emp["description"], "员工表")
        self.assertEqual(emp["primary_key"], "emplid")
        self.assertEqual(emp["primary_key_source"], "pg_constraint")
        self.assertEqual(emp["columns"][0]["description"], "工号")
        self.assertEqual(len(emp["foreign_keys"]), 1)
        self.assertEqual(emp["foreign_keys"][0]["target_table"], "departments")

    def test_metadata_to_rows(self):
        meta = extract_source_metadata(_sample_data(), {})
        rows = metadata_to_rows(meta)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["表"], "employees")
        self.assertIn("样本值", rows[0])


class MergeTests(unittest.TestCase):
    def test_merge_edits_overrides_desc_and_pk(self):
        base = extract_source_metadata(_sample_data(), {})
        edits = {
            "employees": {
                "description": "员工主数据",
                "primary_key": "emplid",
                "columns": [{"name": "name", "kind": "text", "description": "员工姓名"}],
            }
        }
        merged = merge_metadata_edits(base, edits)
        self.assertEqual(merged["employees"]["description"], "员工主数据")
        self.assertEqual(merged["employees"]["primary_key_source"], "manual")
        name_col = [c for c in merged["employees"]["columns"] if c["name"] == "name"][0]
        self.assertEqual(name_col["description"], "员工姓名")
        # 未编辑的表保持原样
        self.assertEqual(merged["departments"]["description"], "")

    def test_merge_ignores_unknown_table(self):
        base = extract_source_metadata(_sample_data(), {})
        merged = merge_metadata_edits(base, {"ghost": {"description": "x"}})
        self.assertNotIn("ghost", merged)


class ColumnEditTests(unittest.TestCase):
    def _base_with_fk(self):
        data = _sample_data()
        meta = extract_source_metadata(data, {})
        # 人工加一条外键，验证重命名联动
        meta["employees"]["foreign_keys"] = [{
            "source_column": "dept_id",
            "target_table": "departments",
            "target_column": "dept_id",
        }]
        return data, meta

    def test_rename_column_updates_pk_and_fk(self):
        _, base = self._base_with_fk()
        edits = {
            "employees": {
                "description": "",
                "primary_key": "emplid",
                "columns": [
                    {"name": "emp_no", "kind": "text", "description": "工号", "_old_name": "emplid"},
                    {"name": "name", "kind": "text", "description": "", "_old_name": "name"},
                    {"name": "dept_id", "kind": "text", "description": "", "_old_name": "dept_id"},
                    {"name": "salary", "kind": "integer", "description": "", "_old_name": "salary"},
                ],
            }
        }
        merged = merge_metadata_edits(base, edits)
        emp = merged["employees"]
        names = [c["name"] for c in emp["columns"]]
        self.assertEqual(names[0], "emp_no")
        # 主键跟随重命名
        self.assertEqual(emp["primary_key"], "emp_no")
        # 外键 source_column 不在重命名范围，保持不变
        self.assertEqual(emp["foreign_keys"][0]["source_column"], "dept_id")
        # 统计字段保留
        emp_no = emp["columns"][0]
        self.assertTrue(emp_no["unique"])
        self.assertEqual(emp_no["null_count"], 0)

    def test_rename_fk_column_updates_fk(self):
        _, base = self._base_with_fk()
        edits = {
            "employees": {
                "description": "",
                "primary_key": "emplid",
                "columns": [
                    {"name": "emplid", "kind": "text", "description": "", "_old_name": "emplid"},
                    {"name": "name", "kind": "text", "description": "", "_old_name": "name"},
                    {"name": "dept_ref", "kind": "text", "description": "", "_old_name": "dept_id"},
                    {"name": "salary", "kind": "integer", "description": "", "_old_name": "salary"},
                ],
            }
        }
        merged = merge_metadata_edits(base, edits)
        self.assertEqual(
            merged["employees"]["foreign_keys"][0]["source_column"], "dept_ref"
        )

    def test_kind_and_description_edit(self):
        base = extract_source_metadata(_sample_data(), {})
        edits = {
            "employees": {
                "description": "",
                "primary_key": "emplid",
                "columns": [
                    {"name": "emplid", "kind": "text", "description": "工号", "_old_name": "emplid"},
                    {"name": "name", "kind": "text", "description": "姓名", "_old_name": "name"},
                    {"name": "dept_id", "kind": "text", "description": "部门", "_old_name": "dept_id"},
                    {"name": "salary", "kind": "float", "description": "薪资", "_old_name": "salary"},
                ],
            }
        }
        merged = merge_metadata_edits(base, edits)
        cols = {c["name"]: c for c in merged["employees"]["columns"]}
        self.assertEqual(cols["salary"]["kind"], "float")
        self.assertEqual(cols["salary"]["description"], "薪资")
        self.assertEqual(cols["emplid"]["description"], "工号")

    def test_duplicate_or_empty_names_dropped(self):
        base = extract_source_metadata(_sample_data(), {})
        edits = {
            "employees": {
                "description": "",
                "primary_key": "emplid",
                "columns": [
                    {"name": "emplid", "kind": "text", "description": "", "_old_name": "emplid"},
                    {"name": "", "kind": "text", "description": "", "_old_name": "name"},
                    {"name": "emplid", "kind": "text", "description": "", "_old_name": "dept_id"},
                    {"name": "salary", "kind": "integer", "description": "", "_old_name": "salary"},
                ],
            }
        }
        merged = merge_metadata_edits(base, edits)
        names = [c["name"] for c in merged["employees"]["columns"]]
        self.assertEqual(names, ["emplid", "salary"])

    def test_rename_columns_in_data(self):
        data, meta = self._base_with_fk()
        edits = {
            "employees": {
                "description": "",
                "primary_key": "emplid",
                "columns": [
                    {"name": "emp_no", "kind": "text", "description": "", "_old_name": "emplid"},
                    {"name": "name", "kind": "text", "description": "", "_old_name": "name"},
                    {"name": "dept_id", "kind": "text", "description": "", "_old_name": "dept_id"},
                    {"name": "salary", "kind": "integer", "description": "", "_old_name": "salary"},
                ],
            }
        }
        merged = merge_metadata_edits(meta, edits)
        renamed = rename_columns_in_data(data, merged)
        self.assertEqual(
            list(renamed["employees"].columns),
            ["emp_no", "name", "dept_id", "salary"],
        )
        # 原数据不被修改
        self.assertEqual(list(data["employees"].columns)[0], "emplid")
        # 未编辑的表保持原列
        self.assertEqual(list(renamed["departments"].columns), ["dept_id", "dept_name"])


class PersistenceTests(unittest.TestCase):
    def test_save_load_roundtrip(self):
        meta = extract_source_metadata(_sample_data(), {})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "meta.json")
            save_source_metadata(path, meta)
            loaded = load_source_metadata(path)
            self.assertEqual(loaded["employees"]["primary_key"], "emplid")
            self.assertEqual(loaded["departments"]["row_count"], 2)

    def test_load_missing_file_returns_empty(self):
        self.assertEqual(load_source_metadata("no/such/file.json"), {})


if __name__ == "__main__":
    unittest.main()
