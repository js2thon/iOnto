"""Deterministic ontology query pipeline.

The LLM is limited to semantic interpretation and final wording. All data access,
query execution, validation and evidence assembly are deterministic Python code.
"""
from __future__ import annotations

import hashlib
import json
import operator
import re
from typing import Any, Dict, List, Optional, Tuple

import networkx as nx


PLAN_VERSION = "1.2"
ALLOWED_INTENTS = {"lookup", "search", "count", "neighbors", "path", "aggregate",
                   "search_neighbors"}
AGGREGATE_FUNCTIONS = {"sum", "avg", "min", "max", "count"}
FILTER_OPERATORS = {
    "eq": operator.eq, "ne": operator.ne, "gt": operator.gt,
    "gte": operator.ge, "lt": operator.lt, "lte": operator.le,
}
# 模型输出漂移时 filters 字段名的常见别名
FILTER_FIELD_ALIASES = {"field": "property", "column": "property", "attr": "property",
                        "op": "operator", "operation": "operator"}


class QueryPlanError(ValueError):
    """Raised when an LLM-proposed plan is invalid against the ontology."""


def ontology_schema(ontology: Any) -> Dict[str, Any]:
    return {
        "object_types": {
            name: {
                "primary_key": info.get("primary_key"),
                "properties": list(info.get("properties") or []),
                "description": info.get("description", ""),
            }
            for name, info in ontology.object_types.items()
        },
        "relations": {
            name: {
                "source": info.get("source"),
                "target": info.get("target"),
                "description": info.get("description", ""),
            }
            for name, info in ontology.link_types.items()
        },
    }


def _json_object(text: str) -> Dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        # 模型输出被截断/非法 JSON 时也走重试路径，而不是直接冒泡
        raise QueryPlanError(f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise QueryPlanError("模型返回的查询计划必须是 JSON 对象")
    return data


def _normalize_filters(raw: Any) -> Any:
    """归一化 filters 字段名漂移（field/op 等别名 → property/operator）。"""
    if not isinstance(raw, list):
        return raw
    normalized = []
    for item in raw:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        fixed = dict(item)
        for alias, canonical in FILTER_FIELD_ALIASES.items():
            if alias in fixed and canonical not in fixed:
                fixed[canonical] = fixed.pop(alias)
        normalized.append(fixed)
    return normalized


def interpret_question(client: Any, model: str, question: str, ontology: Any) -> Dict[str, Any]:
    """Ask the LLM for a plan only; it receives schema, never data-access tools.

    校验失败时把错误信息带回模型重试一次（共最多 2 次调用），
    吸收模型输出漂移（字段别名、intent 缺失等）造成的随机失败。
    """
    schema = ontology_schema(ontology)
    system = (
        "你是本体查询意图解析器。你只能输出一个 JSON 查询计划，不得回答用户问题，"
        "不得调用工具，不得虚构本体类型、属性或关系。只能使用下列 intent："
        "lookup（按主键取对象）、search（关键词搜索）、count（计数）、"
        "neighbors（查对象关联对象）、path（查两个对象间路径）、"
        "aggregate（聚合计算：sum/avg/min/max/count，可选 group_by 分组）、"
        "search_neighbors（按非主键属性或关键词找到源对象，再沿关系查其邻居）。"
        "过滤器仅支持 eq/ne/gt/gte/lt/lte/contains，"
        "每个过滤条件必须用字段名 property、operator、value。"
        "JSON 字段：intent,target_type,primary_key,keyword,filters,source_type,"
        "source_pk,target_type_to,target_pk,relation_type,direction,limit,"
        "aggregate_function,aggregate_property,group_by。"
        "不确定时用 null；不要猜测主键。"
        "当用户要求列出/查找某类对象但没有具体关键词时，使用 search，keyword 设为空字符串，"
        "表示按对象类型列出；不得因为没有关键词而编造关键词。"
        "当用户要求求和/平均/最大/最小/分组统计时，使用 aggregate，"
        "aggregate_function 取 sum/avg/min/max/count，aggregate_property 为被聚合属性"
        "（count 可为 null），group_by 为分组属性（可为 null）。"
        "当用户按姓名/名称等非主键属性询问某对象的信息（如“张三的X是多少”“张三汇报给谁”），"
        "使用 search 并用 filters 按该属性 eq 过滤（如 property=姓名属性, operator=eq, "
        "value=该名称），不要用 neighbors/path（它们需要主键）。"
        "当用户按姓名/名称询问某对象关联的另一类对象（如“张三属于哪个部门”“张三汇报给谁”，"
        "且答案在另一张表/另一类对象里），使用 search_neighbors：source_type=源对象类型，"
        "keyword 或 filters 定位源对象（如姓名），direction/relation_type 指定关系方向。"
        "输出必须是紧凑 JSON，不要换行缩进，确保完整不截断。"
        "\n本体 Schema：\n" + json.dumps(schema, ensure_ascii=False)
    )
    request = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": question}],
        "temperature": 0,
        "max_tokens": 700,
    }

    def _call() -> str:
        try:
            response = client.chat.completions.create(
                **request, response_format={"type": "json_object"}
            )
        except Exception as exc:
            # Some OpenAI-compatible gateways do not implement response_format.
            message = str(exc).lower()
            if not any(token in message for token in ("response_format", "json_object", "unknown parameter", "unsupported")):
                raise
            response = client.chat.completions.create(**request)
        return response.choices[0].message.content or "{}"

    raw_text = _call()
    try:
        return _validate_plan(_json_object(raw_text), ontology)
    except QueryPlanError as first_error:
        retry_messages = request["messages"] + [
            {"role": "assistant", "content": raw_text},
            {"role": "user", "content":
             f"你上一次输出的查询计划未通过校验，错误：{first_error}。"
             "请严格按系统提示的字段名和 intent 枚举重新输出一个修正后的 JSON 查询计划。"},
        ]
        retry_request = dict(request, messages=retry_messages)
        try:
            response = client.chat.completions.create(
                **retry_request, response_format={"type": "json_object"}
            )
        except Exception as exc:
            message = str(exc).lower()
            if not any(token in message for token in ("response_format", "json_object", "unknown parameter", "unsupported")):
                raise first_error
            response = client.chat.completions.create(**retry_request)
        raw_text = response.choices[0].message.content or "{}"
        return _validate_plan(_json_object(raw_text), ontology)


