"""Tests for the ontology modeling kernel (Ontology / AutoOntologyBuilder /
metadata layer / design layer). Imports ontology_modeling directly — never
the Streamlit app.
"""
import unittest

import pandas as pd

from ontology_modeling import (
    AutoOntologyBuilder,
    FkCandidate,
    Ontology,
    OntologyDesignSpec,
    PropertyDesign,
    TypeDesign,
    LinkDesign,
    detect_fk_candidates,
    extract_table_meta,
    extract_table_metas,
    primary_key_candidates,
    preview_ontology_from_spec,
    score_fk_candidates,
    spec_from_ontology,
    validate_design,
)


def make_data():
    return {
        "employees": pd.DataFrame({
            "emplid": ["E001", "E002", "E003"],
            "name": ["张三", "李四", "王五"],
            "salary": [10000, 20000, 30000],
            "dept_id": ["D01", "D02", "D01"],
        }),
        "departments": pd.DataFrame({
            "dept_id": ["D01", "D02"],
            "dept_name": ["研发", "销售"],
        }),
    }


class TestOntologyCore(unittest.TestCase):
    def test_export_from_dict_roundtrip(self):
        builder = AutoOntologyBuilder()
        ontology = builder.from_dataframes(make_data())
        data = ontology.snapshot_dict()
        rebuilt = Ontology.from_dict(data)
        self.assertEqual(rebuilt.snapshot_dict(), data)

    def test_add_objects_rejects_empty_pk(self):
        ontology = Ontology()
        ontology.add_object_type("t", "id", ["id"])
        with self.assertRaises(ValueError):
            ontology.add_objects("t", [{"id": None}])

    def test_add_objects_rejects_duplicate_pk(self):
        ontology = Ontology()
        ontology.add_object_type("t", "id", ["id"])
        ontology.add_objects("t", [{"id": "1"}])
        with self.assertRaises(ValueError):
            ontology.add_objects("t", [{"id": "1"}])

    def test_add_links_skips_dangling_targets(self):
        ontology = Ontology()
        ontology.add_object_type("a", "id", ["id"])
        ontology.add_objects("a", [{"id": "1"}])
        ontology.add_link_type("r", "a", "a")
        ontology.add_links("r", [("1", "1"), ("1", "ghost")])
        self.assertEqual(ontology.links.number_of_edges(), 1)


class TestPrimaryKeyInference(unittest.TestCase):
    def test_convention_id(self):
        df = pd.DataFrame({"id": [1, 2], "name": ["a", "b"]})
        self.assertEqual(AutoOntologyBuilder.infer_primary_key(df, "t"), "id")

    def test_convention_table_id(self):
        df = pd.DataFrame({"emp_id": [1, 2], "name": ["a", "b"]})
        self.assertEqual(AutoOntologyBuilder.infer_primary_key(df, "emp"), "emp_id")

    def test_fallback_unique_column(self):
        df = pd.DataFrame({"code": [1, 2], "name": ["a", "a"]})
        self.assertEqual(AutoOntologyBuilder.infer_primary_key(df, "t"), "code")

    def test_no_guess_returns_empty(self):
        df = pd.DataFrame({"name": ["a", "a"]})
        self.assertEqual(AutoOntologyBuilder.infer_primary_key(df, "t"), "")

    def test_candidates_first_matches_infer(self):
        df = pd.DataFrame({"id": [1, 2], "code": [10, 20], "name": ["a", "b"]})
        cands = primary_key_candidates(df, "t")
        self.assertEqual(cands[0].column, "id")
        self.assertEqual(cands[0].column, AutoOntologyBuilder.infer_primary_key(df, "t"))
        self.assertTrue(all(c.unique and c.non_null for c in cands))

    def test_candidates_empty_columns_raises(self):
        with self.assertRaises(ValueError):
            primary_key_candidates(pd.DataFrame(), "t")


