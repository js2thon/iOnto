"""LLM 语义增强：为自动生成的 TBox 补充业务语义。

规则优先 + LLM 建议 + 人工确认：本模块只产出「建议」（suggestions），
不直接修改 OntologySchema。建议经 UI 人工确认后由 apply_suggestions
合入 schema，保持与映射工作台一致的审核风格。

LLM 输出强制 JSON schema，解析失败/字段缺失时降级为空建议，
不阻断规则生成的 TBox 主流程。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import ObjectType, OntologySchema, Property, SemanticTerms

MAX_TABLES_PER_REQUEST = 25
MAX_COLUMNS_PER_TABLE = 40

_PROMPT_TEMPLATE = """你是企业本体建模专家。根据以下数据表结构，为每个业务对象生成语义增强建议。

要求：
1. business_definition：一句话业务定义（中文，说明这个对象在企业中代表什么）
2. label_zh：中文显示名（2-6 字）
3. label_en：英文显示名（驼峰式）
4. aliases：业务别名列表（含中英文，最多 5 个）
5. suggested_category：从 master/transaction/organization/process/reference/event/other 中选一个
6. suggested_parent：候选父类名（仅当有明确层次关系时给出，否则为 null）
7. columns：每个列的语义建议（description 一句话中文说明；enum_values 仅当列明显是枚举时给出候选值列表，否则为空）

只输出紧凑 JSON，不要换行缩进，结构如下：
{{
  "tables": [
    {{
      "table": "表名",
      "business_definition": "...",
      "label_zh": "...",
      "label_en": "...",
      "aliases": ["..."],
      "suggested_category": "master",
      "suggested_parent": null,
      "columns": [
        {{"column": "列名", "description": "...", "enum_values": []}}
      ]
    }}
  ]
}}

表结构：
{schema_text}"""


@dataclass
class ColumnSuggestion:
    column: str
    description: str = ""
    enum_values: List[Any] = field(default_factory=list)


@dataclass
class TableSuggestion:
    table: str
    business_definition: str = ""
    label_zh: str = ""
    label_en: str = ""
    aliases: List[str] = field(default_factory=list)
    suggested_category: str = ""
    suggested_parent: Optional[str] = None
    columns: List[ColumnSuggestion] = field(default_factory=list)


@dataclass
class EnhancementSuggestions:
    tables: List[TableSuggestion] = field(default_factory=list)
    model: str = ""
    error: str = ""

    def for_table(self, table: str) -> Optional[TableSuggestion]:
        for t in self.tables:
            if t.table == table:
                return t
        return None


def _schema_text_from_tables(tables: Dict[str, Any]) -> str:
    """把 AutogenTable 字典渲染成紧凑的表结构文本（供 LLM 阅读）。"""
    lines: List[str] = []
    for name, table in tables.items():
        cols = ", ".join(
            f"{c.name}({c.kind})" for c in (table.columns or [])[:MAX_COLUMNS_PER_TABLE]
        )
        pk = f" PK={table.primary_key}" if table.primary_key else ""
        fks = ""
        for fk in (table.foreign_keys or [])[:10]:
            fks += f" FK:{fk.source_column}->{fk.target_table}.{fk.target_column}"
        desc = f" -- {table.description}" if table.description else ""
        lines.append(f"{name}({cols}{pk}{fks}){desc}")
    return "\n".join(lines)


def _parse_llm_json(raw: str) -> Dict[str, Any]:
    """解析 LLM 返回的 JSON；容忍 markdown 代码块包裹。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("tables"), list):
        raise ValueError("LLM response missing 'tables' list")
    return data


