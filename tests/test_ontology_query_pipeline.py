import unittest
from types import SimpleNamespace

import networkx as nx

from ontology_query_pipeline import (
    QueryPlanError,
    _validate_plan,
    build_provenance,
    execute_query_plan,
    interpret_question,
    validate_result,
)


def sample_ontology():
    ontology = SimpleNamespace(
        object_types={
            "Employee": {"primary_key": "employee_id", "properties": ["employee_id", "name", "department_id", "salary"]},
            "Department": {"primary_key": "department_id", "properties": ["department_id", "name"]},
        },
        objects={
            "Employee": {
                "E1": {"employee_id": "E1", "name": "Alice", "department_id": "D1", "salary": 100},
                "E2": {"employee_id": "E2", "name": "Bob", "department_id": "D1", "salary": 200},
                "E3": {"employee_id": "E3", "name": "Carol", "department_id": "D2", "salary": 300},
            },
            "Department": {"D1": {"department_id": "D1", "name": "Data"}},
        },
        link_types={
            "employee_to_department": {
                "source": "Employee", "target": "Department",
                "source_property": "department_id", "target_property": "department_id",
            }
        },
        data_mapping={},
        links=nx.MultiDiGraph(),
    )
    ontology.links.add_node("Employee:E1", type="Employee", pk="E1")
    ontology.links.add_node("Employee:E2", type="Employee", pk="E2")
    ontology.links.add_node("Employee:E3", type="Employee", pk="E3")
    ontology.links.add_node("Department:D1", type="Department", pk="D1")
    ontology.links.add_edge("Employee:E1", "Department:D1", relation_type="employee_to_department")
    ontology.links.add_edge("Employee:E2", "Department:D1", relation_type="employee_to_department")
    return ontology


