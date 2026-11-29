#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
iOnto V5.0
企业本体建模 Pipeline 工作台

功能：
- Pipeline 五大模块：数据源 → 本体建模 → 智能问答 → 问题测评 → 版本管理
- CSV / Excel 多文件导入
- PostgreSQL 数据源：连接配置、Schema 选表、按表加载后自动本体建模
- 主键选择与自动推断
- 自动识别外键关系 + 手动配置关系
- Schema 图谱：Class / Property / Object Property
- 实例图谱：类型过滤、节点数量控制、实体搜索
- 一跳邻居展开与最短路径查询
- 关系质量检查：悬空外键、孤立节点、重复关系等
- 对象 Action：创建、更新、删除
- LLM 问答（可选，支持 OpenAI 兼容接口）
  · LLM 仅负责问题理解与最终表达，不直接调用数据工具
  · 结构化查询计划 → 本体确定性执行 → 结果校验 → 证据链
  · 查询计划、执行结果、校验报告与证据链均可追溯
- 问题测评：CQ 问题集管理、自动测评、确定性比对、失败归因
- 版本管理：版本快照、差异比较、生命周期、回滚
- JSON / OWL 导出

安装：
pip install streamlit pandas networkx pyvis openai rdflib openpyxl sqlalchemy psycopg2-binary

运行：
streamlit run ontology_studio_v3.py
"""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import networkx as nx
import pandas as pd
import streamlit as st
from ontology_query_pipeline import execute_query_pipeline
from ontology_domain.mapping_workbench_ui import render_mapping_workbench
from ontology_domain.graph_workbench_ui import render_graph_workbench
from ontology_domain.source_metadata import (
    extract_source_metadata,
    load_source_metadata,
    merge_metadata_edits,
    metadata_to_rows,
    rename_columns_in_data,
    save_source_metadata,
)
from obda import (
    PostgresVirtualSource,
    RegisteredSource,
    SourceConnection,
    SourceRegistry,
    VirtualOntologyAdapter,
)
from pyvis.network import Network
from rdflib import Graph, Literal, Namespace, OWL, RDF, RDFS, URIRef

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None


# ---------------------------------------------------------------------
# 页面配置与主题
# ---------------------------------------------------------------------
st.set_page_config(
    page_title="iOnto V5.1",
    page_icon="🕸️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
<style>
:root {
    --ionto-bg: #fafafa;
    --ionto-surface: #ffffff;
    --ionto-text: #181818;
    --ionto-text-muted: #6A6A6A;
    --ionto-border: #e8e8e8;
    --ionto-border-strong: #e0e0e0;
    --ionto-radius-s: 8px;
    --ionto-radius-m: 12px;
}

/* ---- 布局与留白（约 1.5 倍常规 Streamlit） ---- */
.stApp { background-color: #fafafa; color: #181818; }
.block-container { padding-top: 3rem; padding-bottom: 4rem; max-width: 1200px; }
.stApp, .stMarkdown, p, li, span, label {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI",
        "PingFang SC", "Microsoft YaHei", sans-serif;
}

/* ---- 文字层级：标题更粗更深，正文更浅 ---- */
h1 { color: #181818 !important; font-size: 24px !important; font-weight: 700 !important; }
h2, h3 { color: #181818 !important; font-size: 18px !important; font-weight: 600 !important; }
h4 { color: #181818 !important; font-size: 16px !important; font-weight: 600 !important; }
p, li, span, label, .stMarkdown { color: #3d3d3d; font-size: 15px; }
.stCaption, [data-testid="stCaptionContainer"] p,
p[data-testid="stCaption"] {
    color: #6A6A6A !important; font-size: 13px !important;
}

/* ---- 侧边栏 ---- */
section[data-testid="stSidebar"] {
    background-color: #ffffff; border-right: 1px solid #e8e8e8;
}
section[data-testid="stSidebar"] .block-container { padding-top: 2rem; }
section[data-testid="stSidebar"] label,
section[data-testid="stSidebar"] p { color: #181818 !important; }
section[data-testid="stSidebar"] h2 { font-size: 16px !important; }

/* ---- 输入控件 ---- */
.stTextInput input, .stNumberInput input, .stTextArea textarea {
    background-color: #ffffff; color: #181818 !important;
    border: 1px solid #e0e0e0; border-radius: 8px;
}
.stTextInput input:focus, .stNumberInput input:focus, .stTextArea textarea:focus {
    border-color: #181818 !important; box-shadow: none !important;
}

/* ---- 按钮：主操作黑底白字（唯一强调色），次要白底描边 ---- */
.stButton button, [data-testid="stBaseButton-secondary"],
[data-testid="stDownloadButton"] button {
    background: #ffffff !important; color: #181818 !important;
    border: 1px solid #e0e0e0 !important; border-radius: 8px !important;
    font-weight: 500; padding: 0.4rem 1rem;
    transition: background-color 0.15s ease, border-color 0.15s ease;
}
.stButton button:hover, [data-testid="stBaseButton-secondary"]:hover,
[data-testid="stDownloadButton"] button:hover {
    background: #f5f5f5 !important; border-color: #c8c8c8 !important;
}
.stButton button[kind="primary"], [data-testid="stBaseButton-primary"] {
    background: #181818 !important; color: #ffffff !important;
    border: 1px solid #181818 !important; border-radius: 8px !important;
    font-weight: 600; padding: 0.4rem 1rem;
}
.stButton button[kind="primary"]:hover,
[data-testid="stBaseButton-primary"]:hover {
    background: #333333 !important; border-color: #333333 !important;
}

/* ---- Tabs：扁平、无底色块 ---- */
.stTabs [data-baseweb="tab"] {
    background-color: transparent !important; color: #6A6A6A !important;
    border-radius: 8px 8px 0 0; font-weight: 500;
}
.stTabs [data-baseweb="tab"]:hover {
    background-color: #f0f0f0 !important; color: #181818 !important;
}
.stTabs [data-baseweb="tab-highlight"] { background-color: #181818 !important; }
.stTabs [data-baseweb="tab-border"] { background-color: #181818 !important; }
.stTabs [aria-selected="true"] {
    background-color: transparent !important; color: #181818 !important;
    font-weight: 600;
}

/* ---- Expander / 容器：白底、12px 圆角、细边框 ---- */
[data-testid="stExpander"] {
    background-color: #ffffff; border: 1px solid #e8e8e8;
    border-radius: 12px; overflow: hidden;
}
[data-testid="stExpanderDetails"] { border: none !important; }

/* ---- Metric：去边框、留白加大 ---- */
[data-testid="stMetric"] {
    background-color: #ffffff; border: 1px solid #e8e8e8;
    border-radius: 12px; padding: 16px 20px;
}
[data-testid="stMetricLabel"] p { color: #6A6A6A !important; font-size: 13px !important; }
[data-testid="stMetricValue"] { color: #181818 !important; font-weight: 600 !important; }

/* ---- 提示条：收敛为浅色细边框样式 ---- */
[data-testid="stAlert"] { border-radius: 12px; }
[data-testid="stAlert"] p { font-size: 14px; }

/* ---- 数据表格 ---- */
[data-testid="stDataFrame"] { border-radius: 12px; overflow: hidden; }

footer { visibility: hidden; }
</style>
""",
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------
# 建模内核已抽取到 ontology_modeling.py（可独立测试，无 Streamlit 依赖）
from ontology_modeling import (  # noqa: F401
    AutoOntologyBuilder,
    ColumnMeta,
    FkCandidate,
    Ontology,
    OntologyDesignSpec,
    PANDAS_KIND_MAP,
    PrimaryKeyCandidate,
    PropertyDesign,
    TableMeta,
    TypeDesign,
    LinkDesign,
    detect_fk_candidates,
    extract_table_meta,
    extract_table_metas,
    json_safe,
    make_node_id,
    primary_key_candidates,
    preview_ontology_from_spec,
    safe_records,
    score_fk_candidates,
    spec_from_ontology,
    validate_design,
)
from ontology_visualization import create_ontology_graph




# ---------------------------------------------------------------------
# 图谱可视化
# ---------------------------------------------------------------------
TYPE_COLORS = [
    "#1f1f1f", "#363636", "#4d4d4d", "#646464",
    "#7a7a7a", "#919191", "#a8a8a8", "#bfbfbf",
]


def font_color_for(background: str) -> str:
    """按背景亮度选择黑/白字体色，保证灰阶节点可读。"""
    value = background.lstrip("#")
    r, g, b = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return "#1a1a1a" if (r * 299 + g * 587 + b * 114) / 1000 > 150 else "#ffffff"



def pyvis_html(net):
    """
    生成 PyVis HTML。
    直接生成 HTML 字符串，避免 Windows GBK 默认编码导致 UnicodeEncodeError。
    """
    try:
        # 直接生成 HTML，不调用 save_graph()
        html = net.generate_html()

        if not html:
            raise RuntimeError("PyVis 未能生成 HTML 内容")

        return html

    except Exception as e:
        raise RuntimeError(f"图谱 HTML 生成失败: {str(e)}") from e


def create_schema_graph(ontology: Ontology) -> str:
    net = Network(
        height="720px", width="100%", directed=True,
        bgcolor="#f5f5f5", font_color="#1f1f1f",
        cdn_resources="in_line",
    )
    net.barnes_hut(gravity=-5000, central_gravity=0.3, spring_length=180)

    for index, (type_name, info) in enumerate(ontology.object_types.items()):
        props = info.get("properties", [])
        description = html.escape(str(info.get("description", "")))
        title = (
            f"<b>实体类型：</b>{html.escape(type_name)}<br>"
            f"<b>主键：</b>{html.escape(str(info['primary_key']))}<br>"
            f"<b>属性数量：</b>{len(props)}<br>"
            f"<b>描述：</b>{description}<br>"
            f"<b>属性：</b>{html.escape(', '.join(props))}"
        )
        node_bg = TYPE_COLORS[index % len(TYPE_COLORS)]
        net.add_node(
            f"CLASS:{type_name}",
            label=type_name,
            title=title,
            shape="box",
            color=node_bg,
            size=32,
            font={"color": font_color_for(node_bg), "size": 17},
        )

    for relation_name, info in ontology.link_types.items():
        source, target = info["source"], info["target"]
        if source not in ontology.object_types or target not in ontology.object_types:
            continue
        net.add_edge(
            f"CLASS:{source}",
            f"CLASS:{target}",
            label=relation_name,
            title=html.escape(str(info.get("description", relation_name))),
            arrows="to",
            color="#4d4d4d",
            width=3,
            font={"color": "#4d4d4d", "size": 13, "strokeWidth": 2,
                  "strokeColor": "#f5f5f5"},
        )

    for type_name, info in ontology.object_types.items():
        class_id = f"CLASS:{type_name}"
        for prop in info.get("properties", []):
            prop_id = f"PROP:{type_name}:{prop}"
            net.add_node(
                prop_id,
                label=prop,
                title=f"属性：{html.escape(prop)}<br>所属类型："
                      f"{html.escape(type_name)}",
                shape="ellipse",
                color="#d9d9d9",
                size=13,
                font={"color": "#1f1f1f", "size": 11},
            )
            net.add_edge(
                class_id, prop_id, label="hasProperty",
                color="#a8a8a8", arrows="to", dashes=True,
                font={"color": "#7a7a7a", "size": 9},
            )

    net.set_options("""
    {
      "interaction": {"hover": true, "navigationButtons": true,
        "keyboard": true, "tooltipDelay": 100},
      "physics": {"enabled": true,
        "stabilization": {"enabled": true, "iterations": 400}},
      "edges": {"smooth": {"enabled": true, "type": "dynamic"}}
    }
    """)
    return pyvis_html(net)


def create_instance_graph(
    ontology: Ontology,
    selected_types: List[str],
    max_nodes: int = 500,
    search_text: str = "",
    focus_node: Optional[str] = None,
    hops: int = 1,
    physics: bool = True,
) -> Tuple[str, int, int, bool]:
    """构建实例子图；返回 HTML、节点数、边数、是否发生节点截断。"""
    graph = ontology.links
    allowed_types = set(selected_types)
    candidates: List[str] = []

    search_text = search_text.strip().lower()
    for node_id, attrs in graph.nodes(data=True):
        node_type = attrs.get("type")
        if node_type not in allowed_types:
            continue
        if search_text:
            searchable = " ".join(
                [node_id] + [str(v) for v in attrs.values()]
            ).lower()
            if search_text not in searchable:
                continue
        candidates.append(node_id)

    truncated = len(candidates) > max_nodes
    chosen = set(candidates[:max_nodes])

    # 若指定焦点节点，则以焦点为中心展开一跳或多跳邻居
    if focus_node and focus_node in graph:
        neighborhood = {focus_node}
        frontier = {focus_node}
        for _ in range(max(1, hops)):
            next_frontier = set()
            for node in frontier:
                next_frontier.update(graph.predecessors(node))
                next_frontier.update(graph.successors(node))
            next_frontier -= neighborhood
            neighborhood.update(next_frontier)
            frontier = next_frontier

        neighborhood = {
            n for n in neighborhood
            if graph.nodes[n].get("type") in allowed_types
        }
        chosen = neighborhood
        if len(chosen) > max_nodes:
            chosen = set(list(chosen)[:max_nodes])
            truncated = True

    net = Network(
        height="740px", width="100%", directed=True,
        notebook=False, bgcolor="#f5f5f5", font_color="#1f1f1f",
        cdn_resources="in_line",
    )

    if physics:
        net.barnes_hut(
            gravity=-4500, central_gravity=0.25,
            spring_length=150, spring_strength=0.04, damping=0.12,
        )
    else:
        net.toggle_physics(False)

    type_color = {
        t: TYPE_COLORS[i % len(TYPE_COLORS)]
        for i, t in enumerate(ontology.object_types)
    }

    for node_id in chosen:
        attrs = graph.nodes[node_id]
        node_type = attrs.get("type", "Unknown")
        obj = ontology.objects.get(node_type, {}).get(attrs.get("pk"), {})
        attr_html = "<br>".join(
            f"<b>{html.escape(str(k))}</b>: "
            f"{html.escape(str(v))}"
            for k, v in obj.items() if v is not None
        )
        title = (
            f"<b>类型：</b>{html.escape(str(node_type))}<br>"
            f"<b>节点：</b>{html.escape(node_id)}<br>{attr_html}"
        )
        node_bg = type_color.get(node_type, "#919191")
        net.add_node(
            node_id,
            label=f"{node_type}\\n{attrs.get('pk', '')}",
            title=title,
            shape="dot",
            size=24,
            color={
                "background": node_bg,
                "border": "#1f1f1f",
                "highlight": {"background": "#1f1f1f", "border": "#1f1f1f"},
            },
            borderWidth=2,
            font={"color": font_color_for(node_bg), "size": 13,
                  "strokeWidth": 3, "strokeColor": "#f5f5f5"},
        )

    for source, target, key, attrs in graph.edges(keys=True, data=True):
        if source not in chosen or target not in chosen:
            continue
        relation = attrs.get("relation_type", key)
        net.add_edge(
            source, target,
            label=str(relation),
            title=(
                f"<b>关系：</b>{html.escape(str(relation))}<br>"
                f"<b>起点：</b>{html.escape(source)}<br>"
                f"<b>终点：</b>{html.escape(target)}<br>"
                f"<b>描述：</b>{html.escape(str(attrs.get('description', '')))}"
            ),
            arrows="to",
            color={"color": "#919191", "highlight": "#1f1f1f",
                   "hover": "#4d4d4d"},
            width=2,
            font={"color": "#4d4d4d", "size": 11,
                  "strokeWidth": 2, "strokeColor": "#f5f5f5"},
        )

    options = """
    {
      "interaction": {"hover": true, "navigationButtons": true,
        "keyboard": true, "multiselect": true, "tooltipDelay": 100,
        "hideEdgesOnDrag": true},
      "nodes": {"shadow": true},
      "edges": {"selectionWidth": 3, "hoverWidth": 2,
        "smooth": {"enabled": true, "type": "dynamic"}},
      "physics": {"enabled": PHYSICS,
        "stabilization": {"enabled": true, "iterations": 350}}
    }
    """.replace("PHYSICS", "true" if physics else "false")
    net.set_options(options)

    return pyvis_html(net), len(chosen), net.num_edges(), truncated


# ---------------------------------------------------------------------
# 关系分析与质量检查
# ---------------------------------------------------------------------
def find_shortest_path(
    ontology: Ontology, source: str, target: str
) -> Optional[List[str]]:
    graph = nx.DiGraph(ontology.links)
    try:
        return nx.shortest_path(graph, source=source, target=target)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        # 业务探索时也尝试无向路径
        try:
            return nx.shortest_path(graph.to_undirected(), source, target)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None


def quality_report(ontology: Ontology) -> Dict[str, Any]:
    graph = ontology.links
    isolated = list(nx.isolates(graph))
    duplicate_edges = []
    edge_seen = set()

    for source, target, key in graph.edges(keys=True):
        signature = (source, target, key)
        if signature in edge_seen:
            duplicate_edges.append(signature)
        edge_seen.add(signature)

    dangling: List[Dict[str, str]] = []
    for relation_name, info in ontology.link_types.items():
        source_type = info["source"]
        target_type = info["target"]
        source_col = info.get("source_property")
        if not source_col or source_type not in ontology.objects:
            continue

        target_keys = set(ontology.objects.get(target_type, {}).keys())
        for source_pk, obj in ontology.objects[source_type].items():
            value = obj.get(source_col)
            if value is not None and str(value) not in target_keys:
                dangling.append({
                    "relation": relation_name,
                    "source": f"{source_type}:{source_pk}",
                    "target_value": str(value),
                })

    invalid_relation_types = [
        name for name, info in ontology.link_types.items()
        if info["source"] not in ontology.object_types
        or info["target"] not in ontology.object_types
    ]

    return {
        "node_count": graph.number_of_nodes(),
        "edge_count": graph.number_of_edges(),
        "isolated_nodes": isolated,
        "dangling_references": dangling,
        "invalid_relation_types": invalid_relation_types,
        "self_loops": list(nx.selfloop_edges(graph, keys=True)),
        "duplicate_edges": duplicate_edges,
    }


