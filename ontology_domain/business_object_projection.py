"""Deterministic projection of human-approved business-object candidates to TBox."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import re

from .models import Identity, ObjectType, OntologySchema, Property
from .schema_autogen import map_kind_to_data_type, stable_id


@dataclass
class BusinessObjectProjectionResult:
    schema: OntologySchema
    report: Dict[str, Any] = field(default_factory=dict)


def _property_token(value: str) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", lambda match: match.group(1) + "_" + match.group(2), str(value or ""))
    return re.sub(r"[^0-9a-zA-Z一-鿿]+", "_", value).strip("_").lower()


def project_approved_business_objects(
    schema: OntologySchema,
    tables: Dict[str, Any],
    discovery: Dict[str, Any],
    approved_candidate_ids: Optional[List[str]] = None,
) -> BusinessObjectProjectionResult:
    """Merge only explicitly approved multi-source candidates into TBox.

    Existing mapping contracts or constraints referencing the classes being
    replaced block projection; this avoids silently invalidating published work.
    """
    approved = set(approved_candidate_ids or [])
    report: Dict[str, Any] = {
        "approved_requested": sorted(approved),
        "projected": [],
        "blocked": [],
        "skipped": [],
    }
    if not approved:
        report["status"] = "not_requested"
        return BusinessObjectProjectionResult(schema=schema, report=report)

    source_ref_to_key = {
        f"{getattr(table, 'source_id', 'default') or 'default'}::{getattr(table, 'table', key)}": key
        for key, table in tables.items()
    }
    object_id_by_table = {key: stable_id("object-type", key) for key in tables}
    candidates = {
        candidate["id"]: candidate
        for candidate in (discovery or {}).get("object_candidates", [])
        if isinstance(candidate, dict) and candidate.get("id")
    }

    for candidate_id in sorted(approved):
        candidate = candidates.get(candidate_id)
        if candidate is None:
            report["blocked"].append({"candidate_id": candidate_id, "reason": "candidate_not_found"})
            continue
        source_tables = list(candidate.get("source_tables") or [])
        if len(source_tables) < 2:
            report["skipped"].append({"candidate_id": candidate_id, "reason": "single_table_candidate"})
            continue
        table_keys = [source_ref_to_key.get(ref) for ref in source_tables]
        if any(key is None for key in table_keys):
            report["blocked"].append({"candidate_id": candidate_id, "reason": "source_table_not_found"})
            continue
        old_object_ids = {object_id_by_table[key] for key in table_keys}
        if not old_object_ids.issubset(set(schema.object_types)):
            report["blocked"].append({"candidate_id": candidate_id, "reason": "source_object_missing"})
            continue

        old_property_ids = {
            pid for pid, prop in schema.properties.items()
            if prop.domain_object_type_id in old_object_ids
        }
        old_identity_ids = {
            iid for iid, identity in schema.identities.items()
            if identity.object_type_id in old_object_ids
        }
        old_relationship_ids = {
            rid for rid, rel in schema.relationships.items()
            if rel.source_object_type_id in old_object_ids or rel.target_object_type_id in old_object_ids
        }

        contract_conflicts = []
        for contract in schema.mapping_contracts.values():
            target = contract.target_ref or {}
            if (target.get("object_type_id") in old_object_ids
                    or target.get("property_id") in old_property_ids
                    or target.get("relationship_id") in old_relationship_ids):
                contract_conflicts.append(contract.id)
            if set(contract.identity_refs or []) & old_identity_ids:
                contract_conflicts.append(contract.id)
        constraint_conflicts = [
            constraint.id for constraint in schema.constraints.values()
            if constraint.target_ref in old_object_ids | old_property_ids | old_identity_ids | old_relationship_ids
        ]
        if contract_conflicts or constraint_conflicts:
            report["blocked"].append({
                "candidate_id": candidate_id,
                "reason": "referenced_by_existing_contract_or_constraint",
                "mapping_contract_ids": sorted(set(contract_conflicts)),
                "constraint_ids": sorted(set(constraint_conflicts)),
            })
            continue

        property_sources: Dict[str, List[Dict[str, Any]]] = {}
        for prop_candidate in candidate.get("properties") or []:
            token = _property_token(prop_candidate.get("name"))
            if token:
                property_sources[token] = list(prop_candidate.get("source_fields") or [])
        type_by_token: Dict[str, str] = {}
        property_ids: Dict[str, str] = {}
        conflict = None
        for token, fields in property_sources.items():
            types = {
                map_kind_to_data_type(str(field.get("data_type") or "string"),
                                      str(field.get("data_type") or ""))
                for field in fields
            }
            if len(types) > 1:
                if types.issubset({"integer", "decimal"}):
                    data_type = "decimal"
                else:
                    conflict = {"property": token, "incompatible_data_types": sorted(types)}
                    break
            else:
                data_type = next(iter(types), "string")
            type_by_token[token] = data_type
            property_ids[token] = stable_id("business-property", candidate_id, token)

        if conflict:
            report["blocked"].append({
                "candidate_id": candidate_id, "reason": "property_type_conflict", **conflict,
            })
            continue

        merged_object_id = stable_id("business-object", candidate_id)
        merged_properties = {}
        for token, fields in property_sources.items():
            descriptions = [str(field.get("description") or "") for field in fields]
            description = next((value for value in descriptions if value), "")
            pid = property_ids[token]
            merged_properties[pid] = Property(
                id=pid,
                name=token,
                label=description or token,
                domain_object_type_id=merged_object_id,
                data_type=type_by_token[token],
                description=description,
                nullable=True,
                metadata={
                    "generated_from": "approved_business_object_candidate",
                    "business_object_candidate_id": candidate_id,
                    "source_fields": fields,
                },
            )

        merged_identities = {}
        identity_ids = []
        for identity in candidate.get("identity_candidates") or []:
            source_id = str(identity.get("source_id") or "default")
            table_name = str(identity.get("table") or "")
            refs = []
            for column in identity.get("columns") or []:
                token = _property_token(column)
                if token in property_ids:
                    refs.append(property_ids[token])
            if not refs:
                continue
            iid = stable_id("business-identity", candidate_id, source_id, table_name)
            identity_ids.append(iid)
            merged_identities[iid] = Identity(
                id=iid,
                object_type_id=merged_object_id,
                name=f"{source_id}:{table_name} identity",
                property_refs=refs,
                identity_type="composite" if len(refs) > 1 else "technical",
                unique_scope=source_id,
                status="draft",
                metadata={
                    "source_id": source_id,
                    "source_table": table_name,
                    "source_identity_columns": list(identity.get("columns") or []),
                    "declared": bool(identity.get("declared")),
                },
            )

        # Replace source object/property/identity nodes, then redirect existing edges.
        for oid in old_object_ids:
            schema.object_types.pop(oid, None)
        for pid in old_property_ids:
            schema.properties.pop(pid, None)
        for iid in old_identity_ids:
            schema.identities.pop(iid, None)
        for rid in old_relationship_ids:
            rel = schema.relationships[rid]
            if rel.source_object_type_id in old_object_ids:
                rel.source_object_type_id = merged_object_id
            if rel.target_object_type_id in old_object_ids:
                rel.target_object_type_id = merged_object_id
            # A relationship between two source representations of the same
            # business object becomes an internal join, not a self-relation.
            if rel.source_object_type_id == rel.target_object_type_id:
                schema.relationships.pop(rid, None)

        schema.properties.update(merged_properties)
        schema.identities.update(merged_identities)
        schema.object_types[merged_object_id] = ObjectType(
            id=merged_object_id,
            name=str(candidate.get("name") or candidate_id),
            label=str(candidate.get("name") or candidate_id),
            description="Approved business object projected from multiple source tables.",
            object_category="master",
            property_ids=list(merged_properties),
            identity_ids=identity_ids,
            relationship_ids=[],
            status="draft",
            metadata={
                "generated_from": "business_object_discovery",
                "business_object_candidate_id": candidate_id,
                "source_ids": list(candidate.get("source_ids") or []),
                "source_tables": source_tables,
                "source_table_object_ids": sorted(old_object_ids),
            },
        )

        # Rebuild endpoint indexes after relationship redirection.
        for obj in schema.object_types.values():
            obj.relationship_ids = []
        for rid, rel in schema.relationships.items():
            if rel.source_object_type_id in schema.object_types:
                schema.object_types[rel.source_object_type_id].relationship_ids.append(rid)
            if rel.target_object_type_id in schema.object_types and rel.target_object_type_id != rel.source_object_type_id:
                schema.object_types[rel.target_object_type_id].relationship_ids.append(rid)

        report["projected"].append({
            "candidate_id": candidate_id,
            "object_type_id": merged_object_id,
            "source_tables": source_tables,
            "property_count": len(merged_properties),
            "identity_count": len(merged_identities),
        })

    report["status"] = "completed" if not report["blocked"] else "completed_with_blockers"
    report["schema_errors"] = schema.validate()
    return BusinessObjectProjectionResult(schema=schema, report=report)