def _validate_plan(raw: Dict[str, Any], ontology: Any) -> Dict[str, Any]:
    raw = dict(raw)
    raw["filters"] = _normalize_filters(raw.get("filters"))
    intent = str(raw.get("intent") or "").strip().lower()
    if intent not in ALLOWED_INTENTS:
        raise QueryPlanError(f"不支持的查询意图：{intent or '未识别'}")
    plan = dict(raw)
    plan["plan_version"] = PLAN_VERSION
    plan["intent"] = intent
    plan["limit"] = max(1, min(int(raw.get("limit") or 50), 200))
    types = ontology.object_types
    if intent in {"lookup", "search", "count", "aggregate"}:
        t = str(raw.get("target_type") or "")
        if t and t not in types:
            raise QueryPlanError(f"本体中不存在对象类型：{t}")
        if intent == "lookup" and not t:
            raise QueryPlanError("按主键查询必须指定 target_type")
        if intent == "lookup" and raw.get("primary_key") in (None, ""):
            raise QueryPlanError("按主键查询缺少 primary_key")
        if intent == "aggregate" and not t:
            raise QueryPlanError("聚合查询必须指定 target_type")
        # Empty keyword is a valid type-scoped listing query (e.g. “列出所有员工”).
        # The executor interprets it as no text filter and still applies type/attribute filters.
        plan["keyword"] = str(raw.get("keyword") or "").strip()
        plan["target_type"] = t or None
        raw_filters = raw.get("filters") or []
        if raw_filters and not t:
            raise QueryPlanError("使用属性过滤时必须明确指定 target_type")
        for item in raw_filters:
            if not isinstance(item, dict):
                raise QueryPlanError("filters 中存在非法条件")
            prop = str(item.get("property") or "")
            if t and prop not in types[t].get("properties", []):
                raise QueryPlanError(f"属性 {t}.{prop} 不存在")
            if item.get("operator") not in set(FILTER_OPERATORS) | {"contains"}:
                raise QueryPlanError(f"不支持过滤操作符：{item.get('operator')}")
            if "value" not in item:
                raise QueryPlanError(f"过滤条件 {prop} 缺少 value")
        if intent == "aggregate":
            func = str(raw.get("aggregate_function") or "").strip().lower()
            if func not in AGGREGATE_FUNCTIONS:
                raise QueryPlanError(
                    f"不支持的聚合函数：{func or '未指定'}（支持 sum/avg/min/max/count）")
            plan["aggregate_function"] = func
            agg_prop = str(raw.get("aggregate_property") or "")
            if func == "count":
                plan["aggregate_property"] = agg_prop or None
            else:
                if not agg_prop:
                    raise QueryPlanError(f"聚合函数 {func} 必须指定 aggregate_property")
                if agg_prop not in types[t].get("properties", []):
                    raise QueryPlanError(f"属性 {t}.{agg_prop} 不存在")
                plan["aggregate_property"] = agg_prop
            group_by = str(raw.get("group_by") or "")
            if group_by:
                if group_by not in types[t].get("properties", []):
                    raise QueryPlanError(f"分组属性 {t}.{group_by} 不存在")
            plan["group_by"] = group_by or None
    if intent in {"neighbors", "path", "search_neighbors"}:
        stype = str(raw.get("source_type") or "")
        if intent == "search_neighbors":
            # 两跳查询：按 keyword/filters 定位源对象（不需要主键）
            if stype and stype not in types:
                raise QueryPlanError(f"本体中不存在对象类型：{stype}")
            if not stype:
                raise QueryPlanError("search_neighbors 必须指定 source_type")
            keyword = str(raw.get("keyword") or "").strip()
            raw_filters = raw.get("filters") or []
            if not keyword and not raw_filters:
                raise QueryPlanError(
                    "search_neighbors 需要 keyword 或 filters 之一来定位源对象")
            for item in raw_filters:
                if not isinstance(item, dict):
                    raise QueryPlanError("filters 中存在非法条件")
                prop = str(item.get("property") or "")
                if prop not in types[stype].get("properties", []):
                    raise QueryPlanError(f"属性 {stype}.{prop} 不存在")
                if item.get("operator") not in set(FILTER_OPERATORS) | {"contains"}:
                    raise QueryPlanError(f"不支持过滤操作符：{item.get('operator')}")
                if "value" not in item:
                    raise QueryPlanError(f"过滤条件 {prop} 缺少 value")
            plan["keyword"] = keyword
            plan["target_type"] = None
        else:
            spk = raw.get("source_pk")
            if stype not in types or spk in (None, ""):
                raise QueryPlanError("关系查询必须提供有效的 source_type 和 source_pk")
        if intent == "path":
            ttype = str(raw.get("target_type_to") or "")
            tpk = raw.get("target_pk")
            if ttype not in types or tpk in (None, ""):
                raise QueryPlanError("路径查询必须提供有效的 target_type_to 和 target_pk")
        relation = raw.get("relation_type")
        if relation and relation not in ontology.link_types:
            raise QueryPlanError(f"本体中不存在关系类型：{relation}")
        if relation:
            rel_info = ontology.link_types[relation]
            allowed_source = rel_info.get("source")
            allowed_target = rel_info.get("target")
            if intent in {"neighbors", "search_neighbors"} and stype not in {allowed_source, allowed_target}:
                raise QueryPlanError(f"关系 {relation} 不连接对象类型 {stype}")
            if intent == "path" and not (
                stype == allowed_source and str(raw.get("target_type_to")) == allowed_target
            ):
                raise QueryPlanError(f"路径类型与关系 {relation} 的定义方向不一致")
        direction = str(raw.get("direction") or "out").lower()
        if direction not in {"out", "in", "both"}:
            raise QueryPlanError("direction 仅支持 out/in/both")
        plan["direction"] = direction
    plan["filters"] = raw.get("filters") or []
    return plan


