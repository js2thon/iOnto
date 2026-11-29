"""Tests for the WebVOWL/OntoSphere-style ontology visualization."""
import unittest

import pandas as pd

from ontology_modeling import AutoOntologyBuilder, Ontology
from ontology_visualization import (
    DATAPROP_VISIBLE_THRESHOLD,
    build_graph_data,
    create_ontology_graph,
)


def make_data():
    return {
        "employees": pd.DataFrame({
            "emp_id": ["E001", "E002", "E003"],
            "name": ["张三", "李四", "王五"],
            "salary": [10000, 20000, 30000],
            "dept_id": ["D01", "D02", "D01"],
        }),
        "departments": pd.DataFrame({
            "dept_id": ["D01", "D02"],
            "dept_name": ["研发", "销售"],
        }),
    }


def make_ontology():
    return AutoOntologyBuilder().from_dataframes(make_data())


class TestBuildGraphData(unittest.TestCase):
    def setUp(self):
        self.ontology = make_ontology()
        self.data = build_graph_data(self.ontology)

    def test_class_nodes(self):
        classes = [n for n in self.data["nodes"] if n["kind"] == "class"]
        self.assertEqual(len(classes), 2)
        emp = next(n for n in classes if n["label"] == "employees")
        self.assertEqual(emp["count"], 3)
        self.assertEqual(emp["primary_key"], "emp_id")
        self.assertIn("name", emp["properties"])
        self.assertTrue(emp["description"])

    def test_objectprop_edges(self):
        ops = [e for e in self.data["edges"] if e["kind"] == "objectprop"]
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]["source"], "cls:employees")
        self.assertEqual(ops[0]["target"], "cls:departments")
        self.assertEqual(ops[0]["source_property"], "dept_id")
        self.assertEqual(ops[0]["target_property"], "dept_id")

    def test_datatype_nodes_aggregated(self):
        dts = [n for n in self.data["nodes"] if n["kind"] == "datatype"]
        kinds = {n["dt_kind"] for n in dts}
        self.assertEqual(kinds, {"text", "integer"})
        self.assertLessEqual(len(dts), 6)

    def test_dataprop_edges(self):
        dps = [e for e in self.data["edges"] if e["kind"] == "dataprop"]
        self.assertEqual(len(dps), 6)
        salary = next(e for e in dps if e["label"] == "salary")
        self.assertEqual(salary["source"], "cls:employees")
        self.assertEqual(salary["target"], "dt:integer")

    def test_kind_fallback_from_instance_values(self):
        # 无 table_metas：实例值兜底推断
        data = build_graph_data(self.ontology, None)
        dps = [e for e in data["edges"] if e["kind"] == "dataprop"]
        salary = next(e for e in dps if e["label"] == "salary")
        self.assertEqual(salary["target"], "dt:integer")
        name = next(e for e in dps if e["label"] == "name")
        self.assertEqual(name["target"], "dt:text")

    def test_empty_ontology(self):
        data = build_graph_data(Ontology())
        self.assertEqual(data["nodes"], [])
        self.assertEqual(data["edges"], [])
        self.assertEqual(data["meta"]["class_count"], 0)

    def test_dangling_link_skipped(self):
        ontology = make_ontology()
        ontology.add_link_type("ghost_rel", "employees", "nonexistent")
        data = build_graph_data(ontology)
        ops = [e for e in data["edges"] if e["kind"] == "objectprop"]
        self.assertEqual(len(ops), 1)  # ghost 被跳过

    def test_dataprop_threshold(self):
        ontology = make_ontology()
        # 构造超阈值列数
        columns = {f"col_{i}": [i, i + 1] for i in range(DATAPROP_VISIBLE_THRESHOLD)}
        columns["emp_id"] = ["E1", "E2"]
        ontology2 = AutoOntologyBuilder().from_dataframes({
            "big": pd.DataFrame(columns)})
        data = build_graph_data(ontology2)
        self.assertFalse(data["meta"]["dataprop_default_visible"])
        self.assertTrue(self.data["meta"]["dataprop_default_visible"])

    def test_abox_nodes_and_edges(self):
        abox = self.data["abox"]
        self.assertEqual(len(abox["nodes"]), 5)  # 3 员工 + 2 部门
        self.assertEqual(len(abox["edges"]), 3)
        self.assertFalse(abox["truncated"])
        node_ids = {n["id"] for n in abox["nodes"]}
        self.assertIn("employees:E001", node_ids)
        self.assertIn("departments:D01", node_ids)

    def test_abox_truncation(self):
        ontology = make_ontology()
        # 直接构造超限实例
        for i in range(400):
            ontology.objects["employees"][f"X{i}"] = {"emp_id": f"X{i}"}
            ontology.links.add_node(f"employees:X{i}", type="employees", pk=f"X{i}")
        data = build_graph_data(ontology)
        self.assertTrue(data["abox"]["truncated"])
        self.assertLessEqual(len(data["abox"]["nodes"]), 300)

    def test_meta_counts(self):
        meta = self.data["meta"]
        self.assertEqual(meta["class_count"], 2)
        self.assertEqual(meta["objectprop_count"], 1)
        self.assertEqual(meta["dataprop_count"], 6)
        self.assertEqual(meta["instance_count"], 5)


class TestCreateOntologyGraph(unittest.TestCase):
    def test_html_contains_d3_cdn(self):
        html = create_ontology_graph(make_ontology())
        self.assertIn("d3@7", html)
        self.assertIn("d3.min.js", html)

    def test_html_contains_data(self):
        html = create_ontology_graph(make_ontology())
        self.assertIn("cls:employees", html)
        self.assertIn("dt:integer", html)
        self.assertIn("employees_to_departments", html)

    def test_html_contains_legend_and_toolbar(self):
        html = create_ontology_graph(make_ontology())
        self.assertIn("wv-legend", html)
        self.assertIn("btn-tbox", html)
        self.assertIn("btn-abox", html)
        self.assertIn("btn-dataprop", html)
        self.assertIn("wv-search", html)
        self.assertIn("btn-png", html)

    def test_html_contains_ontosphere_features(self):
        # OntoSphere 风格：小地图 / 统计面板 / 布局选择 / 边标签开关 / 搜索徽章
        html = create_ontology_graph(make_ontology())
        self.assertIn("wv-minimap", html)
        self.assertIn("wv-stats", html)
        self.assertIn("wv-layout", html)
        self.assertIn("btn-labels", html)
        self.assertIn("wv-search-badge", html)
        self.assertIn("focusNode", html)
        self.assertIn("updateMinimap", html)

    def test_html_contains_layout_algorithms(self):
        html = create_ontology_graph(make_ontology())
        self.assertIn("radial", html)
        self.assertIn("grid", html)
        self.assertIn("force", html)

    def test_html_is_nonempty_string(self):
        html = create_ontology_graph(make_ontology())
        self.assertIsInstance(html, str)
        self.assertGreater(len(html), 5000)

    def test_empty_ontology_html(self):
        html = create_ontology_graph(Ontology())
        self.assertIsInstance(html, str)
        self.assertIn("d3@7", html)


if __name__ == "__main__":
    unittest.main()
