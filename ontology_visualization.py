"""WebVOWL/OntoSphere-style ontology visualization (D3 force-directed).

Pure data assembly (testable without Streamlit) plus a self-contained HTML
generator. Visual language follows WebVOWL (circular class nodes, rectangular
datatype nodes, colored property labels, two-level hover highlight); the
T-Box/A-Box view switch, in-canvas search with match cycling, focus-node
neighbor expansion, minimap, layout picker and stats panel follow OntoSphere
(simplified: the canvas is read-only — the ontology comes from the design
studio).
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from ontology_modeling import Ontology, TableMeta

DATAPROP_VISIBLE_THRESHOLD = 80
ABOX_NODE_LIMIT = 300
# 边标签超过该数量时默认隐藏，仅选中/悬停时显示（OntoSphere 大图策略）
EDGE_LABEL_VISIBLE_THRESHOLD = 60

KIND_LABELS = {
    "text": "string", "integer": "integer", "float": "float",
    "boolean": "boolean", "date": "date", "other": "other",
}


def _infer_kind_from_value(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "float"
    if isinstance(value, (datetime,)):
        return "date"
    if isinstance(value, str):
        return "text"
    return "other"


def _column_kind(
    ontology: Ontology,
    type_name: str,
    prop: str,
    table_metas: Optional[Dict[str, TableMeta]],
) -> str:
    """列 kind：table_metas 优先，实例值兜底，最终 other。"""
    if table_metas:
        source_table = (ontology.data_mapping.get(type_name) or {}).get(
            "source_name", type_name)
        meta = table_metas.get(source_table)
        if meta is not None:
            for column in meta.columns:
                if column.name == prop:
                    return column.kind
    objects = ontology.objects.get(type_name) or {}
    for obj in objects.values():
        value = obj.get(prop)
        if value is not None:
            return _infer_kind_from_value(value)
    return "other"


def build_graph_data(
    ontology: Ontology,
    table_metas: Optional[Dict[str, TableMeta]] = None,
    *,
    dataprop_threshold: int = DATAPROP_VISIBLE_THRESHOLD,
    abox_node_limit: int = ABOX_NODE_LIMIT,
) -> Dict[str, Any]:
    """组装 T-Box（类/数据类型/属性边）与 A-Box（实例）图数据。"""
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    datatype_kinds: Dict[str, int] = {}

    for type_name, info in ontology.object_types.items():
        nodes.append({
            "id": f"cls:{type_name}",
            "kind": "class",
            "label": type_name,
            "count": len(ontology.objects.get(type_name) or {}),
            "primary_key": info.get("primary_key", ""),
            "properties": list(info.get("properties") or []),
            "description": info.get("description", ""),
        })
        for prop in info.get("properties") or []:
            kind = _column_kind(ontology, type_name, prop, table_metas)
            datatype_kinds[kind] = datatype_kinds.get(kind, 0) + 1
            edges.append({
                "id": f"dp:{type_name}:{prop}",
                "kind": "dataprop",
                "source": f"cls:{type_name}",
                "target": f"dt:{kind}",
                "label": str(prop),
                "description": "",
            })

    for kind, usage in sorted(datatype_kinds.items()):
        nodes.append({
            "id": f"dt:{kind}",
            "kind": "datatype",
            "label": KIND_LABELS.get(kind, kind),
            "dt_kind": kind,
            "usage": usage,
        })

    for link_name, info in ontology.link_types.items():
        source = str(info.get("source") or "")
        target = str(info.get("target") or "")
        if source not in ontology.object_types or target not in ontology.object_types:
            continue
        edges.append({
            "id": f"op:{link_name}",
            "kind": "objectprop",
            "source": f"cls:{source}",
            "target": f"cls:{target}",
            "label": link_name,
            "source_property": str(info.get("source_property") or ""),
            "target_property": str(info.get("target_property") or ""),
            "description": str(info.get("description") or ""),
        })

    # ---- A-Box：实例节点 + 关系边（截断保护） ----
    abox_nodes: List[Dict[str, Any]] = []
    abox_edges: List[Dict[str, Any]] = []
    included: set = set()
    truncated = False
    for node_id, attrs in ontology.links.nodes(data=True):
        if len(abox_nodes) >= abox_node_limit:
            truncated = True
            break
        type_name = attrs.get("type")
        pk = attrs.get("pk")
        if type_name is None or pk is None:
            continue
        abox_nodes.append({
            "id": str(node_id),
            "kind": "instance",
            "label": str(pk),
            "type": str(type_name),
        })
        included.add(str(node_id))
    for source, target, data in ontology.links.edges(data=True):
        if source in included and target in included:
            abox_edges.append({
                "id": f"ae:{source}->{target}:{data.get('relation_type', '')}",
                "source": str(source),
                "target": str(target),
                "label": str(data.get("relation_type") or ""),
            })

    dataprop_count = sum(1 for e in edges if e["kind"] == "dataprop")
    return {
        "nodes": nodes,
        "edges": edges,
        "abox": {
            "nodes": abox_nodes,
            "edges": abox_edges,
            "truncated": truncated,
        },
        "meta": {
            "class_count": len(ontology.object_types),
            "objectprop_count": sum(1 for e in edges if e["kind"] == "objectprop"),
            "dataprop_count": dataprop_count,
            "datatype_count": len(datatype_kinds),
            "instance_count": len(abox_nodes),
            "dataprop_default_visible": dataprop_count <= dataprop_threshold,
            "abox_node_limit": abox_node_limit,
            "abox_truncated": truncated,
        },
    }


def create_ontology_graph(
    ontology: Ontology,
    table_metas: Optional[Dict[str, TableMeta]] = None,
) -> str:
    """生成自包含 HTML（D3 v7 力导向，WebVOWL 视觉 + OntoSphere 交互）。"""
    data = build_graph_data(ontology, table_metas)
    graph_json = json.dumps(data, ensure_ascii=False, default=str)
    return _render_html(graph_json)


def _render_html(graph_json: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<style>
  html, body {{ margin: 0; padding: 0; background: #f5f5f5;
    font-family: "Source Sans Pro", "PingFang SC", "Microsoft YaHei", sans-serif; }}
  #wv-toolbar {{ display: flex; gap: 8px; padding: 8px 12px;
    background: #ffffff; border-bottom: 1px solid #e0e0e0; align-items: center;
    flex-wrap: wrap; }}
  #wv-toolbar button {{ background: #ffffff; color: #1f1f1f;
    border: 1px solid #d6d6d6; border-radius: 6px; padding: 4px 12px;
    font-size: 13px; font-weight: 600; cursor: pointer; }}
  #wv-toolbar button:hover {{ background: #ececec; border-color: #bfbfbf; }}
  #wv-toolbar button.active {{ background: #1f1f1f; color: #ffffff;
    border-color: #1f1f1f; }}
  #wv-toolbar select {{ border: 1px solid #d6d6d6; border-radius: 6px;
    padding: 4px 6px; font-size: 13px; background: #ffffff; }}
  #wv-search {{ border: 1px solid #d6d6d6; border-radius: 6px;
    padding: 4px 10px; font-size: 13px; width: 170px; }}
  #wv-mode {{ display: flex; gap: 0; }}
  #wv-mode button {{ border-radius: 0; }}
  #wv-mode button:first-child {{ border-radius: 6px 0 0 6px; }}
  #wv-mode button:last-child {{ border-radius: 0 6px 6px 0; }}
  #wv-graph {{ position: relative; width: 100%; height: 660px;
    background: #f5f5f5; }}
  #wv-legend {{ position: absolute; left: 12px; bottom: 12px;
    background: rgba(255,255,255,0.92); border: 1px solid #e0e0e0;
    border-radius: 8px; padding: 8px 12px; font-size: 12px; color: #3d3d3d;
    line-height: 1.8; pointer-events: none; }}
  #wv-legend .row {{ display: flex; align-items: center; gap: 8px; }}
  #wv-legend .sw {{ width: 14px; height: 14px; display: inline-block;
    border: 1px solid #1f1f1f; border-radius: 3px; }}
  #wv-legend .sw.circle {{ border-radius: 50%; }}
  #wv-stats {{ position: absolute; right: 12px; top: 12px;
    background: rgba(255,255,255,0.92); border: 1px solid #e0e0e0;
    border-radius: 8px; padding: 8px 12px; font-size: 12px; color: #3d3d3d;
    line-height: 1.7; pointer-events: none; }}
  #wv-stats b {{ font-size: 13px; }}
  #wv-minimap {{ position: absolute; right: 12px; bottom: 12px;
    background: rgba(255,255,255,0.92); border: 1px solid #e0e0e0;
    border-radius: 8px; pointer-events: none; }}
  #wv-tip {{ position: fixed; display: none; z-index: 999;
    background: #2b2b2b; color: #ffffff; padding: 8px 12px;
    border-radius: 6px; font-size: 12px; line-height: 1.6;
    max-width: 320px; pointer-events: none; }}
  #wv-count {{ margin-left: auto; font-size: 12px; color: #7a7a7a;
    align-self: center; }}
  #wv-search-badge {{ font-size: 11px; color: #7a7a7a; min-width: 52px; }}
  .node {{ cursor: pointer; }}
  .node .badge {{ font-size: 10px; font-weight: 700; fill: #ffffff; }}
  .node.selected circle {{ stroke-width: 3; }}
</style>
</head>
<body>
<div id="wv-toolbar">
  <div id="wv-mode">
    <button id="btn-tbox" class="active">T-Box</button>
    <button id="btn-abox">A-Box</button>
  </div>
  <button id="btn-fit">⤢ 适应画布</button>
  <select id="wv-layout" title="布局算法">
    <option value="force">力导向</option>
    <option value="radial">环形</option>
    <option value="grid">网格</option>
  </select>
  <button id="btn-layout">↻ 重新布局</button>
  <button id="btn-dataprop">▦ 数据属性</button>
  <button id="btn-labels">🏷 边标签</button>
  <button id="btn-png">⬇ 导出 PNG</button>
  <input id="wv-search" type="text" placeholder="搜索节点，Enter 跳转…"/>
  <span id="wv-search-badge"></span>
  <span id="wv-count"></span>
</div>
<div id="wv-graph">
  <div id="wv-stats"></div>
  <div id="wv-legend"></div>
  <svg id="wv-minimap" width="150" height="100"></svg>
</div>
<div id="wv-tip"></div>

<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script>
const DATA = {graph_json};
const EDGE_LABEL_THRESHOLD = {EDGE_LABEL_VISIBLE_THRESHOLD};

const COLORS = {{
  classFill: "#a9c6e0", classStroke: "#1f1f1f",
  dtFill: "#e0c887", dtStroke: "#1f1f1f",
  opLabel: "#a9c6e0", dpLabel: "#a8c09a",
  edge: "#4d4d4d", direct: "#c25b56", indirect: "#d9a066",
  instanceFill: "#a9c6e0", instanceStroke: "#6a6a6a",
  selected: "#c25b56",
}};
const TYPE_PALETTE = ["#a9c6e0","#a8c09a","#e0c887","#c9a8c0",
  "#a0c0b8","#d4b896","#b8a8d0","#c0b8a0"];

const container = document.getElementById("wv-graph");
const width = container.clientWidth || 900;
const height = 660;

const svg = d3.select("#wv-graph").insert("svg", "#wv-stats")
  .attr("width", "100%").attr("height", height);
const defs = svg.append("defs");
defs.append("marker").attr("id", "arrow-op")
  .attr("viewBox", "0 -5 10 10").attr("refX", 9).attr("refY", 0)
  .attr("markerWidth", 8).attr("markerHeight", 8)
  .attr("orient", "auto")
  .append("path").attr("d", "M0,-4L8,0L0,4").attr("fill", COLORS.edge);
defs.append("marker").attr("id", "arrow-op-hl")
  .attr("viewBox", "0 -5 10 10").attr("refX", 9).attr("markerWidth", 8)
  .attr("markerHeight", 8).attr("orient", "auto")
  .append("path").attr("d", "M0,-4L8,0L0,4").attr("fill", COLORS.direct);
defs.append("marker").attr("id", "arrow-ae")
  .attr("viewBox", "0 -5 10 10").attr("refX", 9).attr("markerWidth", 6)
  .attr("markerHeight", 6).attr("orient", "auto")
  .append("path").attr("d", "M0,-3L6,0L0,3").attr("fill", COLORS.edge);

const zoomLayer = svg.append("g");
const gEdges = zoomLayer.append("g");
const gNodes = zoomLayer.append("g");

let mode = "tbox";
let datapropVisible = DATA.meta.dataprop_default_visible;
let layoutAlgo = "force";
let simulation = null;
let currentNodes = [], currentEdges = [];
let selectedNodeId = null;
let searchMatches = [], searchIndex = -1;
const adjacency = new Map();

function nodeRadius(d) {{
  if (d.kind === "class") {{
    return Math.max(18, Math.min(40, 18 + Math.min(14, Math.sqrt(d.count || 0) * 2)));
  }}
  return 10;
}}

function buildAdjacency(nodes, edges) {{
  adjacency.clear();
  nodes.forEach(n => adjacency.set(n.id, new Set()));
  edges.forEach(e => {{
    if (adjacency.has(e.source)) adjacency.get(e.source).add(e.target);
    if (adjacency.has(e.target)) adjacency.get(e.target).add(e.source);
  }});
}}

function labelWidth(text) {{
  return Math.max(30, String(text).length * 7 + 12);
}}

function edgeLabelsDefaultVisible() {{
  // OntoSphere 策略：大图默认隐藏边标签，仅悬停/选中时显示
  return currentEdges.length <= EDGE_LABEL_THRESHOLD;
}}

function renderGraph() {{
  gEdges.selectAll("*").remove();
  gNodes.selectAll("*").remove();
  simulation && simulation.stop();
  selectedNodeId = null;
  searchMatches = []; searchIndex = -1;
  updateSearchBadge();

  if (mode === "tbox") {{
    currentNodes = DATA.nodes.map(d => ({{...d}}));
    currentEdges = DATA.edges.filter(e =>
      e.kind === "objectprop" || (e.kind === "dataprop" && datapropVisible))
      .map(e => ({{...e}}));
  }} else {{
    currentNodes = DATA.abox.nodes.map(d => ({{...d}}));
    currentEdges = DATA.abox.edges.map(e => ({{...e}}));
  }}
  buildAdjacency(currentNodes, currentEdges);
  labelsVisible = edgeLabelsDefaultVisible();
  document.getElementById("btn-labels").classList.toggle("active", labelsVisible);

  // ---- edges ----
  const edge = gEdges.selectAll("g.edge").data(currentEdges).join("g")
    .attr("class", "edge").attr("data-kind", d => d.kind);

  edge.append("line")
    .attr("stroke", COLORS.edge)
    .attr("stroke-width", d => d.kind === "objectprop" ? 2 : 1.4)
    .attr("marker-end", d => d.kind === "dataprop" ? null : "url(#arrow-op)");

  const edgeLabel = edge.append("g").attr("class", "edge-label")
    .style("display", labelsVisible ? null : "none");
  edgeLabel.append("rect")
    .attr("fill", d => d.kind === "dataprop" ? COLORS.dpLabel : COLORS.opLabel)
    .attr("stroke", "#1f1f1f").attr("stroke-width", 0.8)
    .attr("rx", 3).attr("height", 18);
  edgeLabel.append("text")
    .attr("text-anchor", "middle").attr("dominant-baseline", "central")
    .attr("font-size", 11).attr("font-weight", 600)
    .attr("fill", "#1f1f1f").text(d => d.label);

  // ---- nodes ----
  const node = gNodes.selectAll("g.node").data(currentNodes, d => d.id)
    .join("g").attr("class", "node").attr("data-kind", d => d.kind)
    .call(d3.drag()
      .on("start", (event, d) => {{
        if (!event.active) simulation.alphaTarget(0.25).restart();
        d.fx = d.x; d.fy = d.y;
      }})
      .on("drag", (event, d) => {{ d.fx = event.x; d.fy = event.y; }})
      .on("end", (event, d) => {{
        if (!event.active) simulation.alphaTarget(0);
        if (!d.pinned) {{ d.fx = null; d.fy = null; }}
      }}));

  node.append("circle")
    .attr("fill", d => d.kind === "datatype" ? COLORS.dtFill :
      d.kind === "instance" ? TYPE_PALETTE[(d.type || "").length % TYPE_PALETTE.length] :
      COLORS.classFill)
    .attr("stroke", d => d.kind === "instance" ? COLORS.instanceStroke : COLORS.classStroke)
    .attr("stroke-width", d => d.kind === "class" ? 1.6 : 1)
    .attr("r", nodeRadius);

  // 类节点右上角实例数徽章（OntoSphere 节点卡片信息）
  node.filter(d => d.kind === "class" && d.count > 0)
    .append("text")
    .attr("class", "badge")
    .attr("x", d => nodeRadius(d) * 0.72)
    .attr("y", d => -nodeRadius(d) * 0.72)
    .attr("text-anchor", "middle").attr("dominant-baseline", "central")
    .text(d => d.count);

  node.append("text")
    .attr("text-anchor", "middle")
    .attr("y", d => nodeRadius(d) + 14)
    .attr("font-size", 12).attr("font-weight", 600)
    .attr("fill", "#1f1f1f")
    .text(d => d.label);

  // ---- tooltip / hover / click ----
  const tip = document.getElementById("wv-tip");
  node.on("mouseenter", (event, d) => {{
    tip.style.display = "block";
    tip.innerHTML = tooltipHtml(d);
    highlight(d.id);
    if (!labelsVisible) showEdgeLabelsFor(d.id);
  }}).on("mousemove", event => {{
    tip.style.left = (event.clientX + 14) + "px";
    tip.style.top = (event.clientY - 10) + "px";
  }}).on("mouseleave", () => {{
    tip.style.display = "none";
    clearHighlight();
    if (!labelsVisible) hideAllEdgeLabels();
  }}).on("click", (event, d) => {{
    event.stopPropagation();
    selectNode(d.id);
  }});

  edge.on("mouseenter", (event, d) => {{
    tip.style.display = "block";
    tip.innerHTML = edgeTooltipHtml(d);
    highlightEdge(d);
    if (!labelsVisible) {{
      d3.select(event.currentTarget).select("g.edge-label").style("display", null);
    }}
  }}).on("mousemove", event => {{
    tip.style.left = (event.clientX + 14) + "px";
    tip.style.top = (event.clientY - 10) + "px";
  }}).on("mouseleave", (event, d) => {{
    tip.style.display = "none";
    clearHighlight();
    if (!labelsVisible) {{
      d3.select(event.currentTarget).select("g.edge-label").style("display", "none");
    }}
  }});

  svg.on("click", () => deselectNode());

  // ---- force simulation ----
  applyLayout();

  updateCount();
  updateLegend();
  updateStats();
  setTimeout(() => fitView(), 150);
}}

function applyLayout() {{
  simulation && simulation.stop();
  const linkDistance = d => d.kind === "dataprop" ? 90 : 170;
  if (layoutAlgo === "radial") {{
    // 环形布局：按度数排序绕圈放置，力导向微调
    const byId = new Map(currentNodes.map(n => [n.id, n]));
    const deg = new Map(currentNodes.map(n => [n.id, 0]));
    currentEdges.forEach(e => {{
      deg.set(e.source.id, (deg.get(e.source.id) || 0) + 1);
      deg.set(e.target.id, (deg.get(e.target.id) || 0) + 1);
    }});
    const ordered = [...currentNodes].sort((a, b) =>
      (deg.get(b.id) || 0) - (deg.get(a.id) || 0));
    const R = Math.min(width, height) * 0.36;
    ordered.forEach((n, i) => {{
      const angle = (i / Math.max(1, ordered.length)) * 2 * Math.PI - Math.PI / 2;
      n.fx = width / 2 + R * Math.cos(angle);
      n.fy = height / 2 + R * Math.sin(angle);
      n.pinned = true;
    }});
    simulation = d3.forceSimulation(currentNodes)
      .force("link", d3.forceLink(currentEdges).id(d => d.id).distance(linkDistance))
      .force("collide", d3.forceCollide().radius(d => nodeRadius(d) + 24))
      .alpha(0.15);
  }} else if (layoutAlgo === "grid") {{
    const cols = Math.ceil(Math.sqrt(currentNodes.length));
    currentNodes.forEach((n, i) => {{
      n.fx = 60 + (i % cols) * (width - 120) / Math.max(1, cols - 1);
      n.fy = 60 + Math.floor(i / cols) * (height - 120) / Math.max(1, Math.ceil(currentNodes.length / cols) - 1);
      n.pinned = true;
    }});
    simulation = d3.forceSimulation(currentNodes)
      .force("collide", d3.forceCollide().radius(d => nodeRadius(d) + 8))
      .alpha(0.1);
  }} else {{
    currentNodes.forEach(d => {{ d.pinned = false; d.fx = null; d.fy = null; }});
    simulation = d3.forceSimulation(currentNodes)
      .force("link", d3.forceLink(currentEdges).id(d => d.id).distance(linkDistance))
      .force("charge", d3.forceManyBody()
        .strength(d => d.kind === "class" ? -900 : d.kind === "instance" ? -250 : -300))
      .force("collide", d3.forceCollide().radius(d => nodeRadius(d) + 24))
      .force("x", d3.forceX(width / 2).strength(0.05))
      .force("y", d3.forceY(height / 2).strength(0.05));
  }}
  simulation.on("tick", tick);
  simulation.restart();
  setTimeout(() => updateMinimap(), 200);
}}

let labelsVisible = true;

function tick() {{
  const edge = gEdges.selectAll("g.edge");
  edge.select("line")
    .attr("x1", d => shorten(d.source, d.target, false, "x"))
    .attr("y1", d => shorten(d.source, d.target, false, "y"))
    .attr("x2", d => shorten(d.source, d.target, true, "x"))
    .attr("y2", d => shorten(d.source, d.target, true, "y"));
  edge.select("g.edge-label")
    .attr("transform", d => {{
      const mx = (d.source.x + d.target.x) / 2;
      const my = (d.source.y + d.target.y) / 2;
      const w = labelWidth(d.label);
      return `translate(${{mx - w / 2}}, ${{my - 9}})`;
    }});
  edge.select("g.edge-label rect").attr("width", d => labelWidth(d.label));
  gNodes.selectAll("g.node").attr("transform", d => `translate(${{d.x}}, ${{d.y}})`);
  updateMinimap();
}}

function showEdgeLabelsFor(nodeId) {{
  gEdges.selectAll("g.edge").select("g.edge-label")
    .style("display", d =>
      d.source.id === nodeId || d.target.id === nodeId ? null : "none");
}}

function hideAllEdgeLabels() {{
  gEdges.selectAll("g.edge").select("g.edge-label").style("display", "none");
}}

function selectNode(nodeId) {{
  selectedNodeId = nodeId;
  const d = currentNodes.find(n => n.id === nodeId);
  if (!d) return;
  gNodes.selectAll("g.node").classed("selected", n => n.id === nodeId)
    .select("circle")
    .attr("stroke", n => n.id === nodeId ? COLORS.selected :
      (n.kind === "instance" ? COLORS.instanceStroke : COLORS.classStroke))
    .attr("stroke-width", n => n.id === nodeId ? 3 :
      (n.kind === "class" ? 1.6 : 1));
  highlight(nodeId);
  if (!labelsVisible) showEdgeLabelsFor(nodeId);
  updateStats(d);
}}

function deselectNode() {{
  selectedNodeId = null;
  gNodes.selectAll("g.node").classed("selected", false).select("circle")
    .attr("stroke", d => d.kind === "instance" ? COLORS.instanceStroke : COLORS.classStroke)
    .attr("stroke-width", d => d.kind === "class" ? 1.6 : 1);
  clearHighlight();
  if (!labelsVisible) hideAllEdgeLabels();
  updateStats();
}}

function shorten(a, b, isTarget, axis) {{
  if (a.x === undefined) return 0;
  const dx = b.x - a.x, dy = b.y - a.y;
  const len = Math.sqrt(dx * dx + dy * dy) || 1;
  const ra = nodeRadius(a) + 3, rb = nodeRadius(b) + 6;
  const t = isTarget ? (len - rb) / len : ra / len;
  return (isTarget ? a : a)[axis] + dx * t;
}}

function tooltipHtml(d) {{
  if (d.kind === "class") {{
    return `<b>${{d.label}}</b><br/>实例数：${{d.count}}<br/>主键：${{d.primary_key}}` +
      `<br/>属性（${{d.properties.length}}）：${{d.properties.join("、")}}` +
      (d.description ? `<br/>${{d.description}}` : "");
  }}
  if (d.kind === "datatype") {{
    return `<b>${{d.label}}</b>（数据类型）<br/>使用次数：${{d.usage}}`;
  }}
  return `<b>${{d.type}}: ${{d.label}}</b><br/>实例`;
}}

function edgeTooltipHtml(d) {{
  if (d.kind === "objectprop") {{
    return `<b>${{d.label}}</b>（对象属性）<br/>${{d.source.label}}.${{d.source_property}}` +
      ` → ${{d.target.label}}.${{d.target_property}}` +
      (d.description ? `<br/>${{d.description}}` : "");
  }}
  if (d.kind === "dataprop") {{
    return `<b>${{d.label}}</b>（数据属性）<br/>${{d.source.label}} → ${{d.target.label}}`;
  }}
  return `<b>${{d.label}}</b><br/>${{d.source.label}} → ${{d.target.label}}`;
}}

function highlight(nodeId) {{
  const direct = adjacency.get(nodeId) || new Set();
  const indirect = new Set();
  direct.forEach(n => (adjacency.get(n) || new Set()).forEach(m => {{
    if (m !== nodeId && !direct.has(m)) indirect.add(m);
  }}));
  gNodes.selectAll("g.node")
    .style("opacity", d => d.id === nodeId || direct.has(d.id) ? 1 :
      indirect.has(d.id) ? 0.55 : 0.12)
    .select("circle")
    .attr("stroke", d => d.id === nodeId || direct.has(d.id) ? COLORS.direct :
      indirect.has(d.id) ? COLORS.indirect :
      (d.kind === "instance" ? COLORS.instanceStroke : COLORS.classStroke));
  gEdges.selectAll("g.edge")
    .style("opacity", d =>
      d.source.id === nodeId || d.target.id === nodeId ? 1 : 0.08);
}}

function highlightEdge(edgeData) {{
  gNodes.selectAll("g.node")
    .style("opacity", d => d.id === edgeData.source.id || d.id === edgeData.target.id ? 1 : 0.15);
  gEdges.selectAll("g.edge")
    .style("opacity", d => d.id === edgeData.id ? 1 : 0.08);
}}

function clearHighlight() {{
  gNodes.selectAll("g.node").style("opacity", 1).select("circle")
    .attr("stroke", d => selectedNodeId === d.id ? COLORS.selected :
      (d.kind === "instance" ? COLORS.instanceStroke : COLORS.classStroke));
  gEdges.selectAll("g.edge").style("opacity", 1);
}}

function fitView() {{
  if (!currentNodes.length || currentNodes[0].x === undefined) return;
  const xs = currentNodes.map(n => n.x), ys = currentNodes.map(n => n.y);
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minY = Math.min(...ys), maxY = Math.max(...ys);
  const w = Math.max(maxX - minX, 50), h = Math.max(maxY - minY, 50);
  const scale = Math.min(width / (w + 120), height / (h + 120), 2);
  const tx = width / 2 - scale * (minX + maxX) / 2;
  const ty = height / 2 - scale * (minY + maxY) / 2;
  svg.transition().duration(300)
    .call(zoomBehavior.transform, d3.zoomIdentity.translate(tx, ty).scale(scale));
}}

const zoomBehavior = d3.zoom().scaleExtent([0.2, 4])
  .on("zoom", event => {{
    zoomLayer.attr("transform", event.transform);
    updateMinimap();
  }});
svg.call(zoomBehavior);

// ---- minimap（OntoSphere：右下角概览，点击跳转） ----
const minimapSvg = d3.select("#wv-minimap");
const MM_W = 150, MM_H = 100;
let minimapViewport = null;
function updateMinimap() {{
  if (!currentNodes.length || currentNodes[0].x === undefined) return;
  const xs = currentNodes.map(n => n.x), ys = currentNodes.map(n => n.y);
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minY = Math.min(...ys), maxY = Math.max(...ys);
  const w = Math.max(maxX - minX, 1), h = Math.max(maxY - minY, 1);
  const s = Math.min(MM_W / w, MM_H / h) * 0.9;
  const ox = (MM_W - w * s) / 2 - minX * s;
  const oy = (MM_H - h * s) / 2 - minY * s;
  minimapSvg.selectAll("circle").remove();
  minimapSvg.selectAll("circle").data(currentNodes).join("circle")
    .attr("cx", d => d.x * s + ox).attr("cy", d => d.y * s + oy)
    .attr("r", 1.5)
    .attr("fill", d => d.kind === "datatype" ? COLORS.dtFill :
      d.kind === "instance" ? TYPE_PALETTE[(d.type || "").length % TYPE_PALETTE.length] :
      COLORS.classFill)
    .attr("stroke", "none");
  const t = d3.zoomTransform(svg.node());
  const vw = width / t.k, vh = height / t.k;
  minimapSvg.selectAll("rect").remove();
  minimapSvg.append("rect")
    .attr("x", (-t.x / t.k) * s + ox).attr("y", (-t.y / t.k) * s + oy)
    .attr("width", vw * s).attr("height", vh * s)
    .attr("fill", "none").attr("stroke", COLORS.direct).attr("stroke-width", 1);
}}
minimapSvg.attr("pointer-events", "all").style("cursor", "pointer")
  .on("click", (event) => {{
    if (!currentNodes.length || currentNodes[0].x === undefined) return;
    const rect = minimapSvg.node().getBoundingClientRect();
    const mx = event.clientX - rect.left, my = event.clientY - rect.top;
    const xs = currentNodes.map(n => n.x), ys = currentNodes.map(n => n.y);
    const minX = Math.min(...xs), maxX = Math.max(...xs);
    const minY = Math.min(...ys), maxY = Math.max(...ys);
    const w = Math.max(maxX - minX, 1), h = Math.max(maxY - minY, 1);
    const s = Math.min(MM_W / w, MM_H / h) * 0.9;
    const ox = (MM_W - w * s) / 2 - minX * s;
    const oy = (MM_H - h * s) / 2 - minY * s;
    const gx = (mx - ox) / s, gy = (my - oy) / s;
    const t = d3.zoomTransform(svg.node());
    svg.transition().duration(300)
      .call(zoomBehavior.transform,
        d3.zoomIdentity.translate(width / 2 - t.k * gx, height / 2 - t.k * gy).scale(t.k));
  }});

function updateCount() {{
  const m = DATA.meta;
  const el = document.getElementById("wv-count");
  if (mode === "tbox") {{
    el.textContent = `${{m.class_count}} 类 · ${{m.objectprop_count}} 关系 · ${{m.dataprop_count}} 属性`;
  }} else {{
    el.textContent = `${{m.instance_count}} 实例` +
      (DATA.abox.truncated ? `（已截断至 ${{m.abox_node_limit}}）` : "");
  }}
}}

function updateStats(focus) {{
  const el = document.getElementById("wv-stats");
  const m = DATA.meta;
  let html = `<b>统计</b><br/>类 ${{m.class_count}} · 关系 ${{m.objectprop_count}}<br/>` +
    `属性 ${{m.dataprop_count}} · 实例 ${{m.instance_count}}`;
  if (focus) {{
    const deg = (adjacency.get(focus.id) || new Set()).size;
    html += `<br/><b>选中</b><br/>${{focus.label}}<br/>度数 ${{deg}}`;
    if (focus.kind === "class") html += ` · 实例 ${{focus.count}}`;
  }}
  el.innerHTML = html;
}}

function updateLegend() {{
  const el = document.getElementById("wv-legend");
  if (mode === "tbox") {{
    el.innerHTML =
      `<div class="row"><span class="sw circle" style="background:${{COLORS.classFill}}"></span>类（业务对象）</div>` +
      `<div class="row"><span class="sw" style="background:${{COLORS.dtFill}}"></span>数据类型</div>` +
      `<div class="row"><span class="sw" style="background:${{COLORS.opLabel}}"></span>对象属性</div>` +
      `<div class="row"><span class="sw" style="background:${{COLORS.dpLabel}}"></span>数据属性</div>`;
  }} else {{
    el.innerHTML =
      `<div class="row"><span class="sw circle" style="background:${{COLORS.instanceFill}}"></span>实例（按类型着色）</div>` +
      `<div class="row"><span class="sw" style="background:#ffffff"></span>关系边</div>`;
  }}
}}

// ---- toolbar ----
document.getElementById("btn-tbox").onclick = () => {{
  if (mode === "tbox") return;
  mode = "tbox";
  document.getElementById("btn-tbox").classList.add("active");
  document.getElementById("btn-abox").classList.remove("active");
  renderGraph();
}};
document.getElementById("btn-abox").onclick = () => {{
  if (mode === "abox") return;
  mode = "abox";
  document.getElementById("btn-abox").classList.add("active");
  document.getElementById("btn-tbox").classList.remove("active");
  renderGraph();
}};
document.getElementById("btn-fit").onclick = () => fitView();
document.getElementById("wv-layout").onchange = (event) => {{
  layoutAlgo = event.target.value;
  applyLayout();
  setTimeout(() => fitView(), 200);
}};
document.getElementById("btn-layout").onclick = () => {{
  if (layoutAlgo === "force") {{
    currentNodes.forEach(d => {{ d.pinned = false; d.fx = null; d.fy = null; }});
  }}
  applyLayout();
}};
const btnDataprop = document.getElementById("btn-dataprop");
btnDataprop.classList.toggle("active", datapropVisible);
btnDataprop.onclick = () => {{
  datapropVisible = !datapropVisible;
  btnDataprop.classList.toggle("active", datapropVisible);
  renderGraph();
}};
const btnLabels = document.getElementById("btn-labels");
btnLabels.onclick = () => {{
  labelsVisible = !labelsVisible;
  btnLabels.classList.toggle("active", labelsVisible);
  gEdges.selectAll("g.edge").select("g.edge-label")
    .style("display", labelsVisible ? null : "none");
}};
document.getElementById("btn-png").onclick = () => {{
  const serializer = new XMLSerializer();
  const svgEl = svg.node().cloneNode(true);
  svgEl.setAttribute("width", width);
  svgEl.setAttribute("height", height);
  const blob = new Blob([serializer.serializeToString(svgEl)],
    {{type: "image/svg+xml;charset=utf-8"}});
  const url = URL.createObjectURL(blob);
  const img = new Image();
  img.onload = () => {{
    const canvas = document.createElement("canvas");
    canvas.width = width * 2; canvas.height = height * 2;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#f5f5f5";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const a = document.createElement("a");
    a.download = "ontology_graph.png";
    a.href = canvas.toDataURL("image/png");
    a.click();
    URL.revokeObjectURL(url);
  }};
  img.src = url;
}};

// ---- search（OntoSphere：Enter 循环跳转匹配 + 徽章计数） ----
function updateSearchBadge() {{
  const el = document.getElementById("wv-search-badge");
  if (!searchMatches.length) {{ el.textContent = ""; return; }}
  el.textContent = `${{searchIndex + 1}}/${{searchMatches.length}}`;
}}

function focusNode(d) {{
  if (d.x === undefined) return;
  const t = d3.zoomTransform(svg.node());
  const k = Math.max(t.k, 1.2);
  svg.transition().duration(400)
    .call(zoomBehavior.transform,
      d3.zoomIdentity.translate(width / 2 - k * d.x, height / 2 - k * d.y).scale(k));
  selectNode(d.id);
}}

const searchInput = document.getElementById("wv-search");
searchInput.addEventListener("input", event => {{
  const query = event.target.value.trim().toLowerCase();
  if (!query) {{
    searchMatches = []; searchIndex = -1;
    updateSearchBadge();
    deselectNode();
    return;
  }}
  searchMatches = currentNodes.filter(n =>
    String(n.label).toLowerCase().includes(query) ||
    String(n.id).toLowerCase().includes(query));
  searchIndex = searchMatches.length ? 0 : -1;
  updateSearchBadge();
  if (searchMatches.length) focusNode(searchMatches[0]);
}});
searchInput.addEventListener("keydown", event => {{
  if (event.key !== "Enter" || !searchMatches.length) return;
  event.preventDefault();
  searchIndex = (searchIndex + 1) % searchMatches.length;
  updateSearchBadge();
  focusNode(searchMatches[searchIndex]);
}});

renderGraph();
</script>
</body>
</html>
"""
