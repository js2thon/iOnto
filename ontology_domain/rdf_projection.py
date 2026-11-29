"""RDF projection between the V5 domain model and rdflib graphs.

This module is the single coupling point between iOnto's V5
OntologySchema/OntologyInstance model and the RDF ecosystem (rdflib,
pyshacl, owlrl, ontosphere). Projection is one-directional per call:
schema and instances are projected into graphs; SHACL shapes are derived
from the schema; a Turtle/TriG export feeds the browser canvas.

Identifier mapping is lossless and reversible: V5 ids such as
"object-type:uuid" or "type:sha256prefix" become URI local names by
replacing ":" with "-", and a reverse registry maps URIs back to V5 ids.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from rdflib import RDF, RDFS, OWL, SH, Graph, Literal, Namespace, URIRef
from rdflib.namespace import XSD

from .instances import OntologyInstance
from .models import OntologySchema, Property, Relationship

INFERRED_GRAPH_IRI = "urn:ionto:inferred"
SHACL_MAX_TRIPLES = 200_000

_XSD_TYPE_MAP = {
    "string": XSD.string,
    "integer": XSD.integer,
    "decimal": XSD.decimal,
    "number": XSD.double,
    "boolean": XSD.boolean,
    "date": XSD.date,
    "datetime": XSD.dateTime,
    "enum": XSD.string,
    "json": XSD.string,
    "object_ref": XSD.string,
}


class ProjectionError(ValueError):
    """Raised when a V5 entity cannot be projected to RDF."""


def _term_for_id(v5_id: str) -> str:
    return v5_id.replace(":", "-")


def _id_from_term(term: str) -> str:
    # Reverse of _term_for_id: V5 ids are "prefix:body" where body is a
    # uuid, a sha256 prefix, or a short slug — none of which contain ":".
    # The term replaces every ":" with "-", so only the first "-" is the
    # separator; the rest of the body keeps its original hyphens.
    head, sep, rest = term.partition("-")
    if not sep:
        return term
    return f"{head}:{rest}"


class ProjectionContext:
    """Namespace plus the V5-id <-> URI registry for one projection."""

    def __init__(self, ontology_id: str):
        self.ontology_id = ontology_id
        self.namespace = Namespace(f"https://ionto.local/{ontology_id}/")
        self._uri_to_id: Dict[str, str] = {}
        self._id_to_uri: Dict[str, URIRef] = {}

    def uri_for(self, v5_id: str) -> URIRef:
        cached = self._id_to_uri.get(v5_id)
        if cached is not None:
            return cached
        term = _term_for_id(v5_id)
        uri = self.namespace[term]
        self._id_to_uri[v5_id] = uri
        self._uri_to_id[str(uri)] = v5_id
        return uri

    def id_for(self, uri: URIRef) -> Optional[str]:
        return self._uri_to_id.get(str(uri))

    @property
    def registry(self) -> Dict[str, str]:
        return dict(self._uri_to_id)


def _typed_literal(value: Any, data_type: str) -> Literal:
    """Project a V5 property value as a typed RDF literal.

    Values that cannot be represented in the declared XSD type (e.g. a
    string where integer is declared) are projected as plain string
    literals so SHACL reports a datatype violation instead of crashing
    the projection.
    """
    if value is None:
        raise ProjectionError("None cannot be projected as a typed literal")
    xsd_type = _XSD_TYPE_MAP.get(data_type, XSD.string)
    if data_type == "integer":
        try:
            return Literal(int(value), datatype=XSD.integer)
        except (TypeError, ValueError):
            return Literal(str(value))
    if data_type == "decimal":
        return Literal(str(value), datatype=XSD.decimal)
    if data_type == "number":
        try:
            return Literal(float(value), datatype=XSD.double)
        except (TypeError, ValueError):
            return Literal(str(value))
    if data_type == "boolean":
        if isinstance(value, bool):
            return Literal(value, datatype=XSD.boolean)
        return Literal(str(value))
    return Literal(str(value), datatype=xsd_type)


def project_schema(schema: OntologySchema, context: Optional[ProjectionContext] = None) -> Graph:
    """Project the T-Box: object types, properties, relationships, identities."""
    ctx = context or ProjectionContext(schema.ontology_id)
    graph = Graph()
    graph.bind("ionto", ctx.namespace)
    graph.bind("owl", OWL)
    graph.bind("rdfs", RDFS)

    for obj in schema.object_types.values():
        cls = ctx.uri_for(obj.id)
        graph.add((cls, RDF.type, OWL.Class))
        graph.add((cls, RDFS.label, Literal(obj.label)))
        if obj.description:
            graph.add((cls, RDFS.comment, Literal(obj.description)))

    for prop in schema.properties.values():
        uri = ctx.uri_for(prop.id)
        graph.add((uri, RDF.type, OWL.DatatypeProperty))
        graph.add((uri, RDFS.label, Literal(prop.label)))
        domain = schema.object_types.get(prop.domain_object_type_id)
        if domain is not None:
            graph.add((uri, RDFS.domain, ctx.uri_for(domain.id)))
        xsd_type = _XSD_TYPE_MAP.get(prop.data_type, XSD.string)
        graph.add((uri, RDFS.range, xsd_type))

    for rel in schema.relationships.values():
        uri = ctx.uri_for(rel.id)
        graph.add((uri, RDF.type, OWL.ObjectProperty))
        graph.add((uri, RDFS.label, Literal(rel.label)))
        source = schema.object_types.get(rel.source_object_type_id)
        target = schema.object_types.get(rel.target_object_type_id)
        if source is not None:
            graph.add((uri, RDFS.domain, ctx.uri_for(source.id)))
        if target is not None:
            graph.add((uri, RDFS.range, ctx.uri_for(target.id)))

    for identity in schema.identities.values():
        obj = schema.object_types.get(identity.object_type_id)
        if obj is None:
            continue
        cls = ctx.uri_for(obj.id)
        for prop_id in identity.property_refs:
            prop = schema.properties.get(prop_id)
            if prop is not None:
                graph.add((cls, OWL.hasKey, ctx.uri_for(prop.id)))
    return graph


def project_instances(
    schema: OntologySchema,
    instances: Iterable[OntologyInstance],
    context: Optional[ProjectionContext] = None,
) -> Graph:
    """Project the A-Box: typed instances, property literals, relationship edges."""
    ctx = context or ProjectionContext(schema.ontology_id)
    graph = Graph()
    graph.bind("ionto", ctx.namespace)

    for instance in instances:
        obj = schema.object_types.get(instance.object_type_id)
        if obj is None:
            raise ProjectionError(
                f"Instance {instance.id} references unknown ObjectType {instance.object_type_id}"
            )
        node = ctx.uri_for(instance.id)
        graph.add((node, RDF.type, ctx.uri_for(obj.id)))
        for prop_id, value in instance.properties.items():
            prop = schema.properties.get(prop_id)
            if prop is None:
                raise ProjectionError(
                    f"Instance {instance.id} references unknown Property {prop_id}"
                )
            graph.add((node, ctx.uri_for(prop.id), _typed_literal(value, prop.data_type)))
        for rel_id, target_ids in instance.relationship_refs.items():
            rel = schema.relationships.get(rel_id)
            if rel is None:
                raise ProjectionError(
                    f"Instance {instance.id} references unknown Relationship {rel_id}"
                )
            for target_id in target_ids:
                graph.add((node, ctx.uri_for(rel.id), ctx.uri_for(target_id)))
    return graph


def build_shacl_shapes(schema: OntologySchema, context: Optional[ProjectionContext] = None) -> Graph:
    """Derive SHACL NodeShapes/PropertyShapes from the V5 schema.

    Structural rules (datatype, cardinality, enum membership) are always
    generated. Constraints with validation_engine == "shacl" are attached
    as additional shape constraints whose URI encodes the constraint id so
    validation reports can be traced back to the V5 Constraint.
    """
    ctx = context or ProjectionContext(schema.ontology_id)
    graph = Graph()
    graph.bind("ionto", ctx.namespace)
    graph.bind("sh", SH)

    for obj in schema.object_types.values():
        shape = ctx.uri_for(f"shape:{obj.id}")
        graph.add((shape, RDF.type, SH.NodeShape))
        graph.add((shape, SH.targetClass, ctx.uri_for(obj.id)))

    for prop in schema.properties.values():
        obj = schema.object_types.get(prop.domain_object_type_id)
        if obj is None:
            continue
        node_shape = ctx.uri_for(f"shape:{obj.id}")
        prop_shape = ctx.uri_for(f"shape:{prop.id}")
        graph.add((prop_shape, RDF.type, SH.PropertyShape))
        graph.add((prop_shape, SH.path, ctx.uri_for(prop.id)))
        graph.add((node_shape, SH.property, prop_shape))
        xsd_type = _XSD_TYPE_MAP.get(prop.data_type, XSD.string)
        graph.add((prop_shape, SH.datatype, xsd_type))
        if prop.required:
            graph.add((prop_shape, SH.minCount, Literal(1)))
        if prop.max_cardinality is not None:
            graph.add((prop_shape, SH.maxCount, Literal(prop.max_cardinality)))
        if prop.enum_values:
            graph.add((prop_shape, SH["in"], _enum_list(graph, prop_shape, prop.enum_values)))

    for rel in schema.relationships.values():
        source = schema.object_types.get(rel.source_object_type_id)
        if source is None:
            continue
        node_shape = ctx.uri_for(f"shape:{source.id}")
        rel_shape = ctx.uri_for(f"shape:{rel.id}")
        graph.add((rel_shape, RDF.type, SH.PropertyShape))
        graph.add((rel_shape, SH.path, ctx.uri_for(rel.id)))
        graph.add((node_shape, SH.property, rel_shape))
        if rel.target_min_cardinality:
            graph.add((rel_shape, SH.minCount, Literal(rel.target_min_cardinality)))
        if rel.target_max_cardinality is not None:
            graph.add((rel_shape, SH.maxCount, Literal(rel.target_max_cardinality)))

    for constraint in schema.constraints.values():
        if constraint.validation_engine != "shacl":
            continue
        target_shape = _shape_for_target(schema, ctx, constraint.target_ref)
        if target_shape is None:
            continue
        constraint_node = ctx.uri_for(f"constraint:{constraint.id}")
        graph.add((constraint_node, RDF.type, SH.PropertyShape))
        graph.add((constraint_node, SH.path, _constraint_path(schema, ctx, constraint))
                 if _constraint_path(schema, ctx, constraint) is not None else (constraint_node, SH.path, SH.path))
        graph.add((target_shape, SH.property, constraint_node))
        graph.add((constraint_node, SH.message, Literal(constraint.message or constraint.name)))
        severity = _shacl_severity(constraint.severity)
        if severity is not None:
            graph.add((constraint_node, SH.severity, severity))
        _apply_constraint_rule(graph, constraint_node, constraint)
    return graph


def _enum_list(graph: Graph, shape: URIRef, values: List[Any]) -> URIRef:
    # Items are typed xsd:string literals to match the projected instance
    # literals; pyshacl compares typed and plain literals as unequal.
    list_node = URIRef(str(shape) + "-in")
    items = [Literal(str(v), datatype=XSD.string) for v in values]
    current = list_node
    for index, item in enumerate(items):
        graph.add((current, RDF.first, item))
        nxt = RDF.nil if index == len(items) - 1 else URIRef(f"{list_node}-{index + 1}")
        graph.add((current, RDF.rest, nxt))
        current = nxt
    return list_node


def _shape_for_target(schema: OntologySchema, ctx: ProjectionContext, target_ref: str) -> Optional[URIRef]:
    if target_ref in schema.object_types:
        return ctx.uri_for(f"shape:{target_ref}")
    prop = schema.properties.get(target_ref)
    if prop is not None:
        return ctx.uri_for(f"shape:{prop.domain_object_type_id}")
    rel = schema.relationships.get(target_ref)
    if rel is not None:
        return ctx.uri_for(f"shape:{rel.source_object_type_id}")
    return None


def _constraint_path(schema: OntologySchema, ctx: ProjectionContext, constraint) -> Optional[URIRef]:
    if constraint.target_ref in schema.properties or constraint.target_ref in schema.relationships:
        return ctx.uri_for(constraint.target_ref)
    return None


def _shacl_severity(severity: str):
    mapping = {"block": SH.Violation, "error": SH.Violation, "warning": SH.Warning, "info": SH.Info}
    return mapping.get(severity)


def _apply_constraint_rule(graph: Graph, node: URIRef, constraint) -> None:
    """Translate the small closed set of constraint types to SHACL atoms."""
    rule = constraint.constraint_type
    params = constraint.parameters or {}
    if rule == "required":
        graph.add((node, SH.minCount, Literal(1)))
    elif rule == "unique":
        graph.add((node, SH.uniqueLang, Literal(False)) if params.get("case_insensitive")
                  else (node, SH.nodeKind, SH.IRI))
    elif rule == "pattern" and constraint.expression:
        graph.add((node, SH.pattern, Literal(constraint.expression)))
    elif rule == "min_length" and params.get("value") is not None:
        graph.add((node, SH.minLength, Literal(int(params["value"]))))
    elif rule == "max_length" and params.get("value") is not None:
        graph.add((node, SH.maxLength, Literal(int(params["value"]))))
    elif rule == "min_value" and params.get("value") is not None:
        graph.add((node, SH.minInclusive, Literal(params["value"])))
    elif rule == "max_value" and params.get("value") is not None:
        graph.add((node, SH.maxInclusive, Literal(params["value"])))
    # Unknown constraint types stay as message-only shapes; the report still
    # surfaces them via the constraint id.


def run_shacl_validation(
    schema: OntologySchema,
    instances: Iterable[OntologyInstance],
    *,
    max_triples: int = SHACL_MAX_TRIPLES,
) -> Dict[str, Any]:
    """Validate projected instances against generated SHACL shapes.

    Returns a structured report; each result carries the V5 instance id,
    property/relationship path, and the originating Constraint id when the
    violation came from an explicit shacl-engine constraint.
    """
    try:
        from pyshacl import validate as pyshacl_validate
    except ImportError as exc:  # pragma: no cover - environment guard
        raise ProjectionError("pyshacl is not installed") from exc

    ctx = ProjectionContext(schema.ontology_id)
    data_graph = project_instances(schema, instances, ctx)
    shapes_graph = build_shacl_shapes(schema, ctx)
    if len(data_graph) + len(shapes_graph) > max_triples:
        return {
            "conformance": None,
            "skipped": "graph_too_large",
            "triple_count": len(data_graph) + len(shapes_graph),
            "results": [],
        }

    conforms, results_graph, results_text = pyshacl_validate(
        data_graph, shacl_graph=shapes_graph, inference="none", advanced=True
    )
    results = _parse_shacl_results(results_graph, ctx, schema)
    return {
        "conformance": bool(conforms),
        "skipped": None,
        "triple_count": len(data_graph) + len(shapes_graph),
        "results": results,
        "results_text": results_text,
    }


def _parse_shacl_results(results_graph: Graph, ctx: ProjectionContext, schema: OntologySchema) -> List[Dict[str, Any]]:
    sh = SH
    parsed: List[Dict[str, Any]] = []
    for result in results_graph.subjects(RDF.type, sh.ValidationResult):
        focus = results_graph.value(result, sh.focusNode)
        path = results_graph.value(result, sh.resultPath)
        value = results_graph.value(result, sh.value)
        message = results_graph.value(result, sh.resultMessage)
        severity = results_graph.value(result, sh.resultSeverity)
        # pyshacl reports the originating shape in sh:sourceShape; explicit
        # V5 constraints use "constraint:<id>" URIs, structural shapes use
        # "shape:<id>" URIs.
        source = (results_graph.value(result, sh.sourceShape)
                  or results_graph.value(result, sh.sourceConstraint))
        constraint_id = None
        if source is not None:
            v5_id = ctx.id_for(source)
            if v5_id and v5_id.startswith("constraint:"):
                constraint_id = v5_id[len("constraint:"):]
        path_id = ctx.id_for(path) if path is not None else None
        parsed.append({
            "focus_instance_id": ctx.id_for(focus) if focus is not None else str(focus),
            "path": path_id or (str(path) if path is not None else None),
            "value": str(value) if value is not None else None,
            "message": str(message) if message is not None else "",
            "severity": str(severity).rsplit("#", 1)[-1] if severity is not None else None,
            "constraint_id": constraint_id,
            "target_ref": schema.constraints[constraint_id].target_ref if constraint_id and constraint_id in schema.constraints else None,
        })
    return parsed


def export_turtle(
    schema: OntologySchema,
    instances: Iterable[OntologyInstance],
    *,
    include_schema: bool = True,
) -> str:
    """Serialize the projection as Turtle for the browser canvas."""
    ctx = ProjectionContext(schema.ontology_id)
    graph = Graph()
    graph.bind("ionto", ctx.namespace)
    if include_schema:
        graph += project_schema(schema, ctx)
    graph += project_instances(schema, instances, ctx)
    return graph.serialize(format="turtle")


def export_trig(
    schema: OntologySchema,
    instances: Iterable[OntologyInstance],
    inferred: Optional[Graph] = None,
) -> str:
    """Serialize asserted data plus the inferred named graph as TriG."""
    from rdflib import Dataset

    ctx = ProjectionContext(schema.ontology_id)
    dataset = Dataset()
    asserted = dataset.graph(URIRef("urn:ionto:data"))
    for triple in project_schema(schema, ctx):
        asserted.add(triple)
    for triple in project_instances(schema, instances, ctx):
        asserted.add(triple)
    if inferred is not None:
        inferred_graph = dataset.graph(URIRef(INFERRED_GRAPH_IRI))
        for triple in inferred:
            inferred_graph.add(triple)
    return dataset.serialize(format="trig")


# ----------------------------------------------------------------------
# Canvas edit capture: ontosphere MCP tool calls -> V5 edit operations
# ----------------------------------------------------------------------

# Only these canvas tools are translated into V5 edit operations; every
# other tool (layout, focus, query, export...) is read-only or
# canvas-local and never reaches the write path.
CANVAS_EDIT_TOOLS = {"addNode", "removeNode", "addLink", "removeLink", "updateNode"}


class CanvasEditTranslationError(ValueError):
    """Raised when a canvas tool call cannot map to V5 edit operations."""


def translate_canvas_tool_call(
    schema: OntologySchema,
    instances: Iterable[OntologyInstance],
    tool: str,
    params: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Translate one ontosphere MCP edit tool call into V5 edit operations.

    The returned operations are EditPlan operations (same whitelist the
    LLM path uses); the caller stages them as a proposal. IRIs are mapped
    back to V5 ids through the projection registry. Anything that cannot
    be mapped losslessly raises CanvasEditTranslationError — the canvas
    edit is then rejected with a structured report instead of being
    partially applied.
    """
    if tool not in CANVAS_EDIT_TOOLS:
        raise CanvasEditTranslationError(f"tool {tool!r} is not an editable canvas operation")

    ctx = ProjectionContext(schema.ontology_id)
    # Register every known id so reverse lookups resolve.
    for object_type in schema.object_types:
        ctx.uri_for(object_type)
    for prop_id in schema.properties:
        ctx.uri_for(prop_id)
    for rel_id in schema.relationships:
        ctx.uri_for(rel_id)
    for inst in instances:
        ctx.uri_for(inst.id)

    def resolve(iri: str) -> str:
        v5_id = ctx.id_for(URIRef(iri))
        if v5_id is None:
            raise CanvasEditTranslationError(f"IRI {iri} is not part of this ontology projection")
        return v5_id

    if tool == "addNode":
        return _translate_add_node(schema, ctx, params, resolve)
    if tool == "removeNode":
        instance_id = resolve(str(params.get("iri", "")))
        return [{"op": "remove_instance", "instance_id": instance_id}]
    if tool == "addLink":
        return [{
            "op": "add_relationship",
            "relationship_id": resolve(str(params.get("predicateIri", ""))),
            "source_instance_id": resolve(str(params.get("subjectIri", ""))),
            "target_instance_id": resolve(str(params.get("objectIri", ""))),
        }]
    if tool == "removeLink":
        return [{
            "op": "remove_relationship",
            "relationship_id": resolve(str(params.get("predicateIri", ""))),
            "source_instance_id": resolve(str(params.get("subjectIri", ""))),
            "target_instance_id": resolve(str(params.get("objectIri", ""))),
        }]
    if tool == "updateNode":
        return _translate_update_node(schema, ctx, params, resolve)
    raise CanvasEditTranslationError(f"unhandled tool {tool!r}")  # pragma: no cover


