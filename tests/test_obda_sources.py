"""Tests for LocalFrameSource and normalize_row."""
import math
import unittest
from datetime import datetime

from obda.sources import LocalFrameSource, normalize_row


class TestNormalizeRow(unittest.TestCase):
    def test_none_and_nan(self):
        row = {"a": None, "b": float("nan")}
        clean = normalize_row(row)
        self.assertIsNone(clean["a"])
        self.assertIsNone(clean["b"])

    def test_numpy_scalar_item(self):
        class FakeNumpyInt:
            def item(self):
                return 42
        clean = normalize_row({"n": FakeNumpyInt()})
        self.assertEqual(clean["n"], 42)

    def test_datetime_isoformat(self):
        clean = normalize_row({"t": datetime(2026, 11, 27, 10, 30)})
        self.assertEqual(clean["t"], "2026-11-27T10:30:00")

    def test_plain_scalars_passthrough(self):
        clean = normalize_row({"s": "x", "i": 1, "f": 1.5, "b": True})
        self.assertEqual(clean, {"s": "x", "i": 1, "f": 1.5, "b": True})

    def test_other_becomes_str(self):
        clean = normalize_row({"o": [1, 2]})
        self.assertEqual(clean["o"], "[1, 2]")


class TestLocalFrameSource(unittest.TestCase):
    def setUp(self):
        self.source = LocalFrameSource("local:test", {
            "employees": [
                {"emplid": "E003", "name": "王五", "salary": 30000},
                {"emplid": "E001", "name": "张三", "salary": 10000},
                {"emplid": "E002", "name": "李四", "salary": 20000},
            ],
            "departments": [
                {"dept_id": "D01", "dept_name": "研发"},
                {"dept_id": "D02", "dept_name": "销售"},
            ],
        })

    def test_fetch_rows_ordered_by_key(self):
        result = self.source.fetch_rows(
            "employees", pushed=None)
        # no order fields -> original order
        self.assertEqual([r["emplid"] for r in result.rows], ["E003", "E001", "E002"])

        from obda.predicates import CompiledPredicate
        pushed = CompiledPredicate(order_fields=["emplid"])
        result = self.source.fetch_rows("employees", pushed=pushed)
        self.assertEqual([r["emplid"] for r in result.rows], ["E001", "E002", "E003"])

    def test_fetch_row_by_key(self):
        row = self.source.fetch_row_by_key("employees", ["emplid"], "E002")
        self.assertEqual(row["name"], "李四")
        self.assertIsNone(self.source.fetch_row_by_key("employees", ["emplid"], "E999"))

    def test_fetch_key_columns_sorted(self):
        keys = self.source.fetch_key_columns("employees", ["emplid"])
        self.assertEqual(keys, ["E001", "E002", "E003"])

    def test_fetch_join_pairs(self):
        source = LocalFrameSource("local:j", {
            "emp": [
                {"emplid": "E1", "dept_id": "D01"},
                {"emplid": "E2", "dept_id": "D02"},
                {"emplid": "E3", "dept_id": None},
                {"emplid": "E4", "dept_id": "D99"},  # dangling FK
            ],
            "dept": [
                {"dept_id": "D01"},
                {"dept_id": "D02"},
            ],
        })
        pairs = source.fetch_join_pairs("emp", "dept", [{
            "source_pk": "emplid", "target_pk": "dept_id",
            "source_field": "dept_id", "target_field": "dept_id",
        }])
        # NULL FK skipped, dangling FK skipped (INNER JOIN semantics)
        self.assertEqual(pairs, [("E1", "D01"), ("E2", "D02")])

    def test_mutate_visible_on_next_fetch(self):
        self.source.mutate("employees", [{"emplid": "E001", "name": "张三改", "salary": 999}])
        row = self.source.fetch_row_by_key("employees", ["emplid"], "E001")
        self.assertEqual(row["salary"], 999)

    def test_table_schema_kinds(self):
        schema = self.source.table_schema("employees")
        self.assertEqual(schema.columns["emplid"], "text")
        self.assertEqual(schema.columns["salary"], "integer")

    def test_health_check(self):
        check = self.source.health_check()
        self.assertTrue(check["ok"])


if __name__ == "__main__":
    unittest.main()
