import unittest

from ontology_domain.business_object_discovery import discover_business_objects
from ontology_domain.schema_autogen import AutogenColumn, AutogenForeignKey, AutogenTable
from ontology_domain.tbox_pipeline import run_tbox_pipeline


class BusinessObjectDiscoveryTests(unittest.TestCase):
    def _table(self, name, source, key="", business_name="", pk_source="pg_constraint"):
        return AutogenTable(
            table=name,
            source_id=source,
            source_kind="postgresql",
            business_object_key=key,
            business_object_name=business_name,
            primary_key="customer_id",
            primary_key_columns=["customer_id"],
            primary_key_source=pk_source,
            columns=[
                AutogenColumn(name="customer_id", kind="integer", nullable=False, unique=True),
                AutogenColumn(name="name", kind="text", description="客户名称"),
            ],
        )

    def test_explicit_business_key_merges_sources_and_preserves_lineage(self):
        tables = {
            "crm_customer": self._table("crm_customer", "crm", "customer", "客户"),
            "erp_customer": self._table("erp_customer", "erp", "customer", "客户"),
        }
        result = discover_business_objects(tables)
        self.assertEqual(1, len(result["object_candidates"]))
        candidate = result["object_candidates"][0]
        self.assertEqual(["crm", "erp"], candidate["source_ids"])
        self.assertEqual("explicit_key", candidate["merge_policy"])
        self.assertEqual("pending", candidate["review_status"])
        name_prop = next(p for p in candidate["properties"] if p["name"] == "name")
        self.assertEqual(2, len(name_prop["source_fields"]))
        self.assertTrue(all(i["declared"] for i in candidate["identity_candidates"]))

    def test_heuristic_match_is_review_candidate_not_auto_merge(self):
        tables = {
            "customer": self._table("customer", "crm"),
            "customer_info": self._table("customer_info", "erp"),
        }
        result = discover_business_objects(tables)
        self.assertEqual(2, len(result["object_candidates"]))
        self.assertEqual(1, len(result["merge_candidates"]))
        self.assertFalse(result["merge_candidates"][0]["auto_merge"])
        self.assertEqual("pending_review", result["merge_candidates"][0]["status"])

    def test_foreign_key_becomes_relation_candidate_with_evidence(self):
        customer = self._table("customers", "crm")
        order = AutogenTable(
            table="orders", source_id="crm", source_kind="postgresql",
            columns=[AutogenColumn(name="id", kind="integer"),
                     AutogenColumn(name="customer_id", kind="integer")],
            primary_key="id", primary_key_columns=["id"],
            foreign_keys=[AutogenForeignKey(
                "orders", "customer_id", "customers", "customer_id",
                constraint_name="fk_orders_customer",
            )],
        )
        result = discover_business_objects({"customers": customer, "orders": order})
        self.assertEqual(1, len(result["relation_candidates"]))
        relation = result["relation_candidates"][0]
        self.assertEqual("fk_orders_customer", relation["evidence"])
        self.assertEqual(1.0, relation["confidence"])
        self.assertIsNotNone(relation["target_object_candidate"])

    def test_approved_candidate_projects_deterministic_merged_tbox(self):
        metadata = {
            "crm_customer": {
                "source_id": "crm", "business_object_key": "customer",
                "business_object_name": "客户", "primary_key": "id",
                "primary_key_source": "pg_constraint",
                "columns": [
                    {"name": "id", "kind": "integer", "nullable": False, "unique": True},
                    {"name": "name", "kind": "text"},
                ], "foreign_keys": [],
            },
            "erp_customer": {
                "source_id": "erp", "business_object_key": "customer",
                "business_object_name": "客户", "primary_key": "id",
                "primary_key_source": "pg_constraint",
                "columns": [
                    {"name": "id", "kind": "integer", "nullable": False, "unique": True},
                    {"name": "name", "kind": "text"},
                ], "foreign_keys": [],
            },
        }
        draft = run_tbox_pipeline(source_metadata=metadata)
        candidate_id = draft.business_object_discovery["object_candidates"][0]["id"]
        approved = run_tbox_pipeline(
            source_metadata=metadata,
            approved_business_object_ids=[candidate_id],
        )
        self.assertEqual(1, len(approved.schema.object_types))
        self.assertEqual(2, len(approved.schema.identities))
        self.assertEqual(2, len(approved.schema.properties))
        self.assertEqual(candidate_id, next(iter(approved.schema.object_types.values())).metadata["business_object_candidate_id"])
        self.assertEqual(1, len(approved.business_object_projection["projected"]))
        self.assertEqual([], approved.schema.validate())

    def test_projection_blocks_incompatible_property_types(self):
        metadata = {
            "crm_customer": {
                "source_id": "crm", "business_object_key": "customer",
                "primary_key": "id",
                "columns": [{"name": "id", "kind": "integer"}, {"name": "status", "kind": "integer"}],
                "foreign_keys": [],
            },
            "erp_customer": {
                "source_id": "erp", "business_object_key": "customer",
                "primary_key": "id",
                "columns": [{"name": "id", "kind": "integer"}, {"name": "status", "kind": "text"}],
                "foreign_keys": [],
            },
        }
        draft = run_tbox_pipeline(source_metadata=metadata)
        candidate_id = draft.business_object_discovery["object_candidates"][0]["id"]
        result = run_tbox_pipeline(source_metadata=metadata, approved_business_object_ids=[candidate_id])
        self.assertEqual(2, len(result.schema.object_types))
        self.assertEqual("property_type_conflict", result.business_object_projection["blocked"][0]["reason"])

    def test_pipeline_exposes_discovery_without_silently_merging_tbox(self):
        metadata = {
            "customer_a": {
                "source_id": "crm", "business_object_key": "customer",
                "business_object_name": "客户",
                "primary_key": "id",
                "columns": [
                    {"name": "id", "kind": "integer", "nullable": False, "unique": True},
                    {"name": "name", "kind": "text"},
                ],
                "foreign_keys": [],
            },
            "customer_b": {
                "source_id": "erp", "business_object_key": "customer",
                "business_object_name": "客户",
                "primary_key": "id",
                "columns": [
                    {"name": "id", "kind": "integer", "nullable": False, "unique": True},
                    {"name": "name", "kind": "text"},
                ],
                "foreign_keys": [],
            },
        }
        result = run_tbox_pipeline(source_metadata=metadata)
        self.assertEqual(1, len(result.business_object_discovery["object_candidates"]))
        self.assertIn("business_object_discovery:objects=1", result.steps)
        # Existing TBox projection remains conservative until a merge is approved.
        self.assertEqual(2, len(result.schema.object_types))


if __name__ == "__main__":
    unittest.main()