def _translate_add_node(
    schema: OntologySchema, ctx: ProjectionContext,
    params: Dict[str, Any], resolve,
) -> List[Dict[str, Any]]:
    type_iri = str(params.get("typeIri") or "")
    if not type_iri:
        raise CanvasEditTranslationError("addNode requires typeIri to map to an ObjectType")
    object_type_id = resolve(type_iri)
    if object_type_id not in schema.object_types:
        raise CanvasEditTranslationError(
            f"addNode type {type_iri} is not a projected ObjectType (schema-level edits are not supported from the canvas)"
        )
    label = str(params.get("label") or "")
    if not label:
        raise CanvasEditTranslationError("addNode requires a label to derive identity values")

    # Derive identity from the first identity property of the object type.
    identity = next(
        (schema.identities[i] for i in schema.object_types[object_type_id].identity_ids),
        None,
    )
    if identity is None or not identity.property_refs:
        raise CanvasEditTranslationError(
            f"ObjectType {object_type_id} has no Identity; canvas-created instances cannot be keyed"
        )
    identity_property = schema.properties.get(identity.property_refs[0])
    if identity_property is None:
        raise CanvasEditTranslationError("identity property missing from schema")

    return [{
        "op": "add_instance",
        "object_type_id": object_type_id,
        "identity_values": {identity_property.id: label},
        "properties": {identity_property.id: label},
    }]