def _matches(obj: Dict[str, Any], filters: List[Dict[str, Any]]) -> bool:
    for item in filters:
        actual, expected = obj.get(item["property"]), item["value"]
        op = item["operator"]
        if op == "contains":
            ok = str(expected).lower() in str(actual or "").lower()
        else:
            ok = False
            try:
                left, right = actual, expected
                if op in {"gt", "gte", "lt", "lte"}:
                    left, right = float(left), float(right)
                elif isinstance(left, (int, float)) and not isinstance(left, bool):
                    right = float(right)
                ok = FILTER_OPERATORS[op](left, right)
            except (TypeError, ValueError):
                ok = False
            if op == "eq" and not ok:
                # 姓名等字段常带附加信息（如 "张三 (Zhang San)"），
                # 精确相等失败时回退为包含匹配，避免整串比较漏配
                ok = str(expected).lower() in str(actual or "").lower()
        if not ok:
            return False
    return True


def _record(ontology: Any, type_name: str, pk: str) -> Optional[Dict[str, Any]]:
    obj = ontology.objects.get(type_name, {}).get(str(pk))
    if obj is None:
        return None
    return {"type": type_name, "primary_key": str(pk),
            "node_id": f"{type_name}:{pk}", "data": dict(obj)}


def _numeric(value: Any) -> Optional[float]:
    try:
        if value is None or isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _aggregate_values(values: List[float], func: str) -> Optional[float]:
    if not values:
        return None
    if func == "sum":
        return sum(values)
    if func == "avg":
        return sum(values) / len(values)
    if func == "min":
        return min(values)
    if func == "max":
        return max(values)
    return None


