"""Ontology modeling kernel: Ontology, AutoOntologyBuilder, metadata and design layers.

Extracted verbatim from ontology_studio_v3.py so it can be imported and
tested without Streamlit. The Ontology data structures are unchanged.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import networkx as nx
import pandas as pd
from rdflib import Graph, Literal, Namespace, OWL, RDF, RDFS, URIRef

from obda.sources import pg_kind


def json_safe(value: Any) -> Any:
    """将 Pandas / NumPy 类型转换为可 JSON 序列化类型。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def safe_records(df: pd.DataFrame) -> List[Dict[str, Any]]:
    return [
        {str(k): json_safe(v) for k, v in row.items()}
        for row in df.to_dict(orient="records")
    ]


def make_node_id(type_name: str, pk: Any) -> str:
    return f"{type_name}:{pk}"


# ---------------------------------------------------------------------
# 本体数据模型
# ---------------------------------------------------------------------
class Ontology:
    def __init__(self) -> None:
        self.object_types: Dict[str, Dict[str, Any]] = {}
        self.objects: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.links = nx.MultiDiGraph()
        self.link_types: Dict[str, Dict[str, Any]] = {}
        self.data_mapping: Dict[str, Dict[str, Any]] = {}
        self.actions_log: List[Dict[str, Any]] = []

    def add_object_type(
        self,
        name: str,
        primary_key: str,
        properties: List[str],
        description: str = "",
    ) -> None:
        self.object_types[name] = {
            "primary_key": primary_key,
            "properties": list(properties),
            "description": description,
        }
        self.objects.setdefault(name, {})

    def add_objects(self, type_name: str, records: List[Dict[str, Any]]) -> None:
        if type_name not in self.object_types:
            raise ValueError(f"ObjectType '{type_name}' 不存在")
        pk_field = self.object_types[type_name]["primary_key"]

        for row_number, record in enumerate(records, start=1):
            clean = {str(k): json_safe(v) for k, v in record.items()}
            pk_value = clean.get(pk_field)
            if pk_value is None or str(pk_value).strip() == "":
                raise ValueError(
                    f"对象类型 {type_name} 第 {row_number} 行主键 {pk_field} 为空；拒绝静默丢弃记录"
                )

            key = str(pk_value)
            if key in self.objects[type_name]:
                raise ValueError(
                    f"对象类型 {type_name} 存在重复主键 {key}；拒绝覆盖已有实例"
                )
            self.objects[type_name][key] = clean
            self.links.add_node(
                make_node_id(type_name, key),
                type=type_name,
                pk=key,
                label=f"{type_name}:{key}",
                **{str(k): str(v) for k, v in clean.items() if v is not None},
            )

    def add_link_type(
        self,
        name: str,
        source_type: str,
        target_type: str,
        description: str = "",
        source_property: str = "",
        target_property: str = "",
    ) -> None:
        self.link_types[name] = {
            "source": source_type,
            "target": target_type,
            "description": description,
            "source_property": source_property,
            "target_property": target_property,
        }

    def add_links(
        self,
        link_name: str,
        pairs: List[Tuple[str, str]],
    ) -> None:
        if link_name not in self.link_types:
            return

        info = self.link_types[link_name]
        src_type, tgt_type = info["source"], info["target"]

        for src_pk, tgt_pk in pairs:
            src_node = make_node_id(src_type, src_pk)
            tgt_node = make_node_id(tgt_type, tgt_pk)
            if src_node in self.links and tgt_node in self.links:
                self.links.add_edge(
                    src_node,
                    tgt_node,
                    key=link_name,
                    label=link_name,
                    relation_type=link_name,
                    source_type=src_type,
                    target_type=tgt_type,
                    source_pk=str(src_pk),
                    target_pk=str(tgt_pk),
                    description=info.get("description", ""),
                )

    def create_object(self, type_name: str, data: Dict[str, Any]) -> Optional[str]:
        if type_name not in self.object_types:
            return None

        pk_field = self.object_types[type_name]["primary_key"]
        clean = {str(k): json_safe(v) for k, v in data.items()}
        if clean.get(pk_field) is None or str(clean.get(pk_field)).strip() == "":
            raise ValueError(f"创建 {type_name} 失败：必须显式提供有效主键 {pk_field}")

        key = str(clean[pk_field])
        if key in self.objects[type_name]:
            raise ValueError(f"主键 {key} 已存在")

        self.objects[type_name][key] = clean
        self.links.add_node(
            make_node_id(type_name, key),
            type=type_name,
            pk=key,
            label=f"{type_name}:{key}",
            **{str(k): str(v) for k, v in clean.items() if v is not None},
        )
        self.actions_log.append({
            "action": "create", "type": type_name, "pk": key,
            "data": clean, "timestamp": datetime.now().isoformat(),
        })
        return key

    def update_object(
        self, type_name: str, primary_key: str, updates: Dict[str, Any]
    ) -> bool:
        key = str(primary_key)
        if type_name not in self.objects or key not in self.objects[type_name]:
            return False

        pk_field = self.object_types[type_name]["primary_key"]
        if pk_field in updates and str(updates[pk_field]) != key:
            raise ValueError("不允许通过更新操作修改主键")

        clean_updates = {k: json_safe(v) for k, v in updates.items()}
        self.objects[type_name][key].update(clean_updates)
        node_id = make_node_id(type_name, key)

        if node_id in self.links:
            for k, v in clean_updates.items():
                self.links.nodes[node_id][k] = str(v) if v is not None else None

        self.actions_log.append({
            "action": "update", "type": type_name, "pk": key,
            "updates": clean_updates, "timestamp": datetime.now().isoformat(),
        })
        return True

    def delete_object(self, type_name: str, primary_key: str) -> bool:
        key = str(primary_key)
        if type_name not in self.objects or key not in self.objects[type_name]:
            return False

        del self.objects[type_name][key]
        node_id = make_node_id(type_name, key)
        if node_id in self.links:
            self.links.remove_node(node_id)

        self.actions_log.append({
            "action": "delete", "type": type_name, "pk": key,
            "timestamp": datetime.now().isoformat(),
        })
        return True

    def summary(self) -> str:
        lines = ["### 本体摘要"]
        lines.append(f"- **Object Types**：{list(self.object_types.keys())}")
        for type_name, info in self.object_types.items():
            count = len(self.objects.get(type_name, {}))
            lines.append(
                f"  - `{type_name}`：**{count}** 个对象；"
                f"主键：`{info['primary_key']}`；"
                f"属性数：{len(info['properties'])}"
            )
        lines.append(f"- **Link Types**：{list(self.link_types.keys())}")
        lines.append(f"- **实体节点数**：{self.links.number_of_nodes()}")
        lines.append(f"- **关系边数**：{self.links.number_of_edges()}")
        lines.append(f"- **Action 次数**：{len(self.actions_log)}")
        return "\n".join(lines)

    def _extract_question_tokens(self, question: str) -> List[str]:
        """从问题中提取可用于匹配实体的关键词（数字 ID、英文词、中文词）。"""
        text = (question or "").strip().lower()
        if not text:
            return []

        tokens: List[str] = []
        # 连续数字 / 字母数字 ID（如 1001、emp_1001）
        tokens.extend(re.findall(r"[a-z0-9][a-z0-9_\-]{1,}", text))
        # 中文连续词（2 字以上）
        tokens.extend(re.findall(r"[\u4e00-\u9fff]{2,}", text))
        # 去重并过滤过短 token
        seen = set()
        result = []
        for t in tokens:
            t = t.strip()
            if len(t) < 2 or t in seen:
                continue
            # 过滤常见停用词（中英）
            if t in {
                "哪个", "哪些", "什么", "多少", "如何", "怎么", "是否",
                "属于", "相关", "关系", "查询", "显示", "列出", "所有",
                "the", "and", "or", "for", "with", "from", "that", "this",
                "what", "which", "where", "when", "how", "many", "list",
            }:
                continue
            seen.add(t)
            result.append(t)
        return result

    def retrieve_relevant_objects(
        self,
        question: str,
        max_per_type: int = 30,
        max_total: int = 120,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        按问题关键词检索相关实例，并补充其一跳邻居。
        无命中时回退为每种类型少量样本，保证问答仍可用。
        """
        tokens = self._extract_question_tokens(question)
        selected: Dict[str, Dict[str, Dict[str, Any]]] = {
            t: {} for t in self.object_types
        }
        matched_node_ids: List[str] = []

        def _record_matches(obj: Dict[str, Any], tokens: List[str]) -> bool:
            if not tokens:
                return False
            blob = " ".join(str(v).lower() for v in obj.values() if v is not None)
            return any(tok in blob for tok in tokens)

        # 1) 关键词命中
        if tokens:
            for type_name, objects in self.objects.items():
                for pk, obj in objects.items():
                    if _record_matches(obj, tokens):
                        selected[type_name][pk] = obj
                        matched_node_ids.append(make_node_id(type_name, pk))
                        if len(selected[type_name]) >= max_per_type:
                            break

        # 2) 一跳邻居扩展（关系路径问答更完整）
        if matched_node_ids and self.links.number_of_edges() > 0:
            neighbor_ids = set()
            for nid in matched_node_ids[:80]:
                if nid not in self.links:
                    continue
                neighbor_ids.update(self.links.predecessors(nid))
                neighbor_ids.update(self.links.successors(nid))
            for nid in neighbor_ids:
                attrs = self.links.nodes.get(nid) or {}
                t = attrs.get("type")
                pk = attrs.get("pk")
                if not t or pk is None or t not in selected:
                    continue
                if pk in selected[t]:
                    continue
                obj = self.objects.get(t, {}).get(str(pk))
                if obj is None:
                    continue
                if len(selected[t]) >= max_per_type:
                    continue
                selected[t][str(pk)] = obj

        # 3) 无命中则回退抽样
        total = sum(len(v) for v in selected.values())
        if total == 0:
            for type_name, objects in self.objects.items():
                for pk, obj in list(objects.items())[: min(10, max_per_type)]:
                    selected[type_name][pk] = obj

        # 4) 全局上限裁剪（保持类型尽量均衡）
        total = sum(len(v) for v in selected.values())
        if total > max_total:
            # 按类型轮询截断
            result: Dict[str, List[Dict[str, Any]]] = {t: [] for t in selected}
            keys = {t: list(objs.keys()) for t, objs in selected.items()}
            while sum(len(v) for v in result.values()) < max_total:
                progressed = False
                for t in list(keys.keys()):
                    if not keys[t]:
                        continue
                    pk = keys[t].pop(0)
                    result[t].append(selected[t][pk])
                    progressed = True
                    if sum(len(v) for v in result.values()) >= max_total:
                        break
                if not progressed:
                    break
            return result

        return {
            t: list(objs.values())
            for t, objs in selected.items()
            if objs
        }

    def to_context_for_llm(
        self,
        max_objects: Optional[int] = None,
        question: Optional[str] = None,
        mode: str = "retrieve",
        max_chars: int = 60000,
    ) -> str:
        """
        构建 LLM 上下文。

        mode:
          - retrieve: 按问题检索相关对象（推荐，默认）
          - sample:   每种类型最多 max_objects 条
          - full:     尽量全量，但仍受 max_chars 硬限制

        max_chars 为序列化后字符串的软上限，防止超出模型上下文。
        """
        context: Dict[str, Any] = {
            "object_types": {},
            "link_types": self.link_types,
            "sample_objects": {},
            "recent_actions": self.actions_log[-5:],
            "context_mode": mode,
            "note": "仅包含与问题相关或抽样的实例；完整数据见本体工作台。",
        }

        for type_name, info in self.object_types.items():
            count = len(self.objects.get(type_name, {}))
            context["object_types"][type_name] = {
                "primary_key": info["primary_key"],
                "properties": info["properties"],
                "description": info.get("description", ""),
                "count": count,
            }

        if mode == "retrieve" and question:
            context["sample_objects"] = self.retrieve_relevant_objects(
                question,
                max_per_type=max_objects or 30,
                max_total=(max_objects or 30) * max(1, len(self.object_types)),
            )
            context["context_mode"] = "retrieve"
        else:
            limit = max_objects
            if mode == "full":
                # 全量模式仍设安全上限，避免一次序列化百万行
                limit = None
            for type_name in self.object_types:
                records = list(self.objects.get(type_name, {}).values())
                if limit is not None:
                    records = records[:limit]
                context["sample_objects"][type_name] = records

        # 紧凑 JSON，并按字符预算逐步收缩实例
        def _dump(ctx: Dict[str, Any]) -> str:
            return json.dumps(ctx, ensure_ascii=False, separators=(",", ":"), default=str)

        payload = _dump(context)
        if len(payload) <= max_chars:
            return payload

        # 超限：按类型均匀裁剪 sample_objects
        samples = context.get("sample_objects") or {}
        if samples:
            # 每轮减半
            for _ in range(8):
                for t in list(samples.keys()):
                    arr = samples[t]
                    if not isinstance(arr, list) or len(arr) <= 1:
                        continue
                    samples[t] = arr[: max(1, len(arr) // 2)]
                context["sample_objects"] = samples
                context["note"] = (
                    "上下文已按大小自动裁剪；若答案不完整，请缩小问题范围或提高检索上限。"
                )
                payload = _dump(context)
                if len(payload) <= max_chars:
                    return payload

            # 仍超限：只保留 schema
            context["sample_objects"] = {}
            context["note"] = (
                "实例数据过大已全部省略，仅保留类型与关系定义。"
                "请改用「智能检索」或减少数据量后重试。"
            )
            payload = _dump(context)

        return payload

    def export_json(self, compact: bool = False) -> str:
        """导出完整本体 JSON。

        compact=True 时使用紧凑分隔符（版本快照落盘用），
        默认 indent=2 便于人工阅读（下载按钮用）。
        边导出完整属性（含 key=关系名），保证 from_dict 可无损重建。
        """
        data = {
            "format_version": 2,
            "object_types": self.object_types,
            "objects": self.objects,
            "link_types": self.link_types,
            "links": [
                {
                    "source": u,
                    "target": v,
                    "key": str(k),
                    **{str(attr): json_safe(val) for attr, val in d.items()},
                }
                for u, v, k, d in self.links.edges(keys=True, data=True)
            ],
            "data_mapping": self.data_mapping,
            "actions_log": self.actions_log,
            "exported_at": datetime.now().isoformat(),
        }
        if compact:
            return json.dumps(
                data, ensure_ascii=False, separators=(",", ":"), default=str
            )
        return json.dumps(data, ensure_ascii=False, indent=2, default=str)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Ontology":
        """从 export_json 格式的字典重建本体（版本加载 / 回滚 / 刷新恢复）。

        重建顺序：先注册类型并导入实例（先节点），再注册关系类型，
        最后显式以 key=关系名 加边——若不传 key，networkx 会分配整数键，
        get_neighbors / find_path / 关系分析中的关系名会静默劣化。
        兼容旧格式（links 只有 type 无 key）：用 type 作 key，属性从 link_types 推导。
        """
        ontology = cls()

        for type_name, info in (data.get("object_types") or {}).items():
            ontology.add_object_type(
                str(type_name),
                str(info.get("primary_key", "")),
                [str(p) for p in info.get("properties", [])],
                str(info.get("description", "")),
            )

        for type_name, objects in (data.get("objects") or {}).items():
            if type_name in ontology.object_types:
                ontology.add_objects(type_name, list(objects.values()))

        for link_name, info in (data.get("link_types") or {}).items():
            ontology.add_link_type(
                str(link_name),
                str(info.get("source", "")),
                str(info.get("target", "")),
                str(info.get("description", "")),
                str(info.get("source_property", "")),
                str(info.get("target_property", "")),
            )

        for edge in data.get("links") or []:
            source = str(edge.get("source", ""))
            target = str(edge.get("target", ""))
            if source not in ontology.links or target not in ontology.links:
                # 两端节点必须已存在，避免产生无 type 属性的幽灵节点
                continue

            key = edge.get("key")
            attrs = {
                str(k): v for k, v in edge.items()
                if k not in ("source", "target", "key")
            }
            if key is None:
                # 旧格式降级：type 即关系名，缺失属性从 link_types 推导
                key = str(edge.get("type") or edge.get("label") or "")
                info = ontology.link_types.get(str(key), {})
                src_type = ontology.links.nodes[source].get("type", "")
                tgt_type = ontology.links.nodes[target].get("type", "")
                attrs.setdefault("label", key)
                attrs.setdefault("relation_type", key)
                attrs.setdefault("source_type", src_type)
                attrs.setdefault("target_type", tgt_type)
                attrs.setdefault("description", info.get("description", ""))

            ontology.links.add_edge(source, target, key=str(key), **attrs)

        ontology.data_mapping = {
            str(k): dict(v) for k, v in (data.get("data_mapping") or {}).items()
        }
        ontology.actions_log = list(data.get("actions_log") or [])
        return ontology

    def snapshot_dict(self) -> Dict[str, Any]:
        """导出为字典（快照落盘 / hash 计算用，不含时间戳字段）。"""
        data = json.loads(self.export_json(compact=True))
        data.pop("exported_at", None)
        return data

    def export_owl(self) -> str:
        graph = Graph()
        ex = Namespace("http://example.org/ontology#")
        graph.bind("ex", ex)
        graph.bind("owl", OWL)
        graph.bind("rdfs", RDFS)
        ontology_uri = URIRef("http://example.org/ontology")
        graph.add((ontology_uri, RDF.type, OWL.Ontology))

        for type_name, info in self.object_types.items():
            cls = ex[type_name]
            graph.add((cls, RDF.type, OWL.Class))
            graph.add((cls, RDFS.label, Literal(type_name)))
            if info.get("description"):
                graph.add((cls, RDFS.comment, Literal(info["description"])))

            for prop in info["properties"]:
                prop_uri = ex[f"{type_name}_{prop}"]
                graph.add((prop_uri, RDF.type, OWL.DatatypeProperty))
                graph.add((prop_uri, RDFS.domain, cls))
                graph.add((prop_uri, RDFS.label, Literal(prop)))

        # 导出全部实例，不再截断为固定 40 条
        for type_name, objects in self.objects.items():
            for pk, obj in objects.items():
                instance = ex[f"{type_name}_{pk}"]
                graph.add((instance, RDF.type, ex[type_name]))
                graph.add((instance, RDFS.label, Literal(f"{type_name}:{pk}")))
                for prop, value in obj.items():
                    if value is not None:
                        graph.add((
                            instance,
                            ex[f"{type_name}_{prop}"],
                            Literal(str(value)),
                        ))

        for relation_name, info in self.link_types.items():
            prop = ex[relation_name]
            graph.add((prop, RDF.type, OWL.ObjectProperty))
            graph.add((prop, RDFS.domain, ex[info["source"]]))
            graph.add((prop, RDFS.range, ex[info["target"]]))
            graph.add((prop, RDFS.label, Literal(relation_name)))
            if info.get("description"):
                graph.add((prop, RDFS.comment, Literal(info["description"])))

        for source, target, data in self.links.edges(data=True):
            relation_name = data.get("relation_type") or data.get("label")
            if relation_name:
                graph.add((
                    ex[source.replace(":", "_")],
                    ex[relation_name],
                    ex[target.replace(":", "_")],
                ))

        return graph.serialize(format="xml")


# ---------------------------------------------------------------------
# 自动建模
# ---------------------------------------------------------------------
class AutoOntologyBuilder:
    def __init__(self) -> None:
        self.ontology = Ontology()

    @staticmethod
    def infer_primary_key(df: pd.DataFrame, table_name: str) -> str:
        candidates = primary_key_candidates(df, table_name)
        return candidates[0].column if candidates else ""

    def from_design(
        self,
        spec: "OntologyDesignSpec",
        data: Dict[str, pd.DataFrame],
    ) -> Ontology:
        """按设计规格物化本体：类型名/列子集/描述/双侧 join 列全部可自定义。

        物化全部经由 add_object_type / add_objects / add_link_type / add_links，
        与 from_dataframes 同构；主键校验语义一致（空值/重复抛错）。
        """
        errors = validate_design(spec, data)
        if errors:
            raise ValueError("设计规格校验未通过：" + "；".join(errors))

        table_for_type = {t.name: t.source_table for t in spec.types}

        for design in spec.types:
            props = [design.primary_key] + [
                p.name for p in _type_property_designs(design)
                if p.name != design.primary_key
            ]
            merged_df = _materialize_type_frame(design, data)
            subset_df = merged_df.loc[:, props]
            if subset_df[design.primary_key].isna().any() or subset_df[design.primary_key].astype(str).str.strip().eq("").any():
                raise ValueError(f"业务对象 {design.name} 主键列 {design.primary_key} 存在空值")
            if subset_df[design.primary_key].astype(str).duplicated().any():
                raise ValueError(f"业务对象 {design.name} 主键列 {design.primary_key} 存在重复值")

            self.ontology.add_object_type(
                design.name,
                design.primary_key,
                props,
                design.description or f"来自数据源：{design.source_table}",
            )
            self.ontology.add_objects(design.name, safe_records(subset_df))
            self.ontology.data_mapping[design.name] = {
                "source_name": design.source_table,
                "join_tables": list(design.join_tables),
                "primary_key": design.primary_key,
                "columns": props,
                "row_count": len(merged_df),
                "loaded_count": len(self.ontology.objects[design.name]),
            }

        for link in spec.links:
            source_design = next(
                (t for t in spec.types if t.name == link.source_type), None)
            target_design = next(
                (t for t in spec.types if t.name == link.target_type), None)
            if source_design is None or target_design is None:
                continue
            source_df = _materialize_type_frame(source_design, data)
            target_df = _materialize_type_frame(target_design, data)
            pairs = _materialize_join_pairs(
                source_df, target_df,
                source_pk=source_design.primary_key,
                source_col=link.source_property,
                target_col=link.target_property,
                target_pk=target_design.primary_key,
            )
            self.ontology.add_link_type(
                link.name,
                link.source_type,
                link.target_type,
                link.description or "手动指定",
                source_property=link.source_property,
                target_property=link.target_property,
            )
            self.ontology.add_links(link.name, pairs)

        return self.ontology

    def from_dataframes(
        self,
        data: Dict[str, pd.DataFrame],
        primary_keys: Optional[Dict[str, str]] = None,
        manual_links: Optional[List[Dict[str, Any]]] = None,
    ) -> Ontology:
        primary_keys = primary_keys or {}
        manual_links = manual_links or []

        normalized_data: Dict[str, pd.DataFrame] = {}
        actual_pks: Dict[str, str] = {}

        for table_name, original_df in data.items():
            df = original_df.copy()
            df.columns = [str(col).strip() for col in df.columns]
            df = df.loc[:, [c for c in df.columns if c != ""]]

            if df.empty and len(df.columns) == 0:
                continue

            pk = primary_keys.get(table_name) or self.infer_primary_key(df, table_name)
            if not pk or pk not in df.columns:
                raise ValueError(
                    f"数据表 {table_name} 无法自动识别可靠主键，请在本体建模配置中人工选择主键"
                )
            if df[pk].isna().any() or df[pk].astype(str).str.strip().eq("").any():
                raise ValueError(f"数据表 {table_name} 主键列 {pk} 存在空值")
            if df[pk].astype(str).duplicated().any():
                raise ValueError(f"数据表 {table_name} 主键列 {pk} 存在重复值")

            actual_pks[table_name] = pk
            normalized_data[table_name] = df

            self.ontology.add_object_type(
                table_name,
                pk,
                list(df.columns),
                f"来自数据源：{table_name}",
            )
            self.ontology.add_objects(table_name, safe_records(df))
            self.ontology.data_mapping[table_name] = {
                "source_name": table_name,
                "primary_key": pk,
                "columns": list(df.columns),
                "row_count": len(df),
                "loaded_count": len(self.ontology.objects[table_name]),
            }

        self._auto_detect_links(normalized_data, actual_pks)

        for link in manual_links:
            self._add_manual_link(normalized_data, link)

        return self.ontology

    def _auto_detect_links(
        self,
        data: Dict[str, pd.DataFrame],
        primary_keys: Dict[str, str],
        fk_match_ratio_min: float = 0.8,
    ) -> None:
        for source_table, source_df in data.items():
            source_pk = primary_keys[source_table]

            for target_table, target_df in data.items():
                if source_table == target_table:
                    continue

                target_pk = primary_keys[target_table]
                target_columns = {str(c).lower(): str(c) for c in target_df.columns}

                candidate_columns = []
                for col in source_df.columns:
                    col_name = str(col)
                    lower = col_name.lower()
                    if col_name == source_pk:
                        continue
                    if (
                        lower == target_pk.lower()
                        or lower == f"{target_table.lower()}_id"
                        or lower.endswith(f"_{target_table.lower()}_id")
                    ):
                        candidate_columns.append(col_name)

                target_values = set(
                    str(v) for v in target_df[target_pk].dropna().tolist()
                )
                for source_col in candidate_columns:
                    # 值集命中率过滤：列名规则命中但值集不匹配的列名巧合
                    # 不建关系（与 schema_autogen 的阈值语义一致）。
                    non_null_values = source_df[source_col].dropna().tolist()
                    if non_null_values:
                        matched = sum(
                            1 for v in non_null_values if str(v) in target_values
                        )
                        ratio = matched / len(non_null_values)
                        if ratio < fk_match_ratio_min:
                            continue

                    relation_name = f"{source_table}_to_{target_table}"
                    if relation_name not in self.ontology.link_types:
                        self.ontology.add_link_type(
                            relation_name,
                            source_table,
                            target_table,
                            f"自动识别：{source_table}.{source_col} → "
                            f"{target_table}.{target_pk}",
                            source_property=source_col,
                            target_property=target_pk,
                        )

                    pairs = [
                        (str(row[source_pk]), str(row[source_col]))
                        for _, row in source_df.iterrows()
                        if pd.notna(row[source_pk]) and pd.notna(row[source_col])
                    ]
                    self.ontology.add_links(relation_name, pairs)

    def _add_manual_link(
        self,
        data: Dict[str, pd.DataFrame],
        link: Dict[str, Any],
    ) -> None:
        source = link["source"]
        target = link["target"]
        source_col = link["source_col"]
        relation_name = link["name"]

        if source not in data or target not in data:
            raise ValueError(f"关系 {relation_name} 的源表或目标表不存在")
        if source_col not in data[source].columns:
            raise ValueError(f"源关联列 {source}.{source_col} 不存在")

        source_pk = self.ontology.object_types[source]["primary_key"]
        target_pk = self.ontology.object_types[target]["primary_key"]

        self.ontology.add_link_type(
            relation_name,
            source,
            target,
            link.get("description", "手动指定"),
            source_property=source_col,
            target_property=target_pk,
        )
        pairs = [
            (str(row[source_pk]), str(row[source_col]))
            for _, row in data[source].iterrows()
            if pd.notna(row.get(source_pk)) and pd.notna(row.get(source_col))
        ]
        self.ontology.add_links(relation_name, pairs)
# ---------------------------------------------------------------------
# 元数据层：表 / 列 / 主键候选 / 外键候选
# ---------------------------------------------------------------------
PANDAS_KIND_MAP = {
    # text / string (pandas 1.x object, 2.x string, 3.x str)
    "object": "text", "string": "text", "str": "text",
    # integers
    "int64": "integer", "int32": "integer", "int16": "integer", "int8": "integer",
    "Int64": "integer", "Int32": "integer", "Int16": "integer", "Int8": "integer",
    "uint64": "integer", "uint32": "integer", "uint16": "integer", "uint8": "integer",
    "UInt64": "integer", "UInt32": "integer",
    # floats
    "float64": "float", "float32": "float", "Float64": "float", "Float32": "float",
    # boolean
    "bool": "boolean", "boolean": "boolean",
    # datetime (exact keys; prefix fallback handled in _column_kind)
    "datetime64[ns]": "date", "datetime64[ns, tz]": "date",
}


@dataclass
class ColumnMeta:
    name: str
    kind: str                 # text/integer/float/boolean/date/other
    unique: bool
    non_null: bool
    null_count: int
    distinct_count: int
    sample_values: List[Any]


@dataclass
class PrimaryKeyCandidate:
    column: str
    reason: str
    unique: bool
    non_null: bool


@dataclass
class FkCandidate:
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    rule: str
    match_count: Optional[int] = None


@dataclass
class TableMeta:
    table: str
    source_kind: str
    row_count: int
    columns: List[ColumnMeta] = field(default_factory=list)
    primary_key_candidates: List[PrimaryKeyCandidate] = field(default_factory=list)
    fk_candidates: List[FkCandidate] = field(default_factory=list)


def _column_kind(df: pd.DataFrame, col: str,
                 column_kinds: Optional[Dict[str, str]] = None) -> str:
    """Map a pandas dtype to a coarse ontology kind.

    Prefer explicit overrides (e.g. PG catalog). Fall back to a version-stable
    dtype map that covers pandas 1.x ``object``, 2.x ``string`` and 3.x ``str``.
    """
    if column_kinds and col in column_kinds:
        return str(column_kinds[col])
    dtype_name = str(df[col].dtype)
    mapped = PANDAS_KIND_MAP.get(dtype_name)
    if mapped:
        return mapped
    # Prefix fallbacks for parameterized / nullable extension dtypes
    lower = dtype_name.lower()
    if lower.startswith("str") or lower.startswith("string"):
        return "text"
    if lower.startswith("int") or lower.startswith("uint"):
        return "integer"
    if lower.startswith("float"):
        return "float"
    if lower.startswith("bool"):
        return "boolean"
    if lower.startswith("datetime") or lower.startswith("date"):
        return "date"
    return "other"


def _column_stats(df: pd.DataFrame, col: str) -> Dict[str, Any]:
    series = df[col]
    non_null_series = series.dropna()
    distinct = int(series.nunique(dropna=True))
    samples: List[Any] = []
    seen = set()
    for value in non_null_series:
        text = str(value)
        if text not in seen:
            seen.add(text)
            samples.append(json_safe(value))
        if len(samples) >= 3:
            break
    return {
        "unique": bool(series.is_unique),
        "non_null": bool(series.notna().all()),
        "null_count": int(series.isna().sum()),
        "distinct_count": distinct,
        "sample_values": samples,
    }


def primary_key_candidates(df: pd.DataFrame, table_name: str) -> List[PrimaryKeyCandidate]:
    """主键候选：命名约定列优先，其次任意唯一非空列。顺序与 infer_primary_key 一致。"""
    if len(df.columns) == 0:
        raise ValueError(f"表 {table_name} 没有可用列")

    candidates: List[PrimaryKeyCandidate] = []
    for col in df.columns:
        stats = _column_stats(df, col)
        if not (stats["unique"] and stats["non_null"]):
            continue
        col_lower = str(col).lower()
        if (
            col_lower in ("id", "pk")
            or col_lower.endswith("_id")
            or col_lower == f"{table_name.lower()}_id"
        ):
            candidates.append(PrimaryKeyCandidate(
                column=str(col), reason="命名约定 + 唯一非空",
                unique=True, non_null=True))
    for col in df.columns:
        stats = _column_stats(df, col)
        if not (stats["unique"] and stats["non_null"]):
            continue
        if any(c.column == str(col) for c in candidates):
            continue
        candidates.append(PrimaryKeyCandidate(
            column=str(col), reason="唯一非空",
            unique=True, non_null=True))
    return candidates


def detect_fk_candidates(
    table_columns: Dict[str, List[str]],
    primary_keys: Dict[str, str],
) -> List[FkCandidate]:
    """外键候选：列名 == 目标主键 / {目标表}_id / _{目标表}_id 三规则（与 _auto_detect_links 一致）。"""
    candidates: List[FkCandidate] = []
    for source_table in table_columns:
        source_pk = primary_keys.get(source_table)
        for target_table in table_columns:
            if source_table == target_table:
                continue
            target_pk = primary_keys.get(target_table)
            if not target_pk:
                continue
            for col in table_columns[source_table]:
                col_name = str(col)
                if source_pk and col_name == source_pk:
                    continue
                lower = col_name.lower()
                rule = None
                if lower == str(target_pk).lower():
                    rule = "列名=目标主键"
                elif lower == f"{target_table.lower()}_id":
                    rule = "列名={目标表}_id"
                elif lower.endswith(f"_{target_table.lower()}_id"):
                    rule = "列名后缀_{目标表}_id"
                if rule:
                    candidates.append(FkCandidate(
                        source_table=source_table, source_column=col_name,
                        target_table=target_table, target_column=str(target_pk),
                        rule=rule))
    return candidates


def score_fk_candidates(
    candidates: List[FkCandidate],
    data: Dict[str, pd.DataFrame],
) -> List[FkCandidate]:
    """填充 match_count：源列非空值在目标主键值集合中的命中数。"""
    scored: List[FkCandidate] = []
    for cand in candidates:
        source_df = data.get(cand.source_table)
        target_df = data.get(cand.target_table)
        if source_df is None or target_df is None:
            scored.append(FkCandidate(**{**cand.__dict__, "match_count": None}))
            continue
        if cand.source_column not in source_df.columns or cand.target_column not in target_df.columns:
            scored.append(FkCandidate(**{**cand.__dict__, "match_count": None}))
            continue
        target_values = set(
            str(v) for v in target_df[cand.target_column].dropna().tolist()
        )
        count = sum(
            1 for v in source_df[cand.source_column].dropna().tolist()
            if str(v) in target_values
        )
        scored.append(FkCandidate(**{**cand.__dict__, "match_count": count}))
    return scored


def extract_table_meta(
    df: pd.DataFrame, table_name: str, *,
    source_kind: str = "file",
    column_kinds: Optional[Dict[str, str]] = None,
    fk_candidates: Optional[List[FkCandidate]] = None,
) -> TableMeta:
    columns = [
        ColumnMeta(name=str(col), kind=_column_kind(df, col, column_kinds),
                   **_column_stats(df, col))
        for col in df.columns
    ]
    return TableMeta(
        table=table_name, source_kind=source_kind, row_count=int(len(df)),
        columns=columns,
        primary_key_candidates=primary_key_candidates(df, table_name),
        fk_candidates=fk_candidates or [],
    )


def extract_table_metas(
    raw_data: Dict[str, pd.DataFrame],
    source_kinds: Dict[str, str],
    pg_column_kinds: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, TableMeta]:
    """提取全部表元数据（含外键候选评分）。"""
    pg_column_kinds = pg_column_kinds or {}
    usable = {
        name: df for name, df in raw_data.items()
        if isinstance(df, pd.DataFrame) and len(df.columns) > 0
    }
    table_columns = {name: [str(c) for c in df.columns] for name, df in usable.items()}
    primary_keys = {
        name: AutoOntologyBuilder.infer_primary_key(df, name)
        for name, df in usable.items()
    }
    fk_candidates = score_fk_candidates(
        detect_fk_candidates(table_columns, primary_keys), usable)
    metas: Dict[str, TableMeta] = {}
    for name, df in usable.items():
        metas[name] = extract_table_meta(
            df, name,
            source_kind=source_kinds.get(name, "file"),
            column_kinds=pg_column_kinds.get(name),
            fk_candidates=[c for c in fk_candidates if c.source_table == name],
        )
    return metas


# ---------------------------------------------------------------------
# 设计层：业务对象 / 关系设计规格
# ---------------------------------------------------------------------
@dataclass
class PropertyDesign:
    """属性级设计：支持从源列改名（alias）与自定义属性（无源列）。"""
    name: str                      # 本体中的属性名
    source_column: str = ""        # 源表列名；空 = 自定义属性（无数据）
    source_table: str = ""         # 多表组合时该属性来自的表；空 = 主源表
    description: str = ""


@dataclass
class TypeDesign:
    id: str
    name: str
    source_table: str
    primary_key: str
    properties: List[str] = field(default_factory=list)
    description: str = ""
    # 多表组合：附加源表（按主键 join 合并属性）；主源表始终参与
    join_tables: List[str] = field(default_factory=list)
    # 属性级设计（与 properties 二选一；非空时优先）
    property_designs: List[PropertyDesign] = field(default_factory=list)


@dataclass
class LinkDesign:
    id: str
    name: str
    source_type: str
    source_property: str
    target_type: str
    target_property: str
    description: str = ""


@dataclass
class OntologyDesignSpec:
    types: List[TypeDesign] = field(default_factory=list)
    links: List[LinkDesign] = field(default_factory=list)


def _type_source_tables(design: "TypeDesign") -> List[str]:
    """类型涉及的全部源表：主源表 + join 表（去重、保序）。"""
    tables = [design.source_table]
    for t in design.join_tables:
        if t and t not in tables:
            tables.append(t)
    return tables


def _type_property_designs(design: "TypeDesign") -> List["PropertyDesign"]:
    """统一取属性级设计：property_designs 优先，否则从 properties 推导。"""
    if design.property_designs:
        return design.property_designs
    return [PropertyDesign(name=p, source_column=p,
                           source_table=design.source_table)
            for p in design.properties]


def _resolve_property_source(
    design: "TypeDesign", prop: "PropertyDesign",
    data: Dict[str, pd.DataFrame],
) -> Optional[str]:
    """解析属性实际来源表：显式指定 > 主源表 > 逐表查找。"""
    tables = _type_source_tables(design)
    if prop.source_table and prop.source_table in tables:
        return prop.source_table
    if prop.source_column:
        for t in tables:
            if t in data and prop.source_column in [str(c) for c in data[t].columns]:
                return t
    return None


def validate_design(spec: OntologyDesignSpec,
                    data: Dict[str, pd.DataFrame]) -> List[str]:
    """校验设计规格；返回错误清单（空列表 = 通过）。"""
    errors: List[str] = []
    seen_names = set()
    for t in spec.types:
        if not t.name or not str(t.name).strip():
            errors.append("存在名称为空的业务对象")
        elif t.name in seen_names:
            errors.append(f"业务对象名称重复：{t.name}")
        else:
            seen_names.add(t.name)
        if t.source_table not in data:
            errors.append(f"业务对象 {t.name or '(未命名)'} 的源数据表不存在：{t.source_table}")
            continue
        for jt in t.join_tables:
            if jt not in data:
                errors.append(f"业务对象 {t.name} 的组合表 {jt} 不存在")
        all_tables = _type_source_tables(t)
        table_columns = {
            tb: [str(c) for c in data[tb].columns] for tb in all_tables if tb in data
        }
        if not t.primary_key or t.primary_key not in table_columns.get(t.source_table, []):
            errors.append(f"业务对象 {t.name} 的主键 {t.primary_key} 不在源表 {t.source_table} 的列中")
        # join 表必须能按主键对上（主键列存在且非空）
        for jt in t.join_tables:
            if jt in data and t.primary_key not in table_columns.get(jt, []):
                errors.append(
                    f"业务对象 {t.name} 的组合表 {jt} 缺少主键列 {t.primary_key}，无法按主键合并")
        prop_names = set()
        for prop in _type_property_designs(t):
            if not prop.name or not str(prop.name).strip():
                errors.append(f"业务对象 {t.name} 存在名称为空的属性")
                continue
            if prop.name in prop_names:
                errors.append(f"业务对象 {t.name} 的属性名重复：{prop.name}")
            prop_names.add(prop.name)
            if prop.source_column:
                src = _resolve_property_source(t, prop, data)
                if src is None:
                    errors.append(
                        f"业务对象 {t.name} 的属性 {prop.name} 的源列 {prop.source_column}"
                        f" 不在其任何源表的列中")
    seen_link_names = set()
    for link in spec.links:
        if not link.name or not str(link.name).strip():
            errors.append("存在名称为空的关系")
        elif link.name in seen_link_names:
            errors.append(f"关系名称重复：{link.name}")
        else:
            seen_link_names.add(link.name)
        if link.source_type not in seen_names:
            errors.append(f"关系 {link.name or '(未命名)'} 引用了未定义的源类型：{link.source_type}")
        if link.target_type not in seen_names:
            errors.append(f"关系 {link.name or '(未命名)'} 引用了未定义的目标类型：{link.target_type}")
        for side_type, side_col, label in (
            (link.source_type, link.source_property, "源"),
            (link.target_type, link.target_property, "目标"),
        ):
            design = next((t for t in spec.types if t.name == side_type), None)
            if design is None:
                continue
            all_columns: List[str] = []
            for tb in _type_source_tables(design):
                if tb in data:
                    all_columns.extend(str(c) for c in data[tb].columns)
            if side_col and side_col not in all_columns:
                errors.append(
                    f"关系 {link.name} 的{label}关联列 {side_col} 不在类型 {side_type} 的源表列中")
    return errors


def _materialize_join_pairs(
    source_df: pd.DataFrame, target_df: pd.DataFrame,
    source_pk: str, source_col: str,
    target_col: str, target_pk: str,
) -> List[Tuple[str, str]]:
    """统一 join 物化器：目标侧按 join 列建索引，产出 (源pk, 目标pk) 对。

    target_col == target_pk 时退化为旧 _add_manual_link 的直接值语义。
    悬空 join 值不产出 pair（add_links 本来也会静默丢弃）。
    """
    target_index: Dict[str, List[str]] = {}
    for _, row in target_df.iterrows():
        join_value = row.get(target_col)
        if pd.isna(join_value):
            continue
        target_pk_value = row.get(target_pk)
        if pd.isna(target_pk_value):
            continue
        target_index.setdefault(str(join_value), []).append(str(target_pk_value))
    pairs: List[Tuple[str, str]] = []
    for _, row in source_df.iterrows():
        join_value = row.get(source_col)
        if pd.isna(join_value):
            continue
        source_pk_value = row.get(source_pk)
        if pd.isna(source_pk_value):
            continue
        for target_pk_value in target_index.get(str(join_value), []):
            pairs.append((str(source_pk_value), target_pk_value))
    return pairs


def _materialize_type_frame(
    design: "TypeDesign",
    data: Dict[str, pd.DataFrame],
) -> pd.DataFrame:
    """物化类型的合并数据框：主源表 + join 表按主键左连接。

    属性级设计生效时按 (源表, 源列) 重命名列；自定义属性（无源列）填 None。
    join 表缺主键行时该侧属性为 None（左连接语义）。
    """
    base = data[design.source_table]
    merged = base
    for jt in design.join_tables:
        if jt not in data or jt == design.source_table:
            continue
        right = data[jt]
        if design.primary_key not in [str(c) for c in right.columns]:
            continue
        right_cols = [design.primary_key] + [
            str(c) for c in right.columns
            if str(c) != design.primary_key and str(c) not in [str(c2) for c2 in merged.columns]
        ]
        merged = pd.merge(
            merged, right.loc[:, right_cols],
            on=design.primary_key, how="left",
        )

    prop_designs = _type_property_designs(design)
    if not prop_designs:
        return merged

    merged_columns = [str(c) for c in merged.columns]
    out = pd.DataFrame(index=merged.index)
    out[design.primary_key] = merged[design.primary_key]
    for prop in prop_designs:
        if prop.name == design.primary_key:
            continue
        if not prop.source_column:
            out[prop.name] = None
            continue
        src = _resolve_property_source(design, prop, data)
        if src is None or prop.source_column not in merged_columns:
            out[prop.name] = None
            continue
        out[prop.name] = merged[prop.source_column]
    return out


def spec_from_ontology(ontology: "Ontology") -> OntologyDesignSpec:
    """从已生成本体推导初始设计规格（存量本体可编辑）。"""
    types: List[TypeDesign] = []
    for index, (name, info) in enumerate(ontology.object_types.items()):
        mapping = ontology.data_mapping.get(name) or {}
        types.append(TypeDesign(
            id=f"t{index}", name=name,
            source_table=str(mapping.get("source_name") or name),
            primary_key=str(info.get("primary_key") or ""),
            properties=list(info.get("properties") or []),
            description=str(info.get("description") or ""),
            join_tables=[str(t) for t in (mapping.get("join_tables") or [])],
        ))
    links: List[LinkDesign] = []
    for index, (name, info) in enumerate(ontology.link_types.items()):
        links.append(LinkDesign(
            id=f"l{index}", name=name,
            source_type=str(info.get("source") or ""),
            source_property=str(info.get("source_property") or ""),
            target_type=str(info.get("target") or ""),
            target_property=str(info.get("target_property") or ""),
            description=str(info.get("description") or ""),
        ))
    return OntologyDesignSpec(types=types, links=links)


def preview_ontology_from_spec(
    spec: OntologyDesignSpec,
    materialized: Optional["Ontology"] = None,
) -> "Ontology":
    """从设计规格构建预览本体：T-Box 实时反映设计，A-Box 合并已物化实例。

    仅供可视化实时预览（不物化、不落盘）。类型签名（主键+属性）与已
    物化本体一致的类型并入其实例；关系定义一致的并入其边；不一致的
    类型/关系按空实例预览。
    """
    ontology = Ontology()
    matched_types: set = set()
    for design in spec.types:
        props = [design.primary_key] + [
            p for p in design.properties if p != design.primary_key
        ]
        ontology.add_object_type(
            design.name,
            design.primary_key,
            props,
            design.description or f"来自数据源：{design.source_table}",
        )
        ontology.data_mapping[design.name] = {
            "source_name": design.source_table,
            "primary_key": design.primary_key,
            "columns": props,
        }
        if materialized is not None:
            info = materialized.object_types.get(design.name)
            if (
                info is not None
                and info.get("primary_key") == design.primary_key
                and list(info.get("properties") or []) == props
            ):
                matched_types.add(design.name)
                ontology.objects[design.name] = dict(
                    materialized.objects.get(design.name) or {})

    matched_links: set = set()
    for link in spec.links:
        ontology.add_link_type(
            link.name,
            link.source_type,
            link.target_type,
            link.description or "手动指定",
            source_property=link.source_property,
            target_property=link.target_property,
        )
        if materialized is not None:
            info = materialized.link_types.get(link.name)
            if info is not None and (
                info.get("source") == link.source_type
                and info.get("target") == link.target_type
                and info.get("source_property") == link.source_property
                and info.get("target_property") == link.target_property
            ):
                matched_links.add(link.name)

    if materialized is not None:
        for node_id, attrs in materialized.links.nodes(data=True):
            if attrs.get("type") in matched_types:
                ontology.links.add_node(node_id, **dict(attrs))
        for source, target, key, data in materialized.links.edges(
                keys=True, data=True):
            if (
                key in matched_links
                and source in ontology.links
                and target in ontology.links
            ):
                ontology.links.add_edge(source, target, key=key, **dict(data))
    return ontology