class TestFkCandidates(unittest.TestCase):
    def test_three_rules(self):
        table_columns = {
            "emp": ["emp_id", "name", "dept_id", "old_dept_id", "departments_id"],
            "dept": ["dept_id", "dept_name"],
            "departments": ["departments_id", "name"],
        }
        primary_keys = {"emp": "emp_id", "dept": "dept_id",
                        "departments": "departments_id"}
        cands = detect_fk_candidates(table_columns, primary_keys)
        pairs = {(c.source_table, c.source_column, c.target_table) for c in cands}
        self.assertIn(("emp", "dept_id", "dept"), pairs)   # 规则1：列名=目标主键
        self.assertIn(("emp", "old_dept_id", "dept"), pairs)  # 规则3：后缀_{目标表}_id
        self.assertIn(("emp", "departments_id", "departments"), pairs)  # 规则2：列名={目标表}_id
        # 源主键列不作为外键候选
        self.assertNotIn(("emp", "emp_id", "dept"), pairs)
        # 无自环
        self.assertNotIn(("dept", "dept_id", "dept"), pairs)

    def test_from_dataframes_auto_links_unchanged(self):
        builder = AutoOntologyBuilder()
        ontology = builder.from_dataframes(make_data())
        self.assertIn("employees_to_departments", ontology.link_types)
        info = ontology.link_types["employees_to_departments"]
        self.assertEqual(info["source"], "employees")
        self.assertEqual(info["target"], "departments")
        self.assertEqual(info["source_property"], "dept_id")
        self.assertEqual(info["target_property"], "dept_id")
        self.assertEqual(ontology.links.number_of_edges(), 3)

    def test_score_fk_candidates_counts(self):
        data = make_data()
        cands = [FkCandidate(
            source_table="employees", source_column="dept_id",
            target_table="departments", target_column="dept_id",
            rule="列名=目标主键")]
        scored = score_fk_candidates(cands, data)
        self.assertEqual(scored[0].match_count, 3)
        # 悬空值不计
        data2 = make_data()
        data2["employees"] = pd.DataFrame({
            "emplid": ["E1", "E2"], "dept_id": ["D01", "D99"],
        })
        scored2 = score_fk_candidates(cands, data2)
        self.assertEqual(scored2[0].match_count, 1)


class TestFromDesign(unittest.TestCase):
    def test_column_subset(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid", properties=["emplid", "name"]),
        ])
        ontology = AutoOntologyBuilder().from_design(spec, data)
        self.assertEqual(ontology.object_types["employees"]["properties"],
                         ["emplid", "name"])
        self.assertEqual(ontology.objects["employees"]["E001"],
                         {"emplid": "E001", "name": "张三"})

    def test_custom_name_and_description(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="员工", source_table="employees",
                       primary_key="emplid", properties=["emplid", "name"],
                       description="员工对象"),
        ])
        ontology = AutoOntologyBuilder().from_design(spec, data)
        self.assertIn("员工", ontology.object_types)
        self.assertEqual(ontology.object_types["员工"]["description"], "员工对象")
        self.assertEqual(ontology.data_mapping["员工"]["source_name"], "employees")

    def test_custom_target_join_column(self):
        data = {
            "emp": pd.DataFrame({
                "emplid": ["E1", "E2"],
                "dept_name": ["研发", "销售"],
            }),
            "dept": pd.DataFrame({
                "dept_id": ["D1", "D2"],
                "dept_name": ["研发", "销售"],
            }),
        }
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="emp", source_table="emp", primary_key="emplid",
                       properties=["emplid", "dept_name"]),
            TypeDesign(id="t1", name="dept", source_table="dept", primary_key="dept_id",
                       properties=["dept_id", "dept_name"]),
        ], links=[
            LinkDesign(id="l0", name="属于", source_type="emp",
                       source_property="dept_name", target_type="dept",
                       target_property="dept_name"),
        ])
        ontology = AutoOntologyBuilder().from_design(spec, data)
        edges = list(ontology.links.edges(data=True))
        self.assertEqual(len(edges), 2)
        endpoints = {(u, v) for u, v, _ in edges}
        self.assertEqual(endpoints, {("emp:E1", "dept:D1"), ("emp:E2", "dept:D2")})

    def test_join_on_target_pk_degenerates_to_legacy(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid",
                       properties=["emplid", "name", "salary", "dept_id"]),
            TypeDesign(id="t1", name="departments", source_table="departments",
                       primary_key="dept_id", properties=["dept_id", "dept_name"]),
        ], links=[
            LinkDesign(id="l0", name="属于", source_type="employees",
                       source_property="dept_id", target_type="departments",
                       target_property="dept_id"),
        ])
        designed = AutoOntologyBuilder().from_design(spec, data)
        auto = AutoOntologyBuilder().from_dataframes(data)
        self.assertEqual(
            sorted(designed.links.edges()),
            sorted(auto.links.edges()),
        )

    def test_pk_validation(self):
        data = {"t": pd.DataFrame({"id": ["1", "1"], "name": ["a", "b"]})}
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="t", source_table="t", primary_key="id",
                       properties=["id", "name"]),
        ])
        with self.assertRaises(ValueError):
            AutoOntologyBuilder().from_design(spec, data)

    def test_validate_design_errors(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="dup", source_table="employees",
                       primary_key="emplid", properties=["emplid"]),
            TypeDesign(id="t1", name="dup", source_table="employees",
                       primary_key="emplid", properties=["emplid"]),
        ], links=[
            LinkDesign(id="l0", name="r", source_type="ghost",
                       source_property="x", target_type="dup",
                       target_property="y"),
        ])
        errors = validate_design(spec, data)
        self.assertTrue(any("重复" in e for e in errors))
        self.assertTrue(any("ghost" in e for e in errors))

    def test_parity_with_from_dataframes(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid",
                       properties=["emplid", "name", "salary", "dept_id"]),
            TypeDesign(id="t1", name="departments", source_table="departments",
                       primary_key="dept_id", properties=["dept_id", "dept_name"]),
        ], links=[
            LinkDesign(id="l0", name="employees_to_departments",
                       source_type="employees", source_property="dept_id",
                       target_type="departments", target_property="dept_id"),
        ])
        designed = AutoOntologyBuilder().from_design(spec, data)
        auto = AutoOntologyBuilder().from_dataframes(data)
        self.assertEqual(designed.object_types, auto.object_types)
        self.assertEqual(designed.objects, auto.objects)
        # description 文案不同（自动 vs 手动），其余字段一致
        for name, info in auto.link_types.items():
            self.assertEqual(designed.link_types[name]["source"], info["source"])
            self.assertEqual(designed.link_types[name]["target"], info["target"])
            self.assertEqual(designed.link_types[name]["source_property"], info["source_property"])
            self.assertEqual(designed.link_types[name]["target_property"], info["target_property"])
        # join_tables 是新字段（多表组合），仅在有组合时出现；对齐后比较
        for mapping in (designed.data_mapping, auto.data_mapping):
            for m in mapping.values():
                m.setdefault("join_tables", [])
        self.assertEqual(designed.data_mapping, auto.data_mapping)
        self.assertEqual(sorted(designed.links.edges()), sorted(auto.links.edges()))