def _execute_aggregate(ontology: Any, plan: Dict[str, Any]) -> Dict[str, Any]:
    """聚合执行：sum/avg/min/max/count，可选 group_by 分组。

    非数值参与 sum/avg/min/max 时跳过该值（与 SQL 数值列语义一致）；
    count 统计对象数（可选 aggregate_property 时统计该属性非空数）。
    """
    t = plan["target_type"]
    func = plan["aggregate_function"]
    agg_prop = plan.get("aggregate_property")
    group_by = plan.get("group_by")
    keyword = str(plan.get("keyword") or "").lower()

    matched: List[Dict[str, Any]] = []
    for pk, obj in ontology.objects.get(t, {}).items():
        if keyword and keyword not in " ".join(str(v).lower() for v in obj.values() if v is not None):
            continue
        if _matches(obj, plan["filters"]):
            matched.append(obj)

    def _agg_one(objs: List[Dict[str, Any]]) -> Dict[str, Any]:
        if func == "count":
            if agg_prop:
                value = sum(1 for o in objs if o.get(agg_prop) is not None)
            else:
                value = len(objs)
            return {"value": value, "matched_count": len(objs)}
        values = [n for n in (_numeric(o.get(agg_prop)) for o in objs) if n is not None]
        return {"value": _aggregate_values(values, func),
                "matched_count": len(objs), "numeric_count": len(values)}

    if group_by:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for obj in matched:
            key = str(obj.get(group_by) if obj.get(group_by) is not None else "")
            groups.setdefault(key, []).append(obj)
        rows = []
        for key in sorted(groups):
            stat = _agg_one(groups[key])
            rows.append({"group": key, **stat})
        return {"intent": "aggregate", "aggregate_function": func,
                "aggregate_property": agg_prop, "group_by": group_by,
                "target_type": t, "groups": rows, "group_count": len(rows),
                "matched_object_count": len(matched)}
    stat = _agg_one(matched)
    return {"intent": "aggregate", "aggregate_function": func,
            "aggregate_property": agg_prop, "group_by": None,
            "target_type": t, "value": stat["value"],
            "matched_object_count": stat["matched_count"],
            "numeric_count": stat.get("numeric_count")}


def _execute_search_neighbors(ontology: Any, plan: Dict[str, Any]) -> Dict[str, Any]:
    """两跳查询：按 keyword/filters 定位源对象，再沿关系展开邻居。

    返回源对象记录 + 邻居对象记录 + 关系证据，供答案措辞引用。
    """
    stype = plan["source_type"]
    keyword = str(plan.get("keyword") or "").lower()
    sources: List[Dict[str, Any]] = []
    for pk, obj in ontology.objects.get(stype, {}).items():
        if keyword and keyword not in " ".join(str(v).lower() for v in obj.values() if v is not None):
            continue
        if _matches(obj, plan["filters"]):
            sources.append(_record(ontology, stype, pk))

    direction = plan["direction"]
    neighbor_records: List[Dict[str, Any]] = []
    relation_evidence: List[Dict[str, Any]] = []
    seen_nodes = set()
    for source in sources:
        node = source["node_id"]
        edges = []
        if direction in {"out", "both"}:
            edges.extend((node, n, d) for _, n, d in ontology.links.out_edges(node, data=True))
        if direction in {"in", "both"}:
            edges.extend((n, node, d) for n, _, d in ontology.links.in_edges(node, data=True))
        for left, right, data in edges:
            rel = str(data.get("relation_type") or "")
            if plan.get("relation_type") and rel != plan["relation_type"]:
                continue
            target_node = right if left == node else left
            target_data = ontology.links.nodes.get(target_node, {})
            t, pk = target_data.get("type"), target_data.get("pk")
            item = _record(ontology, str(t), str(pk)) if t is not None and pk is not None else None
            if item and item["node_id"] not in seen_nodes:
                seen_nodes.add(item["node_id"])
                neighbor_records.append(item)
            relation_evidence.append({"from": left, "to": right, "relation": rel})
    return {"intent": "search_neighbors", "source_type": stype,
            "source_count": len(sources), "sources": sources[:plan["limit"]],
            "count": len(neighbor_records), "records": neighbor_records[:plan["limit"]],
            "truncated": len(neighbor_records) > plan["limit"],
            "relations": relation_evidence}


