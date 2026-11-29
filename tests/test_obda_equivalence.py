"""Core equivalence suite: virtual adapter vs materialized ontology.

The same row data is served through a LocalFrameSource-backed
VirtualOntologyAdapter and through a SimpleNamespace materialized ontology
(the same mock shape as tests/test_ontology_query_pipeline.py). Every
intent x operator combination must produce byte-identical results, and
tampering / source drift must fail validation.
"""
import unittest
from types import SimpleNamespace

import networkx as nx

from obda.adapter import VirtualOntologyAdapter
from obda.sources import LocalFrameSource
from ontology_query_pipeline import (
    execute_query_plan, validate_result, build_provenance,
)

EMPLOYEES = [
    {"emplid": "E001", "name": "张三", "salary": 10000, "dept_id": "D01"},
    {"emplid": "E002", "name": "李四", "salary": 20000, "dept_id": "D02"},
    {"emplid": "E003", "name": "王五", "salary": 30000, "dept_id": "D01"},
    {"emplid": "E004", "name": "赵六", "salary": 15000, "dept_id": None},
]
DEPARTMENTS = [
    {"dept_id": "D01", "dept_name": "研发"},
    {"dept_id": "D02", "dept_name": "销售"},
]

OBJECT_TYPES = {
    "employees": {"primary_key": "emplid",
                  "properties": ["emplid", "name", "salary", "dept_id"],
                  "description": "员工"},
    "departments": {"primary_key": "dept_id",
                    "properties": ["dept_id", "dept_name"],
                    "description": "部门"},
}
LINK_TYPES = {
    "属于": {"source": "employees", "target": "departments",
             "description": "员工属于部门",
             "source_property": "dept_id", "target_property": "dept_id"},
}
DATA_MAPPING = {
    "employees": {"source_name": "employees", "primary_key": "emplid",
                  "columns": ["emplid", "name", "salary", "dept_id"],
                  "row_count": 4, "loaded_count": 4,
                  "source_id": "local:test", "virtual": True},
    "departments": {"source_name": "departments", "primary_key": "dept_id",
                    "columns": ["dept_id", "dept_name"],
                    "row_count": 2, "loaded_count": 2,
                    "source_id": "local:test", "virtual": True},
}


def make_materialized():
    """SimpleNamespace mock, same shape as test_ontology_query_pipeline."""
    ontology = SimpleNamespace(
        object_types=OBJECT_TYPES, objects={}, link_types=LINK_TYPES,
        data_mapping=DATA_MAPPING, links=nx.MultiDiGraph())
    for row in EMPLOYEES:
        ontology.objects.setdefault("employees", {})[str(row["emplid"])] = dict(row)
        ontology.links.add_node(f"employees:{row['emplid']}",
                                type="employees", pk=str(row["emplid"]))
    for row in DEPARTMENTS:
        ontology.objects.setdefault("departments", {})[str(row["dept_id"])] = dict(row)
        ontology.links.add_node(f"departments:{row['dept_id']}",
                                type="departments", pk=str(row["dept_id"]))
    for row in EMPLOYEES:
        if row["dept_id"] is None:
            continue
        src = f"employees:{row['emplid']}"
        tgt = f"departments:{row['dept_id']}"
        ontology.links.add_edge(src, tgt, key="属于", label="属于",
                                relation_type="属于",
                                source_type="employees",
                                target_type="departments",
                                source_pk=str(row["emplid"]),
                                target_pk=str(row["dept_id"]),
                                description="员工属于部门")
    return ontology


def make_virtual():
    source = LocalFrameSource("local:test", {
        "employees": [dict(r) for r in EMPLOYEES],
        "departments": [dict(r) for r in DEPARTMENTS],
    })
    return VirtualOntologyAdapter(
        source, OBJECT_TYPES, LINK_TYPES, DATA_MAPPING)


def strip_volatile(result):
    """Remove keys that legitimately differ (none today; kept for safety)."""
    import copy
    return copy.deepcopy(result)