class TestSpecRoundtrip(unittest.TestCase):
    def test_spec_from_ontology_roundtrip(self):
        data = make_data()
        auto = AutoOntologyBuilder().from_dataframes(data)
        spec = spec_from_ontology(auto)
        rebuilt = AutoOntologyBuilder().from_design(spec, data)
        self.assertEqual(rebuilt.object_types, auto.object_types)
        self.assertEqual(rebuilt.objects, auto.objects)
        self.assertEqual(rebuilt.link_types, auto.link_types)


class TestTableMeta(unittest.TestCase):
    def test_pg_kinds_override_dtype(self):
        df = pd.DataFrame({"id": [1, 2], "name": ["a", "b"]})
        meta = extract_table_meta(
            df, "t", source_kind="postgresql",
            column_kinds={"id": "integer", "name": "text"})
        kinds = {c.name: c.kind for c in meta.columns}
        self.assertEqual(kinds["id"], "integer")
        self.assertEqual(kinds["name"], "text")

    def test_file_dtypes(self):
        df = pd.DataFrame({"id": [1, 2], "name": ["a", "b"]})
        meta = extract_table_meta(df, "t", source_kind="file")
        kinds = {c.name: c.kind for c in meta.columns}
        self.assertEqual(kinds["id"], "integer")
        self.assertEqual(kinds["name"], "text")

    def test_stats_and_samples(self):
        df = pd.DataFrame({"id": [1, 2, 3, None], "name": ["a", "b", "a", None]})
        meta = extract_table_meta(df, "t")
        id_meta = next(c for c in meta.columns if c.name == "id")
        self.assertFalse(id_meta.non_null)
        self.assertEqual(id_meta.null_count, 1)
        self.assertEqual(id_meta.distinct_count, 3)
        name_meta = next(c for c in meta.columns if c.name == "name")
        self.assertEqual(name_meta.sample_values, ["a", "b"])

    def test_extract_table_metas_with_fk(self):
        data = make_data()
        metas = extract_table_metas(data, {"employees": "file", "departments": "file"})
        self.assertIn("employees", metas)
        emp_fk = metas["employees"].fk_candidates
        self.assertTrue(any(c.source_column == "dept_id" for c in emp_fk))
        self.assertTrue(all(c.match_count is not None for c in emp_fk))