# ---------------------------------------------------------------------
# LLM 问答（Tool Calling 优先 + 检索/抽样降级）
# ---------------------------------------------------------------------
ONTOLOGY_TOOLS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_objects",
            "description": (
                "按关键词搜索实体实例。可限定类型。"
                "用于查找员工、部门、订单等业务对象。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "搜索关键词，如主键、姓名、编码",
                    },
                    "type_name": {
                        "type": "string",
                        "description": "可选，限定实体类型名称",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回条数，默认 20，最大 50",
                    },
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_object",
            "description": "按类型与主键精确获取单个实体的全部属性。",
            "parameters": {
                "type": "object",
                "properties": {
                    "type_name": {
                        "type": "string",
                        "description": "实体类型名称",
                    },
                    "primary_key": {
                        "type": "string",
                        "description": "主键值",
                    },
                },
                "required": ["type_name", "primary_key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_neighbors",
            "description": (
                "查询实体的直接关联邻居（入边与出边）。"
                "node_id 格式为 Type:pk，例如 Employee:1001。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "节点 ID，格式 Type:pk",
                    },
                    "type_name": {
                        "type": "string",
                        "description": "若未给 node_id，可用类型+主键",
                    },
                    "primary_key": {
                        "type": "string",
                        "description": "若未给 node_id，可用类型+主键",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回邻居数，默认 30",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_path",
            "description": (
                "查询两个实体之间的最短关系路径。"
                "节点 ID 格式 Type:pk。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "source_node": {
                        "type": "string",
                        "description": "起点节点 ID，如 Employee:1001",
                    },
                    "target_node": {
                        "type": "string",
                        "description": "终点节点 ID，如 Department:D1",
                    },
                },
                "required": ["source_node", "target_node"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "count_objects",
            "description": (
                "统计实体数量。可按类型统计，或按属性值过滤后计数。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "type_name": {
                        "type": "string",
                        "description": "实体类型；省略则返回各类型计数",
                    },
                    "property_name": {
                        "type": "string",
                        "description": "可选过滤属性名",
                    },
                    "property_value": {
                        "type": "string",
                        "description": "可选过滤属性值（字符串匹配）",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_link_types",
            "description": "列出本体中已定义的关系类型及其源/目标实体类型。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


def _make_llm_client(api_key: str, base_url: str):
    """统一创建 LLM 客户端：限制单次超时与重试次数，避免界面长时间无响应。"""
    endpoint = base_url.strip().rstrip("/") if base_url else None
    if endpoint and endpoint.endswith("/chat/completions"):
        endpoint = endpoint[:-len("/chat/completions")]
    return OpenAI(
        api_key=api_key,
        base_url=endpoint,
        timeout=90.0,
        max_retries=1,
    )


def ontology_schema_for_llm(ontology: Ontology) -> str:
    """仅序列化 Schema + 计数，不含实例，供 Tool Calling 系统提示使用。"""
    payload = {
        "object_types": {
            name: {
                "primary_key": info["primary_key"],
                "properties": info["properties"],
                "description": info.get("description", ""),
                "count": len(ontology.objects.get(name, {})),
            }
            for name, info in ontology.object_types.items()
        },
        "link_types": ontology.link_types,
        "graph_stats": {
            "nodes": ontology.links.number_of_nodes(),
            "edges": ontology.links.number_of_edges(),
        },
        "node_id_format": "Type:primary_key，例如 Employee:1001",
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def execute_ontology_tool(
    ontology: Ontology,
    name: str,
    arguments: Dict[str, Any],
) -> Any:
    """执行本体查询工具，返回可 JSON 序列化的结果。"""
    try:
        if name == "search_objects":
            keyword = str(arguments.get("keyword") or "").strip()
            type_name = arguments.get("type_name")
            limit = int(arguments.get("limit") or 20)
            limit = max(1, min(limit, 50))
            if not keyword:
                return {"error": "keyword 不能为空", "results": []}

            types = (
                [str(type_name)]
                if type_name and str(type_name) in ontology.object_types
                else list(ontology.object_types.keys())
            )
            kw = keyword.lower()
            results = []
            for t in types:
                for pk, obj in ontology.objects.get(t, {}).items():
                    blob = " ".join(
                        str(v).lower() for v in obj.values() if v is not None
                    )
                    # 主键精确优先
                    if str(pk).lower() == kw or kw in blob:
                        results.append({
                            "type": t,
                            "primary_key": pk,
                            "node_id": make_node_id(t, pk),
                            "data": obj,
                        })
                        if len(results) >= limit:
                            return {"count": len(results), "results": results}
            return {"count": len(results), "results": results}

        if name == "get_object":
            type_name = str(arguments.get("type_name") or "")
            pk = str(arguments.get("primary_key") or "")
            if type_name not in ontology.object_types:
                return {
                    "error": f"未知类型 {type_name}",
                    "available_types": list(ontology.object_types.keys()),
                }
            obj = ontology.objects.get(type_name, {}).get(pk)
            if obj is None:
                # 尝试大小写不敏感匹配主键
                found = None
                for k, v in ontology.objects.get(type_name, {}).items():
                    if k.lower() == pk.lower():
                        found = (k, v)
                        break
                if found is None:
                    return {"error": f"未找到 {type_name}:{pk}"}
                pk, obj = found
            return {
                "type": type_name,
                "primary_key": pk,
                "node_id": make_node_id(type_name, pk),
                "data": obj,
            }

        if name == "get_neighbors":
            node_id = arguments.get("node_id")
            if not node_id:
                t = arguments.get("type_name")
                pk = arguments.get("primary_key")
                if t and pk is not None:
                    node_id = make_node_id(str(t), pk)
            node_id = str(node_id or "")
            limit = int(arguments.get("limit") or 30)
            limit = max(1, min(limit, 100))
            if node_id not in ontology.links:
                return {"error": f"节点不存在: {node_id}"}

            neighbors = []
            for pred in ontology.links.predecessors(node_id):
                edge_data = ontology.links.get_edge_data(pred, node_id) or {}
                relations = [
                    str(d.get("relation_type") or k)
                    for k, d in edge_data.items()
                ]
                neighbors.append({
                    "neighbor": pred,
                    "type": ontology.links.nodes[pred].get("type"),
                    "direction": "incoming",
                    "relations": relations,
                })
            for succ in ontology.links.successors(node_id):
                edge_data = ontology.links.get_edge_data(node_id, succ) or {}
                relations = [
                    str(d.get("relation_type") or k)
                    for k, d in edge_data.items()
                ]
                neighbors.append({
                    "neighbor": succ,
                    "type": ontology.links.nodes[succ].get("type"),
                    "direction": "outgoing",
                    "relations": relations,
                })
            return {
                "node_id": node_id,
                "neighbor_count": len(neighbors),
                "neighbors": neighbors[:limit],
            }

        if name == "find_path":
            source = str(arguments.get("source_node") or "")
            target = str(arguments.get("target_node") or "")
            path = find_shortest_path(ontology, source, target)
            if not path:
                return {
                    "found": False,
                    "source": source,
                    "target": target,
                    "message": "未找到路径",
                }
            steps = []
            for left, right in zip(path[:-1], path[1:]):
                edge_data = ontology.links.get_edge_data(left, right) or {}
                if not edge_data:
                    # 无向回退时可能边方向相反
                    edge_data = ontology.links.get_edge_data(right, left) or {}
                relations = [
                    str(d.get("relation_type") or k)
                    for k, d in edge_data.items()
                ]
                steps.append({
                    "from": left,
                    "to": right,
                    "relations": relations,
                })
            return {
                "found": True,
                "length": len(path) - 1,
                "path": path,
                "steps": steps,
            }

        if name == "count_objects":
            type_name = arguments.get("type_name")
            prop = arguments.get("property_name")
            prop_val = arguments.get("property_value")
            if type_name:
                type_name = str(type_name)
                if type_name not in ontology.object_types:
                    return {
                        "error": f"未知类型 {type_name}",
                        "available_types": list(ontology.object_types.keys()),
                    }
                objects = ontology.objects.get(type_name, {})
                if prop is not None and prop_val is not None:
                    pv = str(prop_val).lower()
                    matched = [
                        o for o in objects.values()
                        if str(o.get(str(prop), "")).lower() == pv
                    ]
                    return {
                        "type": type_name,
                        "filter": {str(prop): prop_val},
                        "count": len(matched),
                    }
                return {"type": type_name, "count": len(objects)}
            return {
                "counts": {
                    t: len(ontology.objects.get(t, {}))
                    for t in ontology.object_types
                },
                "total": ontology.links.number_of_nodes(),
            }

        if name == "list_link_types":
            return {
                "link_types": [
                    {"name": n, **info}
                    for n, info in ontology.link_types.items()
                ]
            }

        return {"error": f"未知工具: {name}"}
    except Exception as exc:
        return {"error": f"工具执行失败: {exc}"}


def _tool_result_json(data: Any, max_chars: int = 12000) -> str:
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) > max_chars:
        return text[: max_chars - 80] + '..."truncated":true}'
    return text


def _friendly_llm_error(exc: Exception) -> str:
    """将常见 API 错误转成可读提示。"""
    msg = str(exc)
    lower = msg.lower()
    if any(
        k in lower
        for k in (
            "context_length", "maximum context", "too many tokens",
            "token limit", "context window", "payload too large",
            "request too large",
        )
    ):
        return (
            "调用失败：上下文过长。\n"
            "建议使用「工具调用（推荐）」模式，仅按需查询实体，不要传全量对象。"
            f"\n原始错误：{msg}"
        )
    if "timeout" in lower or "timed out" in lower:
        return (
            "调用失败：请求超时。\n"
            "请检查 Base URL / 网络，或改用「工具调用」减少单次上下文。"
            f"\n原始错误：{msg}"
        )
    if any(
        k in lower
        for k in ("tool", "function calling", "tools are not supported",
                  "does not support", "unknown parameter")
    ):
        return (
            "调用失败：当前模型或接口可能不支持 Tool Calling。\n"
            "请在侧边栏切换为「智能检索」降级模式，或更换支持 function calling 的模型。"
            f"\n原始错误：{msg}"
        )
    if any(
        k in lower
        for k in ("could not connect", "connection refused", "connection to server",
                  "source unreachable", "源不可达")
    ):
        return (
            "虚拟数据源不可达：请检查数据库连接（数据源页可做源健康检查）。"
            "虚拟模式下问答需要实时访问源。"
            f"\n原始错误：{msg}"
        )
    return f"调用失败：{msg}"


def _system_prompt_for_tools(ontology: Ontology) -> str:
    schema = ontology_schema_for_llm(ontology)
    return (
        "你是企业本体问答助手。你只能依据工具返回的真实数据回答，禁止编造实体或关系。\n"
        "可用工具：search_objects、get_object、get_neighbors、find_path、"
        "count_objects、list_link_types。\n"
        "节点 ID 格式为 Type:primary_key（例如 Employee:1001）。\n"
        "回答流程建议：先 search_objects 或 get_object 定位实体，"
        "再 get_neighbors / find_path 查关系；统计类问题用 count_objects。\n"
        "若工具结果不足，请说明还缺什么，不要猜测。\n"
        "最终用简洁中文回答用户。\n\n"
        f"当前本体 Schema（无实例数据）：\n{schema}"
    )


def _build_llm_messages_legacy(
    question: str,
    ontology: Ontology,
    max_objects: Optional[int],
    context_mode: str = "retrieve",
) -> List[Dict[str, str]]:
    """降级模式：把检索/抽样实例直接塞进 prompt。"""
    context = ontology.to_context_for_llm(
        max_objects=max_objects,
        question=question,
        mode=context_mode,
        max_chars=60000,
    )
    system_prompt = (
        "你是企业本体问答助手。请严格依据给出的本体结构和业务数据回答，"
        "不要编造不存在的实体、属性或关系。若数据不足，请明确说明。"
        "\n\n当前本体数据（检索/抽样，可能非全量）：\n" + context
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question},
    ]


def ask_llm_with_tools(
    question: str,
    ontology: Ontology,
    api_key: str,
    base_url: str,
    model: str,
    max_rounds: int = 6,
):
    """
    Tool Calling 代理：多轮调用本体查询工具后给出最终回答。
    yield ("status", 文本) / ("token", 文本) / ("error", 文本) /
          ("tool", {"name", "args", "result"})。
    tool 事件用于证据溯源与问题测评（result 截断存储）。
    """
    if not api_key:
        yield ("error", "请先配置 API Key。")
        return
    if OpenAI is None:
        yield ("error", "缺少 openai 依赖，请执行：pip install openai")
        return

    try:
        client = _make_llm_client(api_key, base_url)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": _system_prompt_for_tools(ontology)},
            {"role": "user", "content": question},
        ]

        for round_idx in range(max_rounds):
            yield ("status", f"思考中（第 {round_idx + 1}/{max_rounds} 轮）…")
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=ONTOLOGY_TOOLS,
                tool_choice="auto",
                temperature=0.1,
                max_tokens=1500,
            )
            choice = response.choices[0]
            message = choice.message
            tool_calls = getattr(message, "tool_calls", None) or []

            # 无工具调用 → 最终回答
            if not tool_calls:
                content = (message.content or "").strip()
                if content:
                    yield ("token", content)
                else:
                    yield ("token", "模型没有返回文本。")
                return

            # 记录 assistant 工具调用消息
            assistant_msg: Dict[str, Any] = {
                "role": "assistant",
                "content": message.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments or "{}",
                        },
                    }
                    for tc in tool_calls
                ],
            }
            messages.append(assistant_msg)

            for tc in tool_calls:
                fn_name = tc.function.name
                raw_args = tc.function.arguments or "{}"
                try:
                    args = json.loads(raw_args) if raw_args else {}
                    if not isinstance(args, dict):
                        args = {}
                except json.JSONDecodeError:
                    args = {}
                    result = {"error": f"工具参数不是合法 JSON: {raw_args[:200]}"}
                else:
                    yield (
                        "status",
                        f"调用工具 `{fn_name}`"
                        + (f"（{json.dumps(args, ensure_ascii=False)[:80]}）" if args else ""),
                    )
                    result = execute_ontology_tool(ontology, fn_name, args)

                # 结构化 tool 事件：证据溯源与问题测评消费
                yield (
                    "tool",
                    {
                        "name": fn_name,
                        "args": args,
                        "result": _tool_result_json(result, max_chars=2000),
                    },
                )

                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": _tool_result_json(result),
                })

        # 超出轮次：强制再要一次纯文本答案
        yield ("status", "工具轮次已用尽，正在汇总答案…")
        messages.append({
            "role": "user",
            "content": "请根据已获取的工具结果给出最终中文回答，不要再调用工具。",
        })
        final = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.1,
            max_tokens=1500,
        )
        content = (final.choices[0].message.content or "").strip()
        yield ("token", content or "未能在限定轮次内完成回答，请缩小问题范围后重试。")
    except Exception as exc:
        yield ("error", _friendly_llm_error(exc))


def ask_llm(
    question: str,
    ontology: Ontology,
    api_key: str,
    base_url: str,
    model: str,
    max_objects: Optional[int] = None,
    context_mode: str = "retrieve",
) -> str:
    if not api_key:
        return "请先配置 API Key。"
    if OpenAI is None:
        return "缺少 openai 依赖，请执行：pip install openai"

    try:
        client = _make_llm_client(api_key, base_url)
        response = client.chat.completions.create(
            model=model,
            messages=_build_llm_messages_legacy(
                question, ontology, max_objects, context_mode=context_mode
            ),
            temperature=0.2,
            max_tokens=1500,
        )
        return response.choices[0].message.content or "模型没有返回文本。"
    except Exception as exc:
        return _friendly_llm_error(exc)


def ask_llm_stream(
    question: str,
    ontology: Ontology,
    api_key: str,
    base_url: str,
    model: str,
    max_objects: Optional[int] = None,
    context_mode: str = "retrieve",
):
    """降级模式流式回答（无 Tool Calling）。"""
    if not api_key:
        yield "请先配置 API Key。"
        return
    if OpenAI is None:
        yield "缺少 openai 依赖，请执行：pip install openai"
        return

    try:
        client = _make_llm_client(api_key, base_url)
        stream = client.chat.completions.create(
            model=model,
            messages=_build_llm_messages_legacy(
                question, ontology, max_objects, context_mode=context_mode
            ),
            temperature=0.2,
            max_tokens=1500,
            stream=True,
        )
        got_text = False
        for chunk in stream:
            if not chunk.choices:
                continue
            text = chunk.choices[0].delta.content or ""
            if text:
                got_text = True
                yield text
        if not got_text:
            yield "模型没有返回文本。"
    except Exception as exc:
        yield _friendly_llm_error(exc)


# ---------------------------------------------------------------------
# 数据读取
# ---------------------------------------------------------------------
def read_uploaded_file(uploaded_file: Any) -> pd.DataFrame:
    filename = uploaded_file.name.lower()
    uploaded_file.seek(0)
    if filename.endswith(".csv"):
        try:
            return pd.read_csv(uploaded_file)
        except UnicodeDecodeError:
            uploaded_file.seek(0)
            return pd.read_csv(uploaded_file, encoding="gb18030")
    if filename.endswith((".xlsx", ".xls")):
        return pd.read_excel(uploaded_file)
    raise ValueError(f"不支持的文件格式：{uploaded_file.name}")


# ---------------------------------------------------------------------
# PostgreSQL 数据源
# ---------------------------------------------------------------------
def _pg_dependency_error() -> Optional[str]:
    """检查 SQLAlchemy / psycopg2 是否可用。"""
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        return (
            "缺少 sqlalchemy 依赖，请执行：pip install sqlalchemy psycopg2-binary"
        )
    try:
        import psycopg2  # noqa: F401
    except ImportError:
        return (
            "缺少 psycopg2 依赖，请执行：pip install psycopg2-binary"
        )
    return None


# ---------------------------------------------------------------------
# OBDA 虚拟数据源注册（查询时实时访问 PostgreSQL）
# ---------------------------------------------------------------------
def _register_virtual_source(
    host: str, port: int, database: str, user: str, password: str,
    schema: str, tables: List[str],
) -> Tuple[Optional[VirtualOntologyAdapter], Optional[str]]:
    """注册 PG 源为虚拟数据源并构建适配器；返回 (适配器, 错误)。"""
    try:
        source_id = f"pg:{database}.{schema}"
        connection = SourceConnection(
            host=host, port=int(port), database=database,
            user=user, password=password, schema=schema,
        )
        source = PostgresVirtualSource(source_id, connection)
        health = source.health_check()
        if not health.get("ok"):
            return None, f"源不可达：{health.get('detail', '')}"

        object_types: Dict[str, Dict[str, Any]] = {}
        data_mapping: Dict[str, Dict[str, Any]] = {}
        for table in tables:
            table_schema = source.table_schema(table)
            columns = list(table_schema.columns.keys())
            if not columns:
                return None, f"表 {table} 没有可用列"
            # 样本推断主键（复用 AutoOntologyBuilder 的命名约定逻辑）
            sample = source.fetch_rows(table, limit=200)
            sample_df = pd.DataFrame(sample.rows, columns=columns)
            pk = AutoOntologyBuilder.infer_primary_key(sample_df, table)
            if not pk:
                return None, (
                    f"表 {table} 无法自动识别可靠主键，"
                    "虚拟模式要求稳定主键（lookup/排序依赖）"
                )
            object_types[table] = {
                "primary_key": pk,
                "properties": columns,
                "description": f"虚拟数据源：{source_id}.{table}",
            }
            data_mapping[table] = {
                "source_name": table, "primary_key": pk,
                "columns": columns,
                "source_id": source_id, "virtual": True,
            }

        # 关系：按列名约定识别（同 _auto_detect_links 的约定）
        link_types: Dict[str, Dict[str, Any]] = {}
        table_list = [t for t in tables if t in object_types]
        for source_table in table_list:
            source_pk = object_types[source_table]["primary_key"]
            for target_table in table_list:
                if source_table == target_table:
                    continue
                target_pk = object_types[target_table]["primary_key"]
                for col in object_types[source_table]["properties"]:
                    lower = str(col).lower()
                    if col == source_pk:
                        continue
                    if (
                        lower == target_pk.lower()
                        or lower == f"{target_table.lower()}_id"
                        or lower.endswith(f"_{target_table.lower()}_id")
                    ):
                        link_name = f"{source_table}_to_{target_table}"
                        link_types[link_name] = {
                            "source": source_table, "target": target_table,
                            "description": f"{source_table}.{col} → {target_table}.{target_pk}",
                            "source_property": col,
                            "target_property": target_pk,
                        }
                        break

        registry = SourceRegistry(SOURCE_REGISTRY_FILE)
        registry.upsert(RegisteredSource(
            source_id=source_id, source_kind="postgresql",
            connection=connection, tables=list(tables),
            registered_at=datetime.now().isoformat(),
        ))
        adapter = VirtualOntologyAdapter(
            source, object_types, link_types, data_mapping)
        return adapter, None
    except Exception as exc:
        return None, str(exc)


def build_pg_engine(
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    connect_timeout: int = 8,
):
    """创建 SQLAlchemy Engine（PostgreSQL）。"""
    from sqlalchemy import create_engine
    from urllib.parse import quote_plus

    host = (host or "").strip() or "localhost"
    database = (database or "").strip()
    user = (user or "").strip()
    if not database:
        raise ValueError("数据库名不能为空")
    if not user:
        raise ValueError("用户名不能为空")

    url = (
        f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(password or '')}"
        f"@{host}:{int(port)}/{quote_plus(database)}"
    )
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": int(connect_timeout)},
    )