def execute_query_plan(ontology: Any, plan: Dict[str, Any]) -> Dict[str, Any]:
    """Execute only validated operations against the ontology's canonical object/edge store.

    Virtual mode: when the ontology exposes a virtual_source (OBDA adapter),
    lookup/search/count are delegated to the virtual executor (query-time
    source access); neighbors/path run unchanged on the adapter's lazy
    query-time edge graph.
    """
    virtual_source = getattr(ontology, "virtual_source", None)
    if virtual_source is not None and plan["intent"] in {"lookup", "search", "count", "aggregate"}:
        from obda.executor import execute_virtual_plan
        return execute_virtual_plan(ontology, plan)
    intent = plan["intent"]
    records: List[Dict[str, Any]] = []
    relation_evidence: List[Dict[str, Any]] = []
    if intent == "lookup":
        item = _record(ontology, plan["target_type"], plan["primary_key"])
        records = [item] if item and _matches(item["data"], plan["filters"]) else []
    elif intent in {"search", "count"}:
        types = [plan["target_type"]] if plan.get("target_type") else list(ontology.object_types)
        keyword = str(plan.get("keyword") or "").lower()
        for t in types:
            for pk, obj in ontology.objects.get(t, {}).items():
                if keyword and keyword not in " ".join(str(v).lower() for v in obj.values() if v is not None):
                    continue
                if _matches(obj, plan["filters"]):
                    records.append(_record(ontology, t, pk))
        if intent == "count":
            return {"intent": intent, "count": len(records),
                    "matched_object_count": len(records),
                    "matched_object_ids": [x["node_id"] for x in records[:plan["limit"]]],
                    "records": records[:plan["limit"]], "truncated": len(records) > plan["limit"]}
    elif intent == "aggregate":
        return _execute_aggregate(ontology, plan)
    elif intent == "search_neighbors":
        return _execute_search_neighbors(ontology, plan)
    elif intent == "neighbors":
        source = _record(ontology, plan["source_type"], plan["source_pk"])
        if source is None:
            raise QueryPlanError("源对象不存在")
        node = source["node_id"]
        direction = plan["direction"]
        edges = []
        if direction in {"out", "both"}:
            edges.extend((node, n, d) for _, n, d in ontology.links.out_edges(node, data=True))
        if direction in {"in", "both"}:
            edges.extend((n, node, d) for n, _, d in ontology.links.in_edges(node, data=True))
        for left, right, data in edges:
            rel = str(data.get("relation_type") or "")
            if plan.get("relation_type") and rel != plan["relation_type"]:
                continue
            target_node = right if left == node else left
            target_data = ontology.links.nodes.get(target_node, {})
            t, pk = target_data.get("type"), target_data.get("pk")
            item = _record(ontology, str(t), str(pk)) if t is not None and pk is not None else None
            if item:
                if item and all(existing["node_id"] != item["node_id"] for existing in records):
                    records.append(item)
                relation_evidence.append({"from": left, "to": right, "relation": rel})
        return {"intent": intent, "count": len(records), "records": records[:plan["limit"]],
                "truncated": len(records) > plan["limit"], "relations": relation_evidence}
    elif intent == "path":
        start = f"{plan['source_type']}:{plan['source_pk']}"
        end = f"{plan['target_type_to']}:{plan['target_pk']}"
        if start not in ontology.links or end not in ontology.links:
            raise QueryPlanError("路径起点或终点不存在")
        graph = ontology.links
        if plan.get("relation_type"):
            graph = nx.DiGraph()
            for u, v, data in ontology.links.edges(data=True):
                if data.get("relation_type") == plan["relation_type"]:
                    graph.add_edge(u, v, **data)
        try:
            path = nx.shortest_path(graph, start, end)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            path = []
        for node in path:
            meta = ontology.links.nodes.get(node, {})
            item = _record(ontology, str(meta.get("type")), str(meta.get("pk")))
            if item:
                records.append(item)
        for left, right in zip(path, path[1:]):
            data = ontology.links.get_edge_data(left, right) or {}
            relation_evidence.append({
                "from": left, "to": right,
                "relations": [str(v.get("relation_type") or k) for k, v in data.items()],
            })
        return {"intent": intent, "found": bool(path), "length": max(0, len(path)-1),
                "path": path, "records": records, "relations": relation_evidence}
    return {"intent": intent, "count": len(records), "records": records[:plan["limit"]],
            "truncated": len(records) > plan["limit"], "relations": relation_evidence}