class TestDescriptionEdit(unittest.TestCase):
    def test_description_edit_live(self):
        data = make_data()
        ontology = AutoOntologyBuilder().from_dataframes(data)
        before_objects = dict(ontology.objects)
        before_edges = ontology.links.number_of_edges()
        ontology.object_types["employees"]["description"] = "新描述"
        self.assertEqual(ontology.object_types["employees"]["description"], "新描述")
        self.assertEqual(ontology.objects, before_objects)
        self.assertEqual(ontology.links.number_of_edges(), before_edges)


class TestPreviewOntologyFromSpec(unittest.TestCase):
    def make_spec(self, data):
        return OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid",
                       properties=["emplid", "name", "salary", "dept_id"]),
            TypeDesign(id="t1", name="departments", source_table="departments",
                       primary_key="dept_id", properties=["dept_id", "dept_name"]),
        ], links=[
            LinkDesign(id="l0", name="employees_to_departments",
                       source_type="employees", source_property="dept_id",
                       target_type="departments", target_property="dept_id"),
        ])

    def test_tbox_reflects_spec_without_materialization(self):
        # 未物化：T-Box 仍完整，实例为空
        spec = self.make_spec(make_data())
        preview = preview_ontology_from_spec(spec, None)
        self.assertEqual(set(preview.object_types), {"employees", "departments"})
        self.assertEqual(set(preview.link_types), {"employees_to_departments"})
        self.assertEqual(preview.objects["employees"], {})
        self.assertEqual(preview.links.number_of_nodes(), 0)

    def test_new_type_in_spec_shows_up(self):
        data = make_data()
        materialized = AutoOntologyBuilder().from_dataframes(data)
        spec = self.make_spec(data)
        spec.types.append(TypeDesign(
            id="t2", name="projects", source_table="employees",
            primary_key="emplid", properties=["emplid", "name"]))
        preview = preview_ontology_from_spec(spec, materialized)
        self.assertIn("projects", preview.object_types)
        # 新类型无匹配实例
        self.assertEqual(preview.objects["projects"], {})
        # 已物化类型实例并入
        self.assertEqual(len(preview.objects["employees"]), 3)

    def test_modified_type_signature_drops_instances(self):
        data = make_data()
        materialized = AutoOntologyBuilder().from_dataframes(data)
        spec = self.make_spec(data)
        spec.types[0].properties = ["emplid", "name"]  # 属性子集变化
        preview = preview_ontology_from_spec(spec, materialized)
        self.assertEqual(preview.objects["employees"], {})
        # departments 签名未变，实例仍并入；但关系边因源端悬空被丢弃
        self.assertEqual(len(preview.objects["departments"]), 2)
        self.assertEqual(preview.links.number_of_edges(), 0)

    def test_new_link_in_spec_shows_up(self):
        data = make_data()
        materialized = AutoOntologyBuilder().from_dataframes(data)
        spec = self.make_spec(data)
        spec.links.append(LinkDesign(
            id="l1", name="dept_has_employees", source_type="departments",
            source_property="dept_id", target_type="employees",
            target_property="dept_id"))
        preview = preview_ontology_from_spec(spec, materialized)
        self.assertIn("dept_has_employees", preview.link_types)
        # 新关系无匹配边；旧关系边保留
        self.assertEqual(preview.links.number_of_edges(), 3)

    def test_removed_link_drops_edges(self):
        data = make_data()
        materialized = AutoOntologyBuilder().from_dataframes(data)
        spec = self.make_spec(data)
        spec.links = []
        preview = preview_ontology_from_spec(spec, materialized)
        self.assertEqual(preview.link_types, {})
        self.assertEqual(preview.links.number_of_edges(), 0)
        # 类型实例仍保留
        self.assertEqual(len(preview.objects["employees"]), 3)

    def test_empty_spec(self):
        preview = preview_ontology_from_spec(OntologyDesignSpec(), None)
        self.assertEqual(preview.object_types, {})
        self.assertEqual(preview.link_types, {})


