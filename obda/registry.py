"""Persistent registry of virtual data sources.

Credentials live only here (same trust level as llm_config.json for this
local desktop tool). Version snapshots and exports must never embed them;
they reference sources by source_id only.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SourceConnection:
    """Connection parameters for a PostgreSQL source."""
    host: str = "localhost"
    port: int = 5432
    database: str = ""
    user: str = ""
    password: str = ""
    schema: str = "public"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "host": self.host, "port": int(self.port),
            "database": self.database, "user": self.user,
            "password": self.password, "schema": self.schema,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SourceConnection":
        return cls(
            host=str(data.get("host") or "localhost"),
            port=int(data.get("port") or 5432),
            database=str(data.get("database") or ""),
            user=str(data.get("user") or ""),
            password=str(data.get("password") or ""),
            schema=str(data.get("schema") or "public"),
        )


@dataclass
class RegisteredSource:
    """A registered virtual source: identity + connection + table list."""
    source_id: str
    source_kind: str                      # "postgresql" | "file"
    connection: Optional[SourceConnection] = None   # postgresql only
    file_path: str = ""                   # file only
    tables: List[str] = field(default_factory=list)
    status: str = "active"                # active | unreachable
    registered_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "tables": list(self.tables),
            "status": self.status,
            "registered_at": self.registered_at,
        }
        if self.connection is not None:
            data["connection"] = self.connection.to_dict()
        if self.file_path:
            data["file_path"] = self.file_path
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RegisteredSource":
        conn = data.get("connection")
        return cls(
            source_id=str(data.get("source_id") or ""),
            source_kind=str(data.get("source_kind") or "file"),
            connection=SourceConnection.from_dict(conn) if isinstance(conn, dict) else None,
            file_path=str(data.get("file_path") or ""),
            tables=[str(t) for t in data.get("tables") or []],
            status=str(data.get("status") or "active"),
            registered_at=str(data.get("registered_at") or ""),
        )


class SourceRegistry:
    """JSON-file backed registry with atomic writes (UTF-8, Windows-safe)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._cache: Optional[Dict[str, Dict[str, Any]]] = None

    # ---- persistence ----
    def _load(self) -> Dict[str, Dict[str, Any]]:
        if self._cache is not None:
            return self._cache
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        self._cache = {str(k): v for k, v in data.items() if isinstance(v, dict)}
        return self._cache

    def _save(self, data: Dict[str, Dict[str, Any]]) -> None:
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".obda-registry-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        self._cache = data

    # ---- API ----
    def upsert(self, source: RegisteredSource) -> None:
        data = self._load()
        data[source.source_id] = source.to_dict()
        self._save(data)

    def get(self, source_id: str) -> Optional[RegisteredSource]:
        data = self._load()
        raw = data.get(str(source_id))
        return RegisteredSource.from_dict(raw) if raw is not None else None

    def delete(self, source_id: str) -> bool:
        data = self._load()
        if str(source_id) not in data:
            return False
        del data[str(source_id)]
        self._save(data)
        return True

    def list_sources(self) -> List[RegisteredSource]:
        data = self._load()
        return [RegisteredSource.from_dict(v) for v in data.values()]