def validate_result(ontology: Any, plan: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """Independently re-run deterministic checks against canonical ontology storage.

    Virtual mode: the S0 channel re-fetches from the live source through an
    independent view (fresh caches, no predicate pushdown) and re-runs the
    same authoritative Python semantics. Source drift between execute and
    validate therefore fails closed.
    """
    independent_view = getattr(ontology, "independent_view", None)
    if independent_view is not None:
        ontology = independent_view()
    errors: List[str] = []
    intent = plan["intent"]
    records = result.get("records", [])
    returned_ids = [str(item.get("node_id")) for item in records]

    # Every returned payload must be an exact copy of the canonical ontology instance.
    for item in records:
        t, pk = item.get("type"), str(item.get("primary_key"))
        canonical = ontology.objects.get(t, {}).get(pk)
        if canonical is None:
            errors.append(f"对象不存在：{t}:{pk}")
        elif canonical != item.get("data"):
            errors.append(f"对象内容与本体实例存储不一致：{t}:{pk}")

    if len(returned_ids) != len(set(returned_ids)):
        errors.append("查询结果包含重复对象")

    if intent in {"search", "count"}:
        types = [plan["target_type"]] if plan.get("target_type") else list(ontology.object_types)
        keyword = str(plan.get("keyword") or "").lower()
        expected = []
        for type_name in types:
            for pk, obj in ontology.objects.get(type_name, {}).items():
                blob = " ".join(str(v).lower() for v in obj.values() if v is not None)
                if keyword and keyword not in blob:
                    continue
                if _matches(obj, plan.get("filters", [])):
                    expected.append(f"{type_name}:{pk}")
        expected_total = len(expected)
        if result.get("count") != expected_total:
            errors.append(f"查询总数不一致：执行结果={result.get('count')}，独立复核={expected_total}")
        expected_page = expected[:plan["limit"]]
        if returned_ids != expected_page:
            errors.append("返回对象集合或顺序与独立复核结果不一致")
        if bool(result.get("truncated")) != (expected_total > plan["limit"]):
            errors.append("截断标记与实际结果规模不一致")
        if intent == "count":
            if result.get("matched_object_count") != expected_total:
                errors.append("计数值与独立复核的命中对象总数不一致")
            if result.get("matched_object_ids", []) != expected_page:
                errors.append("计数证据对象 ID 与独立复核结果不一致")

    elif intent == "lookup":
        type_name, pk = plan["target_type"], str(plan["primary_key"])
        canonical = ontology.objects.get(type_name, {}).get(pk)
        expected_ids = [f"{type_name}:{pk}"] if canonical is not None and _matches(canonical, plan.get("filters", [])) else []
        if returned_ids != expected_ids:
            errors.append("主键查询结果与本体实例存储不一致")
        if len(records) > 1:
            errors.append("主键查询返回多条记录")

    elif intent == "aggregate":
        # 独立复核：用相同语义重算聚合值与分组
        t = plan["target_type"]
        func = plan["aggregate_function"]
        agg_prop = plan.get("aggregate_property")
        group_by = plan.get("group_by")
        keyword = str(plan.get("keyword") or "").lower()
        matched = []
        for pk, obj in ontology.objects.get(t, {}).items():
            blob = " ".join(str(v).lower() for v in obj.values() if v is not None)
            if keyword and keyword not in blob:
                continue
            if _matches(obj, plan.get("filters", [])):
                matched.append(obj)

        def _expected_stat(objs: List[Dict[str, Any]]) -> Dict[str, Any]:
            if func == "count":
                value = sum(1 for o in objs if o.get(agg_prop) is not None) if agg_prop else len(objs)
                return {"value": value, "matched_count": len(objs)}
            values = [n for n in (_numeric(o.get(agg_prop)) for o in objs) if n is not None]
            return {"value": _aggregate_values(values, func),
                    "matched_count": len(objs), "numeric_count": len(values)}

        if group_by:
            groups: Dict[str, List[Dict[str, Any]]] = {}
            for obj in matched:
                key = str(obj.get(group_by) if obj.get(group_by) is not None else "")
                groups.setdefault(key, []).append(obj)
            expected_rows = []
            for key in sorted(groups):
                stat = _expected_stat(groups[key])
                expected_rows.append({"group": key, **stat})
            actual_rows = result.get("groups", [])
            if result.get("group_count") != len(expected_rows):
                errors.append("聚合分组数与独立复核不一致")
            if actual_rows != expected_rows:
                errors.append("聚合分组结果与独立复核不一致")
            if result.get("matched_object_count") != len(matched):
                errors.append("聚合命中对象总数与独立复核不一致")
        else:
            stat = _expected_stat(matched)
            if result.get("value") != stat["value"]:
                errors.append(
                    f"聚合值与独立复核不一致：执行结果={result.get('value')}，"
                    f"独立复核={stat['value']}")
            if result.get("matched_object_count") != stat["matched_count"]:
                errors.append("聚合命中对象数与独立复核不一致")
            if func != "count" and result.get("numeric_count") != stat.get("numeric_count"):
                errors.append("聚合数值样本数与独立复核不一致")

    elif intent == "search_neighbors":
        # 独立复核：重算源对象命中与邻居展开
        stype = plan["source_type"]
        keyword = str(plan.get("keyword") or "").lower()
        expected_sources = []
        for pk, obj in ontology.objects.get(stype, {}).items():
            blob = " ".join(str(v).lower() for v in obj.values() if v is not None)
            if keyword and keyword not in blob:
                continue
            if _matches(obj, plan.get("filters", [])):
                expected_sources.append(f"{stype}:{pk}")
        if result.get("source_count") != len(expected_sources):
            errors.append("源对象命中数与独立复核不一致")
        actual_source_ids = [str(item.get("node_id")) for item in result.get("sources", [])]
        if actual_source_ids != expected_sources[:plan["limit"]]:
            errors.append("源对象集合与独立复核结果不一致")

        expected_ids: List[str] = []
        expected_edges = []
        for source_node in expected_sources:
            if source_node not in ontology.links:
                continue
            edges = []
            if plan["direction"] in {"out", "both"}:
                edges.extend((source_node, n, d) for _, n, d in ontology.links.out_edges(source_node, data=True))
            if plan["direction"] in {"in", "both"}:
                edges.extend((n, source_node, d) for n, _, d in ontology.links.in_edges(source_node, data=True))
            for left, right, data in edges:
                relation = str(data.get("relation_type") or "")
                if plan.get("relation_type") and relation != plan["relation_type"]:
                    continue
                node = right if left == source_node else left
                if node not in expected_ids:
                    expected_ids.append(node)
                expected_edges.append((left, right, relation))
        expected_page = expected_ids[:plan["limit"]]
        if returned_ids != expected_page:
            errors.append("邻居对象集合与本体关系图独立复核结果不一致")
        if bool(result.get("truncated")) != (len(expected_ids) > plan["limit"]):
            errors.append("两跳查询截断标记不一致")
        actual_edges = [
            (str(edge.get("from")), str(edge.get("to")), str(edge.get("relation") or ""))
            for edge in result.get("relations", [])
        ]
        if sorted(actual_edges) != sorted(expected_edges):
            errors.append("两跳关系证据与本体关系图不一致或不完整")

    elif intent == "neighbors":
        source = f"{plan['source_type']}:{plan['source_pk']}"
        expected_ids = []
        if source not in ontology.links:
            errors.append("邻居查询源对象在关系图中不存在")
        else:
            edges = []
            if plan["direction"] in {"out", "both"}:
                edges.extend((source, n, d) for _, n, d in ontology.links.out_edges(source, data=True))
            if plan["direction"] in {"in", "both"}:
                edges.extend((n, source, d) for n, _, d in ontology.links.in_edges(source, data=True))
            for left, right, data in edges:
                relation = str(data.get("relation_type") or "")
                if plan.get("relation_type") and relation != plan["relation_type"]:
                    continue
                node = right if left == source else left
                if node not in expected_ids:
                    expected_ids.append(node)
        expected_page = expected_ids[:plan["limit"]]
        if returned_ids != expected_page:
            errors.append("邻居对象集合与本体关系图独立复核结果不一致")
        if bool(result.get("truncated")) != (len(expected_ids) > plan["limit"]):
            errors.append("邻居查询截断标记不一致")
        expected_edges = []
        if source in ontology.links:
            for left, right, data in edges:
                relation = str(data.get("relation_type") or "")
                if plan.get("relation_type") and relation != plan["relation_type"]:
                    continue
                expected_edges.append((left, right, relation))
        actual_edges = [
            (str(edge.get("from")), str(edge.get("to")), str(edge.get("relation") or ""))
            for edge in result.get("relations", [])
        ]
        if sorted(actual_edges) != sorted(expected_edges):
            errors.append("邻居关系证据与本体关系图不一致或不完整")

    elif intent == "path":
        path = result.get("path") or []
        start_node = f"{plan['source_type']}:{plan['source_pk']}"
        end_node = f"{plan['target_type_to']}:{plan['target_pk']}"
        graph = ontology.links
        if plan.get("relation_type"):
            graph = nx.DiGraph()
            for left, right, data in ontology.links.edges(data=True):
                if data.get("relation_type") == plan["relation_type"]:
                    graph.add_edge(left, right)
        try:
            expected_path = nx.shortest_path(graph, start_node, end_node)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            expected_path = []
        if path != expected_path:
            errors.append("返回路径与本体关系图独立计算的最短路径不一致")
        if path:
            if path[0] != start_node or path[-1] != end_node:
                errors.append("路径起点或终点与查询计划不一致")
            if returned_ids != path:
                errors.append("路径对象记录与路径节点序列不一致")
            expected_relations = []
            for left, right in zip(path, path[1:]):
                edge_data = ontology.links.get_edge_data(left, right) or {}
                matching = [
                    data for data in edge_data.values()
                    if not plan.get("relation_type") or data.get("relation_type") == plan["relation_type"]
                ]
                if not matching:
                    errors.append(f"路径包含无效关系边：{left} -> {right}")
                expected_relations.append({
                    "from": left, "to": right,
                    "relations": sorted(str(v.get("relation_type") or k) for k, v in edge_data.items()
                                        if not plan.get("relation_type") or v.get("relation_type") == plan["relation_type"]),
                })
            actual_path_relations = [
                {"from": item.get("from"), "to": item.get("to"),
                 "relations": sorted(item.get("relations") or [])}
                for item in result.get("relations", [])
            ]
            if actual_path_relations != expected_relations:
                errors.append("路径关系证据与本体关系图不一致或不完整")
        if bool(result.get("found")) != bool(expected_path):
            errors.append("路径 found 标记与独立计算结果不一致")
        if result.get("length") != max(0, len(expected_path) - 1):
            errors.append("路径长度与独立计算结果不一致")

    canonical_json = json.dumps(result, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    return {"valid": not errors, "errors": errors, "result_sha256": digest,
            "checked_records": len(records)}


def build_provenance(ontology: Any, plan: Dict[str, Any], result: Dict[str, Any],
                     validation: Dict[str, Any], version_id: Optional[str] = None) -> Dict[str, Any]:
    evidence = []
    record_provenance = getattr(ontology, "record_provenance", None) or {}
    for item in result.get("records", []):
        t = item["type"]
        entry = {
            "evidence_id": f"object:{item['node_id']}",
            "object_type": t, "primary_key": item["primary_key"],
            "object_id": item["node_id"], "record": item["data"],
            "source_mapping": ontology.data_mapping.get(t, {}),
        }
        record_source = record_provenance.get(item["node_id"])
        if record_source is not None:
            entry["record_source"] = record_source
        evidence.append(entry)
    return {
        "version_id": version_id, "plan_version": PLAN_VERSION,
        "query_plan": plan, "evidence": evidence,
        "relation_evidence": result.get("relations", []),
        "validation": validation,
        "result_sha256": validation["result_sha256"],
        "evidence_count": len(evidence),
    }


def generate_answer(client: Any, model: str, question: str,
                    result: Dict[str, Any], provenance: Dict[str, Any]) -> str:
    """LLM may phrase validated evidence; it cannot query or add unsupported facts."""
    payload = {"result": result, "evidence": provenance["evidence"],
               "relations": provenance["relation_evidence"],
               "validation": provenance["validation"]}
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content":
             "你是企业本体问答助手。只根据提供的已验证查询结果和证据回答。"
             "不得推测、补全或引入证据之外的事实。若结果为空，明确说本体数据中未查到。"
             "若校验未通过，不得给出事实性答案，只说明查询校验失败。回答简洁中文。"},
            {"role": "user", "content": "问题：" + question + "\n已验证数据："
             + json.dumps(payload, ensure_ascii=False, default=str)},
        ],
        temperature=0,
        max_tokens=1200,
    )
    return (response.choices[0].message.content or "").strip() or "模型没有返回文本。"