class TestMultiTableComposition(unittest.TestCase):
    """T-Box 多表组合：join_tables 按主键合并属性。"""

    def make_data(self):
        return {
            "employees": pd.DataFrame({
                "emplid": ["E001", "E002", "E003"],
                "name": ["张三", "李四", "王五"],
                "dept_id": ["D01", "D02", "D01"],
            }),
            "emp_profiles": pd.DataFrame({
                "emplid": ["E001", "E002", "E004"],  # E004 悬空，E003 缺失
                "salary": [10000, 20000, 99999],
                "level": ["P5", "P6", "P7"],
            }),
        }

    def test_join_tables_merge_properties(self):
        data = self.make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="员工", source_table="employees",
                       primary_key="emplid",
                       properties=["emplid", "name", "salary", "level"],
                       join_tables=["emp_profiles"]),
        ])
        ontology = AutoOntologyBuilder().from_design(spec, data)
        self.assertEqual(
            ontology.object_types["员工"]["properties"],
            ["emplid", "name", "salary", "level"])
        # E003 在组合表缺失 → salary/level 为 None（左连接语义）
        self.assertEqual(ontology.objects["员工"]["E001"]["salary"], 10000)
        self.assertIsNone(ontology.objects["员工"]["E003"]["salary"])
        # E004 悬空行不进入（主表为准）
        self.assertNotIn("E004", ontology.objects["员工"])
        self.assertEqual(ontology.data_mapping["员工"]["join_tables"], ["emp_profiles"])

    def test_join_table_missing_pk_rejected(self):
        data = self.make_data()
        data["emp_profiles"] = pd.DataFrame({
            "emp_no": ["E001"], "salary": [1]})  # 无 emplid 列
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="员工", source_table="employees",
                       primary_key="emplid", properties=["emplid", "name"],
                       join_tables=["emp_profiles"]),
        ])
        errors = validate_design(spec, data)
        self.assertTrue(any("缺少主键列" in e for e in errors))

    def test_property_from_join_table_resolved(self):
        data = self.make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="员工", source_table="employees",
                       primary_key="emplid",
                       properties=["emplid", "name", "salary"],
                       join_tables=["emp_profiles"]),
        ])
        errors = validate_design(spec, data)
        self.assertEqual(errors, [])


class TestPropertyDesign(unittest.TestCase):
    """T-Box 属性级编辑：改名 / 自定义属性。"""

    def test_property_rename(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid", properties=["emplid", "name"],
                       property_designs=[
                           PropertyDesign(name="emplid", source_column="emplid"),
                           PropertyDesign(name="姓名", source_column="name"),
                       ]),
        ])
        ontology = AutoOntologyBuilder().from_design(spec, data)
        self.assertEqual(
            ontology.object_types["employees"]["properties"], ["emplid", "姓名"])
        self.assertEqual(ontology.objects["employees"]["E001"]["姓名"], "张三")

    def test_custom_property_fills_none(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid", properties=["emplid", "备注"],
                       property_designs=[
                           PropertyDesign(name="emplid", source_column="emplid"),
                           PropertyDesign(name="备注", source_column=""),
                       ]),
        ])
        ontology = AutoOntologyBuilder().from_design(spec, data)
        self.assertIn("备注", ontology.object_types["employees"]["properties"])
        self.assertIsNone(ontology.objects["employees"]["E001"]["备注"])

    def test_duplicate_property_names_rejected(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid", properties=["emplid", "name"],
                       property_designs=[
                           PropertyDesign(name="dup", source_column="name"),
                           PropertyDesign(name="dup", source_column="salary"),
                       ]),
        ])
        errors = validate_design(spec, data)
        self.assertTrue(any("属性名重复" in e for e in errors))

    def test_unknown_source_column_rejected(self):
        data = make_data()
        spec = OntologyDesignSpec(types=[
            TypeDesign(id="t0", name="employees", source_table="employees",
                       primary_key="emplid", properties=["emplid", "x"],
                       property_designs=[
                           PropertyDesign(name="emplid", source_column="emplid"),
                           PropertyDesign(name="x", source_column="no_such_col"),
                       ]),
        ])
        errors = validate_design(spec, data)
        self.assertTrue(any("no_such_col" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