class OntologyQueryPipelineTests(unittest.TestCase):
    def setUp(self):
        self.ontology = sample_ontology()

    def test_lookup_is_deterministic(self):
        plan = _validate_plan({
            "intent": "lookup", "target_type": "Employee", "primary_key": "E1"
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["records"][0]["data"]["name"], "Alice")
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_search_without_keyword_lists_target_type(self):
        plan = _validate_plan({
            "intent": "search", "target_type": "Employee",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["count"], 3)
        self.assertEqual(
            [item["data"]["name"] for item in result["records"]],
            ["Alice", "Bob", "Carol"],
        )
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_count_with_filter(self):
        plan = _validate_plan({
            "intent": "count", "target_type": "Employee",
            "filters": [{"property": "department_id", "operator": "eq", "value": "D1"}],
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["count"], 2)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_neighbors_uses_declared_relation(self):
        plan = _validate_plan({
            "intent": "neighbors", "source_type": "Employee", "source_pk": "E1",
            "relation_type": "employee_to_department", "direction": "out",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["records"][0]["node_id"], "Department:D1")
        self.assertEqual(len(result["relations"]), 1)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_path_returns_relation_evidence(self):
        plan = _validate_plan({
            "intent": "path", "source_type": "Employee", "source_pk": "E1",
            "target_type_to": "Department", "target_pk": "D1",
            "relation_type": "employee_to_department",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        self.assertTrue(result["found"])
        self.assertEqual(result["length"], 1)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_path_relation_evidence_is_validated(self):
        plan = _validate_plan({
            "intent": "path", "source_type": "Employee", "source_pk": "E1",
            "target_type_to": "Department", "target_pk": "D1",
            "relation_type": "employee_to_department",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        result["relations"] = []
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])
        self.assertTrue(any("路径关系证据" in error for error in validation["errors"]))

    def test_path_empty_result_fails_when_path_exists(self):
        plan = _validate_plan({
            "intent": "path", "source_type": "Employee", "source_pk": "E1",
            "target_type_to": "Department", "target_pk": "D1",
            "relation_type": "employee_to_department",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        result.update({"found": False, "path": [], "records": [], "relations": [], "length": 0})
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])
        self.assertTrue(any("独立计算" in error for error in validation["errors"]))

    def test_neighbors_missing_edge_evidence_fails(self):
        plan = _validate_plan({
            "intent": "neighbors", "source_type": "Employee", "source_pk": "E1",
            "relation_type": "employee_to_department", "direction": "out",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        result["relations"] = []
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])
        self.assertTrue(any("关系证据" in error for error in validation["errors"]))

    def test_unknown_property_is_rejected(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "count", "target_type": "Employee",
                "filters": [{"property": "salary_secret", "operator": "eq", "value": 1}],
            }, self.ontology)

    def test_count_is_recomputed_independently(self):
        plan = _validate_plan({
            "intent": "count", "target_type": "Employee",
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        result["count"] = 99
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])
        self.assertTrue(any("独立复核" in error for error in validation["errors"]))

    def test_tampered_result_fails_validation(self):
        plan = _validate_plan({
            "intent": "lookup", "target_type": "Employee", "primary_key": "E1"
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        result["records"][0]["data"]["name"] = "Mallory"
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])

    def test_provenance_contains_plan_and_evidence(self):
        plan = _validate_plan({
            "intent": "lookup", "target_type": "Employee", "primary_key": "E1"
        }, self.ontology)
        result = execute_query_plan(self.ontology, plan)
        validation = validate_result(self.ontology, plan, result)
        provenance = build_provenance(self.ontology, plan, result, validation, "v1")
        self.assertEqual(provenance["version_id"], "v1")
        self.assertEqual(provenance["evidence_count"], 1)
        self.assertEqual(provenance["evidence"][0]["object_id"], "Employee:E1")


class FilterNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.ontology = sample_ontology()

    def test_field_alias_normalized_to_property(self):
        plan = _validate_plan({
            "intent": "count", "target_type": "Employee",
            "filters": [{"field": "department_id", "op": "eq", "value": "D1"}],
        }, self.ontology)
        self.assertEqual(plan["filters"][0]["property"], "department_id")
        self.assertEqual(plan["filters"][0]["operator"], "eq")
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["count"], 2)

    def test_column_and_operation_aliases(self):
        plan = _validate_plan({
            "intent": "count", "target_type": "Employee",
            "filters": [{"column": "salary", "operation": "gt", "value": 150}],
        }, self.ontology)
        self.assertEqual(plan["filters"][0]["property"], "salary")
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["count"], 2)

    def test_canonical_names_not_overwritten(self):
        plan = _validate_plan({
            "intent": "count", "target_type": "Employee",
            "filters": [{"property": "salary", "operator": "gt", "value": 150,
                         "field": "decoy", "op": "ne"}],
        }, self.ontology)
        self.assertEqual(plan["filters"][0]["property"], "salary")
        self.assertEqual(plan["filters"][0]["operator"], "gt")


class InterpretRetryTests(unittest.TestCase):
    def setUp(self):
        self.ontology = sample_ontology()

    def _client(self, responses):
        calls = {"n": 0}

        class FakeCompletions:
            def create(self, **kwargs):
                i = calls["n"]
                calls["n"] += 1
                content = responses[min(i, len(responses) - 1)]
                return SimpleNamespace(choices=[SimpleNamespace(
                    message=SimpleNamespace(content=content))])

        return SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())), calls

    def test_retry_recovers_from_invalid_intent(self):
        responses = [
            '{"intent": null, "target_type": "Employee"}',
            '{"intent": "count", "target_type": "Employee"}',
        ]
        client, calls = self._client(responses)
        plan = interpret_question(client, "m", "多少人", self.ontology)
        self.assertEqual(plan["intent"], "count")
        self.assertEqual(calls["n"], 2)

    def test_retry_recovers_from_field_alias(self):
        responses = [
            '{"intent": "count", "target_type": "Employee", '
            '"filters": [{"field": "salary", "op": "gt", "value": 150}]}',
        ]
        client, calls = self._client(responses)
        plan = interpret_question(client, "m", "高薪多少人", self.ontology)
        self.assertEqual(plan["intent"], "count")
        # 别名在首次校验即被归一化，无需重试
        self.assertEqual(calls["n"], 1)

    def test_second_failure_raises(self):
        responses = [
            '{"intent": "aggregate", "target_type": "Employee"}',
            '{"intent": "bogus", "target_type": "Employee"}',
        ]
        client, calls = self._client(responses)
        with self.assertRaises(QueryPlanError):
            interpret_question(client, "m", "x", self.ontology)
        self.assertEqual(calls["n"], 2)


class AggregateTests(unittest.TestCase):
    def setUp(self):
        self.ontology = sample_ontology()

    def _plan(self, **overrides):
        raw = {"intent": "aggregate", "target_type": "Employee",
               "aggregate_function": "avg", "aggregate_property": "salary"}
        raw.update(overrides)
        return _validate_plan(raw, self.ontology)

    def test_avg(self):
        plan = self._plan()
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["value"], 200.0)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_sum(self):
        plan = self._plan(aggregate_function="sum")
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["value"], 600.0)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_min_max(self):
        for func, expected in (("min", 100.0), ("max", 300.0)):
            plan = self._plan(aggregate_function=func)
            result = execute_query_plan(self.ontology, plan)
            self.assertEqual(result["value"], expected)
            self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_count_function(self):
        plan = self._plan(aggregate_function="count", aggregate_property=None)
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["value"], 3)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_group_by(self):
        plan = self._plan(aggregate_function="sum", group_by="department_id")
        result = execute_query_plan(self.ontology, plan)
        groups = {row["group"]: row["value"] for row in result["groups"]}
        self.assertEqual(groups, {"D1": 300.0, "D2": 300.0})
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_aggregate_with_filters(self):
        plan = self._plan(
            aggregate_function="sum",
            filters=[{"property": "department_id", "operator": "eq", "value": "D1"}])
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["value"], 300.0)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_non_numeric_values_skipped(self):
        # salary 为字符串数值时仍可聚合；非数值跳过
        self.ontology.objects["Employee"]["E3"]["salary"] = "N/A"
        plan = self._plan(aggregate_function="sum")
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["value"], 300.0)
        self.assertEqual(result["numeric_count"], 2)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_tampered_aggregate_fails_validation(self):
        plan = self._plan()
        result = execute_query_plan(self.ontology, plan)
        result["value"] = 999.0
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])
        self.assertTrue(any("聚合值" in e for e in validation["errors"]))

    def test_tampered_group_fails_validation(self):
        plan = self._plan(aggregate_function="sum", group_by="department_id")
        result = execute_query_plan(self.ontology, plan)
        result["groups"][0]["value"] = 999.0
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])

    def test_missing_aggregate_property_rejected(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "aggregate", "target_type": "Employee",
                "aggregate_function": "avg", "aggregate_property": "",
            }, self.ontology)

    def test_unknown_aggregate_property_rejected(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "aggregate", "target_type": "Employee",
                "aggregate_function": "avg", "aggregate_property": "bonus",
            }, self.ontology)

    def test_unknown_aggregate_function_rejected(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "aggregate", "target_type": "Employee",
                "aggregate_function": "median", "aggregate_property": "salary",
            }, self.ontology)

    def test_unknown_group_by_rejected(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "aggregate", "target_type": "Employee",
                "aggregate_function": "sum", "aggregate_property": "salary",
                "group_by": "team",
            }, self.ontology)

    def test_aggregate_requires_target_type(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "aggregate", "aggregate_function": "count",
            }, self.ontology)