class TestEquivalence(unittest.TestCase):
    def setUp(self):
        self.mat = make_materialized()
        self.virt = make_virtual()

    def assert_equivalent(self, plan):
        mat_result = execute_query_plan(self.mat, dict(plan))
        virt_result = execute_query_plan(self.virt, dict(plan))
        self.assertEqual(
            strip_volatile(mat_result), strip_volatile(virt_result),
            f"plan={plan}")
        mat_val = validate_result(self.mat, dict(plan), mat_result)
        virt_val = validate_result(self.virt, dict(plan), virt_result)
        self.assertEqual(mat_val["valid"], virt_val["valid"])
        self.assertTrue(virt_val["valid"], f"virtual validation errors: {virt_val['errors']}")
        return virt_result, virt_val

    # ---- lookup ----
    def test_lookup_hit(self):
        self.assert_equivalent(
            {"intent": "lookup", "target_type": "employees",
             "primary_key": "E002", "keyword": "", "filters": [], "limit": 50})

    def test_lookup_miss(self):
        self.assert_equivalent(
            {"intent": "lookup", "target_type": "employees",
             "primary_key": "E999", "keyword": "", "filters": [], "limit": 50})

    def test_lookup_with_filter(self):
        self.assert_equivalent(
            {"intent": "lookup", "target_type": "employees",
             "primary_key": "E001", "keyword": "",
             "filters": [{"property": "salary", "operator": "gt", "value": 5000}],
             "limit": 50})

    # ---- search ----
    def test_search_keyword(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees",
             "keyword": "张", "filters": [], "limit": 50})

    def test_search_no_keyword_all_types(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": None, "keyword": "",
             "filters": [], "limit": 50})

    def test_search_filter_eq_text(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "name", "operator": "eq", "value": "李四"}],
             "limit": 50})

    def test_search_filter_ne(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "dept_id", "operator": "ne", "value": "D01"}],
             "limit": 50})

    def test_search_filter_gt(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "salary", "operator": "gt", "value": 15000}],
             "limit": 50})

    def test_search_filter_gte_lte(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "salary", "operator": "gte", "value": 15000}],
             "limit": 50})
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "salary", "operator": "lte", "value": 20000}],
             "limit": 50})

    def test_search_filter_lt(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "salary", "operator": "lt", "value": 20000}],
             "limit": 50})

    def test_search_filter_contains(self):
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "name", "operator": "contains", "value": "四"}],
             "limit": 50})

    def test_search_filter_on_none_value(self):
        # dept_id is None for E004: eq must not match, ne must match
        self.assert_equivalent(
            {"intent": "search", "target_type": "employees", "keyword": "",
             "filters": [{"property": "dept_id", "operator": "eq", "value": "D01"}],
             "limit": 50})

    def test_search_truncation_and_limit(self):
        plan = {"intent": "search", "target_type": "employees", "keyword": "",
                "filters": [], "limit": 2}
        mat_result = execute_query_plan(self.mat, dict(plan))
        virt_result = execute_query_plan(self.virt, dict(plan))
        self.assertEqual(mat_result, virt_result)
        self.assertTrue(virt_result["truncated"])
        self.assertEqual(len(virt_result["records"]), 2)

    # ---- count ----
    def test_count_all(self):
        self.assert_equivalent(
            {"intent": "count", "target_type": None, "keyword": "",
             "filters": [], "limit": 50})

    def test_count_filtered(self):
        self.assert_equivalent(
            {"intent": "count", "target_type": "employees", "keyword": "",
             "filters": [{"property": "salary", "operator": "gt", "value": 14000}],
             "limit": 50})

    # ---- neighbors ----
    def test_neighbors_out(self):
        self.assert_equivalent(
            {"intent": "neighbors", "source_type": "employees",
             "source_pk": "E001", "keyword": "", "filters": [],
             "direction": "out", "relation_type": None, "limit": 50})

    def test_neighbors_in(self):
        self.assert_equivalent(
            {"intent": "neighbors", "source_type": "departments",
             "source_pk": "D01", "keyword": "", "filters": [],
             "direction": "in", "relation_type": None, "limit": 50})

    # ---- path ----
    def test_path_found(self):
        self.assert_equivalent(
            {"intent": "path", "source_type": "employees", "source_pk": "E001",
             "target_type_to": "departments", "target_pk": "D01",
             "keyword": "", "filters": [], "direction": "out",
             "relation_type": None, "limit": 50})

    def test_path_not_found(self):
        self.assert_equivalent(
            {"intent": "path", "source_type": "employees", "source_pk": "E004",
             "target_type_to": "departments", "target_pk": "D02",
             "keyword": "", "filters": [], "direction": "out",
             "relation_type": None, "limit": 50})