def _translate_update_node(
    schema: OntologySchema, ctx: ProjectionContext,
    params: Dict[str, Any], resolve,
) -> List[Dict[str, Any]]:
    instance_id = resolve(str(params.get("iri", "")))
    set_properties = params.get("setProperties") or []
    set_ops: Dict[str, Any] = {}
    for entry in set_properties:
        if not isinstance(entry, dict):
            raise CanvasEditTranslationError("setProperties entries must be objects")
        prop_id = resolve(str(entry.get("predicateIri", "")))
        if prop_id not in schema.properties:
            raise CanvasEditTranslationError(
                f"property {prop_id} is not projected (schema-level edits are not supported from the canvas)"
            )
        set_ops[prop_id] = entry.get("value")
    operations: List[Dict[str, Any]] = []
    if set_ops:
        operations.append({
            "op": "update_instance_properties",
            "instance_id": instance_id,
            "set": set_ops,
        })
    if not operations:
        raise CanvasEditTranslationError("updateNode carried no translatable changes")
    return operations


# ----------------------------------------------------------------------
# Ontosphere 精炼回写：从精炼后的 RDF 重建 V5 Schema 新版本
# ----------------------------------------------------------------------

_XSD_TO_DATA_TYPE = {
    str(XSD.string): "string",
    str(XSD.integer): "integer",
    str(XSD.decimal): "decimal",
    str(XSD.double): "number",
    str(XSD.boolean): "boolean",
    str(XSD.date): "date",
    str(XSD.dateTime): "datetime",
}