class SearchNeighborsTests(unittest.TestCase):
    """两跳查询：按非主键属性定位源对象，再沿关系展开邻居。"""

    def setUp(self):
        self.ontology = sample_ontology()

    def _plan(self, **overrides):
        raw = {"intent": "search_neighbors", "source_type": "Employee",
               "keyword": "Alice", "direction": "out"}
        raw.update(overrides)
        return _validate_plan(raw, self.ontology)

    def test_two_hop_by_keyword(self):
        plan = self._plan()
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["source_count"], 1)
        self.assertEqual(result["sources"][0]["data"]["name"], "Alice")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["records"][0]["node_id"], "Department:D1")
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_two_hop_by_filter(self):
        plan = self._plan(
            keyword="",
            filters=[{"property": "name", "operator": "eq", "value": "Bob"}])
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["source_count"], 1)
        self.assertEqual(result["records"][0]["node_id"], "Department:D1")
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_two_hop_multiple_sources_dedup_neighbors(self):
        # Alice 和 Bob 都连 D1：邻居去重，关系证据保留两条
        plan = self._plan(keyword="", filters=[
            {"property": "department_id", "operator": "eq", "value": "D1"}])
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["source_count"], 2)
        self.assertEqual(result["count"], 1)  # D1 去重
        self.assertEqual(len(result["relations"]), 2)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_two_hop_no_match(self):
        plan = self._plan(keyword="Nobody")
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["source_count"], 0)
        self.assertEqual(result["count"], 0)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_two_hop_relation_filter(self):
        plan = self._plan(relation_type="employee_to_department")
        result = execute_query_plan(self.ontology, plan)
        self.assertEqual(result["count"], 1)
        self.assertTrue(validate_result(self.ontology, plan, result)["valid"])

    def test_two_hop_tampered_neighbors_fail(self):
        plan = self._plan()
        result = execute_query_plan(self.ontology, plan)
        result["records"] = []
        result["count"] = 0
        validation = validate_result(self.ontology, plan, result)
        self.assertFalse(validation["valid"])
        self.assertTrue(any("邻居对象集合" in e for e in validation["errors"]))

    def test_two_hop_requires_keyword_or_filters(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "search_neighbors", "source_type": "Employee",
            }, self.ontology)

    def test_two_hop_requires_source_type(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "search_neighbors", "keyword": "Alice",
            }, self.ontology)

    def test_two_hop_unknown_filter_property_rejected(self):
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "search_neighbors", "source_type": "Employee",
                "filters": [{"property": "nickname", "operator": "eq", "value": "A"}],
            }, self.ontology)

    def test_two_hop_relation_not_connected_rejected(self):
        # Department 是 employee_to_department 的 target 侧（反向合法），
        # 需要一个真正不在关系两端的对象类型来验证拒绝
        self.ontology.object_types["Project"] = {
            "primary_key": "project_id", "properties": ["project_id", "title"]}
        self.ontology.objects["Project"] = {}
        with self.assertRaises(QueryPlanError):
            _validate_plan({
                "intent": "search_neighbors", "source_type": "Project",
                "keyword": "P1", "relation_type": "employee_to_department",
            }, self.ontology)


if __name__ == "__main__":
    unittest.main()