class TestFailClosed(unittest.TestCase):
    def setUp(self):
        self.virt = make_virtual()

    def test_tampered_result_fails_validation(self):
        plan = {"intent": "search", "target_type": "employees", "keyword": "",
                "filters": [], "limit": 50}
        result = execute_query_plan(self.virt, dict(plan))
        result["records"][0]["data"]["salary"] = 999999  # tamper
        validation = validate_result(self.virt, dict(plan), result)
        self.assertFalse(validation["valid"])

    def test_source_drift_fails_validation(self):
        plan = {"intent": "search", "target_type": "employees", "keyword": "",
                "filters": [], "limit": 50}
        result = execute_query_plan(self.virt, dict(plan))
        # source changes between execute and validate
        self.virt.source.mutate("employees", [
            {"emplid": "E001", "name": "张三改", "salary": 10000, "dept_id": "D01"},
            {"emplid": "E002", "name": "李四", "salary": 20000, "dept_id": "D02"},
            {"emplid": "E003", "name": "王五", "salary": 30000, "dept_id": "D01"},
        ])
        validation = validate_result(self.virt, dict(plan), result)
        self.assertFalse(validation["valid"])

    def test_source_refresh_visible_on_next_query(self):
        """The core OBDA promise: source updates are visible immediately."""
        plan = {"intent": "lookup", "target_type": "employees",
                "primary_key": "E001", "keyword": "", "filters": [], "limit": 50}
        result = execute_query_plan(self.virt, dict(plan))
        self.assertEqual(result["records"][0]["data"]["name"], "张三")
        # refresh the physical source
        self.virt.source.mutate("employees", [
            {"emplid": "E001", "name": "张三(已更新)", "salary": 10000, "dept_id": "D01"},
            {"emplid": "E002", "name": "李四", "salary": 20000, "dept_id": "D02"},
            {"emplid": "E003", "name": "王五", "salary": 30000, "dept_id": "D01"},
            {"emplid": "E005", "name": "新员工", "salary": 5000, "dept_id": "D01"},
        ])
        # fresh scope: caches cleared
        self.virt.end_scope()
        result2 = execute_query_plan(self.virt, dict(plan))
        self.assertEqual(result2["records"][0]["data"]["name"], "张三(已更新)")
        validation = validate_result(self.virt, dict(plan), result2)
        self.assertTrue(validation["valid"])
        # new row visible
        plan2 = {"intent": "count", "target_type": "employees", "keyword": "",
                 "filters": [], "limit": 50}
        result3 = execute_query_plan(self.virt, dict(plan2))
        self.assertEqual(result3["count"], 4)


class TestProvenance(unittest.TestCase):
    def test_record_source_in_evidence(self):
        virt = make_virtual()
        plan = {"intent": "search", "target_type": "employees", "keyword": "张",
                "filters": [], "limit": 50}
        result = execute_query_plan(virt, dict(plan))
        validation = validate_result(virt, dict(plan), result)
        provenance = build_provenance(virt, dict(plan), result, validation)
        self.assertTrue(provenance["evidence"])
        entry = provenance["evidence"][0]
        self.assertIn("record_source", entry)
        self.assertEqual(entry["record_source"]["source_id"], "local:test")
        self.assertEqual(entry["record_source"]["table"], "employees")
        self.assertIn("fetched_at", entry["record_source"])

    def test_materialized_has_no_record_source(self):
        mat = make_materialized()
        plan = {"intent": "search", "target_type": "employees", "keyword": "张",
                "filters": [], "limit": 50}
        result = execute_query_plan(mat, dict(plan))
        validation = validate_result(mat, dict(plan), result)
        provenance = build_provenance(mat, dict(plan), result, validation)
        entry = provenance["evidence"][0]
        self.assertNotIn("record_source", entry)


if __name__ == "__main__":
    unittest.main()
