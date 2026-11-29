"""Ontology edit plans: the gated write path for canvas and LLM edits.

Mirrors the query pipeline contract: the LLM (or the ontosphere canvas)
only ever produces a declarative JSON plan. The plan is validated against
the current schema/instances with a whitelist, staged as a proposal, and
applied only after human approval — the same pending -> approved gate the
mapping workbench uses for contracts.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .instances import OntologyInstance
from .models import (
    Constraint, Identity, MappingContract, ObjectType, OntologySchema,
    Property, Relationship, new_id,
)

EDIT_PLAN_VERSION = "1.0"

INSTANCE_OPS = {
    "add_instance",
    "update_instance_properties",
    "remove_instance",
    "add_relationship",
    "remove_relationship",
}
SCHEMA_OPS = {
    "add_object_type",
    "add_property",
    "add_relationship_type",
}
ALLOWED_OPS = INSTANCE_OPS | SCHEMA_OPS

_DATA_TYPE_VALUES = {
    "string", "integer", "decimal", "number", "boolean",
    "date", "datetime", "enum", "object_ref", "json",
}


class EditPlanError(ValueError):
    """Raised when an edit plan fails deterministic validation."""


@dataclass
class EditPlan:
    plan_version: str = EDIT_PLAN_VERSION
    intent: str = "edit_ontology"
    base_ontology_id: str = ""
    base_ontology_version: int = 1
    operations: List[Dict[str, Any]] = field(default_factory=list)
    source: str = "canvas"  # canvas | llm
    rationale: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_version": self.plan_version,
            "intent": self.intent,
            "base_ontology_id": self.base_ontology_id,
            "base_ontology_version": self.base_ontology_version,
            "operations": self.operations,
            "source": self.source,
            "rationale": self.rationale,
        }

    def checksum(self) -> str:
        return "sha256:" + hashlib.sha256(
            json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")).encode("utf-8")
        ).hexdigest()


def parse_edit_plan(raw: Any) -> EditPlan:
    """Parse and shape-check a raw (LLM or bridge) edit plan payload."""
    if not isinstance(raw, dict):
        raise EditPlanError("Edit plan must be a JSON object")
    intent = raw.get("intent")
    if intent != "edit_ontology":
        raise EditPlanError(f"Unsupported intent: {intent!r}")
    operations = raw.get("operations")
    if not isinstance(operations, list) or not operations:
        raise EditPlanError("operations must be a non-empty array")
    for index, op in enumerate(operations):
        if not isinstance(op, dict) or "op" not in op:
            raise EditPlanError(f"operations[{index}] must be an object with an 'op' field")
        if op["op"] not in ALLOWED_OPS:
            raise EditPlanError(f"operations[{index}].op {op['op']!r} is not in the whitelist")
    return EditPlan(
        plan_version=str(raw.get("plan_version", EDIT_PLAN_VERSION)),
        intent="edit_ontology",
        base_ontology_id=str(raw.get("base_ontology_id", "")),
        base_ontology_version=int(raw.get("base_ontology_version", 1)),
        operations=operations,
        source=str(raw.get("source", "llm")),
        rationale=str(raw.get("rationale", "")),
    )


def validate_edit_plan(
    schema: OntologySchema,
    instances: Dict[str, OntologyInstance],
    plan: EditPlan,
) -> List[str]:
    """Deterministic whitelist validation. Returns a list of errors (empty = valid)."""
    errors: List[str] = []
    if plan.base_ontology_id and plan.base_ontology_id != schema.ontology_id:
        errors.append(f"base_ontology_id {plan.base_ontology_id} does not match {schema.ontology_id}")
    if plan.base_ontology_version != schema.version:
        errors.append(
            f"base_ontology_version {plan.base_ontology_version} does not match current version {schema.version}"
        )

    # Track the post-plan state so later operations can reference earlier ones.
    known_types = set(schema.object_types)
    known_properties = dict(schema.properties)
    known_relationships = dict(schema.relationships)
    known_instances = set(instances)
    # instance_id -> object_type_id for type checks.
    instance_types = {iid: inst.object_type_id for iid, inst in instances.items()}
    # (relationship_id, source_instance) -> set of targets for cardinality.
    edges: Dict[str, Dict[str, set]] = {}
    for iid, inst in instances.items():
        for rel_id, targets in inst.relationship_refs.items():
            edges.setdefault(rel_id, {}).setdefault(iid, set()).update(targets)

    for index, op in enumerate(plan.operations):
        where = f"operations[{index}] ({op['op']})"
        kind = op["op"]

        if kind == "add_instance":
            object_type_id = op.get("object_type_id")
            if object_type_id not in known_types:
                errors.append(f"{where}: unknown object_type_id {object_type_id!r}")
                continue
            properties = op.get("properties") or {}
            if not isinstance(properties, dict):
                errors.append(f"{where}: properties must be an object")
                continue
            for prop_id, value in properties.items():
                prop = known_properties.get(prop_id)
                if prop is None or prop.domain_object_type_id != object_type_id:
                    errors.append(f"{where}: property {prop_id!r} does not belong to {object_type_id}")
                elif value is None and not prop.nullable:
                    errors.append(f"{where}: property {prop_id!r} is not nullable")
            identity_values = op.get("identity_values") or {}
            if not isinstance(identity_values, dict) or not identity_values:
                errors.append(f"{where}: identity_values must be a non-empty object")
            new_id_value = _compute_instance_id(object_type_id, identity_values)
            if new_id_value in known_instances:
                errors.append(f"{where}: instance {new_id_value} already exists")

        elif kind == "update_instance_properties":
            instance_id = op.get("instance_id")
            if instance_id not in known_instances:
                errors.append(f"{where}: unknown instance_id {instance_id!r}")
                continue
            object_type_id = instance_types[instance_id]
            for prop_id in (op.get("set") or {}):
                prop = known_properties.get(prop_id)
                if prop is None or prop.domain_object_type_id != object_type_id:
                    errors.append(f"{where}: property {prop_id!r} does not belong to {object_type_id}")
            for prop_id in (op.get("remove") or []):
                prop = known_properties.get(prop_id)
                if prop is None or prop.domain_object_type_id != object_type_id:
                    errors.append(f"{where}: property {prop_id!r} does not belong to {object_type_id}")
                elif prop.required:
                    errors.append(f"{where}: cannot remove required property {prop_id!r}")

        elif kind == "remove_instance":
            instance_id = op.get("instance_id")
            if instance_id not in known_instances:
                errors.append(f"{where}: unknown instance_id {instance_id!r}")

        elif kind == "add_relationship":
            relationship_id = op.get("relationship_id")
            rel = known_relationships.get(relationship_id)
            if rel is None:
                errors.append(f"{where}: unknown relationship_id {relationship_id!r}")
                continue
            source_id = op.get("source_instance_id")
            target_id = op.get("target_instance_id")
            if source_id not in known_instances:
                errors.append(f"{where}: unknown source_instance_id {source_id!r}")
            if target_id not in known_instances:
                errors.append(f"{where}: unknown target_instance_id {target_id!r}")
            if source_id in known_instances and target_id in known_instances:
                if instance_types[source_id] != rel.source_object_type_id:
                    errors.append(f"{where}: source instance type does not match relationship source")
                if instance_types[target_id] != rel.target_object_type_id:
                    errors.append(f"{where}: target instance type does not match relationship target")
                existing = edges.get(relationship_id, {}).get(source_id, set())
                if target_id in existing:
                    errors.append(f"{where}: edge {source_id} -> {target_id} already exists")
                elif rel.target_max_cardinality is not None and len(existing) + 1 > rel.target_max_cardinality:
                    errors.append(f"{where}: exceeds target_max_cardinality {rel.target_max_cardinality}")
                else:
                    edges.setdefault(relationship_id, {}).setdefault(source_id, set()).add(target_id)

        elif kind == "remove_relationship":
            relationship_id = op.get("relationship_id")
            if relationship_id not in known_relationships:
                errors.append(f"{where}: unknown relationship_id {relationship_id!r}")
                continue
            source_id = op.get("source_instance_id")
            if source_id not in known_instances:
                errors.append(f"{where}: unknown source_instance_id {source_id!r}")
            target_id = op.get("target_instance_id")
            if target_id not in edges.get(relationship_id, {}).get(source_id, set()):
                errors.append(f"{where}: edge {source_id} -> {target_id} does not exist")
            else:
                edges[relationship_id][source_id].discard(target_id)

        elif kind == "add_object_type":
            name = op.get("name")
            if not isinstance(name, str) or not name.strip():
                errors.append(f"{where}: name is required")
            for existing in known_types:
                if schema.object_types[existing].name == name:
                    errors.append(f"{where}: object type name {name!r} already exists")

        elif kind == "add_property":
            object_type_id = op.get("object_type_id")
            if object_type_id not in known_types:
                errors.append(f"{where}: unknown object_type_id {object_type_id!r}")
                continue
            name = op.get("name")
            data_type = op.get("data_type", "string")
            if not isinstance(name, str) or not name.strip():
                errors.append(f"{where}: name is required")
            if data_type not in _DATA_TYPE_VALUES:
                errors.append(f"{where}: unsupported data_type {data_type!r}")

        elif kind == "add_relationship_type":
            source_type = op.get("source_object_type_id")
            target_type = op.get("target_object_type_id")
            if source_type not in known_types:
                errors.append(f"{where}: unknown source_object_type_id {source_type!r}")
            if target_type not in known_types:
                errors.append(f"{where}: unknown target_object_type_id {target_type!r}")

    return errors


def _compute_instance_id(object_type_id: str, identity_values: Dict[str, Any]) -> str:
    # Must match ontology_domain.mapping_engine._instance_id so ids stay
    # stable across mapping runs and agent edits.
    canonical = json.dumps(identity_values, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f"{object_type_id}:{digest}"


def apply_edit_plan(
    schema: OntologySchema,
    instances: Dict[str, OntologyInstance],
    plan: EditPlan,
    *,
    plan_checksum: str,
) -> Dict[str, Any]:
    """Apply a validated plan. Returns new instances plus a synthetic mapping-run result.

    The caller is responsible for persisting via the repository: the
    synthetic run satisfies the instance_lineage foreign key and records
    the plan checksum in every lineage entry.
    """
    errors = validate_edit_plan(schema, instances, plan)
    if errors:
        raise EditPlanError("; ".join(errors))

    import copy

    schema = copy.deepcopy(schema)
    instances = {iid: copy.deepcopy(inst) for iid, inst in instances.items()}
    created: List[Dict[str, Any]] = []
    removed: List[str] = []

    for op in plan.operations:
        kind = op["op"]

        if kind == "add_object_type":
            object_type = ObjectType(
                id=new_id("object-type"), name=op["name"],
                label=op.get("label") or op["name"],
                description=op.get("description", ""),
                status="draft",
            )
            schema.object_types[object_type.id] = object_type

        elif kind == "add_property":
            object_type_id = op["object_type_id"]
            prop = Property(
                id=new_id("property"), name=op["name"],
                label=op.get("label") or op["name"],
                domain_object_type_id=object_type_id,
                data_type=op.get("data_type", "string"),
            )
            schema.properties[prop.id] = prop
            schema.object_types[object_type_id].property_ids.append(prop.id)

        elif kind == "add_relationship_type":
            rel = Relationship(
                id=new_id("relationship"), name=op.get("name") or "related_to",
                label=op.get("label") or op.get("name") or "related_to",
                source_object_type_id=op["source_object_type_id"],
                target_object_type_id=op["target_object_type_id"],
                status="candidate",
            )
            schema.relationships[rel.id] = rel
            schema.object_types[rel.source_object_type_id].relationship_ids.append(rel.id)
            schema.object_types[rel.target_object_type_id].relationship_ids.append(rel.id)

        elif kind == "add_instance":
            object_type_id = op["object_type_id"]
            identity_values = op.get("identity_values") or {}
            instance_id = _compute_instance_id(object_type_id, identity_values)
            instance = OntologyInstance(
                id=instance_id,
                object_type_id=object_type_id,
                identity_values=identity_values,
                properties=op.get("properties") or {},
                ontology_id=schema.ontology_id,
                ontology_version=schema.version,
                metadata={"edit_plan_checksum": plan_checksum},
            )
            instances[instance_id] = instance
            created.append({"instance_id": instance_id, "object_type_id": object_type_id})

        elif kind == "update_instance_properties":
            instance = instances[op["instance_id"]]
            for prop_id, value in (op.get("set") or {}).items():
                instance.properties[prop_id] = value
            for prop_id in (op.get("remove") or []):
                instance.properties.pop(prop_id, None)
            instance.metadata["edit_plan_checksum"] = plan_checksum

        elif kind == "remove_instance":
            instance_id = op["instance_id"]
            instances.pop(instance_id, None)
            removed.append(instance_id)
            for inst in instances.values():
                for targets in inst.relationship_refs.values():
                    if instance_id in targets:
                        targets.remove(instance_id)

        elif kind == "add_relationship":
            source = instances[op["source_instance_id"]]
            source.relationship_refs.setdefault(op["relationship_id"], []).append(
                op["target_instance_id"]
            )
            source.metadata["edit_plan_checksum"] = plan_checksum

        elif kind == "remove_relationship":
            source = instances[op["source_instance_id"]]
            targets = source.relationship_refs.get(op["relationship_id"], [])
            if op["target_instance_id"] in targets:
                targets.remove(op["target_instance_id"])

    schema_errors = schema.validate()
    if schema_errors:
        raise EditPlanError("post-apply schema validation failed: " + "; ".join(schema_errors))

    run_id = new_id("agent-edit-run")
    result = {
        "run_id": run_id,
        "ontology_id": schema.ontology_id,
        "ontology_version": schema.version,
        "success": True,
        "kind": "agent_edit",
        "edit_plan": plan.to_dict(),
        "edit_plan_checksum": plan_checksum,
        "created": created,
        "removed": removed,
        "instances": instances,
    }
    return {"schema": schema, "instances": instances, "result": result}
