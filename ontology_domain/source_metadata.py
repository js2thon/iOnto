"""数据源表结构与元数据提取、编辑与持久化。

提取层复用 ontology_modeling 的画像统计（列类型/空值/唯一性/样本值），
PG 路径叠加 information_schema 的表/列注释、主键与外键约束。
编辑层允许用户补充表描述、列描述并确认主键，保存到 workspace JSON，
供建模（schema_autogen / 映射工作台）作为元数据输入。
"""
from __future__ import annotations

import json
import os
import hashlib
from typing import Any, Dict, List, Optional

import pandas as pd

from ontology_modeling import extract_table_metas


def extract_source_metadata(
    raw_data: Dict[str, pd.DataFrame],
    source_kinds: Dict[str, str],
    pg_column_kinds: Optional[Dict[str, Dict[str, str]]] = None,
    pg_table_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """提取全部表的结构画像 + PG 元数据，返回可编辑的元数据字典。

    结构：{table: {
        "source_kind", "row_count", "description",
        "primary_key", "primary_key_source",
        "columns": [{name, kind, nullable, unique, null_count,
                     distinct_count, sample_values, description}],
        "foreign_keys": [{source_column, target_table, target_column}],
    }}
    """
    pg_column_kinds = pg_column_kinds or {}
    pg_table_metadata = pg_table_metadata or {}
    metas = extract_table_metas(raw_data, source_kinds, pg_column_kinds)

    result: Dict[str, Dict[str, Any]] = {}
    for name, meta in metas.items():
        pg_meta = pg_table_metadata.get(name) or {}
        pg_columns = pg_meta.get("columns") or {}
        columns: List[Dict[str, Any]] = []
        for col in meta.columns:
            pg_col = pg_columns.get(col.name) or {}
            columns.append({
                "name": col.name,
                "kind": col.kind,
                "sql_type": str(pg_col.get("sql_type") or pg_col.get("data_type") or pg_col.get("udt_name") or ""),
                "nullable": bool(pg_col.get("nullable", col.null_count > 0)),
                "unique": col.unique,
                "null_count": col.null_count,
                "distinct_count": col.distinct_count,
                "sample_values": col.sample_values,
                "description": str(pg_col.get("description") or ""),
            })
        pk_columns = pg_meta.get("primary_key_columns") or pg_meta.get("primary_keys") or []
        if isinstance(pk_columns, str):
            pk_columns = [pk_columns]
        pk_columns = [str(value) for value in pk_columns if value]
        pk = pg_meta.get("primary_key")
        if not pk and len(pk_columns) == 1:
            pk = pk_columns[0]
        pk_source = "pg_constraint" if (pk or pk_columns) else ""
        if not pk and not pk_columns:
            for cand in meta.primary_key_candidates:
                if cand.unique and cand.non_null:
                    pk = cand.column
                    pk_source = "inferred"
                    break
        result[name] = {
            "source_kind": meta.source_kind,
            "row_count": meta.row_count,
            "description": str(pg_meta.get("description") or ""),
            "primary_key": pk or "",
            "primary_key_columns": pk_columns or ([str(pk)] if pk else []),
            "primary_key_source": pk_source if (pk or pk_columns) else "",
            "source_id": str(pg_meta.get("source_id") or "default"),
            "business_object_key": str(pg_meta.get("business_object_key") or ""),
            "business_object_name": str(pg_meta.get("business_object_name") or ""),
            "columns": columns,
            "foreign_keys": [
                {
                    "source_column": str(fk.get("source_column") or ""),
                    "target_table": str(fk.get("target_table") or ""),
                    "target_column": str(fk.get("target_column") or ""),
                    "constraint_name": str(fk.get("constraint_name") or ""),
                    "match_ratio": fk.get("match_ratio"),
                    "rule": str(fk.get("rule") or "metadata"),
                }
                for fk in (pg_meta.get("foreign_keys") or [])
            ],
        }
    return result



def validate_source_metadata(metadata: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Validate metadata structure and declared PK/FK references."""
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(metadata, dict) or not metadata:
        return {"valid": False, "errors": ["metadata must be a non-empty object"], "warnings": [], "table_count": 0, "column_count": 0}
    column_count = 0
    for table_name, table in metadata.items():
        if not isinstance(table_name, str) or not table_name.strip() or not isinstance(table, dict):
            errors.append(f"invalid table metadata: {table_name!r}")
            continue
        columns = table.get("columns")
        if not isinstance(columns, list) or not columns:
            errors.append(f"{table_name}: columns must be a non-empty list")
            continue
        names = []
        for index, col in enumerate(columns):
            if not isinstance(col, dict) or not str(col.get("name") or "").strip():
                errors.append(f"{table_name}: column[{index}] has no name")
                continue
            name = str(col["name"]).strip()
            names.append(name)
            column_count += 1
            for key in ("null_count", "distinct_count"):
                value = col.get(key)
                if value is not None:
                    try:
                        if int(value) < 0: errors.append(f"{table_name}.{name}: {key} cannot be negative")
                    except (TypeError, ValueError):
                        errors.append(f"{table_name}.{name}: {key} must be an integer")
        if len(names) != len(set(names)): errors.append(f"{table_name}: duplicate column names")
        try:
            if int(table.get("row_count", 0) or 0) < 0: errors.append(f"{table_name}: row_count cannot be negative")
        except (TypeError, ValueError):
            errors.append(f"{table_name}: row_count must be an integer")
        pk_cols = table.get("primary_key_columns") or ([table.get("primary_key")] if table.get("primary_key") else [])
        if isinstance(pk_cols, str): pk_cols = [pk_cols]
        for pk in pk_cols:
            if pk not in names: errors.append(f"{table_name}: primary key column {pk!r} does not exist")
        if not pk_cols: warnings.append(f"{table_name}: no declared or inferred primary key")
        for fk in table.get("foreign_keys") or []:
            if not isinstance(fk, dict):
                errors.append(f"{table_name}: foreign key entry must be an object")
                continue
            source_col = str(fk.get("source_column") or "")
            target_table = str(fk.get("target_table") or "")
            target_col = str(fk.get("target_column") or "")
            ratio = fk.get("match_ratio")
            if ratio is not None:
                try:
                    if not 0 <= float(ratio) <= 1:
                        errors.append(f"{table_name}: FK match_ratio must be between 0 and 1")
                except (TypeError, ValueError):
                    errors.append(f"{table_name}: FK match_ratio must be numeric")
            if source_col not in names: errors.append(f"{table_name}: FK source column {source_col!r} does not exist")
            target = metadata.get(target_table)
            if target is None:
                warnings.append(f"{table_name}: FK target table {target_table!r} is not in the selected source snapshot")
            elif target_col not in {str(col.get("name") or "") for col in target.get("columns") or [] if isinstance(col, dict)}:
                errors.append(f"{table_name}: FK target column {target_table}.{target_col} does not exist")
    return {"valid": not errors, "errors": errors, "warnings": warnings, "table_count": len(metadata), "column_count": column_count}


def source_metadata_fingerprint(metadata: Dict[str, Dict[str, Any]]) -> str:
    """Stable structural fingerprint excluding sampled values and volatile counts."""
    structural = {}
    for table_name, table in sorted((metadata or {}).items()):
        if not isinstance(table, dict): continue
        structural[table_name] = {
            "source_id": table.get("source_id", "default"),
            "business_object_key": table.get("business_object_key", ""),
            "business_object_name": table.get("business_object_name", ""),
            "columns": sorted([{"name": col.get("name"), "kind": col.get("kind"), "sql_type": col.get("sql_type"), "nullable": col.get("nullable")} for col in (table.get("columns") or []) if isinstance(col, dict)], key=lambda item: str(item.get("name"))),
            "primary_key_columns": table.get("primary_key_columns") or ([table.get("primary_key")] if table.get("primary_key") else []),
            "foreign_keys": sorted([{"source_column": fk.get("source_column"), "target_table": fk.get("target_table"), "target_column": fk.get("target_column")} for fk in (table.get("foreign_keys") or []) if isinstance(fk, dict)], key=lambda item: (str(item.get("source_column")), str(item.get("target_table")), str(item.get("target_column")))),
        }
    payload = json.dumps(structural, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

def metadata_to_rows(metadata: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把元数据展平为表格行（st.dataframe 展示用）。"""
    rows: List[Dict[str, Any]] = []
    for table, meta in metadata.items():
        for col in meta.get("columns") or []:
            rows.append({
                "表": table,
                "列": col["name"],
                "类型": col["kind"],
                "可空": "是" if col.get("nullable") else "否",
                "唯一": "是" if col.get("unique") else "否",
                "空值数": col.get("null_count", 0),
                "去重数": col.get("distinct_count", 0),
                "样本值": ", ".join(str(v) for v in (col.get("sample_values") or [])[:3]),
                "列描述": col.get("description") or "",
            })
    return rows


def save_source_metadata(path: str, metadata: Dict[str, Dict[str, Any]]) -> None:
    """原子写元数据 JSON（UTF-8）。"""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def load_source_metadata(path: str) -> Dict[str, Dict[str, Any]]:
    """读取已保存的元数据；不存在或损坏时返回空字典。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def merge_metadata_edits(
    base: Dict[str, Dict[str, Any]],
    edits: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """把编辑结果合并回基础元数据。

    edits[table] = {"description", "primary_key", "columns": [
        {"name", "kind", "description"}...]}。
    列名可改（重命名同步主键与外键引用）；类型与描述直接覆盖；
    统计字段（空值/去重/样本值）保留提取值。
    """
    merged = json.loads(json.dumps(base, ensure_ascii=False))
    target_rename_maps: Dict[str, Dict[str, str]] = {}
    for table, edit in (edits or {}).items():
        if table not in merged:
            continue
        if "description" in edit:
            merged[table]["description"] = str(edit["description"] or "")
        if "business_object_key" in edit:
            merged[table]["business_object_key"] = str(edit["business_object_key"] or "").strip()
        if "business_object_name" in edit:
            merged[table]["business_object_name"] = str(edit["business_object_name"] or "").strip()
        if "primary_key" in edit:
            merged[table]["primary_key"] = str(edit["primary_key"] or "")
            merged[table]["primary_key_columns"] = [merged[table]["primary_key"]] if merged[table]["primary_key"] else []
            merged[table]["primary_key_source"] = "manual"
        if "primary_key_columns" in edit:
            values = edit.get("primary_key_columns") or []
            if isinstance(values, str):
                values = [values]
            merged[table]["primary_key_columns"] = [str(value) for value in values if value]
            merged[table]["primary_key"] = merged[table]["primary_key_columns"][0] if len(merged[table]["primary_key_columns"]) == 1 else ""
            merged[table]["primary_key_source"] = "manual"

        col_edits = edit.get("columns") or []
        old_cols = merged[table]["columns"]
        stats_by_name = {
            c["name"]: {
                "unique": c.get("unique", False),
                "sql_type": c.get("sql_type", ""),
                "null_count": c.get("null_count", 0),
                "distinct_count": c.get("distinct_count", 0),
                "sample_values": c.get("sample_values") or [],
                "nullable": c.get("nullable", True),
            }
            for c in old_cols
        }
        old_by_name = {c["name"]: c for c in old_cols}

        new_cols: List[Dict[str, Any]] = []
        rename_map: Dict[str, str] = {}
        seen_names = set()
        for col_edit in col_edits:
            old_name = str(col_edit.get("_old_name") or col_edit.get("name") or "")
            new_name = str(col_edit.get("name") or "").strip()
            if not new_name or new_name in seen_names:
                continue
            seen_names.add(new_name)
            if old_name and old_name != new_name:
                rename_map[old_name] = new_name
            stats = stats_by_name.get(old_name) or stats_by_name.get(new_name) or {
                "unique": False, "null_count": 0, "distinct_count": 0,
                "sample_values": [], "nullable": True,
            }
            new_cols.append({
                "name": new_name,
                "kind": str(col_edit.get("kind") or "text"),
                "description": str(col_edit.get("description") or ""),
                **stats,
                "sql_type": str(col_edit.get("sql_type") or stats.get("sql_type") or ""),
            })
        if new_cols:
            merged[table]["columns"] = new_cols

        # 列重命名同步主键
        pk = merged[table].get("primary_key")
        if pk and pk in rename_map:
            merged[table]["primary_key"] = rename_map[pk]
        merged[table]["primary_key_columns"] = [
            rename_map.get(column, column)
            for column in (merged[table].get("primary_key_columns") or ([pk] if pk else []))
        ]

        # 列重命名同步本表外键的 source_column
        for fk in merged[table].get("foreign_keys") or []:
            if fk.get("source_column") in rename_map:
                fk["source_column"] = rename_map[fk["source_column"]]
        if rename_map:
            target_rename_maps[table] = rename_map

    # A renamed referenced column must also update FK target_column in every source table.
    for source_meta in merged.values():
        for fk in source_meta.get("foreign_keys") or []:
            target_map = target_rename_maps.get(str(fk.get("target_table") or ""), {})
            target_column = fk.get("target_column")
            if target_column in target_map:
                fk["target_column"] = target_map[target_column]
    return merged


def rename_columns_in_data(
    raw_data: Dict[str, pd.DataFrame],
    metadata: Dict[str, Dict[str, Any]],
) -> Dict[str, pd.DataFrame]:
    """按元数据中的列名编辑结果重命名 DataFrame 列（数据侧同步）。

    只重命名存在的列；不删除数据列。返回新字典，不修改入参。
    """
    result: Dict[str, pd.DataFrame] = {}
    for name, df in (raw_data or {}).items():
        meta = metadata.get(name)
        if meta is None or not isinstance(df, pd.DataFrame):
            result[name] = df
            continue
        meta_names = [c["name"] for c in (meta.get("columns") or [])]
        if not meta_names or list(df.columns) == meta_names:
            result[name] = df
            continue
        # 按位置对齐重命名（编辑器保证列数与顺序不变）
        if len(meta_names) == len(df.columns):
            result[name] = df.set_axis(meta_names, axis=1)
        else:
            # 列数不一致时按交集重命名
            mapping = {
                old: new for old, new in zip(df.columns, meta_names)
                if old != new
            }
            result[name] = df.rename(columns=mapping)
    return result