def execute_query_pipeline(client: Any, model: str, question: str, ontology: Any,
                           version_id: Optional[str] = None) -> Dict[str, Any]:
    """Full pipeline: interpret -> plan validation -> execute -> validate -> provenance -> answer."""
    begin_scope = getattr(ontology, "begin_scope", None)
    end_scope = getattr(ontology, "end_scope", None)
    if begin_scope is not None:
        begin_scope()
    try:
        return _execute_query_pipeline_inner(
            client, model, question, ontology, version_id)
    finally:
        if end_scope is not None:
            end_scope()


def _execute_query_pipeline_inner(client: Any, model: str, question: str,
                                  ontology: Any,
                                  version_id: Optional[str] = None) -> Dict[str, Any]:
    plan = interpret_question(client, model, question, ontology)
    result = execute_query_plan(ontology, plan)
    validation = validate_result(ontology, plan, result)
    provenance = build_provenance(ontology, plan, result, validation, version_id)
    if not validation["valid"]:
        answer = "查询结果未通过确定性校验，已阻止生成事实性答案。"
    else:
        answer = generate_answer(client, model, question, result, provenance)
    trace = [
        {"name": "query_plan", "args": {}, "result": json.dumps(plan, ensure_ascii=False, default=str)},
        {"name": "ontology_execute", "args": plan, "result": json.dumps(result, ensure_ascii=False, default=str)[:12000]},
        {"name": "deterministic_validation", "args": {}, "result": json.dumps(validation, ensure_ascii=False)},
        {"name": "provenance", "args": {}, "result": json.dumps(provenance, ensure_ascii=False, default=str)[:12000]},
    ]
    return {"answer": answer, "plan": plan, "result": result,
            "validation": validation, "provenance": provenance, "trace": trace}
