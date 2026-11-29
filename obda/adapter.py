"""VirtualOntologyAdapter: duck-typed virtual backend for the query pipeline.

Exposes the same attribute surface as the legacy Ontology
(object_types / objects / links / link_types / data_mapping) so that
execute_query_plan / validate_result / build_provenance work unchanged.
Extra hooks (virtual_source, record_provenance, independent_view,
begin_scope / end_scope) are probed via getattr by the pipeline.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import networkx as nx

from .predicates import CompiledPredicate
from .sources import VirtualSource, normalize_row


def _node_id(type_name: str, pk: Any) -> str:
    return f"{type_name}:{pk}"


class VirtualTypeRows:
    """Lazy, ordered view of one object type's rows.

    Mapping protocol (get/items/contains/len) over rows fetched from the
    live source, ordered by the type's primary key. Every fetched row is
    recorded into the adapter's record_provenance side table.
    """

    def __init__(self, adapter: "VirtualOntologyAdapter", type_name: str,
                 pushdown: bool = True) -> None:
        self._adapter = adapter
        self._type_name = type_name
        self._pushdown = pushdown
        self._rows: Optional[Dict[str, Dict[str, Any]]] = None

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if self._rows is not None:
            return self._rows
        info = self._adapter.object_types[self._type_name]
        pk_field = info["primary_key"]
        table = self._adapter._table_for_type(self._type_name)
        pushed = None
        if self._pushdown:
            # S1 channel: no predicate pushdown here (plan-level pushdown
            # happens in the executor); this path only orders by key.
            pushed = CompiledPredicate(order_fields=[pk_field])
        else:
            pushed = CompiledPredicate(order_fields=[pk_field])
        result = self._adapter.source.fetch_rows(table, pushed=pushed)
        rows: Dict[str, Dict[str, Any]] = {}
        for row in result.rows:
            pk_value = row.get(pk_field)
            if pk_value is None or str(pk_value).strip() == "":
                continue
            key = str(pk_value)
            rows[key] = row
            self._adapter._record_provenance(
                _node_id(self._type_name, key), table, key, pk_field,
                result.fetched_at)
        self._rows = rows
        return rows

    # ---- mapping protocol ----
    def get(self, key: str, default=None):
        return self._load().get(str(key), default)

    def items(self):
        return self._load().items()

    def keys(self):
        return self._load().keys()

    def values(self):
        return self._load().values()

    def __contains__(self, key: object) -> bool:
        return str(key) in self._load()

    def __getitem__(self, key: str):
        return self._load()[str(key)]

    def __len__(self) -> int:
        return len(self._load())

    def __iter__(self):
        return iter(self._load())


class VirtualObjectStore:
    """Mapping of type name -> VirtualTypeRows, created on demand."""

    def __init__(self, adapter: "VirtualOntologyAdapter", pushdown: bool = True) -> None:
        self._adapter = adapter
        self._pushdown = pushdown
        self._views: Dict[str, VirtualTypeRows] = {}

    def get(self, type_name: str, default=None):
        if type_name not in self._adapter.object_types:
            return default if default is not None else {}
        if type_name not in self._views:
            self._views[type_name] = VirtualTypeRows(
                self._adapter, type_name, pushdown=self._pushdown)
        return self._views[type_name]

    def __contains__(self, type_name: object) -> bool:
        return str(type_name) in self._adapter.object_types

    def keys(self):
        return self._adapter.object_types.keys()

    def items(self):
        for type_name in self._adapter.object_types:
            yield type_name, self.get(type_name)


class VirtualOntologyAdapter:
    """Duck-typed virtual ontology backed by a live VirtualSource.

    object_types / link_types / data_mapping are plain dicts (schema layer,
    registered once). objects is a VirtualObjectStore; links is a lazily
    materialized MultiDiGraph built from join queries at query time.
    """

    def __init__(self, source: VirtualSource,
                 object_types: Dict[str, Dict[str, Any]],
                 link_types: Dict[str, Dict[str, Any]],
                 data_mapping: Dict[str, Dict[str, Any]]) -> None:
        self.source = source
        self.object_types = dict(object_types)
        self.link_types = dict(link_types)
        self.data_mapping = dict(data_mapping)
        self.objects = VirtualObjectStore(self)
        self._links: Optional[nx.MultiDiGraph] = None
        self._record_prov: Dict[str, Dict[str, Any]] = {}
        self._scope_depth = 0

    # ---- pipeline hooks (probed via getattr) ----
    @property
    def virtual_source(self) -> VirtualSource:
        return self.source

    @property
    def record_provenance(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._record_prov)

    def begin_scope(self) -> None:
        self._scope_depth += 1

    def end_scope(self) -> None:
        self._scope_depth = max(0, self._scope_depth - 1)
        if self._scope_depth == 0:
            self._links = None
            self.objects = VirtualObjectStore(self)
            self._record_prov = {}

    def independent_view(self) -> "VirtualOntologyAdapter":
        """S0 validation channel: fresh caches, no predicate pushdown."""
        view = VirtualOntologyAdapter(
            self.source, self.object_types, self.link_types, self.data_mapping)
        # S0 must not reuse any S1 cache
        return view

    # ---- internals ----
    def _table_for_type(self, type_name: str) -> str:
        mapping = self.data_mapping.get(type_name) or {}
        return str(mapping.get("source_name") or type_name)

    def _record_provenance(self, node_id: str, table: str, pk: str,
                           pk_field: str, fetched_at: str) -> None:
        self._record_prov[node_id] = {
            "source_id": self.source.source_id,
            "source_kind": self.source.source_kind,
            "table": table,
            "record_key": {pk_field: str(pk)},
            "fetched_at": fetched_at,
        }

    # ---- lazy edge graph ----
    @property
    def links(self) -> nx.MultiDiGraph:
        if self._links is not None:
            return self._links
        graph = nx.MultiDiGraph()
        # nodes: every object of every type (key columns only, cheap)
        for type_name, info in self.object_types.items():
            pk_field = info["primary_key"]
            table = self._table_for_type(type_name)
            keys = self.source.fetch_key_columns(table, [pk_field])
            for key in keys:
                if key is None or str(key).strip() == "":
                    continue
                graph.add_node(
                    _node_id(type_name, key),
                    type=type_name, pk=str(key), label=str(key))
        # edges: one join query per link type
        for link_name, info in self.link_types.items():
            source_type = str(info.get("source") or "")
            target_type = str(info.get("target") or "")
            source_property = str(info.get("source_property") or "")
            target_property = str(info.get("target_property") or "")
            if not (source_type and target_type and source_property and target_property):
                continue
            source_table = self._table_for_type(source_type)
            target_table = self._table_for_type(target_type)
            source_pk = self.object_types.get(source_type, {}).get("primary_key", "")
            target_pk = self.object_types.get(target_type, {}).get("primary_key", "")
            join_keys = [{
                "source_pk": source_pk, "target_pk": target_pk,
                "source_field": source_property, "target_field": target_property,
            }]
            pairs = self.source.fetch_join_pairs(
                source_table, target_table, join_keys)
            for src_pk, tgt_pk in pairs:
                src_node = _node_id(source_type, src_pk)
                tgt_node = _node_id(target_type, tgt_pk)
                if src_node in graph and tgt_node in graph:
                    graph.add_edge(
                        src_node, tgt_node, key=link_name, label=link_name,
                        relation_type=link_name,
                        source_type=source_type, target_type=target_type,
                        source_pk=str(src_pk), target_pk=str(tgt_pk),
                        description=str(info.get("description") or ""))
        self._links = graph
        return graph
