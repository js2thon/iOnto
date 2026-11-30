# Data-Source → TBox Pipeline

## Goal

Produce a high-quality V5 `OntologySchema` (TBox) from relational / file sources with:

1. Rule-based structure (stable IDs, identities, candidate relationships)
2. Optional LLM semantic enrichment (definitions, labels, hierarchy, enums)
3. Human review before semantic fields are applied

## API

```python
from ontology_domain import run_tbox_pipeline

result = run_tbox_pipeline(
    source_metadata=metadata,   # from source_metadata.extract_source_metadata
    version=1,
    detect_junction_tables=True,
    llm_client=None,            # optional OpenAI-compatible client
    llm_model="",
    auto_apply_suggestions=False,
)
schema = result.schema
print(result.steps, result.warnings)
```

## Rule layer highlights

- **Composite PK**: `primary_key_columns` on metadata / AutogenTable
- **PK scoring**: name patterns (`id`, `*_id`, `code`) + uniqueness + null rate
- **Junction tables**: two FKs + few payload columns → N:M `Relationship` (no intermediate ObjectType)
- **Type mapping**: uses SQL native types when available (`jsonb`, `numeric`, `timestamptz`, …)

## LLM layer

Prompt includes column samples, distinct/null counts, and existing descriptions.
Suggestions never mutate the schema until `apply_suggestions` (or `auto_apply_suggestions=True`).
`suggested_parent` is stored as `ObjectType.metadata["parent_object_type_name"]` and, when resolvable, `parent_object_type_id`.

## Tests

```bash
python -m unittest tests.test_tbox_pipeline -v
```


## UI wiring (Studio)

Streamlit entry points call `run_tbox_pipeline` via:

- `_autogenerate_v5_schema` after data load (prefers `source_metadata_v2`)
- metadata save on the Data Source page (re-runs TBox)
- `_autogenerate_v5_schema_from_ontology` after design rebuild (metadata + modeling overlays)

Status is stored in `st.session_state.v5_tbox_status` and shown on Modeling / Mapping / Graph pages.
