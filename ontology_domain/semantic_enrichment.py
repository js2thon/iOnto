"""LLM 语义增强：为自动生成的 TBox 补充业务语义。

规则优先 + LLM 建议 + 人工确认：本模块只产出「建议」（suggestions），
不直接修改 OntologySchema。建议经 UI 人工确认后由 apply_suggestions
合入 schema，保持与映射工作台一致的审核风格。

Enhancements:
- Profile-aware prompt（样本值、唯一率、空值率）
- suggested_parent 落地为 metadata.parent_object_type_name / hierarchy
- 属性 label 与 description 分离
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import ObjectType, OntologySchema, Property, SemanticTerms

MAX_TABLES_PER_REQUEST = 25
MAX_COLUMNS_PER_TABLE = 40

_PROMPT_TEMPLATE = """你是企业本体建模专家。根据以下数据表结构与数据画像，为每个业务对象生成语义增强建议。

要求：
1. business_definition：一句话业务定义（中文，说明这个对象在企业中代表什么）
2. label_zh：中文显示名（2-6 字）
3. label_en：英文显示名（驼峰式）
4. aliases：业务别名列表（含中英文，最多 5 个）
5. suggested_category：从 master/transaction/organization/process/reference/event/other 中选一个
6. suggested_parent：候选父类名（仅当有明确层次关系时给出表名或业务类名，否则为 null）
7. columns：每个列的语义建议：
   - label：短显示名（中文优先，2-8 字）
   - description：一句话中文说明
   - enum_values：仅当列明显是枚举时给出候选值列表，否则为空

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
        {{"column": "列名", "label": "...", "description": "...", "enum_values": []}}
      ]
    }}
  ]
}}

