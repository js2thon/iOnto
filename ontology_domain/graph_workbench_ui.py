"""知识图谱工作台 UI（RDF 投影 / SHACL 校验 / 推理 / ontosphere 画布 / 编辑审核）。

Phase 1: SHACL 校验报告面板。
Phase 2: OWL-RL 推理 + ontosphere 画布嵌入。
Phase 3: 编辑提案审核队列。

页面遵循 mapping_workbench_ui.py 的模式：前置检查 → 指标 → Tabs。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from ontology_domain import OntologySchema, SQLiteOntologyRepository
from ontology_domain.instances import OntologyInstance
from ontology_domain.mapping_workbench import load_latest_schema
from ontology_domain.rdf_projection import (
    ProjectionError, export_trig, export_turtle, run_shacl_validation,
)


def _load_v5_schema() -> OntologySchema | None:
    """加载知识图谱工作台使用的 V5 Schema（与建模结果联动）。

    优先级：
    1. 会话内最新 autogen schema（数据加载或建模重建时生成，与当前
       建模结果一致）；
    2. SQLite 持久化的最新版本（load_latest_schema，legacy 派生 id）；
    3. 当该版本没有任何实例（映射尚未执行成功）时，回退到仓库中最近
       一个带成功运行实例的 schema 版本，让 A-Box 在旧数据上仍可演示。
    """
    legacy_ontology = st.session_state.get("ontology_v2")
    raw_data = st.session_state.get("raw_data_v2") or {}
    if legacy_ontology is None or not raw_data:
        return None
    repository = SQLiteOntologyRepository()

    autogen = st.session_state.get("v5_autogen_schema")
    if autogen is not None:
        # 会话内 autogen 版本可能尚未持久化成功（如保存被门禁拒绝），
        # 重新从仓库取该 ontology_id 的最新版本保证一致。
        try:
            versions = repository.list_schema_versions(autogen.ontology_id)
            if versions:
                latest = max(int(v["version"]) for v in versions)
                if latest >= autogen.version:
                    return repository.load_schema(autogen.ontology_id, latest)
        except Exception:
            pass
        return autogen

    schema = load_latest_schema(legacy_ontology, repository)
    if _load_instances(schema, repository):
        return schema
    fallback = _latest_schema_with_instances(repository)
    return fallback or schema


def _latest_schema_with_instances(repository: SQLiteOntologyRepository) -> OntologySchema | None:
    """Find the most recent schema version that has a succeeded mapping run.

    Uses the same legacy-derived ontology id as schema_autogen/legacy_adapter
    so the fallback actually matches persisted versions.
    """
    from ontology_domain.schema_autogen import legacy_ontology_id

    ontology_id = legacy_ontology_id()
    try:
        rows = repository.list_schema_versions(ontology_id)
    except Exception:
        return None
    for row in sorted(rows, key=lambda r: int(r["version"]), reverse=True):
        try:
            schema = repository.load_schema(ontology_id, int(row["version"]))
        except Exception:
            continue
        if _load_instances(schema, repository):
            return schema
    return None


def _load_instances(schema: OntologySchema, repository: SQLiteOntologyRepository) -> List[OntologyInstance]:
    """从最近一次成功 mapping run 载入实例（OntologyInstance 对象）。"""
    runs = repository.list_mapping_runs(schema.ontology_id, schema.version, limit=1)
    if not runs:
        return []
    run = repository.load_mapping_run(runs[0]["run_id"])
    instances: List[OntologyInstance] = []
    for raw in (run.get("instances") or {}).values():
        try:
            instances.append(OntologyInstance(
                id=raw["id"],
                object_type_id=raw["object_type_id"],
                identity_values=raw.get("identity_values") or {},
                properties=raw.get("properties") or {},
                relationship_refs=raw.get("relationship_refs") or {},
                ontology_id=raw.get("ontology_id"),
                ontology_version=int(raw.get("ontology_version", 1)),
                mapping_versions=raw.get("mapping_versions") or {},
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return instances



def _render_tbox_source_badge() -> None:
    status = st.session_state.get("v5_tbox_status") or {}
    schema = st.session_state.get("v5_autogen_schema")
    if status.get("ok") is False:
        st.warning(
            "最近一次 TBox 生成失败"
            + (f"：{status.get('error')}" if status.get("error") else "")
            + "。画布可能回退到仓库中的历史 Schema。"
        )
        return
    if schema is not None:
        src = status.get("source") or schema.metadata.get("tbox_source") or "autogen"
        st.caption(f"TBox 绑定 · 来源={src} · v{schema.version}")


def render_graph_workbench() -> None:
    st.subheader("知识图谱工作台")
    _render_tbox_source_badge()

    legacy_ontology = st.session_state.get("ontology_v2")
    if legacy_ontology is not None and getattr(legacy_ontology, "virtual_source", None) is not None:
        st.info(
            "当前为虚拟模式（OBDA）：实例在查询时实时访问源，"
            "知识图谱工作台的 SHACL/推理/画布/导出需要物化实例，暂不支持虚拟模式。"
            "请在数据源页改用「加载选中表并自动生成本体」。"
        )
        return

    schema = _load_v5_schema()
    if schema is None:
        st.info("请先在「数据源」加载数据，并在「本体建模」生成本体。")
        return

    repository = SQLiteOntologyRepository()
    instances = _load_instances(schema, repository)

    metric_cols = st.columns(4)
    metric_cols[0].metric("业务对象", len(schema.object_types))
    metric_cols[1].metric("属性", len(schema.properties))
    metric_cols[2].metric("关系", len(schema.relationships))
    metric_cols[3].metric("实例", len(instances))

    tab_shacl, tab_reasoning, tab_canvas, tab_review, tab_export = st.tabs(
        ["SHACL 校验", "OWL-RL 推理", "图谱画布", "编辑审核", "RDF 导出"]
    )

    with tab_shacl:
        _render_shacl_panel(schema, instances)

    with tab_reasoning:
        _render_reasoning_panel(schema, instances)

    with tab_canvas:
        _render_canvas_panel(schema, instances, repository)

    with tab_review:
        _render_review_panel(schema, instances, repository)

    with tab_export:
        _render_export_panel(schema, instances)


def _render_shacl_panel(schema: OntologySchema, instances: List[OntologyInstance]) -> None:
    if not instances:
        st.info("当前本体版本尚无实例（需在映射工作台正式执行后生成）。SHACL 校验针对实例数据。")
        return

    shacl_constraints = [c for c in schema.constraints.values() if c.validation_engine == "shacl"]
    st.caption(
        f"结构规则（类型/基数/枚举）自动生成；显式 SHACL 约束 {len(shacl_constraints)} 条。"
    )

    if st.button("运行 SHACL 校验", type="primary", key="gw_shacl_run"):
        try:
            with st.spinner("SHACL 校验中…"):
                report = run_shacl_validation(schema, instances)
            st.session_state.gw_shacl_report = report
        except ProjectionError as exc:
            st.error(f"SHACL 校验失败：{exc}")
        except Exception as exc:
            st.error(f"SHACL 校验失败：{exc}")

    report = st.session_state.get("gw_shacl_report")
    if not report:
        return

    if report.get("skipped"):
        st.warning(f"已跳过校验（{report['skipped']}，三元组 {report.get('triple_count', 0)}）。")
        return

    if report["conformance"]:
        st.success(f"校验通过：{report['triple_count']} 个三元组全部符合 SHACL Shapes。")
        return

    results = report["results"]
    st.error(f"发现 {len(results)} 个违规。")
    st.dataframe(
        pd.DataFrame([
            {
                "实例": r["focus_instance_id"],
                "路径": r["path"],
                "值": r["value"],
                "严重级": r["severity"],
                "约束": r["constraint_id"] or "（结构规则）",
                "消息": r["message"],
            }
            for r in results
        ]),
        use_container_width=True,
        hide_index=True,
    )


def _render_export_panel(schema: OntologySchema, instances: List[OntologyInstance]) -> None:
    from ontology_domain.canvas_server import ensure_data_dir, get_canvas_server

    export_mode = st.radio(
        "导出格式",
        options=["turtle", "trig"],
        format_func={"turtle": "Turtle（T-Box + A-Box）", "trig": "TriG（含推理命名图）"}.get,
        horizontal=True,
        key="gw_export_mode",
    )

    if export_mode == "trig":
        inferred = st.session_state.get("gw_reasoning_inferred")
        try:
            trig = export_trig(schema, instances, inferred=inferred)
        except ProjectionError as exc:
            st.error(f"导出失败：{exc}")
            return
        st.caption(
            f"TriG 共 {len(trig)} 字符：urn:ionto:data（T-Box + A-Box）"
            + (" + urn:ionto:inferred（推理图）" if inferred is not None else "")
            + "。可直接拖入 Ontosphere 或用 rdfUrl 加载。"
        )
        st.code(trig, language="turtle")
        st.download_button(
            "下载 TriG 文件",
            data=trig,
            file_name=f"ionto_{schema.ontology_id.replace(':', '_')}_v{schema.version}.trig",
            mime="application/trig",
            key="gw_download_trig",
        )
        _render_ontosphere_roundtrip(schema, trig, "trig")
        return

    try:
        turtle = export_turtle(schema, instances)
    except ProjectionError as exc:
        st.error(f"导出失败：{exc}")
        return
    st.caption(
        f"Turtle 共 {len(turtle)} 字符"
        + ("（含 T-Box 与 A-Box）" if instances else "（仅 T-Box，尚无实例）")
        + "。"
    )
    st.code(turtle, language="turtle")
    st.download_button(
        "下载 Turtle 文件",
        data=turtle,
        file_name=f"ionto_{schema.ontology_id.replace(':', '_')}_v{schema.version}.ttl",
        mime="text/turtle",
        key="gw_download_turtle",
    )
    _render_ontosphere_roundtrip(schema, turtle, "turtle")


def _render_ontosphere_roundtrip(
    schema: OntologySchema, content: str, fmt: str
) -> None:
    """Ontosphere 精炼往返：推送当前版本 → 在 Ontosphere 中精炼 → 回写 iOnto。"""
    from ontology_domain.canvas_server import ensure_data_dir, get_canvas_server

    with st.expander("在 Ontosphere 中精炼（往返闭环）", expanded=False):
        st.caption(
            "把当前版本推送到本地 Ontosphere 实例进行专业精炼"
            "（画布编辑、OWL 2 DL 推理、SHACL 验证）；"
            "精炼后导出的 Turtle/TriG 可回写 iOnto 生成新版本。"
        )

        c_push, c_open = st.columns(2)
        pushed_url = st.session_state.get("gw_ontosphere_pushed_url")
        with c_push:
            if st.button("推送到 Ontosphere", type="primary", key="gw_push_ontosphere"):
                try:
                    data_dir = ensure_data_dir()
                    file_name = (
                        f"ionto_{schema.ontology_id.replace(':', '_')}"
                        f"_v{schema.version}_refine.{fmt}"
                    )
                    (data_dir / file_name).write_text(content, encoding="utf-8")
                    server = get_canvas_server()
                    pushed_url = server.data_url(file_name)
                    st.session_state.gw_ontosphere_pushed_url = pushed_url
                    st.success(f"已推送：{file_name}")
                except Exception as exc:
                    st.error(f"推送失败：{exc}")

        with c_open:
            if pushed_url:
                server = get_canvas_server()
                canvas_url = server.canvas_url(
                    pushed_url, view_mode="tbox",
                    ontology_url=pushed_url,
                )
                st.link_button(
                    "打开 Ontosphere 精炼",
                    canvas_url,
                    use_container_width=True,
                )
            else:
                st.info("先推送当前版本，再打开 Ontosphere。")

        _render_ontosphere_writeback(schema)


def _render_ontosphere_writeback(schema: OntologySchema) -> None:
    """从 Ontosphere 导出的 RDF 回写 iOnto（生成新 V5 版本）。"""
    from ontology_domain.rdf_projection import import_refined_rdf

    uploaded = st.file_uploader(
        "上传 Ontosphere 精炼后的 RDF 文件",
        type=["ttl", "trig", "turtle"],
        key="gw_ontosphere_writeback_upload",
    )
    if uploaded is None:
        return

    try:
        content = uploaded.read().decode("utf-8")
    except UnicodeDecodeError:
        st.error("文件不是 UTF-8 文本。")
        return

    if st.button("回写为新版本", type="primary", key="gw_writeback_apply"):
        try:
            with st.spinner("解析精炼后的 RDF 并生成新版本…"):
                repository = SQLiteOntologyRepository()
                new_schema = import_refined_rdf(
                    schema, content, repository,
                    source="ontosphere_refine",
                )
            st.session_state.v5_autogen_schema = new_schema
            st.success(
                f"已回写为版本 {new_schema.version}："
                f"{len(new_schema.object_types)} 业务对象 · "
                f"{len(new_schema.properties)} 属性 · "
                f"{len(new_schema.relationships)} 关系。"
            )
            st.rerun()
        except ProjectionError as exc:
            st.error(f"回写失败：{exc}")
        except Exception as exc:
            st.error(f"回写失败：{exc}")


def _render_reasoning_panel(schema: OntologySchema, instances: List[OntologyInstance]) -> None:
    from ontology_domain.reasoning import run_owlrl

    if not instances:
        st.info("尚无实例可推理（需在映射工作台正式执行后生成）。")
        return

    st.caption(
        "Python 侧 owlrl 推理为权威结果（可导出、参与发布门禁）；"
        "画布内 ontosphere N3 推理仅为交互式即时预览（未持久化）。"
    )

    if st.button("运行 OWL-RL 推理", type="primary", key="gw_reasoning_run"):
        try:
            with st.spinner("OWL-RL 闭包计算中…"):
                report = run_owlrl(schema, instances)
            st.session_state.gw_reasoning_report = {
                "skipped": report["skipped"],
                "asserted_count": report["asserted_count"],
                "inferred_count": report["inferred_count"],
                "duration_ms": report["duration_ms"],
            }
            st.session_state.gw_reasoning_inferred = report["inferred"]
        except Exception as exc:
            st.error(f"推理失败：{exc}")

    report = st.session_state.get("gw_reasoning_report")
    if not report:
        return

    if report.get("skipped"):
        st.warning(
            f"已跳过推理（{report['skipped']}，断言三元组 {report['asserted_count']} 超过上限）。"
        )
        return

    c1, c2, c3 = st.columns(3)
    c1.metric("断言三元组", report["asserted_count"])
    c2.metric("推断三元组", report["inferred_count"])
    c3.metric("耗时", f"{report['duration_ms']} ms")

    inferred = st.session_state.get("gw_reasoning_inferred")
    if inferred is not None and len(inferred) > 0:
        with st.expander("推断三元组（urn:ionto:inferred）", expanded=False):
            st.code(inferred.serialize(format="turtle"), language="turtle")


def _render_canvas_panel(
    schema: OntologySchema,
    instances: List[OntologyInstance],
    repository: SQLiteOntologyRepository,
) -> None:
    from ontology_domain.canvas_server import (
        ensure_data_dir, get_canvas_server,
    )
    from ontology_domain.rdf_projection import translate_canvas_tool_call

    try:
        turtle = export_turtle(schema, instances)
    except ProjectionError as exc:
        st.error(f"投影失败：{exc}")
        return

    data_dir = ensure_data_dir()
    file_name = f"ionto_{schema.ontology_id.replace(':', '_')}_v{schema.version}.ttl"
    (data_dir / file_name).write_text(turtle, encoding="utf-8")
    # T-Box-only export for ontosphere's ?ontology= parameter: the schema
    # graph loads separately so the T-Box view works even without instances.
    tbox_file_name = f"ionto_{schema.ontology_id.replace(':', '_')}_v{schema.version}_tbox.ttl"
    try:
        tbox_turtle = export_turtle(schema, [], include_schema=True)
        (data_dir / tbox_file_name).write_text(tbox_turtle, encoding="utf-8")
    except ProjectionError:
        tbox_file_name = None

    server = get_canvas_server()
    rdf_url = server.data_url(file_name)
    ontology_url = server.data_url(tbox_file_name) if tbox_file_name else None

    view_mode = st.radio(
        "画布视图",
        options=["abox", "tbox"],
        format_func={"abox": "A-Box（实例）", "tbox": "T-Box（模式）"}.get,
        horizontal=True,
        key="gw_canvas_view_mode",
    )
    if not instances and view_mode == "abox":
        st.info("尚无实例（需在映射工作台正式执行后生成）；T-Box 视图可查看自动生成的业务对象与关系。")

    canvas_url = server.canvas_url(rdf_url, view_mode=view_mode, ontology_url=ontology_url)

    st.caption(
        f"画布由本地静态服务提供（{server.base_url}），数据经 RDF 投影导出后由 "
        "ontosphere 加载。支持拖拽编辑、布局、聚类与大图交互。"
    )

    # Canvas edits arrive as MCP tool calls relayed through the bridge.
    # st.components.v1.html cannot receive return values, so the bridge
    # posts tool calls to a small HTTP endpoint on the canvas server and
    # we poll the captured calls on each rerun.
    captured = _poll_canvas_edits(server)
    if captured:
        _stage_canvas_edits(schema, instances, repository, captured)

    if st.button("同步画布编辑到审核队列", key="gw_canvas_sync"):
        st.rerun()

    component_html = _build_canvas_component_html(server, canvas_url)
    st.components.v1.html(component_html, height=760, scrolling=False)


def _poll_canvas_edits(server) -> List[Dict[str, Any]]:
    """Fetch and clear canvas tool calls captured by the bridge endpoint."""
    import urllib.request

    try:
        with urllib.request.urlopen(
            f"{server.base_url}/ionto/edits?nonce={server.nonce}", timeout=2
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload.get("calls") or []
    except Exception:
        return []


def _stage_canvas_edits(
    schema: OntologySchema,
    instances: List[OntologyInstance],
    repository: SQLiteOntologyRepository,
    captured: List[Dict[str, Any]],
) -> None:
    from ontology_domain.edit_plan import EditPlan, validate_edit_plan
    from ontology_domain.rdf_projection import CanvasEditTranslationError

    for call in captured:
        tool = call.get("tool")
        params = call.get("params") or {}
        if tool == "graphState":
            # State snapshots are diffed against the projection, not staged
            # directly; the direct tool-call path covers explicit edits.
            _diff_graph_state(schema, instances, params)
            continue
        try:
            operations = translate_canvas_tool_call(schema, instances, tool, params)
        except CanvasEditTranslationError as exc:
            st.warning(f"画布编辑被拒绝（{tool}）：{exc}")
            continue
        plan = EditPlan(
            base_ontology_id=schema.ontology_id,
            base_ontology_version=schema.version,
            operations=operations,
            source="canvas",
            rationale=f"画布操作 {tool}",
        )
        errors = validate_edit_plan(schema, {i.id: i for i in instances}, plan)
        if errors:
            st.warning(f"画布编辑校验未通过（{tool}）：{'；'.join(errors)}")
            continue
        try:
            repository.save_edit_proposal(
                schema.ontology_id, schema.version, plan.to_dict(),
                source="canvas", diff={"tool": tool, "params": params},
            )
            st.toast(f"画布编辑已进入审核队列：{tool}")
        except Exception as exc:
            st.error(f"暂存画布编辑失败：{exc}")


def _diff_graph_state(
    schema: OntologySchema, instances: List[OntologyInstance], state: Dict[str, Any],
) -> None:
    """Compare a canvas state snapshot with the current projection.

    Nodes/links present on the canvas but absent from the projection are
    user-created canvas edits; they are surfaced as a hint (not staged
    automatically) because the snapshot lacks the property detail needed
    for a lossless edit plan. The direct tool-call path (addNode etc.)
    carries full parameters and stages automatically.
    """
    from ontology_domain.rdf_projection import ProjectionContext

    ctx = ProjectionContext(schema.ontology_id)
    known_iris = set()
    for object_type in schema.object_types:
        known_iris.add(str(ctx.uri_for(object_type)))
    for inst in instances:
        known_iris.add(str(ctx.uri_for(inst.id)))

    canvas_nodes = state.get("nodes") or []
    unknown = [
        node for node in canvas_nodes
        if isinstance(node, dict) and node.get("iri") not in known_iris
    ]
    if unknown:
        st.info(
            f"画布上有 {len(unknown)} 个投影之外的新节点（如需入库，请在「编辑审核」"
            "提交对应编辑计划，或通过画布 MCP 工具调用以携带完整参数）。"
        )


def _build_canvas_component_html(server, canvas_url: str) -> str:
    """Inline the bridge page (index.html) with session parameters.

    st.components.v1.html renders a srcdoc iframe; the bridge page then
    loads the real-origin ontosphere iframe and the same-origin
    BroadcastChannel bridge document. Parameters are injected as a
    data-attribute consumed by the page script.
    """
    from pathlib import Path
    from urllib.parse import quote

    frontend = Path(__file__).parent / "ontosphere_component" / "frontend" / "index.html"
    html = frontend.read_text(encoding="utf-8")
    params = "&".join([
        f"canvasUrl={quote(canvas_url, safe='')}",
        f"nonce={quote(server.nonce, safe='')}",
        f"origin={quote(server.base_url, safe='')}",
        "key=ionto_canvas",
    ])
    marker = '<div id="status">canvas: starting…</div>'
    injected = (
        f'<div id="status">canvas: starting…</div>'
        f'<script>window.__IONTO_PARAMS__ = "{params}";</script>'
    )
    return html.replace(marker, injected)


def _render_review_panel(
    schema: OntologySchema,
    instances: List[OntologyInstance],
    repository: SQLiteOntologyRepository,
) -> None:
    from ontology_domain.edit_plan import (
        EditPlanError, apply_edit_plan, parse_edit_plan, validate_edit_plan,
    )

    st.caption(
        "画布与 LLM 的编辑提案在此排队：计划先经确定性白名单校验，"
        "人工批准后才写入 SQLite（与映射契约同一门禁模式）。"
    )

    # ---- LLM 编辑计划提交 ----
    with st.expander("提交 LLM 编辑计划（JSON）", expanded=False):
        plan_text = st.text_area(
            "EditPlan JSON",
            value=st.session_state.get("gw_edit_plan_text", ""),
            height=180,
            key="gw_edit_plan_input",
            placeholder='{"intent": "edit_ontology", "operations": [{"op": "add_instance", ...}]}',
        )
        if st.button("校验并暂存提案", key="gw_edit_plan_submit"):
            try:
                raw = json.loads(plan_text)
                raw.setdefault("base_ontology_id", schema.ontology_id)
                raw.setdefault("base_ontology_version", schema.version)
                raw.setdefault("source", "llm")
                plan = parse_edit_plan(raw)
                errors = validate_edit_plan(schema, {i.id: i for i in instances}, plan)
                if errors:
                    st.error("校验未通过：\n- " + "\n- ".join(errors))
                else:
                    staged = repository.save_edit_proposal(
                        schema.ontology_id, schema.version, plan.to_dict(),
                        source="llm",
                        diff={"operations": plan.operations},
                    )
                    st.success(f"提案已暂存：{staged['proposal_id']}")
                    st.rerun()
            except json.JSONDecodeError as exc:
                st.error(f"JSON 解析失败：{exc}")
            except EditPlanError as exc:
                st.error(f"计划校验失败：{exc}")

    # ---- 待审提案队列 ----
    proposals = repository.list_edit_proposals(
        schema.ontology_id, schema.version, status="pending"
    )
    if not proposals:
        st.info("暂无待审提案。")
        return

    st.markdown(f"**待审提案**（{len(proposals)} 个）")
    st.dataframe(
        pd.DataFrame([
            {
                "提案": p["proposal_id"],
                "来源": p["source"],
                "创建时间": (p["created_at"] or "")[:19].replace("T", " "),
                "校验和": (p["plan_checksum"] or "")[:20],
            }
            for p in proposals
        ]),
        use_container_width=True,
        hide_index=True,
    )

    selected_id = st.selectbox(
        "选择提案", [p["proposal_id"] for p in proposals], key="gw_review_select"
    )
    if not selected_id:
        return

    try:
        proposal = repository.load_edit_proposal(selected_id)
    except Exception as exc:
        st.error(f"读取提案失败：{exc}")
        return

    st.markdown("**计划内容**")
    st.json({
        "plan_version": proposal.get("plan_version"),
        "source": proposal.get("source"),
        "operations": proposal.get("operations"),
        "rationale": proposal.get("rationale"),
    })

    # Re-validate against the current state before approval.
    try:
        plan = parse_edit_plan(proposal)
        errors = validate_edit_plan(schema, {i.id: i for i in instances}, plan)
    except EditPlanError as exc:
        errors = [str(exc)]
    if errors:
        st.warning("按当前本体状态复检未通过（数据可能已变化）：\n- " + "\n- ".join(errors))

    c1, c2 = st.columns(2)
    with c1:
        if st.button("批准并应用", type="primary", disabled=bool(errors), key="gw_approve"):
            try:
                outcome = apply_edit_plan(
                    schema, {i.id: i for i in instances}, plan,
                    plan_checksum=proposal["plan_checksum"],
                )
                repository.save_schema(outcome["schema"])
                persisted = repository.save_agent_edit_run(
                    outcome["schema"], outcome["result"]
                )
                repository.set_edit_proposal_status(
                    selected_id, "applied", applied_run_id=persisted["run_id"]
                )
                st.success(
                    f"已应用：运行 {persisted['run_id']}，"
                    f"实例 {persisted['instance_count']} 个。"
                )
                st.rerun()
            except (EditPlanError, Exception) as exc:
                st.error(f"应用失败：{exc}")
    with c2:
        if st.button("驳回", key="gw_reject"):
            try:
                repository.set_edit_proposal_status(selected_id, "rejected")
                st.warning("提案已驳回。")
                st.rerun()
            except Exception as exc:
                st.error(f"驳回失败：{exc}")