def list_pg_schemas(engine) -> List[str]:
    """列出可用 schema（排除系统 schema）。"""
    from sqlalchemy import text

    sql = text(
        """
        SELECT schema_name
        FROM information_schema.schemata
        WHERE schema_name NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
          AND schema_name NOT LIKE 'pg_temp_%'
          AND schema_name NOT LIKE 'pg_toast_temp_%'
        ORDER BY schema_name
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql).fetchall()
    return [str(r[0]) for r in rows]


def list_pg_tables(engine, schema: str = "public") -> List[Dict[str, Any]]:
    """列出指定 schema 下的基表（含估算行数，若可用）。"""
    from sqlalchemy import text

    schema = (schema or "public").strip() or "public"
    sql = text(
        """
        SELECT
            t.table_name,
            COALESCE(s.n_live_tup, 0)::bigint AS approx_rows
        FROM information_schema.tables t
        LEFT JOIN pg_stat_user_tables s
          ON s.schemaname = t.table_schema
         AND s.relname = t.table_name
        WHERE t.table_schema = :schema
          AND t.table_type = 'BASE TABLE'
        ORDER BY t.table_name
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql, {"schema": schema}).fetchall()
    return [
        {"table": str(r[0]), "approx_rows": int(r[1] or 0)}
        for r in rows
    ]


def list_pg_columns(engine, schema: str, table_names: List[str]) -> Dict[str, Dict[str, str]]:
    """从 information_schema 提取列类型并归一（建模元数据用）。"""
    from sqlalchemy import text

    if not table_names:
        return {}
    schema = (schema or "public").strip() or "public"
    sql = text(
        """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = :schema AND table_name = ANY(:tables)
        ORDER BY table_name, ordinal_position
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql, {"schema": schema, "tables": list(table_names)}).fetchall()
    result: Dict[str, Dict[str, str]] = {}
    for table, column, data_type in rows:
        result.setdefault(str(table), {})[str(column)] = pg_kind(str(data_type))
    return result


def list_pg_table_metadata(engine, schema: str, table_names: List[str]) -> Dict[str, Dict[str, Any]]:
    """提取表/列注释与外键约束（schema_autogen 的元数据输入）。

    返回 {table: {"description": 表注释, "columns": {col: {"kind", "description", "nullable"}},
    "primary_key": col|None, "foreign_keys": [{source_column, target_table, target_column,
    constraint_name}]}}。
    """
    from sqlalchemy import text

    if not table_names:
        return {}
    schema = (schema or "public").strip() or "public"
    result: Dict[str, Dict[str, Any]] = {
        str(t): {"description": "", "columns": {}, "primary_key": None, "foreign_keys": []}
        for t in table_names
    }

    columns_sql = text(
        """
        SELECT c.table_name, c.column_name, c.data_type, c.is_nullable,
               col_description(
                   (quote_ident(:schema) || '.' || quote_ident(c.table_name))::regclass,
                   c.ordinal_position
               ) AS column_comment
        FROM information_schema.columns c
        WHERE c.table_schema = :schema AND c.table_name = ANY(:tables)
        ORDER BY c.table_name, c.ordinal_position
        """
    )
    tables_sql = text(
        """
        SELECT t.table_name,
               obj_description(
                   (quote_ident(:schema) || '.' || quote_ident(t.table_name))::regclass
               ) AS table_comment
        FROM information_schema.tables t
        WHERE t.table_schema = :schema AND t.table_name = ANY(:tables)
        """
    )
    pk_sql = text(
        """
        SELECT kcu.table_name, kcu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON kcu.constraint_name = tc.constraint_name
         AND kcu.table_schema = tc.table_schema
        WHERE tc.constraint_type = 'PRIMARY KEY'
          AND tc.table_schema = :schema AND tc.table_name = ANY(:tables)
        ORDER BY kcu.table_name, kcu.ordinal_position
        """
    )
    fk_sql = text(
        """
        SELECT
            kcu.table_name AS source_table,
            kcu.column_name AS source_column,
            ccu.table_name AS target_table,
            ccu.column_name AS target_column,
            tc.constraint_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON kcu.constraint_name = tc.constraint_name
         AND kcu.table_schema = tc.table_schema
        JOIN information_schema.constraint_column_usage ccu
          ON ccu.constraint_name = tc.constraint_name
         AND ccu.table_schema = tc.table_schema
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND tc.table_schema = :schema AND tc.table_name = ANY(:tables)
        """
    )
    params = {"schema": schema, "tables": list(table_names)}
    with engine.connect() as conn:
        for table, column, data_type, is_nullable, comment in conn.execute(columns_sql, params):
            entry = result.setdefault(str(table), {"description": "", "columns": {}, "primary_key": None, "foreign_keys": []})
            entry["columns"][str(column)] = {
                "kind": pg_kind(str(data_type)),
                "description": str(comment) if comment else "",
                "nullable": str(is_nullable).upper() == "YES",
            }
        for table, comment in conn.execute(tables_sql, params):
            if str(table) in result and comment:
                result[str(table)]["description"] = str(comment)
        for table, column in conn.execute(pk_sql, params):
            if str(table) in result and result[str(table)]["primary_key"] is None:
                result[str(table)]["primary_key"] = str(column)
        for source, source_col, target, target_col, constraint in conn.execute(fk_sql, params):
            if str(source) in result:
                result[str(source)]["foreign_keys"].append({
                    "source_column": str(source_col),
                    "target_table": str(target),
                    "target_column": str(target_col),
                    "constraint_name": str(constraint),
                })
    return result


def load_pg_tables(
    engine,
    schema: str,
    table_names: List[str],
    row_limit: Optional[int] = None,
) -> Dict[str, pd.DataFrame]:
    """按表名加载为 DataFrame；表名作为实体类型名。

    row_limit 为 None 或 <=0 时全量加载；否则每表最多加载 row_limit 行。
    使用双引号安全引用标识符，避免 SQL 注入与大小写问题。
    """
    from sqlalchemy import text

    schema = (schema or "public").strip() or "public"
    result: Dict[str, pd.DataFrame] = {}

    def _quote_ident(name: str) -> str:
        return '"' + str(name).replace('"', '""') + '"'

    for table in table_names:
        table = str(table).strip()
        if not table:
            continue
        qualified = f"{_quote_ident(schema)}.{_quote_ident(table)}"
        if row_limit is not None and int(row_limit) > 0:
            sql = text(f"SELECT * FROM {qualified} LIMIT :limit")
            params = {"limit": int(row_limit)}
        else:
            sql = text(f"SELECT * FROM {qualified}")
            params = {}
        df = pd.read_sql(sql, engine, params=params)
        # 实体类型名使用表名（不含 schema），与 CSV 文件名逻辑一致
        result[table] = df
    return result


def test_pg_connection(engine) -> str:
    """执行简单查询验证连接，返回服务端版本摘要。"""
    from sqlalchemy import text

    with engine.connect() as conn:
        version = conn.execute(text("SELECT version()")).scalar()
    return str(version or "connected")


# ---------------------------------------------------------------------
# LLM 配置持久化
# ---------------------------------------------------------------------
LLM_CONFIG_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "llm_config.json"
)


def load_llm_config() -> Dict[str, str]:
    """从本地 llm_config.json 读取已保存的 LLM 配置。"""
    try:
        with open(LLM_CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "api_key": str(data.get("api_key", "")),
            "base_url": str(data.get("base_url", "")),
            "model_name": str(data.get("model_name", "gpt-4o-mini")),
        }
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return {"api_key": "", "base_url": "", "model_name": "gpt-4o-mini"}


def save_llm_config(api_key: str, base_url: str, model_name: str) -> None:
    """将 LLM 配置保存到本地 llm_config.json。"""
    directory = os.path.dirname(LLM_CONFIG_FILE) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".llm-config-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(
                {"api_key": api_key, "base_url": base_url, "model_name": model_name},
                f, ensure_ascii=False, indent=2,
            )
            f.flush()
            os.fsync(f.fileno())
        # mkstemp creates owner-only permissions (0600 on POSIX); keep the API
        # key out of partially written files and atomically replace the config.
        os.replace(tmp_path, LLM_CONFIG_FILE)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


# ---------------------------------------------------------------------
# 工作区持久化（版本快照 / 问题集 / 测评运行）
# ---------------------------------------------------------------------
WORKSPACE_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "ontology_workspace"
)
VERSIONS_DIR = os.path.join(WORKSPACE_DIR, "versions")
QUESTION_SETS_DIR = os.path.join(WORKSPACE_DIR, "question_sets")
EVAL_RUNS_DIR = os.path.join(WORKSPACE_DIR, "eval_runs")
CURRENT_POINTER_FILE = os.path.join(WORKSPACE_DIR, "current.json")
SOURCE_REGISTRY_FILE = os.path.join(WORKSPACE_DIR, "source_registry.json")
SOURCE_METADATA_FILE = os.path.join(WORKSPACE_DIR, "source_metadata.json")

VERSION_STATUS_FLOW = ["draft", "validated", "released", "deprecated"]


def _ensure_workspace() -> None:
    """确保工作区目录存在（幂等）。"""
    for path in (WORKSPACE_DIR, VERSIONS_DIR, QUESTION_SETS_DIR, EVAL_RUNS_DIR):
        os.makedirs(path, exist_ok=True)


def _atomic_write_json(path: str, data: Any, compact: bool = True) -> None:
    """原子写 JSON：先写临时文件再 os.replace，显式 UTF-8（Windows 默认 GBK）。"""
    _ensure_workspace()
    text = json.dumps(
        data, ensure_ascii=False,
        separators=(",", ":") if compact else None,
        default=str,
    )
    directory = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".iOnto-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _read_json(path: str) -> Optional[Any]:
    """读 JSON 文件；不存在或损坏时返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _ontology_hash(ontology: Ontology) -> str:
    """本体内容 hash（不含时间戳），用于 dirty 检测。"""
    payload = json.dumps(
        ontology.snapshot_dict(), ensure_ascii=False,
        separators=(",", ":"), default=str, sort_keys=True,
    )
    import hashlib
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _verify_roundtrip(ontology: Ontology) -> Optional[str]:
    """round-trip 自检：export → from_dict → export，比较完整快照内容。

    返回错误描述；None 表示通过。save/load 前后均执行。
    """
    try:
        data = ontology.snapshot_dict()
        rebuilt = Ontology.from_dict(json.loads(json.dumps(data, default=str)))
        rebuilt_data = rebuilt.snapshot_dict()
        if data != rebuilt_data:
            return "快照 round-trip 后存在内容差异（Schema / 实例 / 关系 / 映射 / Action）"
        return None
    except Exception as exc:
        return f"round-trip 自检异常：{exc}"


# ---------------------------------------------------------------------
# 版本管理
# ---------------------------------------------------------------------
def _version_path(version_id: str) -> str:
    version_id = str(version_id or "")
    if (
        not version_id
        or version_id in {".", ".."}
        or os.path.basename(version_id) != version_id
        or any(sep in version_id for sep in ("/", chr(92)))
    ):
        raise ValueError("非法版本 ID")
    return os.path.join(VERSIONS_DIR, f"{version_id}.json")


def _new_version_id() -> str:
    """生成版本 ID：v{YYYYMMDD_HHMM}_{序号}，同分钟内递增。"""
    prefix = f"v{datetime.now().strftime('%Y%m%d_%H%M')}"
    existing = {v["id"] for v in list_versions()}
    seq = 1
    while f"{prefix}_{seq:02d}" in existing:
        seq += 1
    return f"{prefix}_{seq:02d}"


def list_versions() -> List[Dict[str, Any]]:
    """列出全部版本（按 ID 倒序 = 最新在前）。"""
    _ensure_workspace()
    versions: List[Dict[str, Any]] = []
    for filename in os.listdir(VERSIONS_DIR):
        if not filename.endswith(".json"):
            continue
        data = _read_json(os.path.join(VERSIONS_DIR, filename))
        if not isinstance(data, dict):
            continue
        meta = data.get("meta") or {}
        versions.append({
            "id": str(data.get("id") or filename[:-5]),
            "created_at": str(meta.get("created_at", "")),
            "status": str(meta.get("status", "draft")),
            "note": str(meta.get("note", "")),
            "stats": data.get("stats") or {},
        })
    versions.sort(key=lambda v: v["id"], reverse=True)
    return versions


def save_version(
    ontology: Ontology, note: str = "", status: str = "draft"
) -> Tuple[str, Optional[str]]:
    """保存当前本体为版本快照；返回 (版本 ID, 自检错误)。"""
    _ensure_workspace()
    if status not in VERSION_STATUS_FLOW:
        return "", f"非法版本状态：{status}"
    error = _verify_roundtrip(ontology)
    if error:
        return "", error

    version_id = _new_version_id()
    snapshot = ontology.snapshot_dict()
    snapshot["id"] = version_id
    snapshot["meta"] = {
        "created_at": datetime.now().isoformat(),
        "status": status,
        "note": note,
        "ontology_hash": _ontology_hash(ontology),
    }
    snapshot["stats"] = {
        "object_types": len(ontology.object_types),
        "objects": ontology.links.number_of_nodes(),
        "link_types": len(ontology.link_types),
        "links": ontology.links.number_of_edges(),
    }
    _atomic_write_json(_version_path(version_id), snapshot, compact=True)
    _update_current_pointer(version_id, _ontology_hash(ontology))
    return version_id, None


def load_version(version_id: str) -> Tuple[Optional[Ontology], Optional[str]]:
    """加载版本快照为 Ontology；返回 (本体, 自检错误)。"""
    data = _read_json(_version_path(version_id))
    if not isinstance(data, dict):
        return None, f"版本 {version_id} 不存在或已损坏"
    try:
        ontology = Ontology.from_dict(data)
    except Exception as exc:
        return None, f"版本 {version_id} 重建失败：{exc}"
    error = _verify_roundtrip(ontology)
    if error:
        return None, f"版本 {version_id} 自检失败：{error}"
    return ontology, None


def update_version_status(version_id: str, new_status: str) -> bool:
    """更新版本生命周期状态（draft → validated → released → deprecated）。"""
    path = _version_path(version_id)
    data = _read_json(path)
    if not isinstance(data, dict):
        return False
    if new_status not in VERSION_STATUS_FLOW:
        return False
    meta = data.setdefault("meta", {})
    old_status = str(meta.get("status", "draft"))
    allowed = {
        "draft": {"validated", "deprecated"},
        "validated": {"released", "deprecated"},
        "released": {"deprecated"},
        "deprecated": set(),
    }
    if new_status not in allowed.get(old_status, set()):
        return False
    meta["status"] = new_status
    _atomic_write_json(path, data, compact=True)
    return True


def delete_version(version_id: str) -> Tuple[bool, Optional[str]]:
    """删除指定版本快照文件；返回 (成功, 错误)。

    若该版本是 current.json 指针当前绑定的版本，则同时清除指针
    （刷新后不再自动恢复），由调用方决定是否清空当前会话本体。
    """
    path = _version_path(version_id)
    if not os.path.isfile(path):
        return False, f"版本 {version_id} 不存在"
    pointer = read_current_pointer()
    is_current = bool(
        pointer and str(pointer.get("version_id") or "") == str(version_id)
    )
    try:
        os.remove(path)
    except OSError as exc:
        return False, f"删除失败：{exc}"
    if is_current:
        try:
            os.remove(CURRENT_POINTER_FILE)
        except OSError:
            pass
    return True, None


def _update_current_pointer(version_id: str, ontology_hash: str) -> None:
    _atomic_write_json(CURRENT_POINTER_FILE, {
        "version_id": version_id,
        "ontology_hash": ontology_hash,
        "updated_at": datetime.now().isoformat(),
    })


def read_current_pointer() -> Optional[Dict[str, Any]]:
    return _read_json(CURRENT_POINTER_FILE)


def diff_versions(version_id_a: str, version_id_b: str) -> Dict[str, Any]:
    """比较两个版本：Schema 层（类型/关系/映射）+ 实例计数层 + PK 级增删。"""
    data_a = _read_json(_version_path(version_id_a)) or {}
    data_b = _read_json(_version_path(version_id_b)) or {}

    def _schema_diff(
        key: str, fields: List[str]
    ) -> List[Dict[str, Any]]:
        items_a = data_a.get(key) or {}
        items_b = data_b.get(key) or {}
        rows: List[Dict[str, Any]] = []
        for name in sorted(set(items_a) | set(items_b)):
            info_a, info_b = items_a.get(name), items_b.get(name)
            if info_a is None:
                rows.append({"对象": name, "变更": "新增", "V1": "—", "V2": "存在"})
            elif info_b is None:
                rows.append({"对象": name, "变更": "删除", "V1": "存在", "V2": "—"})
            else:
                for field in fields:
                    va, vb = info_a.get(field), info_b.get(field)
                    if va != vb:
                        rows.append({
                            "对象": name,
                            "变更": f"修改 {field}",
                            "V1": str(va),
                            "V2": str(vb),
                        })
        return rows

    # 实例计数层：每类型对象数 / 每关系边数增量
    def _count_diff() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        objects_a = data_a.get("objects") or {}
        objects_b = data_b.get("objects") or {}
        object_rows = []
        pk_added, pk_removed = [], []
        total_objects = sum(len(v) for v in objects_b.values())
        for type_name in sorted(set(objects_a) | set(objects_b)):
            keys_a = set(objects_a.get(type_name, {}))
            keys_b = set(objects_b.get(type_name, {}))
            if len(keys_a) != len(keys_b) or keys_a != keys_b:
                object_rows.append({
                    "对象": type_name,
                    "变更": "实例变化",
                    "V1": f"{len(keys_a)} 个",
                    "V2": f"{len(keys_b)} 个",
                })
                if total_objects <= 2000:
                    pk_added.extend(
                        f"{type_name}:{k}" for k in sorted(keys_b - keys_a)
                    )
                    pk_removed.extend(
                        f"{type_name}:{k}" for k in sorted(keys_a - keys_b)
                    )
        links_a = data_a.get("links") or []
        links_b = data_b.get("links") or []
        edge_counts_a: Dict[str, int] = {}
        edge_counts_b: Dict[str, int] = {}
        for edge in links_a:
            key = str(edge.get("key") or edge.get("type") or "")
            edge_counts_a[key] = edge_counts_a.get(key, 0) + 1
        for edge in links_b:
            key = str(edge.get("key") or edge.get("type") or "")
            edge_counts_b[key] = edge_counts_b.get(key, 0) + 1
        link_rows = []
        for name in sorted(set(edge_counts_a) | set(edge_counts_b)):
            ca = edge_counts_a.get(name, 0)
            cb = edge_counts_b.get(name, 0)
            if ca != cb:
                link_rows.append({
                    "对象": name, "变更": "边数变化",
                    "V1": str(ca), "V2": str(cb),
                })
        return object_rows, link_rows, pk_added, pk_removed

    object_rows, link_rows, pk_added, pk_removed = _count_diff()
    return {
        "object_types": _schema_diff(
            "object_types", ["primary_key", "properties", "description"]
        ),
        "link_types": _schema_diff(
            "link_types",
            ["source", "target", "source_property", "target_property", "description"],
        ),
        "data_mapping": _schema_diff(
            "data_mapping", ["primary_key", "columns", "row_count"]
        ),
        "instance_counts": object_rows + link_rows,
        "pk_added": pk_added[:100],
        "pk_removed": pk_removed[:100],
        "pk_truncated": (
            len(pk_added) + len(pk_removed) > 100
        ),
    }


# ---------------------------------------------------------------------
# 问题集管理（CQ：Competency Question）
# ---------------------------------------------------------------------
QUESTION_CATEGORIES = ["basic", "relation", "aggregation", "complex", "boundary"]
DEFAULT_QUESTION_SET_FILE = os.path.join(QUESTION_SETS_DIR, "default.json")


def load_question_set() -> List[Dict[str, Any]]:
    """加载默认问题集；不存在时返回空列表。"""
    data = _read_json(DEFAULT_QUESTION_SET_FILE)
    if isinstance(data, dict):
        return list(data.get("questions") or [])
    return []


def save_question_set(questions: List[Dict[str, Any]]) -> None:
    """保存问题集；为缺失 question_id 的条目自动分配（Q001 递增）。"""
    existing_ids = {
        q.get("question_id") for q in questions if q.get("question_id")
    }
    max_num = 0
    for qid in existing_ids:
        match = re.match(r"^Q(\d+)$", str(qid))
        if match:
            max_num = max(max_num, int(match.group(1)))
    for question in questions:
        if not question.get("question_id"):
            max_num += 1
            question["question_id"] = f"Q{max_num:03d}"
    _atomic_write_json(DEFAULT_QUESTION_SET_FILE, {
        "questions": questions,
        "updated_at": datetime.now().isoformat(),
    })


def suggest_questions(ontology: Ontology, max_questions: int = 10) -> List[Dict[str, Any]]:
    """从本体确定性生成候选问题（期望答案由本体计算，零成本 ground truth）。

    模板：计数题（count_objects）、属性题（get_object）、邻居题（get_neighbors）。
    标记 provenance=auto 供人工复核。
    """
    candidates: List[Dict[str, Any]] = []

    # 1) 计数题：每类型一题
    for type_name in ontology.object_types:
        count = len(ontology.objects.get(type_name, {}))
        if count == 0:
            continue
        candidates.append({
            "question": f"本体中一共有多少个 {type_name}？",
            "category": "aggregation",
            "expected_answer": str(count),
            "expected_entities": [type_name],
            "expected_relations": [],
            "difficulty": "easy",
            "provenance": "auto",
        })

    # 2) 属性题：每类型取第一个对象
    for type_name, objects in ontology.objects.items():
        if not objects:
            continue
        pk, obj = next(iter(objects.items()))
        pk_field = ontology.object_types[type_name]["primary_key"]
        # 找一个非主键属性作为期望
        prop = next(
            (p for p in ontology.object_types[type_name]["properties"]
             if p != pk_field and obj.get(p) is not None),
            None,
        )
        if prop is None:
            continue
        candidates.append({
            "question": f"{type_name} {pk} 的 {prop} 是什么？",
            "category": "basic",
            "expected_answer": str(obj[prop]),
            "expected_entities": [f"{type_name}:{pk}"],
            "expected_relations": [],
            "difficulty": "easy",
            "provenance": "auto",
        })

    # 3) 邻居题：取有边的节点
    for node_id in list(ontology.links.nodes):
        if len(candidates) >= max_questions:
            break
        neighbors = list(ontology.links.predecessors(node_id))
        neighbors.extend(ontology.links.successors(node_id))
        if not neighbors:
            continue
        candidates.append({
            "question": f"{node_id} 直接关联的实体有哪些？",
            "category": "relation",
            "expected_answer": ", ".join(sorted(neighbors)[:10]),
            "expected_entities": [node_id] + sorted(neighbors)[:5],
            "expected_relations": [],
            "difficulty": "medium",
            "provenance": "auto",
        })

    return candidates[:max_questions]


# ---------------------------------------------------------------------
# 问题测评：确定性比对 + 失败归因 + 运行记录
# ---------------------------------------------------------------------
def _normalize_text(text: str) -> str:
    """答案文本归一化：小写、全角转半角、去标点/空白/markdown 符号。"""
    text = str(text or "").lower()
    # 全角转半角
    text = "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch
        for ch in text
    )
    text = re.sub(r"[*_`#>\[\](){}|~]", " ", text)
    text = re.sub(r"[，。、；：？！,.;:?!\"'\s\-—–]", " ", text)
    return " ".join(text.split())


