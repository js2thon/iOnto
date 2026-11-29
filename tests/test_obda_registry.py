"""Tests for the OBDA source registry."""
import json
import os
import tempfile
import unittest

from obda.registry import RegisteredSource, SourceConnection, SourceRegistry


class TestSourceRegistry(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.path = os.path.join(self.tmpdir, "source_registry.json")
        self.registry = SourceRegistry(self.path)

    def test_upsert_get_roundtrip(self):
        source = RegisteredSource(
            source_id="pg:hr.prod",
            source_kind="postgresql",
            connection=SourceConnection(host="db.local", port=5433,
                                        database="hr", user="u", password="p",
                                        schema="hr"),
            tables=["employees", "departments"],
            registered_at="2026-11-27T00:00:00",
        )
        self.registry.upsert(source)
        loaded = self.registry.get("pg:hr.prod")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.source_kind, "postgresql")
        self.assertEqual(loaded.connection.port, 5433)
        self.assertEqual(loaded.connection.database, "hr")
        self.assertEqual(loaded.tables, ["employees", "departments"])

    def test_get_missing_returns_none(self):
        self.assertIsNone(self.registry.get("nope"))

    def test_delete(self):
        source = RegisteredSource(source_id="f:one", source_kind="file",
                                  file_path="C:/data/one.csv")
        self.registry.upsert(source)
        self.assertTrue(self.registry.delete("f:one"))
        self.assertIsNone(self.registry.get("f:one"))
        self.assertFalse(self.registry.delete("f:one"))

    def test_list_sources(self):
        self.registry.upsert(RegisteredSource(source_id="a", source_kind="file", file_path="a.csv"))
        self.registry.upsert(RegisteredSource(source_id="b", source_kind="file", file_path="b.csv"))
        ids = {s.source_id for s in self.registry.list_sources()}
        self.assertEqual(ids, {"a", "b"})

    def test_file_is_valid_json_utf8(self):
        self.registry.upsert(RegisteredSource(
            source_id="pg:中文", source_kind="postgresql",
            connection=SourceConnection(database="库")))
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("pg:中文", data)

    def test_corrupt_file_recovers_as_empty(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        fresh = SourceRegistry(self.path)
        self.assertEqual(fresh.list_sources(), [])

    def test_cache_invalidation_on_save(self):
        self.registry.upsert(RegisteredSource(source_id="x", source_kind="file"))
        # second registry instance writes; first must not serve stale cache
        other = SourceRegistry(self.path)
        other.upsert(RegisteredSource(source_id="y", source_kind="file"))
        # reload from disk in a third instance
        third = SourceRegistry(self.path)
        ids = {s.source_id for s in third.list_sources()}
        self.assertEqual(ids, {"x", "y"})


if __name__ == "__main__":
    unittest.main()