表结构与画像：
{schema_text}"""


@dataclass
class ColumnSuggestion:
    column: str
    label: str = ""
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
    """把 AutogenTable 字典渲染成带画像的表结构文本（供 LLM 阅读）。"""
    lines: List[str] = []
    for name, table in tables.items():
        col_parts = []
        for c in (table.columns or [])[:MAX_COLUMNS_PER_TABLE]:
            part = f"{c.name}({c.kind}"
            if getattr(c, "unique", False):
                part += ",unique"
            if not getattr(c, "nullable", True):
                part += ",notnull"
            dc = getattr(c, "distinct_count", 0) or 0
            nc = getattr(c, "null_count", 0) or 0
            if dc or nc:
                part += f",dist={dc},null={nc}"
            samples = list(getattr(c, "sample_values", None) or [])[:3]
            if samples:
                sample_s = ",".join(str(v)[:20] for v in samples)
                part += f",ex=[{sample_s}]"
            desc = getattr(c, "description", "") or ""
            if desc:
                part += f",desc={desc[:30]}"
            part += ")"
            col_parts.append(part)
        cols = ", ".join(col_parts)
        pk = f" PK={table.primary_key}" if table.primary_key else ""
        pk_cols = getattr(table, "primary_key_columns", None) or []
        if pk_cols and len(pk_cols) > 1:
            pk = f" PK=({','.join(pk_cols)})"
        fks = ""
        for fk in (table.foreign_keys or [])[:10]:
            fks += f" FK:{fk.source_column}->{fk.target_table}.{fk.target_column}"
        desc = f" -- {table.description}" if table.description else ""
        rc = getattr(table, "row_count", 0) or 0
        rows = f" rows={rc}" if rc else ""
        lines.append(f"{name}({cols}{pk}{fks}){rows}{desc}")
    return "\n".join(lines)


def _extract_json_object(raw: str) -> str:
    """Best-effort extract of a JSON object from model output."""
    import re
    text = (raw or "").strip()
    if not text:
        raise ValueError("LLM returned empty content")
    # Prefer fenced ```json ... ``` blocks
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    # If still wrapped in prose, take outermost JSON value
    if not text.startswith("{") and not text.startswith("["):
        start_obj, start_arr = text.find("{"), text.find("[")
        candidates = [i for i in (start_obj, start_arr) if i >= 0]
        if candidates:
            start = min(candidates)
            end_char = "}" if text[start] == "{" else "]"
            end = text.rfind(end_char)
            if end > start:
                text = text[start : end + 1]
    return text


def _parse_llm_json(raw: str) -> Dict[str, Any]:
    text = _extract_json_object(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        preview = (raw or "").strip().replace("\n", " ")[:240]
        raise ValueError(
            f"LLM JSON parse failed: {exc}. preview={preview!r}"
        ) from exc
    # Some models return a bare list of table objects
    if isinstance(data, list):
        data = {"tables": data}
    if not isinstance(data, dict):
        raise ValueError("LLM response is not a JSON object")
    tables = data.get("tables")
    if tables is None and "table" in data:
        tables = [data]
        data = {"tables": tables}
    if not isinstance(tables, list):
        raise ValueError("LLM response missing 'tables' list")
    return data


def _coerce_suggestions(data: Dict[str, Any]) -> List[TableSuggestion]:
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
                label=str(col.get("label") or ""),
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
    max_tokens: int = 4000,
) -> EnhancementSuggestions:
    """调用 LLM 生成语义增强建议。失败时降级为空建议，不阻断主流程。"""
    if not tables:
        return EnhancementSuggestions(error="no tables: 无可用表结构，请先在数据源加载表")
    if client is None:
        return EnhancementSuggestions(error="LLM client is None")
    if not (model or "").strip():
        return EnhancementSuggestions(error="模型名称为空，请在侧边栏填写模型名称")
    try:
        schema_text = _schema_text_from_tables(
            dict(list(tables.items())[:MAX_TABLES_PER_REQUEST])
        )
        if not schema_text.strip():
            return EnhancementSuggestions(error="表结构文本为空，无法构造 prompt")
        prompt = _PROMPT_TEMPLATE.format(schema_text=schema_text)
        kwargs = {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": "你只输出合法 JSON 对象，不要 Markdown，不要解释。",
                },
                {"role": "user", "content": prompt},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
        # Optional JSON mode — skip silently when the provider rejects it
        response = None
        last_exc: Optional[Exception] = None
        for use_json_mode in (True, False):
            call_kwargs = dict(kwargs)
            if use_json_mode:
                call_kwargs["response_format"] = {"type": "json_object"}
            try:
                response = client.chat.completions.create(**call_kwargs)
                break
            except Exception as exc:  # provider may not support response_format
                last_exc = exc
                msg = str(exc).lower()
                if use_json_mode and (
                    "response_format" in msg
                    or "json_object" in msg
                    or "invalid" in msg
                    or "unknown" in msg
                    or "400" in msg
                ):
                    continue
                raise
        if response is None:
            raise last_exc or RuntimeError("LLM call failed")
        message = response.choices[0].message
        raw = (getattr(message, "content", None) or "") or ""
        # Some compatible APIs put text under model_extra / reasoning fields
        if not raw.strip():
            extra = getattr(message, "model_extra", None) or {}
            if isinstance(extra, dict):
                for key in ("reasoning_content", "text", "output"):
                    if extra.get(key):
                        raw = str(extra[key])
                        break
        data = _parse_llm_json(raw)
        coerced = _coerce_suggestions(data)
        if not coerced:
            preview = raw.strip().replace("\n", " ")[:200]
            return EnhancementSuggestions(
                model=model,
                error=f"LLM 返回了 JSON 但无有效 tables 条目。preview={preview!r}",
            )
        return EnhancementSuggestions(tables=coerced, model=model)
    except Exception as exc:
        return EnhancementSuggestions(model=model, error=f"{type(exc).__name__}: {exc}")


def apply_suggestions(
    schema: OntologySchema,
    suggestions: EnhancementSuggestions,
    *,
    accepted_tables: Optional[Dict[str, Dict[str, bool]]] = None,
) -> int:
    """把人工确认后的建议合入 schema，返回修改的实体数。

    accepted_tables 形如 {"employees": {"definition": True, "label": True,
    "aliases": True, "category": True, "parent": True,
    "columns": {"name": True}}}；None 表示全部接受。
    只覆盖语义字段，不动结构（属性列表/关系/主键）。
    parent 写入 ObjectType.metadata["parent_object_type_name"]，
    若父类已在 schema 中则同时写入 parent_object_type_id。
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
                "category": True, "parent": True, "columns": {},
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
                business_definition=suggestion.business_definition or obj.semantic_terms.business_definition,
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

        if accepted.get("parent") and suggestion.suggested_parent:
            parent_name = suggestion.suggested_parent.strip()
            obj.metadata["parent_object_type_name"] = parent_name
            parent_obj = name_to_type.get(parent_name)
            if parent_obj is not None and parent_obj.id != obj.id:
                obj.metadata["parent_object_type_id"] = parent_obj.id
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
                        touched = True
                    if col_ok and col_suggestion.label:
                        prop.label = col_suggestion.label[:40]
                        touched = True
                    elif col_ok and col_suggestion.description and not prop.label:
                        prop.label = col_suggestion.description[:40]
                        touched = True
                    if (
                        col_ok
                        and col_suggestion.enum_values
                        and prop.data_type in {"string", "enum"}
                    ):
                        prop.data_type = "enum"
                        prop.enum_values = list(col_suggestion.enum_values)
                        touched = True
                    break

        if touched:
            obj.metadata["semantic_enhanced_by"] = suggestions.model or "llm"
            modified += 1
    return modified