def _extract_numbers(text: str) -> List[float]:
    """抽取答案中的数值（处理千分位、百分比、单位）。"""
    text = str(text or "")
    # 去掉千分位逗号
    cleaned = re.sub(r"(\d),(\d{3})", r"\1\2", text)
    numbers = []
    for match in re.finditer(r"-?\d+(?:\.\d+)?", cleaned):
        try:
            numbers.append(float(match.group()))
        except ValueError:
            continue
    return numbers


def compare_answer(
    question: Dict[str, Any],
    answer: str,
    trace: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """确定性比对：主指标为证据召回（expected 出现在工具结果中），辅以文本比对。

    返回 {"passed", "evidence_covered", "text_matched", "numbers_matched"}。
    """
    expected_answer = str(question.get("expected_answer") or "")
    expected_entities = [
        str(e) for e in (question.get("expected_entities") or [])
    ]
    expected_relations = [
        str(r) for r in (question.get("expected_relations") or [])
    ]

    # 主指标：证据召回——expected_entities/relations 出现在工具返回结果中
    tool_blob = " ".join(
        str(item.get("result") or "") for item in trace
    )
    evidence_covered = bool(trace) and all(
        expected in tool_blob for expected in expected_entities + expected_relations
    ) if (expected_entities or expected_relations) else bool(trace)

    # 辅助：文本归一化包含比对
    norm_answer = _normalize_text(answer)
    norm_expected = _normalize_text(expected_answer)
    text_matched = bool(norm_expected) and norm_expected in norm_answer

    # 数值比对：期望与答案中的数字集合按容差比较
    numbers_matched = None
    expected_numbers = _extract_numbers(expected_answer)
    if expected_numbers:
        answer_numbers = _extract_numbers(answer)
        numbers_matched = len(answer_numbers) > 0 and all(
            any(abs(a - e) <= max(0.01, abs(e) * 0.001) for a in answer_numbers)
            for e in expected_numbers
        )

    passed = bool(
        (numbers_matched is True)
        or (text_matched and evidence_covered)
        or (text_matched and not (expected_entities or expected_relations))
    )
    return {
        "passed": passed,
        "evidence_covered": evidence_covered,
        "text_matched": text_matched,
        "numbers_matched": numbers_matched,
    }


def attribute_failure(
    question: Dict[str, Any],
    answer: str,
    trace: List[Dict[str, Any]],
    comparison: Dict[str, Any],
    error_text: str,
    ontology: Ontology,
) -> str:
    """失败归因：有序决策树，一条结果只归一个码（可复现）。

    E00 未配置 LLM / E01 API 错误 / E02 超时 / E04 无查询证据阶段 /
    E05 工具结果未覆盖期望 / E06 覆盖但答案缺失 / E07 数值不匹配 /
    E08 文本不匹配 / E09 问题集漂移（期望实体不存在）/ E10 轮次耗尽
    """
    if not answer and not trace and not error_text:
        return "E00"
    if error_text:
        if "超时" in error_text or "timeout" in error_text.lower():
            return "E02"
        return "E01"
    # 问题集漂移：期望实体在当前版本不存在（不计模型失败率）
    for expected in question.get("expected_entities") or []:
        expected = str(expected)
        if ":" in expected:
            type_name, pk = expected.split(":", 1)
            if type_name not in ontology.objects or pk not in ontology.objects.get(type_name, {}):
                return "E09"
        elif expected not in ontology.object_types:
            return "E09"
    if not trace:
        return "E04"
    if not comparison.get("evidence_covered"):
        return "E05"
    if not answer.strip():
        return "E06"
    if comparison.get("numbers_matched") is False:
        return "E07"
    if not comparison.get("text_matched"):
        return "E08"
    return "E10"


def summarize_results(run: Dict[str, Any]) -> Dict[str, Any]:
    """汇总测评指标：答案准确率 / 执行成功率 / 证据覆盖率。"""
    results = run.get("results") or []
    total = len(results)
    if total == 0:
        return {"total": 0, "accuracy": 0.0, "execution_rate": 0.0,
                "evidence_rate": 0.0}
    passed = sum(1 for r in results if r.get("passed"))
    executed = sum(1 for r in results if r.get("error") is None)
    evidenced = sum(1 for r in results if r.get("evidence_covered"))
    return {
        "total": total,
        "accuracy": round(passed / total, 4),
        "execution_rate": round(executed / total, 4),
        "evidence_rate": round(evidenced / total, 4),
    }


def list_eval_runs() -> List[Dict[str, Any]]:
    """列出全部测评运行（按 run_id 倒序）。"""
    _ensure_workspace()
    runs: List[Dict[str, Any]] = []
    for filename in os.listdir(EVAL_RUNS_DIR):
        if not filename.endswith(".json"):
            continue
        data = _read_json(os.path.join(EVAL_RUNS_DIR, filename))
        if not isinstance(data, dict):
            continue
        runs.append({
            "run_id": str(data.get("run_id") or filename[:-5]),
            "version_id": str(data.get("version_id") or ""),
            "status": str(data.get("status") or "completed"),
            "started_at": str(data.get("started_at") or ""),
            "config": data.get("config") or {},
            "metrics": data.get("metrics") or {},
            "result_count": len(data.get("results") or []),
        })
    runs.sort(key=lambda r: r["run_id"], reverse=True)
    return runs


def load_eval_run(run_id: str) -> Optional[Dict[str, Any]]:
    return _read_json(os.path.join(EVAL_RUNS_DIR, f"{run_id}.json"))


def save_eval_run(run: Dict[str, Any]) -> None:
    """保存测评运行（逐题追加时也整体落盘，支持断点续跑）。"""
    run["metrics"] = summarize_results(run)
    _atomic_write_json(
        os.path.join(EVAL_RUNS_DIR, f"{run['run_id']}.json"), run, compact=True
    )


# ---------------------------------------------------------------------
# Streamlit 主界面（st.navigation 多页 + 页面函数）
# ---------------------------------------------------------------------
st.title("iOnto")

# ---- 全局 session_state 初始化（延续 v2 key，避免破坏现有交互） ----
if "ontology_v2" not in st.session_state:
    st.session_state.ontology_v2 = None
if "raw_data_v2" not in st.session_state:
    st.session_state.raw_data_v2 = {}
if "messages_v2" not in st.session_state:
    st.session_state.messages_v2 = []
if "pk_config" not in st.session_state:
    st.session_state.pk_config = {}
if "manual_links_config" not in st.session_state:
    st.session_state.manual_links_config = []
if "restored_version_id" not in st.session_state:
    st.session_state.restored_version_id = None
if "design_spec_v2" not in st.session_state:
    st.session_state.design_spec_v2 = None
if "table_meta_v2" not in st.session_state:
    st.session_state.table_meta_v2 = {}
if "table_meta_fp_v2" not in st.session_state:
    st.session_state.table_meta_fp_v2 = ""
if "pg_column_kinds_v2" not in st.session_state:
    st.session_state.pg_column_kinds_v2 = {}
if "pg_table_metadata_v2" not in st.session_state:
    st.session_state.pg_table_metadata_v2 = {}
if "source_metadata_v2" not in st.session_state:
    st.session_state.source_metadata_v2 = load_source_metadata(SOURCE_METADATA_FILE)
if "design_next_id" not in st.session_state:
    st.session_state.design_next_id = 0

# ---- 刷新恢复：session 为空且 current.json 存在时自动重建本体 ----
if st.session_state.ontology_v2 is None:
    pointer = read_current_pointer()
    if pointer and pointer.get("version_id"):
        ontology_restored, restore_error = load_version(
            str(pointer["version_id"])
        )
        if ontology_restored is not None:
            st.session_state.ontology_v2 = ontology_restored
            st.session_state.restored_version_id = str(pointer["version_id"])
        elif restore_error:
            st.warning(f"自动恢复版本失败：{restore_error}")


# ---- 侧边栏：LLM 配置 + 问答模式（全局共享） ----
with st.sidebar:
    st.header("LLM 配置")
    saved_llm_config = load_llm_config()
    api_key = st.text_input(
        "API Key", value=saved_llm_config["api_key"], type="password"
    )
    base_url = st.text_input(
        "Base URL",
        value=saved_llm_config["base_url"],
        placeholder="https://api.openai.com/v1",
    )
    model_name = st.text_input(
        "模型名称", value=saved_llm_config["model_name"]
    )
    if st.button("保存 LLM 配置"):
        try:
            save_llm_config(api_key, base_url, model_name)
            st.success("LLM 配置已保存，下次启动自动加载。")
        except OSError as exc:
            st.error(f"保存失败：{exc}")

    st.divider()
    with st.expander("重置当前本体"):
        if st.button("确认重置"):
            st.session_state.ontology_v2 = None
            st.session_state.raw_data_v2 = {}
            st.session_state.messages_v2 = []
            st.session_state.pk_config = {}
            st.session_state.manual_links_config = []
            st.session_state.source_kinds_v2 = {}
            st.session_state.design_spec_v2 = None
            st.session_state.table_meta_v2 = {}
            st.session_state.table_meta_fp_v2 = ""
            st.session_state.pg_column_kinds_v2 = {}
            st.session_state.design_next_id = 0
            for state_key in (
                "v5_mapping_schema", "v5_mapping_source_fingerprint",
                "v5_mapping_source_changed", "v5_mapping_preview",
                "v5_mapping_last_run", "v5_mapping_last_release",
            ):
                st.session_state.pop(state_key, None)
            st.rerun()


# ---------------------------------------------------------------------
# 页面 1：Pipeline 总览
# ---------------------------------------------------------------------
def _v5_pipeline_stats() -> Dict[str, int]:
    """V5 侧 pipeline 统计（schema 版本数 / 映射运行数 / 发布数 / 实例数）。"""
    try:
        from ontology_domain.schema_autogen import legacy_ontology_id
        from ontology_domain.sqlite_repository import SQLiteOntologyRepository

        repository = SQLiteOntologyRepository()
        ontology_id = legacy_ontology_id()
        versions = repository.list_schema_versions(ontology_id)
        releases = repository.list_releases(ontology_id)
        runs = repository.list_mapping_runs(ontology_id, max([int(v["version"]) for v in versions] + [0]), limit=1) if versions else []
        instance_count = 0
        if runs:
            run = repository.load_mapping_run(runs[0]["run_id"])
            instance_count = len(run.get("instances") or {})
        return {
            "schema_versions": len(versions),
            "mapping_runs": len(runs),
            "releases": len(releases),
            "instances": instance_count,
        }
    except Exception:
        return {"schema_versions": 0, "mapping_runs": 0, "releases": 0, "instances": 0}


def render_overview() -> None:
    ontology = st.session_state.ontology_v2

    st.subheader("Pipeline 总览")

    v5_stats = _v5_pipeline_stats()

    # 七阶段状态流（含映射工作台与知识图谱工作台）
    stages = [
        ("数据源", bool(st.session_state.raw_data_v2) or ontology is not None),
        ("本体建模", ontology is not None),
        ("映射工作台", v5_stats["mapping_runs"] > 0),
        ("知识图谱工作台", v5_stats["instances"] > 0),
        ("智能问答", ontology is not None and bool(api_key)),
        ("问题测评", len(list_eval_runs()) > 0),
        ("版本管理", len(list_versions()) > 0 or v5_stats["releases"] > 0),
    ]
    cols = st.columns(len(stages))
    for col, (name, ready) in zip(cols, stages):
        col.metric(name, "就绪" if ready else "待完成")

    # 当前版本卡片 + dirty 检测
    pointer = read_current_pointer()
    if pointer and pointer.get("version_id"):
        st.subheader("当前版本")
        version_id = str(pointer["version_id"])
        dirty = False
        if ontology is not None:
            dirty = _ontology_hash(ontology) != pointer.get("ontology_hash")
        st.info(
            f"**{version_id}**"
            + ("　有未保存修改" if dirty else "")
        )
    if st.session_state.restored_version_id:
        st.success(
            f"已从版本 {st.session_state.restored_version_id} 自动恢复"
            "（刷新后自动重建）。"
        )
        st.session_state.restored_version_id = None

    # 本体统计
    if ontology is not None:
        st.subheader("本体统计")
        virtual_source = getattr(ontology, "virtual_source", None)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("实体类型", len(ontology.object_types))
        if virtual_source is not None:
            m2.metric("实体实例", "查询时实时")
            m3.metric("关系类型", len(ontology.link_types))
            m4.metric("关系实例", "查询时物化")
        else:
            m2.metric("实体实例", ontology.links.number_of_nodes())
            m3.metric("关系类型", len(ontology.link_types))
            m4.metric("关系实例", ontology.links.number_of_edges())

    # V5 Pipeline 统计（TBox 版本 / 映射运行 / 发布 / 实例）
    if v5_stats["schema_versions"] > 0:
        st.subheader("V5 Pipeline 统计")
        v1, v2, v3, v4 = st.columns(4)
        v1.metric("TBox 版本", v5_stats["schema_versions"])
        v2.metric("映射运行", v5_stats["mapping_runs"])
        v3.metric("发布版本", v5_stats["releases"])
        v4.metric("物化实例", v5_stats["instances"])

    # 最近一次测评指标
    runs = list_eval_runs()
    if runs:
        latest = runs[0]
        metrics = latest.get("metrics") or {}
        st.subheader("最近测评")
        e1, e2, e3, e4 = st.columns(4)
        e1.metric("运行", latest["run_id"])
        e2.metric(
            "答案准确率",
            f"{metrics.get('accuracy', 0):.0%}"
            if metrics.get("total") else "—",
        )
        e3.metric(
            "执行成功率",
            f"{metrics.get('execution_rate', 0):.0%}"
            if metrics.get("total") else "—",
        )
        e4.metric(
            "证据覆盖率",
            f"{metrics.get('evidence_rate', 0):.0%}"
            if metrics.get("total") else "—",
        )
    else:
        st.info("尚无测评运行。请到「问题测评」页创建问题集并运行测评。")


# ---------------------------------------------------------------------
# 页面 2：数据源
# ---------------------------------------------------------------------
def _build_ontology_from_raw(
    raw_data: Dict[str, pd.DataFrame],
    primary_keys: Optional[Dict[str, str]] = None,
    manual_links: Optional[List[Dict[str, Any]]] = None,
) -> "Ontology":
    """从原始表数据构建本体（自动推断主键 + 自动识别外键 + 可选手动关系）。"""
    if not raw_data:
        raise ValueError("没有可建模的数据表")

    # 过滤无列空表，避免主键推断失败
    cleaned: Dict[str, pd.DataFrame] = {}
    for name, df in raw_data.items():
        if df is None:
            continue
        if not isinstance(df, pd.DataFrame):
            continue
        if len(df.columns) == 0:
            continue
        cleaned[str(name)] = df

    if not cleaned:
        raise ValueError("所有数据表均无可用列，无法建模")

    pks: Dict[str, str] = dict(primary_keys or {})
    for table_name, df in cleaned.items():
        if table_name not in pks or pks[table_name] not in df.columns:
            pks[table_name] = AutoOntologyBuilder.infer_primary_key(df, table_name)

    builder = AutoOntologyBuilder()
    return builder.from_dataframes(cleaned, pks, manual_links or [])


def _dedupe_columns(df: pd.DataFrame, table_name: str) -> pd.DataFrame:
    """列名去重：strip 后重复的列依次加后缀 _2/_3…（pyarrow 序列化要求唯一列名）。

    pandas 读 CSV 时对完全重复的列名自动加 .1/.2 后缀，此处统一归一为 _2/_3。
    """
    df = df.copy()
    df = df.loc[:, [str(c).strip() != "" for c in df.columns]]
    stripped = [str(col).strip() for col in df.columns]
    seen: Dict[str, int] = {}
    new_names: List[str] = []
    for col in stripped:
        count = seen.get(col, 0) + 1
        seen[col] = count
        new_names.append(col if count == 1 else f"{col}_{count}")
    df.columns = new_names
    return df


def _commit_raw_data(
    preview_data: Dict[str, pd.DataFrame],
    auto_build: bool = True,
    source_kind: str = "file",
) -> Optional[str]:
    """将预览数据写入会话；默认自动生成本体。

    返回错误信息；成功返回 None。
    """
    preview_data = {
        str(name): _dedupe_columns(df, str(name))
        for name, df in (preview_data or {}).items()
        if isinstance(df, pd.DataFrame)
    }
    st.session_state.raw_data_v2 = preview_data or {}
    st.session_state.source_kinds_v2 = {str(name): source_kind for name in (preview_data or {})}
    st.session_state.pop("v5_mapping_preview", None)
    st.session_state.pop("v5_mapping_last_run", None)
    # 数据源变更后旧 schema 不再匹配，强制映射工作台重新初始化
    st.session_state.pop("v5_mapping_schema", None)
    st.session_state.pop("v5_mapping_source_fingerprint", None)
    st.session_state.pop("v5_mapping_source_changed", None)
    st.session_state.pop("v5_mapping_schema_source", None)
    st.session_state.messages_v2 = []
    st.session_state.manual_links_config = []
    st.session_state.pk_config = {}
    st.session_state.design_spec_v2 = None
    st.session_state.table_meta_v2 = {}
    st.session_state.table_meta_fp_v2 = ""
    if source_kind != "postgresql":
        st.session_state.pg_column_kinds_v2 = {}
        st.session_state.pg_table_metadata_v2 = {}

    # 自动提取表结构与元数据（数据源页可视化 + 可编辑保存）
    try:
        st.session_state.source_metadata_v2 = extract_source_metadata(
            st.session_state.raw_data_v2,
            st.session_state.source_kinds_v2,
            st.session_state.get("pg_column_kinds_v2") or {},
            st.session_state.get("pg_table_metadata_v2") or {},
        )
    except Exception:
        st.session_state.source_metadata_v2 = {}

    if not auto_build:
        st.session_state.ontology_v2 = None
        return None

    try:
        ontology = _build_ontology_from_raw(preview_data)
        st.session_state.ontology_v2 = ontology
        # 把推断出的主键写回配置，便于后续在建模页调整
        for type_name, info in ontology.object_types.items():
            st.session_state.pk_config[type_name] = info["primary_key"]
        _autogenerate_v5_schema(preview_data, source_kind)
        return None
    except Exception as exc:
        st.session_state.ontology_v2 = None
        return str(exc)


def _autogenerate_v5_schema(
    preview_data: Dict[str, pd.DataFrame], source_kind: str
) -> None:
    """从元数据自动生成 V5 Schema 并持久化（知识图谱工作台 TBox 数据源）。

    PG 路径用表/列注释 + FK 约束；文件路径用画像元数据 + 值集命中率。
    失败静默（建模页的 legacy 流程不受影响），结果缓存到 session。
    """
    try:
        from ontology_domain.schema_autogen import (
            AutogenColumn, AutogenForeignKey, AutogenTable,
            autogen_tables_from_table_metas, autogenerate_and_persist,
        )
        from ontology_domain.sqlite_repository import SQLiteOntologyRepository
        from ontology_modeling import extract_table_metas

        pg_metadata = st.session_state.get("pg_table_metadata_v2") or {}
        tables: Dict[str, AutogenTable] = {}
        if source_kind == "postgresql" and pg_metadata:
            for table_name, meta in pg_metadata.items():
                if table_name not in preview_data:
                    continue
                columns = [
                    AutogenColumn(
                        name=col_name,
                        kind=col_info.get("kind", "text"),
                        description=col_info.get("description", ""),
                        nullable=col_info.get("nullable", True),
                    )
                    for col_name, col_info in (meta.get("columns") or {}).items()
                ]
                foreign_keys = [
                    AutogenForeignKey(
                        source_table=table_name,
                        source_column=fk["source_column"],
                        target_table=fk["target_table"],
                        target_column=fk["target_column"],
                        rule="PG外键约束",
                        constraint_name=fk.get("constraint_name"),
                    )
                    for fk in (meta.get("foreign_keys") or [])
                    if fk.get("target_table") in preview_data
                ]
                tables[table_name] = AutogenTable(
                    table=table_name,
                    columns=columns,
                    description=meta.get("description", ""),
                    primary_key=meta.get("primary_key"),
                    foreign_keys=foreign_keys,
                )
        else:
            metas = extract_table_metas(
                preview_data,
                st.session_state.get("source_kinds_v2") or {},
                st.session_state.get("pg_column_kinds_v2") or {},
            )
            tables = autogen_tables_from_table_metas(metas)

        if not tables:
            return
        repository = SQLiteOntologyRepository()
        schema = autogenerate_and_persist(tables, repository)
        st.session_state.v5_autogen_schema = schema
    except Exception:
        # 自动生成是增强路径，不阻断主流程。
        st.session_state.pop("v5_autogen_schema", None)


def _autogenerate_v5_schema_from_ontology(ontology: "Ontology") -> None:
    """建模页重建本体后同步刷新 V5 autogen schema（TBox 联动）。

    从 legacy Ontology 的 object_types/link_types 直接转换（含设计页的
    类型改名、列子集、手动关系），保证知识图谱工作台 TBox 与建模结果
    一致；主键/描述取自 legacy 结构。
    """
    try:
        from ontology_domain.schema_autogen import (
            AutogenColumn, AutogenForeignKey, AutogenTable,
            autogenerate_and_persist,
        )
        from ontology_domain.sqlite_repository import SQLiteOntologyRepository

        tables: Dict[str, AutogenTable] = {}
        for type_name, info in ontology.object_types.items():
            prop_names = list(info.get("properties") or [])
            pk = info.get("primary_key")
            if pk and pk not in prop_names:
                prop_names.insert(0, pk)
            columns = [AutogenColumn(name=str(p)) for p in prop_names]
            tables[type_name] = AutogenTable(
                table=type_name,
                columns=columns,
                description=str(info.get("description") or ""),
                primary_key=pk,
            )
        for link_name, link_info in ontology.link_types.items():
            source = link_info.get("source")
            target = link_info.get("target")
            if source not in tables or target not in tables:
                continue
            tables[source].foreign_keys.append(AutogenForeignKey(
                source_table=source,
                source_column=str(link_info.get("source_property") or ""),
                target_table=target,
                target_column=str(link_info.get("target_property") or ""),
                rule="建模关系",
            ))
        if not tables:
            return
        repository = SQLiteOntologyRepository()
        schema = autogenerate_and_persist(tables, repository)
        st.session_state.v5_autogen_schema = schema
        # 建模重建后 TBox 已变，映射工作台的旧 schema 失效
        st.session_state.pop("v5_mapping_schema", None)
        st.session_state.pop("v5_mapping_source_fingerprint", None)
        st.session_state.pop("v5_mapping_source_changed", None)
        st.session_state.pop("v5_mapping_schema_source", None)
    except Exception:
        st.session_state.pop("v5_autogen_schema", None)


def render_data_source() -> None:
    st.subheader("数据源")

    tab_file, tab_pg = st.tabs(["文件上传", "PostgreSQL"])

    # ---- 文件上传 ----
    with tab_file:
        uploaded_files = st.file_uploader(
            "支持 CSV / Excel，可多选",
            type=["csv", "xlsx", "xls"],
            accept_multiple_files=True,
        )

        if uploaded_files:
            with st.expander("已上传文件预览", expanded=True):
                preview_data: Dict[str, pd.DataFrame] = {}
                load_errors = []
                for file in uploaded_files:
                    table_name = os.path.splitext(file.name)[0]
                    try:
                        preview_data[table_name] = read_uploaded_file(file)
                        st.write(
                            f"**{file.name}**：{len(preview_data[table_name])} 行 × "
                            f"{len(preview_data[table_name].columns)} 列"
                        )
                        st.dataframe(
                            preview_data[table_name].head(5),
                            use_container_width=True,
                        )
                    except Exception as exc:
                        load_errors.append(f"{file.name}：{exc}")

                if load_errors:
                    for error in load_errors:
                        st.error(error)

                if st.button(
                    "读取文件并自动生成本体",
                    type="primary",
                    key="ds_commit_files",
                ):
                    err = _commit_raw_data(preview_data, auto_build=True)
                    if err:
                        st.error(f"自动建模失败：{err}")
                    else:
                        st.success("已加载数据并自动生成本体。")
                        st.rerun()

    # ---- PostgreSQL ----
    with tab_pg:
        dep_error = _pg_dependency_error()
        if dep_error:
            st.warning(dep_error)
        else:
            st.markdown("**连接参数**")
            pg_cfg = st.session_state.setdefault(
                "pg_config",
                {
                    "host": "localhost",
                    "port": 5432,
                    "database": "",
                    "user": "",
                    "password": "",
                    "schema": "public",
                },
            )
            c1, c2, c3 = st.columns(3)
            with c1:
                pg_host = st.text_input(
                    "Host", value=str(pg_cfg.get("host") or "localhost"),
                    key="pg_host",
                )
                pg_user = st.text_input(
                    "用户名", value=str(pg_cfg.get("user") or ""),
                    key="pg_user",
                )
            with c2:
                pg_port = st.number_input(
                    "Port", min_value=1, max_value=65535,
                    value=int(pg_cfg.get("port") or 5432), step=1,
                    key="pg_port",
                )
                pg_password = st.text_input(
                    "密码", value=str(pg_cfg.get("password") or ""),
                    type="password", key="pg_password",
                )
            with c3:
                pg_database = st.text_input(
                    "数据库", value=str(pg_cfg.get("database") or ""),
                    key="pg_database",
                )
                pg_schema = st.text_input(
                    "Schema",
                    value=str(pg_cfg.get("schema") or "public"),
                    key="pg_schema",
                    help="默认为 public；连接成功后也可从下拉列表切换。",
                )

            st.session_state.pg_config = {
                "host": pg_host,
                "port": int(pg_port),
                "database": pg_database,
                "user": pg_user,
                "password": pg_password,
                "schema": pg_schema,
            }

            btn_c1, btn_c2, _ = st.columns([1, 1, 2])
            with btn_c1:
                test_clicked = st.button("测试连接", key="pg_test_conn")
            with btn_c2:
                list_clicked = st.button(
                    "加载表列表", type="primary", key="pg_list_tables"
                )

            if test_clicked or list_clicked:
                try:
                    engine = build_pg_engine(
                        host=pg_host,
                        port=int(pg_port),
                        database=pg_database,
                        user=pg_user,
                        password=pg_password,
                    )
                    version = test_pg_connection(engine)
                    st.session_state.pg_engine_ok = True
                    st.session_state.pg_last_error = None
                    if test_clicked:
                        st.success(f"连接成功。{version[:120]}")
                    if list_clicked:
                        schemas = list_pg_schemas(engine)
                        st.session_state.pg_schemas = schemas
                        active_schema = (
                            pg_schema if pg_schema in schemas
                            else (schemas[0] if schemas else "public")
                        )
                        tables = list_pg_tables(engine, active_schema)
                        st.session_state.pg_tables = tables
                        st.session_state.pg_active_schema = active_schema
                        st.success(
                            f"Schema `{active_schema}` 下共 {len(tables)} 张基表。"
                        )
                except Exception as exc:
                    st.session_state.pg_engine_ok = False
                    st.session_state.pg_last_error = str(exc)
                    st.session_state.pg_tables = []
                    st.error(f"连接或查询失败：{exc}")

            tables_meta: List[Dict[str, Any]] = list(
                st.session_state.get("pg_tables") or []
            )
            schemas_cached: List[str] = list(
                st.session_state.get("pg_schemas") or []
            )
            if tables_meta or schemas_cached:
                st.markdown("**选择数据表**")
                if schemas_cached:
                    default_schema = st.session_state.get(
                        "pg_active_schema", pg_schema
                    )
                    schema_index = (
                        schemas_cached.index(default_schema)
                        if default_schema in schemas_cached
                        else 0
                    )
                    selected_schema = st.selectbox(
                        "Schema",
                        schemas_cached,
                        index=schema_index,
                        key="pg_schema_select",
                    )
                    if selected_schema != st.session_state.get("pg_active_schema"):
                        try:
                            engine = build_pg_engine(
                                host=pg_host,
                                port=int(pg_port),
                                database=pg_database,
                                user=pg_user,
                                password=pg_password,
                            )
                            tables_meta = list_pg_tables(engine, selected_schema)
                            st.session_state.pg_tables = tables_meta
                            st.session_state.pg_active_schema = selected_schema
                            st.session_state.pg_config["schema"] = selected_schema
                        except Exception as exc:
                            st.error(f"切换 Schema 失败：{exc}")
                            tables_meta = []

                table_names = [t["table"] for t in tables_meta]
                if table_names:
                    st.dataframe(
                        pd.DataFrame(tables_meta).rename(
                            columns={
                                "table": "表名",
                                "approx_rows": "约行数 (pg_stat)",
                            }
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )
                    selected_tables = st.multiselect(
                        "要导入的表（将作为实体类型）",
                        options=table_names,
                        default=[],
                        key="pg_selected_tables",
                        help="可多选；表名将作为本体中的 Object Type 名称。",
                    )
                    row_limit = st.number_input(
                        "每表最大行数（0 = 全量）",
                        min_value=0,
                        max_value=5_000_000,
                        value=50_000,
                        step=1000,
                        key="pg_row_limit",
                        help=(
                            "大数据表建议先限行验证建模；确认后再全量导入。"
                            "全量导入可能占用较多内存。"
                        ),
                    )

                    c_load, c_virtual = st.columns(2)
                    with c_load:
                        load_clicked = st.button(
                            "加载选中表并自动生成本体",
                            type="primary",
                            key="pg_load_tables",
                        )
                    with c_virtual:
                        virtual_clicked = st.button(
                            "注册为虚拟数据源",
                            key="pg_register_virtual",
                        )
                    if load_clicked and selected_tables:
                        try:
                            with st.spinner(
                                f"正在从 PostgreSQL 加载 {len(selected_tables)} 张表并建模…"
                            ):
                                engine = build_pg_engine(
                                    host=pg_host,
                                    port=int(pg_port),
                                    database=pg_database,
                                    user=pg_user,
                                    password=pg_password,
                                )
                                active_schema = st.session_state.get(
                                    "pg_active_schema", pg_schema
                                )
                                limit = (
                                    int(row_limit) if int(row_limit) > 0 else None
                                )
                                preview_data = load_pg_tables(
                                    engine,
                                    schema=str(active_schema),
                                    table_names=selected_tables,
                                    row_limit=limit,
                                )
                                try:
                                    st.session_state.pg_column_kinds_v2 = list_pg_columns(
                                        engine, str(active_schema), selected_tables
                                    )
                                except Exception:
                                    st.session_state.pg_column_kinds_v2 = {}
                                try:
                                    st.session_state.pg_table_metadata_v2 = list_pg_table_metadata(
                                        engine, str(active_schema), selected_tables
                                    )
                                except Exception:
                                    st.session_state.pg_table_metadata_v2 = {}
                            if not preview_data:
                                st.warning("未加载到任何数据，请检查表选择。")
                            else:
                                with st.expander("加载结果预览", expanded=True):
                                    for name, df in preview_data.items():
                                        st.write(
                                            f"**{name}**：{len(df)} 行 × "
                                            f"{len(df.columns)} 列"
                                        )
                                        st.dataframe(
                                            df.head(5),
                                            use_container_width=True,
                                        )
                                err = _commit_raw_data(
                                    preview_data, auto_build=True, source_kind="postgresql"
                                )
                                if err:
                                    st.error(f"数据已加载，但自动建模失败：{err}")
                                    st.info(
                                        "请到「本体建模」页手动配置主键后重新生成。"
                                    )
                                else:
                                    ont = st.session_state.ontology_v2
                                    st.success(
                                        f"已加载 {len(preview_data)} 张表并自动生成本体："
                                        f"{len(ont.object_types)} 个类型 · "
                                        f"{ont.links.number_of_nodes()} 个实例 · "
                                        f"{ont.links.number_of_edges()} 条关系。"
                                        "请到「本体建模」查看详情。"
                                    )
                                st.rerun()
                        except Exception as exc:
                            st.error(f"加载表失败：{exc}")

                    if virtual_clicked and selected_tables:
                        try:
                            with st.spinner("正在注册虚拟数据源并校验源可达性…"):
                                active_schema = st.session_state.get(
                                    "pg_active_schema", pg_schema
                                )
                                adapter, err = _register_virtual_source(
                                    host=pg_host, port=int(pg_port),
                                    database=pg_database, user=pg_user,
                                    password=pg_password, schema=str(active_schema),
                                    tables=selected_tables,
                                )
                            if err or adapter is None:
                                st.error(f"虚拟数据源注册失败：{err}")
                            else:
                                st.session_state.ontology_v2 = adapter
                                st.session_state.raw_data_v2 = {}
                                st.session_state.source_kinds_v2 = {}
                                st.session_state.messages_v2 = []
                                st.session_state.v5_mapping_schema = None
                                st.session_state.pop("v5_mapping_preview", None)
                                st.session_state.pop("v5_mapping_last_run", None)
                                st.success(
                                    f"虚拟模式已启用（{adapter.source.source_id} · "
                                    f"{len(adapter.object_types)} 个类型 · "
                                    f"{len(adapter.link_types)} 种关系）。"
                                    "问答将实时查询源，源数据刷新后无需重新装载。"
                                )
                                st.rerun()
                        except Exception as exc:
                            st.error(f"虚拟数据源注册失败：{exc}")

                else:
                    st.info("当前 Schema 下没有基表。")

    # ---- 表结构与元数据：可视化 + 编辑 + 保存 ----
    _render_source_metadata_panel()

    if st.session_state.ontology_v2 is not None:
        ont = st.session_state.ontology_v2
        st.success(
            f"当前本体已就绪：{len(ont.object_types)} 个实体类型 · "
            f"{ont.links.number_of_nodes()} 个实例 · "
            f"{len(ont.link_types)} 种关系 · "
            f"{ont.links.number_of_edges()} 条关系边。"
        )
    elif st.session_state.raw_data_v2:
        st.warning(
            f"已读取 {len(st.session_state.raw_data_v2)} 个数据表，"
            "但尚未生成有效本体。请到「本体建模」配置主键后重新生成。"
        )


def _render_source_metadata_panel() -> None:
    """数据源页的表结构/元数据面板：提取结果可视化 + 编辑保存。"""
    metadata = st.session_state.get("source_metadata_v2") or {}
    if not metadata:
        return

    st.divider()
    st.subheader("表结构与元数据")
    st.caption(
        "自动提取的列类型、空值、唯一性、样本值与 PG 注释/主键/外键；"
        "可编辑表描述、列描述并确认主键，保存后供建模使用。"
    )

    tab_overview, tab_edit = st.tabs(["结构总览", "元数据编辑"])

    with tab_overview:
        rows = metadata_to_rows(metadata)
        st.dataframe(
            pd.DataFrame(rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "样本值": st.column_config.TextColumn(width="medium"),
                "列描述": st.column_config.TextColumn(width="medium"),
            },
        )

        fk_rows = []
        for table, meta in metadata.items():
            for fk in meta.get("foreign_keys") or []:
                fk_rows.append({
                    "表": table,
                    "列": fk["source_column"],
                    "引用表": fk["target_table"],
                    "引用列": fk["target_column"],
                })
        if fk_rows:
            st.markdown("**外键关系（PG 约束）**")
            st.dataframe(
                pd.DataFrame(fk_rows),
                use_container_width=True,
                hide_index=True,
            )

        pk_rows = [{
            "表": table,
            "主键": meta.get("primary_key") or "—",
            "来源": {
                "pg_constraint": "PG 约束",
                "inferred": "自动推断",
                "manual": "人工确认",
            }.get(meta.get("primary_key_source"), "—"),
            "行数": meta.get("row_count", 0),
            "表描述": meta.get("description") or "",
        } for table, meta in metadata.items()]
        st.markdown("**主键与表描述**")
        st.dataframe(
            pd.DataFrame(pk_rows),
            use_container_width=True,
            hide_index=True,
        )

    with tab_edit:
        edits: Dict[str, Dict[str, Any]] = {}
        for table, meta in metadata.items():
            with st.expander(
                f"**{table}**（{meta.get('row_count', 0)} 行 · "
                f"{len(meta.get('columns') or [])} 列）"
            ):
                col_desc, col_pk = st.columns([3, 1])
                with col_desc:
                    table_desc = st.text_input(
                        "表描述",
                        value=str(meta.get("description") or ""),
                        key=f"smeta_desc_{table}",
                    )
                with col_pk:
                    col_names = [c["name"] for c in (meta.get("columns") or [])]
                    current_pk = str(meta.get("primary_key") or "")
                    pk_index = (
                        col_names.index(current_pk)
                        if current_pk in col_names else 0
                    )
                    table_pk = st.selectbox(
                        "主键",
                        options=col_names or ["（无列）"],
                        index=pk_index if col_names else 0,
                        key=f"smeta_pk_{table}",
                    )
                edits[table] = {
                    "description": table_desc,
                    "primary_key": table_pk if col_names else "",
                    "columns": [],
                }

                # 列结构直接编辑：列名 / 类型 / 描述（data_editor）
                col_rows = [{
                    "列名": c["name"],
                    "类型": c["kind"],
                    "列描述": str(c.get("description") or ""),
                    "_old_name": c["name"],
                } for c in (meta.get("columns") or [])]
                if col_rows:
                    edited = st.data_editor(
                        pd.DataFrame(col_rows),
                        use_container_width=True,
                        hide_index=True,
                        num_rows="fixed",
                        key=f"smeta_editor_{table}",
                        column_config={
                            "列名": st.column_config.TextColumn(
                                width="medium", required=True,
                                help="重命名列（保存后同步主键/外键引用与数据列名）",
                            ),
                            "类型": st.column_config.SelectboxColumn(
                                width="small",
                                options=[
                                    "text", "integer", "float",
                                    "boolean", "date", "other",
                                ],
                                help="列数据类型",
                            ),
                            "列描述": st.column_config.TextColumn(width="large"),
                            "_old_name": None,
                        },
                        disabled=["_old_name"],
                    )
                    edits[table]["columns"] = [
                        {
                            "name": str(r["列名"]).strip(),
                            "kind": str(r["类型"]),
                            "description": str(r["列描述"] or ""),
                            "_old_name": str(r["_old_name"]),
                        }
                        for _, r in edited.iterrows()
                    ]

                    # 只读统计参考
                    stats_rows = [{
                        "列": c["name"],
                        "空值": c.get("null_count", 0),
                        "去重": c.get("distinct_count", 0),
                        "样本": ", ".join(
                            str(v) for v in (c.get("sample_values") or [])[:2]
                        ),
                    } for c in (meta.get("columns") or [])]
                    with st.expander("列统计（只读）", expanded=False):
                        st.dataframe(
                            pd.DataFrame(stats_rows),
                            use_container_width=True,
                            hide_index=True,
                        )

        if st.button("保存元数据", type="primary", key="smeta_save"):
            try:
                merged = merge_metadata_edits(metadata, edits)
                save_source_metadata(SOURCE_METADATA_FILE, merged)
                st.session_state.source_metadata_v2 = merged
                # 列名编辑同步到会话数据（建模/映射用新列名）
                if st.session_state.get("raw_data_v2"):
                    st.session_state.raw_data_v2 = rename_columns_in_data(
                        st.session_state.raw_data_v2, merged
                    )
                    # 列名变了，表元数据缓存失效
                    st.session_state.table_meta_v2 = {}
                    st.session_state.table_meta_fp_v2 = ""
                # 主键确认结果同步到建模配置
                for table, meta in merged.items():
                    if meta.get("primary_key"):
                        st.session_state.pk_config[table] = meta["primary_key"]
                st.success("元数据已保存到 ontology_workspace/source_metadata.json。")
            except Exception as exc:
                st.error(f"保存失败：{exc}")


# ---------------------------------------------------------------------
# 页面 3：本体建模（建模配置 + 生成后的 7 个子 tab）
# ---------------------------------------------------------------------
def _ensure_table_metas(raw_data: Dict[str, pd.DataFrame]) -> Dict[str, Any]:
    """提取并缓存表元数据（fingerprint 变更才重算）。"""
    from ontology_domain.mapping_workbench import source_fingerprint

    fingerprint = source_fingerprint(raw_data, st.session_state.get("source_kinds_v2") or {})
    if (
        st.session_state.table_meta_v2
        and st.session_state.table_meta_fp_v2 == fingerprint
    ):
        return st.session_state.table_meta_v2
    metas = extract_table_metas(
        raw_data,
        st.session_state.get("source_kinds_v2") or {},
        st.session_state.get("pg_column_kinds_v2") or {},
    )
    st.session_state.table_meta_v2 = metas
    st.session_state.table_meta_fp_v2 = fingerprint
    return metas


def _ensure_design_spec(raw_data: Dict[str, pd.DataFrame]) -> OntologyDesignSpec:
    """获取或推导设计规格；无 spec 时从当前本体或元数据初始化。"""
    spec = st.session_state.design_spec_v2
    if spec is not None and (spec.types or spec.links):
        return spec
    ontology = st.session_state.ontology_v2
    if ontology is not None:
        spec = spec_from_ontology(ontology)
    else:
        metas = _ensure_table_metas(raw_data)
        types = []
        next_id = st.session_state.design_next_id
        for table, meta in metas.items():
            pk = meta.primary_key_candidates[0].column if meta.primary_key_candidates else ""
            if not pk:
                continue
            types.append(TypeDesign(
                id=f"t{next_id}", name=table, source_table=table,
                primary_key=pk, properties=[c.name for c in meta.columns],
                description=f"来自数据源：{table}"))
            next_id += 1
        spec = OntologyDesignSpec(types=types)
        st.session_state.design_next_id = next_id
    # 推导出的 id 可能与已有 widget key 冲突，统一重排保证唯一
    _renumber_spec_ids(spec)
    st.session_state.design_spec_v2 = spec
    return spec


def _renumber_spec_ids(spec: OntologyDesignSpec) -> None:
    """按当前顺序重排 type/link id，避免与既有 widget key 撞车。"""
    next_id = st.session_state.design_next_id
    for design in spec.types:
        design.id = f"t{next_id}"
        next_id += 1
    for link in spec.links:
        link.id = f"l{next_id}"
        next_id += 1
    st.session_state.design_next_id = next_id


def _render_metadata_panel(raw_data: Dict[str, pd.DataFrame]) -> None:
    """数据表元数据：表级摘要 + 选表列证据表。"""
    metas = _ensure_table_metas(raw_data)
    if not metas:
        st.warning("没有可提取元数据的数据表。")
        return

    st.markdown("**数据表元数据**")
    summary_rows = []
    for table, meta in metas.items():
        pk_text = "、".join(c.column for c in meta.primary_key_candidates[:3]) or "无候选"
        summary_rows.append({
            "表名": table,
            "来源": "PostgreSQL" if meta.source_kind == "postgresql" else "文件",
            "行数": meta.row_count,
            "列数": len(meta.columns),
            "主键候选": pk_text,
            "外键候选数": len(meta.fk_candidates),
        })
    st.dataframe(pd.DataFrame(summary_rows), use_container_width=True, hide_index=True)

    selected_table = st.selectbox(
        "查看表的列详情",
        list(metas.keys()),
        key="design_meta_table",
    )
    meta = metas.get(selected_table)
    if meta is not None:
        col_rows = [{
            "列": c.name,
            "类型": c.kind,
            "唯一": "是" if c.unique else "否",
            "非空": "是" if c.non_null else "否",
            "空值数": c.null_count,
            "样本值": "、".join(str(v) for v in c.sample_values),
        } for c in meta.columns]
        st.dataframe(pd.DataFrame(col_rows), use_container_width=True, hide_index=True)


def _render_type_designs(
    spec: OntologyDesignSpec,
    raw_data: Dict[str, pd.DataFrame],
    metas: Dict[str, Any],
) -> None:
    """业务对象设计：每条 TypeDesign 一个 expander。

    支持多表组合（join_tables 按主键合并属性）与属性级编辑
    （改名/换源列/自定义属性），参考 OntoSphere T-Box authoring。
    """
    st.markdown("**业务对象**")
    table_names = list(raw_data.keys())
    if not table_names:
        st.info("请先在「数据源」页加载数据。")
        return

    to_remove = None
    for design in spec.types:
        meta = metas.get(design.source_table)
        pk_help = "\n".join(
            f"{c.column}（{c.reason}）" for c in (meta.primary_key_candidates if meta else [])
        ) or "无自动候选"
        join_note = f" + {len(design.join_tables)} 表组合" if design.join_tables else ""
        header = (
            f"{design.name or '(未命名)'} · 源 {design.source_table}{join_note} · "
            f"主键 {design.primary_key or '未选'} · {len(design.properties)} 属性"
        )
        with st.expander(header):
            c1, c2 = st.columns(2)
            with c1:
                source_table = st.selectbox(
                    "源数据表", table_names,
                    index=table_names.index(design.source_table)
                    if design.source_table in table_names else 0,
                    key=f"design_src_{design.id}",
                )
                design.source_table = source_table
                meta = metas.get(source_table)
                columns = [c.name for c in meta.columns] if meta else []
                design.name = st.text_input(
                    "类型名称", value=design.name,
                    key=f"design_name_{design.id}",
                ).strip()
            with c2:
                pk_options = columns
                pk_index = (
                    pk_options.index(design.primary_key)
                    if design.primary_key in pk_options else 0
                )
                design.primary_key = st.selectbox(
                    "主键", pk_options, index=pk_index,
                    key=f"design_pk_{design.id}",
                    help=pk_help,
                )
                design.description = st.text_input(
                    "描述", value=design.description,
                    key=f"design_desc_{design.id}",
                )

            # ---- 多表组合：按主键 join 合并属性 ----
            other_tables = [t for t in table_names if t != design.source_table]
            join_default = [t for t in design.join_tables if t in other_tables]
            design.join_tables = st.multiselect(
                "组合表（按主键合并属性）",
                other_tables, default=join_default,
                key=f"design_joins_{design.id}",
                help="选中后，组合表中主键相同的行会把额外列合并进该业务对象",
            )
            all_columns: List[str] = list(columns)
            for jt in design.join_tables:
                jt_meta = metas.get(jt)
                if jt_meta:
                    for c in jt_meta.columns:
                        if c.name not in all_columns:
                            all_columns.append(c.name)

            # ---- 属性编辑：列子集 + 属性级改名/自定义 ----
            kind_map: Dict[str, str] = {}
            for tb in [design.source_table] + design.join_tables:
                tb_meta = metas.get(tb)
                if tb_meta:
                    for c in tb_meta.columns:
                        kind_map.setdefault(c.name, c.kind)
            default_props = [p for p in design.properties if p in all_columns]
            design.properties = st.multiselect(
                "属性（列子集）",
                all_columns,
                default=default_props,
                key=f"design_props_{design.id}",
                format_func=lambda col, km=kind_map: f"{col} · {km.get(col, '?')}",
            )

            # 属性级设计：从 properties 推导可编辑行
            if design.property_designs:
                existing = {p.name: p for p in design.property_designs}
                design.property_designs = [
                    existing.get(p, PropertyDesign(name=p, source_column=p,
                                                   source_table=design.source_table))
                    for p in design.properties
                ]
            with st.expander("属性编辑（改名 / 自定义属性）", expanded=False):
                _render_property_designs(design, all_columns)

            if design.source_table in raw_data:
                preview_cols: List[str] = []
                for c in [design.primary_key] + design.properties:
                    if c and c in raw_data[design.source_table].columns and c not in preview_cols:
                        preview_cols.append(c)
                preview_df = raw_data[design.source_table]
                if preview_cols:
                    st.dataframe(
                        preview_df[preview_cols].head(5),
                        use_container_width=True, hide_index=True,
                    )
            if st.button("删除该业务对象", key=f"design_del_{design.id}"):
                to_remove = design.id

    if to_remove is not None:
        spec.types = [t for t in spec.types if t.id != to_remove]
        st.rerun()

    add_c1, _ = st.columns([1, 2])
    with add_c1:
        new_table = st.selectbox("从表添加", table_names, key="design_add_table")
        if st.button("添加业务对象", key="design_add_type"):
            meta = metas.get(new_table)
            pk = meta.primary_key_candidates[0].column if meta and meta.primary_key_candidates else ""
            next_id = st.session_state.design_next_id
            st.session_state.design_next_id = next_id + 1
            spec.types.append(TypeDesign(
                id=f"t{next_id}", name=new_table, source_table=new_table,
                primary_key=pk,
                properties=[c.name for c in meta.columns] if meta else [],
                description=f"来自数据源：{new_table}",
            ))
            st.rerun()


def _render_property_designs(design: TypeDesign, all_columns: List[str]) -> None:
    """属性级编辑表：每行 = 本体属性名 + 源列（可空 = 自定义属性）。"""
    if not design.property_designs:
        st.caption("先在上方「属性（列子集）」选择列，再在此逐属性改名或改为自定义。")
        return
    col_options = ["（自定义，无源列）"] + all_columns
    to_remove_prop = None
    for i, prop in enumerate(design.property_designs):
        pc1, pc2, pc3 = st.columns([2, 2, 1])
        with pc1:
            prop.name = st.text_input(
                "属性名", value=prop.name,
                key=f"pd_name_{design.id}_{i}",
            ).strip()
        with pc2:
            current = prop.source_column if prop.source_column in col_options else "（自定义，无源列）"
            selected = st.selectbox(
                "源列", col_options,
                index=col_options.index(current) if current in col_options else 0,
                key=f"pd_col_{design.id}_{i}",
            )
            prop.source_column = "" if selected == "（自定义，无源列）" else selected
        with pc3:
            if st.button("删", key=f"pd_del_{design.id}_{i}"):
                to_remove_prop = i
    if to_remove_prop is not None:
        removed = design.property_designs.pop(to_remove_prop)
        if removed.name in design.properties:
            design.properties.remove(removed.name)
        st.rerun()


def _render_fk_candidates(
    spec: OntologyDesignSpec,
    raw_data: Dict[str, pd.DataFrame],
    metas: Dict[str, Any],
) -> None:
    """外键候选面板：自动检测结果 + 采纳为关系定义。"""
    all_candidates = []
    for meta in metas.values():
        all_candidates.extend(meta.fk_candidates)
    if not all_candidates:
        return

    with st.expander(f"外键候选（自动检测 {len(all_candidates)} 条）"):
        rows = [{
            "源表.列": f"{c.source_table}.{c.source_column}",
            "目标表.主键": f"{c.target_table}.{c.target_column}",
            "规则": c.rule,
            "匹配数": c.match_count if c.match_count is not None else "—",
        } for c in all_candidates]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

        type_by_table = {t.source_table: t.name for t in spec.types}
        labels = []
        usable = []
        for c in all_candidates:
            source_type = type_by_table.get(c.source_table)
            target_type = type_by_table.get(c.target_table)
            if not source_type or not target_type:
                continue
            labels.append(
                f"{source_type}.{c.source_column} → {target_type}.{c.target_column}"
                f"（匹配 {c.match_count}）"
            )
            usable.append((c, source_type, target_type))
        if not usable:
            st.info("先在上方定义对应源表/目标表的业务对象，才能采纳外键候选。")
            return
        selected = st.multiselect("选择要采纳的候选", labels, key="design_fk_select")
        if st.button("采纳所选为关系定义", key="design_fk_adopt"):
            adopted = 0
            for label in selected:
                index = labels.index(label)
                cand, source_type, target_type = usable[index]
                if any(l.name == f"{source_type}_to_{target_type}" for l in spec.links):
                    continue
                next_id = st.session_state.design_next_id
                st.session_state.design_next_id = next_id + 1
                spec.links.append(LinkDesign(
                    id=f"l{next_id}",
                    name=f"{source_type}_to_{target_type}",
                    source_type=source_type,
                    source_property=cand.source_column,
                    target_type=target_type,
                    target_property=cand.target_column,
                    description=f"采纳外键候选：{c.rule}",
                ))
                adopted += 1
            if adopted:
                st.success(f"已采纳 {adopted} 条候选为关系定义。")
                st.rerun()
            else:
                st.info("所选候选均已存在对应关系。")


def _render_link_designs(
    spec: OntologyDesignSpec,
    raw_data: Dict[str, pd.DataFrame],
) -> None:
    """关系设计：每条 LinkDesign 一个 expander。"""
    st.markdown("**关系**")
    type_names = [t.name for t in spec.types]
    if not type_names:
        st.info("先定义业务对象，再配置关系。")
        return
    table_for_type = {t.name: t.source_table for t in spec.types}

    to_remove = None
    for link in spec.links:
        header = (
            f"{link.name or '(未命名)'}：{link.source_type}.{link.source_property}"
            f" → {link.target_type}.{link.target_property}"
        )
        with st.expander(header):
            c1, c2 = st.columns(2)
            with c1:
                link.name = st.text_input(
                    "关系名称", value=link.name,
                    key=f"link_name_{link.id}",
                ).strip()
                src_index = (
                    type_names.index(link.source_type)
                    if link.source_type in type_names else 0
                )
                link.source_type = st.selectbox(
                    "源类型", type_names, index=src_index,
                    key=f"link_src_{link.id}",
                )
                source_columns = [
                    str(c) for c in raw_data.get(
                        table_for_type.get(link.source_type, ""), pd.DataFrame()
                    ).columns
                ]
                src_col_index = (
                    source_columns.index(link.source_property)
                    if link.source_property in source_columns else 0
                )
                link.source_property = st.selectbox(
                    "源关联列", source_columns, index=src_col_index,
                    key=f"link_src_col_{link.id}",
                )
            with c2:
                tgt_index = (
                    type_names.index(link.target_type)
                    if link.target_type in type_names else 0
                )
                link.target_type = st.selectbox(
                    "目标类型", type_names, index=tgt_index,
                    key=f"link_tgt_{link.id}",
                )
                target_design = next(
                    (t for t in spec.types if t.name == link.target_type), None)
                target_columns = [
                    str(c) for c in raw_data.get(
                        target_design.source_table if target_design else "",
                        pd.DataFrame(),
                    ).columns
                ]
                default_target = link.target_property or (
                    target_design.primary_key if target_design else ""
                )
                tgt_col_index = (
                    target_columns.index(default_target)
                    if default_target in target_columns else 0
                )
                link.target_property = st.selectbox(
                    "目标关联列", target_columns, index=tgt_col_index,
                    key=f"link_tgt_col_{link.id}",
                )
                link.description = st.text_input(
                    "描述", value=link.description,
                    key=f"link_desc_{link.id}",
                )
            if st.button("删除该关系", key=f"link_del_{link.id}"):
                to_remove = link.id

    if to_remove is not None:
        spec.links = [l for l in spec.links if l.id != to_remove]
        st.rerun()

    if st.button("添加关系", key="design_add_link"):
        next_id = st.session_state.design_next_id
        st.session_state.design_next_id = next_id + 1
        first_type = type_names[0]
        second_type = type_names[-1]
        spec.links.append(LinkDesign(
            id=f"l{next_id}", name=f"relation_{next_id}",
            source_type=first_type, source_property="",
            target_type=second_type, target_property="",
            description="",
        ))
        st.rerun()


def _apply_description_edits(ontology: Ontology, spec: OntologyDesignSpec) -> int:
    """把 spec 中的描述差异 live 应用到当前本体；返回应用条数。"""
    applied = 0
    for design in spec.types:
        info = ontology.object_types.get(design.name)
        if info is None:
            continue
        new_desc = design.description or f"来自数据源：{design.source_table}"
        if info.get("description") != new_desc:
            info["description"] = new_desc
            applied += 1
    for link in spec.links:
        info = ontology.link_types.get(link.name)
        if info is None:
            continue
        new_desc = link.description or "手动指定"
        if info.get("description") != new_desc:
            info["description"] = new_desc
            applied += 1
    return applied


def _render_semantic_enrichment_panel(raw_data: Dict[str, pd.DataFrame]) -> None:
    """LLM 语义增强：为自动生成的 V5 TBox 补充业务语义（建议 + 人工确认）。"""
    from ontology_domain.schema_autogen import (
        autogen_tables_from_table_metas, autogenerate_and_persist,
    )
    from ontology_domain.semantic_enrichment import (
        apply_suggestions, request_suggestions,
    )
    from ontology_domain.sqlite_repository import SQLiteOntologyRepository

    schema = st.session_state.get("v5_autogen_schema")
    if schema is None:
        return

    with st.expander("LLM 语义增强（TBox）", expanded=False):
        st.caption(
            "规则生成的 TBox 语义扁平（类描述/标签/层次不足）。"
            "LLM 只产出建议，人工确认后合入 V5 Schema；失败不影响规则主流程。"
        )

        if st.button("生成语义建议", key="enrich_request"):
            if not api_key:
                st.error("请先在侧边栏配置 LLM API Key。")
            else:
                try:
                    with st.spinner("LLM 正在分析表结构并生成语义建议…"):
                        metas = extract_table_metas(
                            raw_data,
                            st.session_state.get("source_kinds_v2") or {},
                            st.session_state.get("pg_column_kinds_v2") or {},
                        )
                        tables = autogen_tables_from_table_metas(metas)
                        client = _make_llm_client(api_key, base_url)
                        suggestions = request_suggestions(client, model_name, tables)
                    st.session_state.v5_enrich_suggestions = suggestions
                except Exception as exc:
                    st.error(f"语义建议生成失败：{exc}")

        suggestions = st.session_state.get("v5_enrich_suggestions")
        if not suggestions:
            return
        if suggestions.error:
            st.warning(f"LLM 建议不可用（已降级为规则结果）：{suggestions.error}")
            return

        st.success(f"已生成 {len(suggestions.tables)} 个业务对象的语义建议。")

        accepted: Dict[str, Dict[str, Any]] = {}
        for suggestion in suggestions.tables:
            with st.expander(f"**{suggestion.table}**", expanded=False):
                c_def, c_label = st.columns(2)
                with c_def:
                    take_def = st.checkbox(
                        "业务定义", value=True, key=f"enr_def_{suggestion.table}"
                    )
                with c_label:
                    take_label = st.checkbox(
                        "中文标签", value=True, key=f"enr_label_{suggestion.table}"
                    )
                if take_def and suggestion.business_definition:
                    st.markdown(f"定义：{suggestion.business_definition}")
                if take_label and suggestion.label_zh:
                    st.markdown(f"标签：{suggestion.label_zh} / {suggestion.label_en}")
                if suggestion.aliases:
                    st.markdown(f"别名：{', '.join(suggestion.aliases)}")
                if suggestion.suggested_category:
                    st.markdown(f"建议分类：{suggestion.suggested_category}")
                if suggestion.suggested_parent:
                    st.markdown(f"建议父类：{suggestion.suggested_parent}")

                col_accepted: Dict[str, bool] = {}
                if suggestion.columns:
                    col_rows = []
                    for col in suggestion.columns:
                        col_ok = st.checkbox(
                            col.column, value=True,
                            key=f"enr_col_{suggestion.table}_{col.column}",
                        )
                        col_accepted[col.column] = col_ok
                        col_rows.append({
                            "列": col.column,
                            "建议描述": col.description,
                            "枚举值": ", ".join(str(v) for v in col.enum_values[:5]),
                            "采纳": "是" if col_ok else "否",
                        })
                    st.dataframe(
                        pd.DataFrame(col_rows),
                        use_container_width=True, hide_index=True,
                    )
                accepted[suggestion.table] = {
                    "definition": take_def,
                    "label": take_label,
                    "aliases": True,
                    "category": True,
                    "columns": col_accepted,
                }

        if st.button("确认并合入 V5 Schema", type="primary", key="enrich_apply"):
            try:
                modified = apply_suggestions(schema, suggestions, accepted_tables=accepted)
                if modified:
                    repository = SQLiteOntologyRepository()
                    repository.save_schema(schema)
                    st.session_state.v5_autogen_schema = schema
                    st.success(f"已合入 {modified} 个业务对象的语义增强。")
                else:
                    st.info("没有可合入的建议。")
            except Exception as exc:
                st.error(f"合入失败：{exc}")


def _render_design_studio(raw_data: Dict[str, pd.DataFrame], *, expanded: bool) -> None:
    """业务对象设计工作台：元数据 → 类型/关系设计 → 按设计生成本体。"""
    with st.expander("业务对象设计", expanded=expanded):
        if not raw_data:
            st.info("请先在「数据源」页上传 CSV / Excel 或连接 PostgreSQL。")
            return

        metas = _ensure_table_metas(raw_data)
        spec = _ensure_design_spec(raw_data)

        _render_metadata_panel(raw_data)
        _render_semantic_enrichment_panel(raw_data)
        _render_type_designs(spec, raw_data, metas)
        _render_fk_candidates(spec, raw_data, metas)
        _render_link_designs(spec, raw_data)

        ontology = st.session_state.ontology_v2
        if ontology is not None and ontology.actions_log:
            st.warning(f"重新生成将丢弃 {len(ontology.actions_log)} 条 Action 修改。")

        if st.button("按设计生成本体", type="primary", key="design_build"):
            errors = validate_design(spec, raw_data)
            if errors:
                for err in errors:
                    st.error(err)
            else:
                try:
                    with st.spinner("正在按设计物化本体..."):
                        builder = AutoOntologyBuilder()
                        ontology = builder.from_design(spec, raw_data)
                        st.session_state.ontology_v2 = ontology
                        # 同步刷新 V5 autogen schema，知识图谱工作台 TBox 联动
                        _autogenerate_v5_schema_from_ontology(ontology)
                    st.success(
                        f"本体生成成功：{len(ontology.object_types)} 类型 · "
                        f"{ontology.links.number_of_nodes()} 实例 · "
                        f"{ontology.links.number_of_edges()} 关系。"
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"生成失败：{exc}")

        # 仅描述差异时支持 live 应用
        if ontology is not None:
            current = spec_from_ontology(ontology)
            desc_only = (
                {t.name: (t.primary_key, tuple(t.properties), t.source_table)
                 for t in spec.types}
                == {t.name: (t.primary_key, tuple(t.properties), t.source_table)
                    for t in current.types}
                and {l.name: (l.source_type, l.source_property, l.target_type, l.target_property)
                     for l in spec.links}
                == {l.name: (l.source_type, l.source_property, l.target_type, l.target_property)
                    for l in current.links}
            )
            if desc_only:
                if st.button("应用描述修改", key="design_apply_desc"):
                    applied = _apply_description_edits(ontology, spec)
                    if applied:
                        st.success(f"已即时更新 {applied} 条描述。")
                        st.rerun()
                    else:
                        st.info("没有需要应用的描述修改。")


def render_modeling() -> None:
    ontology = st.session_state.ontology_v2
    raw_data = st.session_state.raw_data_v2 or {}

    # 有原始数据时始终可设计/重建；无本体时默认展开设计区
    if raw_data:
        _render_design_studio(raw_data, expanded=(ontology is None))

    if ontology is None:
        if raw_data:
            st.info(
                "请在上方设计业务对象与关系后点击「按设计生成本体」。"
                "从数据源加载时会尝试自动建模；若自动建模失败，可在此手动生成。"
            )
        else:
            st.info(
                "请先到「数据源」页上传 CSV / Excel，或连接 PostgreSQL 加载数据表。"
            )
        return

    # ---- 已有本体：展示结果 ----
    st.subheader("本体建模结果")

    tabs = st.tabs([
        "概览", "业务对象关系图", "Schema 图谱", "实例图谱",
        "关系分析", "质量检测", "Action", "导出",
    ])

    # 概览
    with tabs[0]:
        st.markdown(ontology.summary())
        metric_cols = st.columns(4)
        metric_cols[0].metric("实体类型", len(ontology.object_types))
        metric_cols[1].metric("实体实例", ontology.links.number_of_nodes())
        metric_cols[2].metric("关系类型", len(ontology.link_types))
        metric_cols[3].metric("关系实例", ontology.links.number_of_edges())

        for type_name in ontology.object_types:
            objects = ontology.objects.get(type_name, {})
            with st.expander(f"{type_name}（{len(objects)} 条）"):
                if objects:
                    st.dataframe(
                        pd.DataFrame(list(objects.values())),
                        use_container_width=True,
                    )
                else:
                    st.info("当前类型没有有效实例。")

        if ontology.link_types:
            st.subheader("关系定义")
            st.dataframe(
                pd.DataFrame([
                    {"关系": name, **info}
                    for name, info in ontology.link_types.items()
                ]),
                use_container_width=True,
            )

    # 业务对象关系图（WebVOWL 风格 D3 力导向，T-Box/A-Box 画布内切换）
    with tabs[1]:
        # T-Box 实时预览：设计规格优先，未物化的类型/关系按空实例展示
        spec = st.session_state.design_spec_v2
        if spec is not None and (spec.types or spec.links):
            preview = preview_ontology_from_spec(spec, ontology)
            if preview.object_types:
                raw_data = st.session_state.raw_data_v2 or {}
                table_metas = _ensure_table_metas(raw_data) if raw_data else {}
                st.caption(
                    "实时预览设计规格（未点「按设计生成本体」时，新增/修改的"
                    "业务对象与关系以空实例展示）。"
                )
                st.components.v1.html(
                    create_ontology_graph(preview, table_metas),
                    height=740,
                    scrolling=True,
                )
            else:
                st.warning("暂无本体结构。")
        elif ontology.object_types:
            raw_data = st.session_state.raw_data_v2 or {}
            table_metas = _ensure_table_metas(raw_data) if raw_data else {}
            st.components.v1.html(
                create_ontology_graph(ontology, table_metas),
                height=740,
                scrolling=True,
            )
        else:
            st.warning("暂无本体结构。")

    # Schema 图谱
    with tabs[2]:
        if ontology.object_types:
            st.components.v1.html(
                create_schema_graph(ontology),
                height=740,
                scrolling=True,
            )
        else:
            st.warning("暂无本体结构。")

    # 实例图谱
    with tabs[3]:
        all_types = list(ontology.object_types.keys())
        c1, c2, c3 = st.columns([2, 1, 1])
        with c1:
            selected_types = st.multiselect(
                "实体类型过滤",
                all_types,
                default=all_types,
                key="v2_graph_types",
            )
        with c2:
            max_nodes = st.number_input(
                "最大节点数", min_value=10, max_value=10000,
                value=500, step=50,
            )
        with c3:
            physics = st.checkbox("动态布局", value=True)

        search_text = st.text_input(
            "实体搜索（支持主键或属性关键词）",
            key="v2_graph_search",
        )

        focus_candidates = [
            node for node, attrs in ontology.links.nodes(data=True)
            if attrs.get("type") in selected_types
        ]
        focus_options = ["不指定焦点"] + focus_candidates
        focus_node = st.selectbox(
            "焦点实体（可选，展开邻居）",
            focus_options,
            key="v2_focus_node",
        )
        hops = st.radio(
            "邻居展开层数", [1, 2, 3], horizontal=True, index=0
        )

        if selected_types:
            graph_html, shown_nodes, shown_edges, truncated = create_instance_graph(
                ontology,
                selected_types=selected_types,
                max_nodes=int(max_nodes),
                search_text=search_text,
                focus_node=None if focus_node == "不指定焦点" else focus_node,
                hops=int(hops),
                physics=physics,
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("当前显示节点", shown_nodes)
            m2.metric("当前显示关系", shown_edges)
            m3.metric("全量节点", ontology.links.number_of_nodes())

            if truncated:
                st.warning(
                    "当前图谱节点超过显示上限，已截断部分节点。"
                    "可提高最大节点数或缩小筛选范围。"
                )
            st.components.v1.html(graph_html, height=760, scrolling=True)
        else:
            st.warning("请至少选择一种实体类型。")

    # 关系分析
    with tabs[4]:
        st.subheader("实体关联路径查询")
        node_options = list(ontology.links.nodes)
        if len(node_options) >= 2:
            c1, c2 = st.columns(2)
            with c1:
                source_node = st.selectbox(
                    "起点实体", node_options, key="v2_path_source"
                )
            with c2:
                target_node = st.selectbox(
                    "终点实体", node_options, index=1,
                    key="v2_path_target",
                )

            if st.button("查询最短关系路径"):
                path = find_shortest_path(
                    ontology, source_node, target_node
                )
                if path:
                    st.success(f"找到路径，共 {len(path) - 1} 条关系边。")
                    st.code("  →  ".join(path))
                    path_edges = []
                    for left, right in zip(path[:-1], path[1:]):
                        edge_data = ontology.links.get_edge_data(left, right) or {}
                        relations = [
                            str(data.get("relation_type", key))
                            for key, data in edge_data.items()
                        ]
                        path_edges.append({
                            "起点": left,
                            "关系": ", ".join(relations),
                            "终点": right,
                        })
                    st.dataframe(pd.DataFrame(path_edges), use_container_width=True)
                else:
                    st.warning("两个实体之间没有找到关系路径。")
        else:
            st.info("至少需要两个实体节点才能进行路径查询。")

        st.subheader("实体邻居查询")
        if node_options:
            selected_node = st.selectbox(
                "选择实体", node_options, key="v2_neighbor_node"
            )
            neighbors = set(ontology.links.predecessors(selected_node))
            neighbors.update(ontology.links.successors(selected_node))
            st.write(f"直接关联实体：{len(neighbors)} 个")
            if neighbors:
                st.dataframe(
                    pd.DataFrame([
                        {
                            "实体": neighbor,
                            "类型": ontology.links.nodes[neighbor].get("type"),
                            "方向": (
                                "指向当前实体"
                                if ontology.links.has_edge(neighbor, selected_node)
                                else "由当前实体指向"
                            ),
                        }
                        for neighbor in sorted(neighbors)
                    ]),
                    use_container_width=True,
                )

    # 质量检测
    with tabs[5]:
        st.subheader("本体关系质量检查")
        report = quality_report(ontology)
        q1, q2, q3, q4 = st.columns(4)
        q1.metric("实体节点", report["node_count"])
        q2.metric("关系边", report["edge_count"])
        q3.metric("孤立节点", len(report["isolated_nodes"]))
        q4.metric("悬空引用", len(report["dangling_references"]))

        if report["dangling_references"]:
            st.warning("发现悬空引用：源对象引用的目标主键不存在。")
            st.dataframe(
                pd.DataFrame(report["dangling_references"]),
                use_container_width=True,
            )
        else:
            st.success("未发现悬空引用。")

        if report["isolated_nodes"]:
            with st.expander("查看孤立节点"):
                st.write(report["isolated_nodes"][:500])
        else:
            st.success("未发现孤立节点。")

        if report["invalid_relation_types"]:
            st.error(f"无效关系定义：{report['invalid_relation_types']}")
        if report["self_loops"]:
            st.warning(f"自环关系数量：{len(report['self_loops'])}")
            st.write(report["self_loops"][:100])
        if report["duplicate_edges"]:
            st.warning(f"重复关系数量：{len(report['duplicate_edges'])}")

    # Action
    with tabs[6]:
        st.subheader("业务对象 Action")
        action_type = st.radio(
            "操作类型", ["更新对象", "新建对象", "删除对象"],
            horizontal=True, key="v2_action_type",
        )
        type_options = list(ontology.object_types.keys())

        if not type_options:
            st.info("暂无实体类型。")
        else:
            selected_type = st.selectbox(
                "实体类型", type_options, key="v2_action_entity_type"
            )
            pk_field = ontology.object_types[selected_type]["primary_key"]
            current_objects = ontology.objects.get(selected_type, {})

            if action_type == "更新对象":
                if not current_objects:
                    st.info("该类型暂无对象。")
                else:
                    selected_pk = st.selectbox(
                        "选择对象主键", list(current_objects.keys()),
                        key="v2_update_pk",
                    )
                    current = current_objects[selected_pk]
                    st.json(current)
                    updates = {}
                    for prop in ontology.object_types[selected_type]["properties"]:
                        if prop == pk_field:
                            continue
                        old_value = current.get(prop)
                        new_value = st.text_input(
                            prop,
                            value="" if old_value is None else str(old_value),
                            key=f"v2_update_{selected_type}_{selected_pk}_{prop}",
                        )
                        if new_value != ("" if old_value is None else str(old_value)):
                            updates[prop] = new_value

                    if st.button("执行更新", key="v2_do_update") and updates:
                        try:
                            ontology.update_object(
                                selected_type, selected_pk, updates
                            )
                            st.success("更新成功。")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))

            elif action_type == "新建对象":
                new_data = {}
                for prop in ontology.object_types[selected_type]["properties"]:
                    default_value = ""
                    new_data[prop] = st.text_input(
                        prop, value=default_value,
                        key=f"v2_create_{selected_type}_{prop}",
                    )
                if st.button("创建对象", key="v2_do_create"):
                    try:
                        new_pk = ontology.create_object(selected_type, new_data)
                        st.success(f"创建成功，主键：{new_pk}")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

            elif action_type == "删除对象":
                if not current_objects:
                    st.info("该类型暂无对象。")
                else:
                    selected_pk = st.selectbox(
                        "选择要删除的对象", list(current_objects.keys()),
                        key="v2_delete_pk",
                    )
                    st.warning("删除对象会同时删除图谱中与该对象关联的边。")
                    if st.button(
                        "确认删除", type="primary", key="v2_do_delete"
                    ):
                        ontology.delete_object(selected_type, selected_pk)
                        st.success("对象已删除。")
                        st.rerun()

        if ontology.actions_log:
            st.subheader("最近 Action 日志")
            st.json(ontology.actions_log[-10:])

    # 导出
    with tabs[7]:
        st.subheader("本体数据导出")
        col1, col2 = st.columns(2)
        with col1:
            st.download_button(
                "下载 JSON",
                data=ontology.export_json(),
                file_name="ontology_v4.json",
                mime="application/json",
                use_container_width=True,
            )
        with col2:
            try:
                owl_data = ontology.export_owl()
                st.download_button(
                    "下载 OWL",
                    data=owl_data,
                    file_name="ontology_v4.owl",
                    mime="application/rdf+xml",
                    use_container_width=True,
                )
            except Exception as exc:
                st.error(f"OWL 导出失败：{exc}")


# ---------------------------------------------------------------------
# 页面 4：智能问答（含证据溯源）
# ---------------------------------------------------------------------
def render_qa() -> None:
    ontology = st.session_state.ontology_v2

    if ontology is None:
        st.info("请先生成本体（「数据源」→「本体建模」），再进行智能问答。")
        return

    st.subheader("智能问答")

    # 虚拟模式指示（OBDA：查询时实时访问源）
    virtual_source = getattr(ontology, "virtual_source", None)
    if virtual_source is not None:
        health = virtual_source.health_check()
        status = "源可达" if health.get("ok") else "源不可达"
        st.caption(
            f"虚拟模式 · {virtual_source.source_id} · {status} · "
            "每次问答实时查询源，校验通道独立重取"
        )

    # 当前版本标签
    pointer = read_current_pointer()
    version_label = (
        f"（版本 {pointer['version_id']}）" if pointer and pointer.get("version_id") else ""
    )
    if version_label:
        st.caption(f"当前绑定{version_label}")

    # 评测运行中禁用问答输入，防止交错
    eval_state = st.session_state.get("eval_state")
    chat_disabled = bool(eval_state and eval_state.get("running"))

    for message in st.session_state.messages_v2:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            # 证据溯源：展示该条回答的工具调用轨迹
            trace = message.get("trace")
            if trace:
                with st.expander(
                    f"🔍 查询证据链（{len(trace)} 个处理阶段）", expanded=False
                ):
                    for i, item in enumerate(trace, 1):
                        st.markdown(
                            f"**{i}. `{item.get('name')}`**　"
                            f"`{json.dumps(item.get('args', {}), ensure_ascii=False)[:120]}`"
                        )
                        st.code(
                            str(item.get("result", ""))[:600], language="json"
                        )

    question = st.chat_input(
        "例如：员工 1001 属于哪个部门？",
        key="v2_chat_input",
        disabled=chat_disabled,
    )
    if chat_disabled:
        st.warning("问题测评运行中，问答暂不可用。")

    if question:
        st.session_state.messages_v2.append({
            "role": "user", "content": question
        })
        with st.chat_message("user"):
            st.markdown(question)

        # 所有问答统一走确定性本体查询 Pipeline；不再提供直接上下文问答旁路。
        with st.chat_message("assistant"):
            status_box = st.empty()
            answer_box = st.empty()
            answer_parts: List[str] = []
            structured_trace: List[Dict[str, Any]] = []
            status_box.caption("正在理解问题并生成结构化本体查询计划…")
            try:
                if not api_key:
                    raise RuntimeError("请先配置 LLM API Key。")
                if OpenAI is None:
                    raise RuntimeError("缺少 openai 依赖，请执行：pip install openai")
                client = _make_llm_client(api_key, base_url)
                pipeline_result = execute_query_pipeline(
                    client, model_name, question, ontology,
                    version_id=pointer.get("version_id") if pointer else None,
                )
                structured_trace = pipeline_result.get("trace", [])
                answer = pipeline_result.get("answer", "")
                validation = pipeline_result.get("validation", {})
                if not validation.get("valid", False):
                    answer_box.error(answer)
                else:
                    answer_box.markdown(answer)
                answer_parts.append(answer)
                status_box.caption(
                    "查询计划已生成 → 本体查询已执行 → "
                    + ("结果校验通过" if validation.get("valid") else "结果校验未通过")
                    + " → 证据链已生成"
                )
            except Exception as exc:
                answer = f"本体查询 Pipeline 执行失败：{_friendly_llm_error(exc)}"
                answer_parts.append(answer)
                answer_box.error(answer)
                structured_trace.append({
                    "name": "pipeline_error", "args": {},
                    "result": str(exc),
                })
            finally:
                status_box.empty()


        st.session_state.messages_v2.append({
            "role": "assistant",
            "content": answer,
            "trace": structured_trace,
            "version_id": pointer.get("version_id") if pointer else None,
        })


# ---------------------------------------------------------------------
# 页面 5：问题测评
# ---------------------------------------------------------------------
def _ensure_list(value: Any) -> List[str]:
    """data_editor 中列表列可能被编辑为字符串；统一转 List[str]。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    text = str(value).strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[,，;；]", text) if part.strip()]


def _eval_state_to_run(eval_state: Dict[str, Any], status: str) -> Dict[str, Any]:
    return {
        "run_id": eval_state["run_id"],
        "version_id": eval_state["version_id"],
        "status": status,
        "started_at": eval_state.get("started_at") or datetime.now().isoformat(),
        "config": eval_state["config"],
        "results": eval_state["results"],
    }


def _render_evaluation_running(eval_state: Dict[str, Any]) -> None:
    """评测运行中：每次 run 只消费一题，完成后落盘并 rerun 下一题。"""
    questions = eval_state["questions"]
    cursor = eval_state["cursor"]
    total = len(questions)

    if cursor >= total:
        # 全部完成
        run = _eval_state_to_run(eval_state, status="completed")
        save_eval_run(run)
        st.session_state.eval_state = None
        st.success(f"测评完成：{total} 题。结果已保存到 {run['run_id']}。")
        st.rerun()
        return

    question = questions[cursor]
    st.progress(cursor / total, text=f"进度 {cursor}/{total}")
    st.info(f"正在测评第 {cursor + 1} 题：{question.get('question', '')}")

    # 停止按钮（题间生效）
    if st.button("⏹️ 停止测评"):
        run = _eval_state_to_run(eval_state, status="stopped")
        save_eval_run(run)
        st.session_state.eval_state = None
        st.warning(f"测评已停止（完成 {cursor}/{total} 题），结果已保存。")
        st.rerun()
        return

    # 消费当前一题：复用在线问答的确定性 Pipeline
    trace: List[Dict[str, Any]] = []
    error_text = ""
    answer = ""
    started = datetime.now()
    try:
        if not api_key:
            raise RuntimeError("请先配置 LLM API Key。")
        if OpenAI is None:
            raise RuntimeError("缺少 openai 依赖，请执行：pip install openai")
        client = _make_llm_client(api_key, base_url)
        pipeline_result = execute_query_pipeline(
            client, model_name, str(question.get("question", "")),
            eval_state["eval_ontology"],
            version_id=eval_state.get("version_id"),
        )
        answer = pipeline_result.get("answer", "")
        trace = pipeline_result.get("trace", [])
        if not pipeline_result.get("validation", {}).get("valid", False):
            error_text = "确定性结果校验未通过"
    except Exception as exc:
        error_text = _friendly_llm_error(exc)
        answer = f"本体查询 Pipeline 执行失败：{error_text}"
    elapsed = (datetime.now() - started).total_seconds()

    comparison = compare_answer(question, answer, trace)
    failure_code = (
        "" if comparison["passed"]
        else attribute_failure(
            question, answer, trace, comparison, error_text,
            eval_state["eval_ontology"],
        )
    )
    eval_state["results"].append({
        "question_id": question.get("question_id", ""),
        "question": question.get("question", ""),
        "category": question.get("category", ""),
        "expected_answer": question.get("expected_answer", ""),
        "answer": answer[:2000],
        "passed": comparison["passed"],
        "evidence_covered": comparison["evidence_covered"],
        "text_matched": comparison["text_matched"],
        "numbers_matched": comparison["numbers_matched"],
        "failure_code": failure_code,
        "pipeline_stages": len(trace),
        "tool_calls": len(trace),  # legacy compatibility for historical evaluation reports
        "elapsed_seconds": round(elapsed, 1),
        "error": error_text or None,
    })
    eval_state["cursor"] = cursor + 1

    # 逐题落盘（断点续跑依据）
    save_eval_run(_eval_state_to_run(eval_state, status="running"))
    st.rerun()


def _render_evaluation_results() -> None:
    """结果与归因：最近一次运行 + 指标 + 回归对比（简版）。"""
    runs = list_eval_runs()
    if not runs:
        st.info("尚无测评运行。")
        return

    run_options = [r["run_id"] for r in runs]
    selected_run_id = st.selectbox("选择测评运行", run_options)
    run = load_eval_run(selected_run_id)
    if not run:
        st.error("加载测评运行失败。")
        return

    metrics = run.get("metrics") or summarize_results(run)
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("题数", metrics.get("total", 0))
    m2.metric(
        "答案准确率",
        f"{metrics.get('accuracy', 0):.0%}" if metrics.get("total") else "—",
    )
    m3.metric(
        "执行成功率",
        f"{metrics.get('execution_rate', 0):.0%}" if metrics.get("total") else "—",
    )
    m4.metric(
        "证据覆盖率",
        f"{metrics.get('evidence_rate', 0):.0%}" if metrics.get("total") else "—",
    )
    st.caption(
        f"运行 {run.get('run_id')} · 版本 {run.get('version_id')} · "
        f"状态 {run.get('status')} · 模型 {(run.get('config') or {}).get('model', '')}"
    )

    results = run.get("results") or []
    if results:
        st.markdown("**逐题结果**")
        st.dataframe(
            pd.DataFrame([
                {
                    "question_id": r.get("question_id"),
                    "问题": r.get("question"),
                    "通过": "✅" if r.get("passed") else "❌",
                    "归因": r.get("failure_code", ""),
                    "Pipeline 阶段": r.get("pipeline_stages", r.get("tool_calls", 0)),
                    "耗时(s)": r.get("elapsed_seconds"),
                }
                for r in results
            ]),
            use_container_width=True,
        )

        # 失败归因分布
        failures = [r.get("failure_code") for r in results if not r.get("passed")]
        if failures:
            st.markdown("**失败归因分布**")
            st.bar_chart(pd.Series(failures).value_counts())

    # 回归对比（简版）：与上一次运行按 question_id join
    if len(runs) >= 2:
        prev_run = load_eval_run(run_options[1])
        if prev_run:
            prev_map = {
                r.get("question_id"): r.get("passed")
                for r in prev_run.get("results") or []
            }
            regressions, improvements = [], []
            for r in results:
                qid = r.get("question_id")
                if qid in prev_map:
                    if prev_map[qid] and not r.get("passed"):
                        regressions.append(qid)
                    elif not prev_map[qid] and r.get("passed"):
                        improvements.append(qid)
            if regressions or improvements:
                st.markdown("**与上次运行对比（回归检测）**")
                c1, c2 = st.columns(2)
                c1.metric("⚠️ 退化（上次通过→本次失败）", len(regressions))
                c2.metric("✅ 改善（上次失败→本次通过）", len(improvements))
                if regressions:
                    st.warning(f"退化问题：{', '.join(regressions)}")


def render_evaluation() -> None:
    ontology = st.session_state.ontology_v2

    st.subheader("问题测评")

    if ontology is None:
        st.info("请先生成本体，再进行问题测评。")
        return

    # ---- 评测运行中：一题一 rerun 状态机 ----
    eval_state = st.session_state.get("eval_state")
    if eval_state and eval_state.get("running"):
        _render_evaluation_running(eval_state)
        return

    # ---- 问题集管理 ----
    questions = load_question_set()

    tab_qs, tab_run, tab_results = st.tabs([
        "问题集", "运行测评", "结果与归因",
    ])

    with tab_qs:
        st.markdown("**问题集编辑**（保存时自动为新增行分配 question_id）")
        edited = st.data_editor(
            pd.DataFrame(questions) if questions else pd.DataFrame(
                columns=[
                    "question_id", "question", "category",
                    "expected_answer", "expected_entities",
                    "expected_relations", "difficulty", "enabled",
                ]
            ),
            use_container_width=True,
            num_rows="dynamic",
            key="v4_question_editor",
        )
        c1, c2 = st.columns(2)
        with c1:
            if st.button("保存问题集", type="primary"):
                rows = edited.to_dict(orient="records")
                for row in rows:
                    row["enabled"] = bool(row.get("enabled", True))
                    row["expected_entities"] = _ensure_list(
                        row.get("expected_entities")
                    )
                    row["expected_relations"] = _ensure_list(
                        row.get("expected_relations")
                    )
                save_question_set(rows)
                st.success(f"已保存 {len(rows)} 个问题。")
                st.rerun()
        with c2:
            if st.button("从本体自动生成候选问题"):
                candidates = suggest_questions(ontology, max_questions=10)
                merged = questions + candidates
                save_question_set(merged)
                st.success(
                    f"已生成 {len(candidates)} 个候选问题"
                    "（provenance=auto，期望答案由本体确定性计算）。"
                )
                st.rerun()

    with tab_run:
        enabled_questions = [q for q in questions if q.get("enabled", True)]
        st.write(f"启用的问题：**{len(enabled_questions)}** / {len(questions)}")

        if not enabled_questions:
            st.warning("问题集为空。请先在「问题集」tab 添加或自动生成问题。")
        elif not api_key:
            st.warning("请先在侧边栏配置 LLM（API Key）。")
        else:
            if st.button("开始测评", type="primary"):
                # 强制先保存版本（版本绑定评测，保证可复现）
                version_id, save_error = save_version(
                    ontology, note="测评前自动保存"
                )
                if save_error:
                    st.error(f"版本保存失败，无法开始测评：{save_error}")
                else:
                    # 冻结副本：防止评测期间 Action 修改污染
                    frozen, freeze_error = load_version(version_id)
                    if frozen is None:
                        st.error(f"冻结副本失败：{freeze_error}")
                    else:
                        st.session_state.eval_state = {
                            "running": True,
                            "cursor": 0,
                            "questions": enabled_questions,
                            "results": [],
                            "run_id": f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
                            "version_id": version_id,
                            "config": {
                                "model": model_name,
                                "base_url": base_url,
                                "mode": "tool_calling",
                                "max_rounds": 4,
                            },
                            "eval_ontology": frozen,
                        }
                        st.rerun()

    with tab_results:
        _render_evaluation_results()


# ---------------------------------------------------------------------
# 页面 6：版本管理
# ---------------------------------------------------------------------
def render_versions() -> None:
    ontology = st.session_state.ontology_v2

    st.subheader("版本管理")

    # ---- 虚拟模式提示 ----
    if ontology is not None and getattr(ontology, "virtual_source", None) is not None:
        st.info(
            "当前为虚拟模式（OBDA）：虚拟本体不支持快照序列化，"
            "无法创建版本快照。请在数据源页改用「加载选中表并自动生成本体」。"
        )
        ontology = None

    # ---- 从当前会话创建版本 ----
    if ontology is not None:
        with st.expander("从当前会话创建版本", expanded=True):
            note = st.text_input(
                "版本备注", value="", key="v4_version_note",
                placeholder="例如：新增 Department.manager 关系",
            )
            if st.button("创建版本快照", type="primary"):
                version_id, error = save_version(ontology, note=note)
                if error:
                    st.error(f"创建失败（round-trip 自检未通过）：{error}")
                else:
                    st.success(f"版本 {version_id} 已创建。")
                    st.rerun()

    # ---- 版本列表 ----
    versions = list_versions()

    # ---- V5 版本与发布（SQLite 持久化轨道） ----
    v5_stats = _v5_pipeline_stats()
    if v5_stats["schema_versions"] > 0:
        st.subheader("V5 TBox 版本（映射工作台 / 知识图谱工作台）")
        try:
            from ontology_domain.schema_autogen import legacy_ontology_id
            from ontology_domain.sqlite_repository import SQLiteOntologyRepository

            repository = SQLiteOntologyRepository()
            ontology_id = legacy_ontology_id()
            v5_versions = repository.list_schema_versions(ontology_id)
            releases = {int(r["ontology_version"]) for r in repository.list_releases(ontology_id)}
            v5_rows = []
            for row in sorted(v5_versions, key=lambda r: int(r["version"]), reverse=True):
                version = int(row["version"])
                runs = repository.list_mapping_runs(ontology_id, version, limit=1)
                v5_rows.append({
                    "版本": f"v{version}",
                    "创建时间": (row.get("created_at") or "")[:19].replace("T", " "),
                    "发布": "已发布" if version in releases else "—",
                    "映射运行": "有" if runs else "—",
                })
            st.dataframe(pd.DataFrame(v5_rows), use_container_width=True, hide_index=True)
            st.caption(
                f"共 {v5_stats['schema_versions']} 个 TBox 版本 · "
                f"{v5_stats['releases']} 个发布 · "
                f"{v5_stats['instances']} 个物化实例。"
                "V5 版本由映射工作台/知识图谱工作台自动管理。"
            )
        except Exception as exc:
            st.warning(f"V5 版本读取失败：{exc}")

    if not versions:
        st.info("尚无版本。生成本体后可在上方创建第一个版本。")
        return

    st.markdown(f"**版本列表**（共 {len(versions)} 个）")
    st.dataframe(
        pd.DataFrame([
            {
                "版本": v["id"],
                "时间": v["created_at"][:19].replace("T", " "),
                "状态": v["status"],
                "备注": v["note"],
                "类型": (v["stats"] or {}).get("object_types", 0),
                "实例": (v["stats"] or {}).get("objects", 0),
                "关系": (v["stats"] or {}).get("links", 0),
            }
            for v in versions
        ]),
        use_container_width=True,
    )

    # ---- 版本操作 ----
    version_ids = [v["id"] for v in versions]
    c1, c2 = st.columns(2)
    with c1:
        selected_id = st.selectbox("选择版本", version_ids, key="v4_version_select")
        selected = next((v for v in versions if v["id"] == selected_id), None)

        if selected:
            # 生命周期流转
            status = selected["status"]
            next_status = {
                "draft": "validated", "validated": "released",
                "released": "deprecated",
            }.get(status)
            bc1, bc2 = st.columns(2)
            with bc1:
                if next_status and st.button(f"升级为 {next_status}"):
                    if update_version_status(selected_id, next_status):
                        st.success(f"已升级为 {next_status}。")
                        st.rerun()
            with bc2:
                if status != "deprecated" and st.button("标记废弃"):
                    if update_version_status(selected_id, "deprecated"):
                        st.success("已标记废弃。")
                        st.rerun()

            # 回滚
            st.divider()
            with st.expander("回滚到此版本"):
                st.warning(
                    "回滚将用该版本替换当前本体；原始数据表会清空"
                    "（防止建模页重新生成覆盖回滚结果），问答历史保留。"
                )
                if st.button("确认回滚", type="primary"):
                    loaded, error = load_version(selected_id)
                    if loaded is None:
                        st.error(f"回滚失败：{error}")
                    else:
                        st.session_state.ontology_v2 = loaded
                        st.session_state.raw_data_v2 = {}
                        _update_current_pointer(
                            selected_id, _ontology_hash(loaded)
                        )
                        st.success(f"已回滚到 {selected_id}。")
                        st.rerun()

            # 删除
            with st.expander("删除此版本"):
                pointer = read_current_pointer()
                is_current = bool(
                    pointer
                    and str(pointer.get("version_id") or "") == str(selected_id)
                )
                if is_current:
                    st.warning(
                        f"版本 {selected_id} 是当前绑定版本。删除将同时清除当前指针"
                        "并清空会话中的本体与原始数据（刷新后不再自动恢复）。"
                    )
                else:
                    st.warning(
                        f"删除版本 {selected_id} 将永久移除其快照文件，不可恢复。"
                    )
                if st.button("确认删除", key="v4_delete_version"):
                    ok, error = delete_version(selected_id)
                    if ok:
                        if is_current:
                            st.session_state.ontology_v2 = None
                            st.session_state.raw_data_v2 = {}
                            st.session_state.source_kinds_v2 = {}
                            st.session_state.messages_v2 = []
                            st.session_state.restored_version_id = None
                            st.session_state.design_spec_v2 = None
                            st.session_state.table_meta_v2 = {}
                            st.session_state.table_meta_fp_v2 = ""
                            st.success(
                                f"版本 {selected_id} 及当前绑定已删除，会话本体已清空。"
                            )
                        else:
                            st.success(f"版本 {selected_id} 已删除。")
                        st.rerun()
                    else:
                        st.error(error or "删除失败。")

    with c2:
        # ---- 差异比较 ----
        st.markdown("**差异比较**")
        if len(version_ids) >= 2:
            diff_a = st.selectbox(
                "版本 A（旧）", version_ids, index=1, key="v4_diff_a"
            )
            diff_b = st.selectbox(
                "版本 B（新）", version_ids, index=0, key="v4_diff_b"
            )
            if diff_a != diff_b and st.button("比较差异"):
                diff = diff_versions(diff_a, diff_b)
                sections = [
                    ("实体类型（Schema）", diff["object_types"]),
                    ("关系类型（Schema）", diff["link_types"]),
                    ("数据映射", diff["data_mapping"]),
                    ("实例与边数", diff["instance_counts"]),
                ]
                has_diff = False
                for title, rows in sections:
                    if rows:
                        has_diff = True
                        st.markdown(f"**{title}**")
                        st.dataframe(
                            pd.DataFrame(rows), use_container_width=True
                        )
                if diff["pk_added"] or diff["pk_removed"]:
                    has_diff = True
                    st.markdown("**实例 PK 级增删**")
                    ca, cb = st.columns(2)
                    with ca:
                        st.markdown(f"新增（{len(diff['pk_added'])}）")
                        st.code("\n".join(diff["pk_added"]) or "无")
                    with cb:
                        st.markdown(f"删除（{len(diff['pk_removed'])}）")
                        st.code("\n".join(diff["pk_removed"]) or "无")
                    if diff["pk_truncated"]:
                        st.caption("清单过长已截断至 100 条。")
                if not has_diff:
                    st.success("两个版本无差异。")
        else:
            st.info("至少需要两个版本才能比较差异。")


# ---------------------------------------------------------------------
# 页面导航
# ---------------------------------------------------------------------
pages = [
    st.Page(render_overview, title="Pipeline 总览", default=True),
    st.Page(render_data_source, title="数据源"),
    st.Page(render_modeling, title="本体建模"),
    st.Page(render_mapping_workbench, title="映射工作台"),
    st.Page(render_graph_workbench, title="知识图谱工作台"),
    st.Page(render_qa, title="智能问答"),
    st.Page(render_evaluation, title="问题测评"),
    st.Page(render_versions, title="版本管理"),
]

pg = st.navigation(pages)
pg.run()
