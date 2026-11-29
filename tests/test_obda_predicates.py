"""Tests for predicate pushdown analysis and SQL compilation (no DB)."""
import unittest

from obda.predicates import (
    FilterSpec, PgPredicateCompiler, analyze_pushdown, compile_row_filter,
)
from obda.sources import TableSchema


def make_schema(columns):
    return TableSchema(columns=columns)


class TestAnalyzePushdown(unittest.TestCase):
    def test_text_eq_pushed(self):
        schema = make_schema({"name": "text"})
        plan = analyze_pushdown(
            [{"property": "name", "operator": "eq", "value": "张三"}],
            keyword="", table_schema=schema, column_map={"name": "name"})
        self.assertEqual(len(plan.pushed), 1)
        self.assertEqual(plan.deferred, [])

    def test_numeric_gt_pushed_when_value_floatable(self):
        schema = make_schema({"salary": "integer"})
        plan = analyze_pushdown(
            [{"property": "salary", "operator": "gt", "value": "15000"}],
            keyword="", table_schema=schema, column_map={"salary": "salary"})
        self.assertEqual(len(plan.pushed), 1)

    def test_numeric_gt_deferred_when_value_not_floatable(self):
        schema = make_schema({"salary": "integer"})
        plan = analyze_pushdown(
            [{"property": "salary", "operator": "gt", "value": "abc"}],
            keyword="", table_schema=schema, column_map={"salary": "salary"})
        self.assertEqual(plan.pushed, [])
        self.assertEqual(len(plan.deferred), 1)
        self.assertTrue(any("不是数值" in r for r in plan.reasons))

    def test_text_gt_deferred(self):
        schema = make_schema({"name": "text"})
        plan = analyze_pushdown(
            [{"property": "name", "operator": "gt", "value": "a"}],
            keyword="", table_schema=schema, column_map={"name": "name"})
        self.assertEqual(plan.pushed, [])
        self.assertEqual(len(plan.deferred), 1)

    def test_contains_text_pushed(self):
        schema = make_schema({"name": "text"})
        plan = analyze_pushdown(
            [{"property": "name", "operator": "contains", "value": "三"}],
            keyword="", table_schema=schema, column_map={"name": "name"})
        self.assertEqual(len(plan.pushed), 1)

    def test_contains_numeric_deferred(self):
        schema = make_schema({"salary": "float"})
        plan = analyze_pushdown(
            [{"property": "salary", "operator": "contains", "value": "1"}],
            keyword="", table_schema=schema, column_map={"salary": "salary"})
        self.assertEqual(plan.pushed, [])
        self.assertEqual(len(plan.deferred), 1)

    def test_keyword_never_pushed(self):
        schema = make_schema({"name": "text"})
        plan = analyze_pushdown(
            [{"property": "name", "operator": "eq", "value": "x"}],
            keyword="张", table_schema=schema, column_map={"name": "name"})
        self.assertTrue(any("keyword" in r for r in plan.reasons))

    def test_unknown_column_deferred(self):
        schema = make_schema({"name": "text"})
        plan = analyze_pushdown(
            [{"property": "ghost", "operator": "eq", "value": "x"}],
            keyword="", table_schema=schema, column_map={})
        self.assertEqual(plan.pushed, [])
        self.assertTrue(any("不在源表列中" in r for r in plan.reasons))


class TestPgPredicateCompiler(unittest.TestCase):
    def setUp(self):
        self.compiler = PgPredicateCompiler()

    def test_eq_text(self):
        compiled = self.compiler.compile(
            "employees", [FilterSpec("name", "eq", "张三")], ["emplid"])
        self.assertEqual(compiled.where_sql, '"name" = :p0')
        self.assertEqual(compiled.params, {"p0": "张三"})
        self.assertEqual(compiled.order_fields, ["emplid"])

    def test_ne_text(self):
        compiled = self.compiler.compile(
            "t", [FilterSpec("name", "ne", "x")], [])
        self.assertEqual(compiled.where_sql, '"name" <> :p0')

    def test_gt_numeric_cast(self):
        compiled = self.compiler.compile(
            "t", [FilterSpec("salary", "gt", 15000)], [])
        self.assertEqual(compiled.where_sql, '"salary" > :p0::float')
        self.assertEqual(compiled.params, {"p0": 15000.0})

    def test_contains_position(self):
        compiled = self.compiler.compile(
            "t", [FilterSpec("name", "contains", "三")], [])
        self.assertEqual(
            compiled.where_sql, 'position(lower(:p0) in lower("name")) > 0')

    def test_multiple_clauses_and_joined(self):
        compiled = self.compiler.compile(
            "t", [FilterSpec("a", "eq", 1), FilterSpec("b", "lt", 5)], [])
        self.assertEqual(compiled.where_sql, '"a" = :p0 AND "b" < :p1::float')

    def test_empty_pushed_no_where(self):
        compiled = self.compiler.compile("t", [], ["k"])
        self.assertEqual(compiled.where_sql, "")
        self.assertEqual(compiled.order_fields, ["k"])


class TestCompileRowFilter(unittest.TestCase):
    def test_row_filter_matches_matches_semantics(self):
        from ontology_query_pipeline import _matches
        compiled = compile_row_filter(
            [FilterSpec("salary", "gt", 15000)], ["emplid"])
        row = {"emplid": "E1", "salary": 20000}
        self.assertTrue(compiled.row_filter(row))
        self.assertEqual(
            compiled.row_filter(row),
            _matches(row, [{"property": "salary", "operator": "gt", "value": 15000}]),
        )

    def test_no_pushed_filter_is_none(self):
        compiled = compile_row_filter([], [])
        self.assertIsNone(compiled.row_filter)


if __name__ == "__main__":
    unittest.main()