def import_refined_rdf(
    base_schema: OntologySchema,
    rdf_content: str,
    repository: Any,
    *,
    source: str = "ontosphere_refine",
) -> OntologySchema:
    """Parse Ontosphere-refined RDF and persist it as a new V5 schema version.

    Only T-Box statements are imported (classes, datatype/object properties,
    labels, comments, domains, ranges, hasKey). A-Box instance statements in
    the file are ignored: instances flow through the mapping workbench, not
    the write-back path. Unknown classes/properties outside the projection
    namespace are skipped so external ontology references do not leak in.
    """
    from .models import Identity, ObjectType, Property, Relationship, SemanticTerms

    ctx = ProjectionContext(base_schema.ontology_id)
    # Pre-register every base entity so URI -> V5-id resolution is exact.
    # The local-name fallback cannot reverse prefixes that contain "-" (e.g.
    # "object-type:uuid"), so the registry is the authoritative mapping.
    for entity_id in (
        list(base_schema.object_types)
        + list(base_schema.properties)
        + list(base_schema.relationships)
        + list(base_schema.identities)
    ):
        ctx.uri_for(entity_id)
    graph = Graph()
    try:
        graph.parse(data=rdf_content, format="turtle")
    except Exception:
        try:
            graph.parse(data=rdf_content, format="trig")
        except Exception as exc:
            raise ProjectionError(f"无法解析精炼后的 RDF：{exc}")

    def resolve(uri: URIRef) -> Optional[str]:
        v5_id = ctx.id_for(uri)
        if v5_id is not None:
            return v5_id
        # URIs the projection produced but this fresh context has not
        # registered yet: derive the V5 id from the local name.
        if str(uri).startswith(str(ctx.namespace)):
            return _id_from_term(str(uri)[len(str(ctx.namespace)):])
        return None

    # Start from the base schema so structure (identities, contracts,
    # constraints) survives; refined labels/comments/types overwrite.
    import copy
    schema = copy.deepcopy(base_schema)
    versions = repository.list_schema_versions(base_schema.ontology_id)
    schema.version = max([int(v["version"]) for v in versions] + [0]) + 1
    schema.metadata["refined_from"] = {
        "base_version": base_schema.version,
        "source": source,
    }

    for cls in graph.subjects(RDF.type, OWL.Class):
        v5_id = resolve(cls)
        if v5_id is None:
            continue
        obj = schema.object_types.get(v5_id)
        if obj is None:
            continue
        label = graph.value(cls, RDFS.label)
        if label is not None and str(label).strip():
            obj.label = str(label)
        comment = graph.value(cls, RDFS.comment)
        if comment is not None and str(comment).strip():
            obj.description = str(comment)

    for uri in graph.subjects(RDF.type, OWL.DatatypeProperty):
        v5_id = resolve(uri)
        if v5_id is None:
            continue
        prop = schema.properties.get(v5_id)
        if prop is None:
            continue
        label = graph.value(uri, RDFS.label)
        if label is not None and str(label).strip():
            prop.label = str(label)
        range_uri = graph.value(uri, RDFS.range)
        if range_uri is not None:
            prop.data_type = _XSD_TO_DATA_TYPE.get(str(range_uri), prop.data_type)

    for uri in graph.subjects(RDF.type, OWL.ObjectProperty):
        v5_id = resolve(uri)
        if v5_id is None:
            continue
        rel = schema.relationships.get(v5_id)
        if rel is None:
            continue
        label = graph.value(uri, RDFS.label)
        if label is not None and str(label).strip():
            rel.label = str(label)

    errors = schema.validate()
    if errors:
        raise ProjectionError("精炼后的 Schema 校验未通过：" + "；".join(errors))
    repository.save_schema(schema)
    return schema