def _coerce_suggestions(data: Dict[str, Any]) -> List[TableSuggestion]:
    """把 LLM JSON 转成 TableSuggestion 列表；字段缺失/类型错误时降级。"""
    result: List[TableSuggestion] = []
    for raw in data["tables"]:
        if not isinstance(raw, dict) or not raw.get("table"):
            continue
        columns: List[ColumnSuggestion] = []
        for col in (raw.get("columns") or [])[:MAX_COLUMNS_PER_TABLE]:
            if not isinstance(col, dict) or not col.get("column"):
                continue
            enum_values = col.get("enum_values") or []
            if not isinstance(enum_values, list):
                enum_values = []
            columns.append(ColumnSuggestion(
                column=str(col["column"]),
                description=str(col.get("description") or ""),
                enum_values=[v for v in enum_values if v is not None][:20],
            ))
        aliases = raw.get("aliases") or []
        if not isinstance(aliases, list):
            aliases = []
        parent = raw.get("suggested_parent")
        result.append(TableSuggestion(
            table=str(raw["table"]),
            business_definition=str(raw.get("business_definition") or ""),
            label_zh=str(raw.get("label_zh") or ""),
            label_en=str(raw.get("label_en") or ""),
            aliases=[str(a) for a in aliases if a][:5],
            suggested_category=str(raw.get("suggested_category") or ""),
            suggested_parent=str(parent) if parent else None,
            columns=columns,
        ))
    return result


def request_suggestions(
    client: Any,
    model: str,
    tables: Dict[str, Any],
    *,
    max_tokens: int = 3000,
) -> EnhancementSuggestions:
    """调用 LLM 生成语义增强建议。

    任何失败（网络/解析/超时）都返回带 error 的空建议，
    不抛异常——规则生成的 TBox 始终可用。
    """
    if not tables:
        return EnhancementSuggestions(error="no tables")
    try:
        schema_text = _schema_text_from_tables(dict(list(tables.items())[:MAX_TABLES_PER_REQUEST]))
        prompt = _PROMPT_TEMPLATE.format(schema_text=schema_text)
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
            temperature=0.2,
        )
        raw = response.choices[0].message.content or ""
        data = _parse_llm_json(raw)
        return EnhancementSuggestions(
            tables=_coerce_suggestions(data),
            model=model,
        )
    except Exception as exc:  # LLM 是增强路径，失败降级
        return EnhancementSuggestions(model=model, error=str(exc))


def apply_suggestions(
    schema: OntologySchema,
    suggestions: EnhancementSuggestions,
    *,
    accepted_tables: Optional[Dict[str, Dict[str, bool]]] = None,
) -> int:
    """把人工确认后的建议合入 schema，返回修改的实体数。

    accepted_tables 形如 {"employees": {"definition": True, "label": True,
    "aliases": True, "category": True, "columns": {"name": True}}}；
    None 表示全部接受。只覆盖语义字段，不动结构（属性/关系/主键）。
    """
    modified = 0
    name_to_type: Dict[str, ObjectType] = {
        t.name: t for t in schema.object_types.values()
    }
    for suggestion in suggestions.tables:
        obj = name_to_type.get(suggestion.table)
        if obj is None:
            continue
        accepted = (accepted_tables or {}).get(suggestion.table)
        if accepted is None:
            accepted = {
                "definition": True, "label": True, "aliases": True,
                "category": True, "columns": {},
            }
        touched = False

        if accepted.get("definition") and suggestion.business_definition:
            obj.description = suggestion.business_definition
            touched = True
        if accepted.get("label") and suggestion.label_zh:
            obj.label = suggestion.label_zh
            touched = True
        if accepted.get("aliases") and suggestion.aliases:
            obj.semantic_terms = SemanticTerms(
                business_definition=suggestion.business_definition,
                aliases=list(suggestion.aliases),
            )
            touched = True
        if (
            accepted.get("category")
            and suggestion.suggested_category in
            {"master", "transaction", "organization", "process", "reference", "event", "other"}
        ):
            obj.object_category = suggestion.suggested_category
            touched = True

        col_accepted = accepted.get("columns") or {}
        for col_suggestion in suggestion.columns:
            for prop in schema.properties.values():
                if (
                    prop.domain_object_type_id == obj.id
                    and prop.name == col_suggestion.column
                ):
                    col_ok = col_accepted.get(col_suggestion.column, True)
                    if col_ok and col_suggestion.description:
                        prop.description = col_suggestion.description
                        prop.label = col_suggestion.description[:40]
                        touched = True
                    if (
                        col_ok
                        and col_suggestion.enum_values
                        and prop.data_type == "string"
                    ):
                        prop.data_type = "enum"
                        prop.enum_values = list(col_suggestion.enum_values)
                        touched = True
                    break

        if touched:
            obj.metadata["semantic_enhanced_by"] = suggestions.model or "llm"
            modified += 1
    return modified
